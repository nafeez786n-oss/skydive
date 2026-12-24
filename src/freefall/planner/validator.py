"""Extended plan validation, topological sorting, and bounded context summarization (M4)."""

from __future__ import annotations

from collections import deque
from typing import Any

from ..core.contracts import ProjectPlan, RiskTier, TaskStatus, validate_plan_dag


class PlannerError(ValueError):
    """Raised when an objective or generated ProjectPlan fails validation."""


def validate_plan(
    plan: ProjectPlan,
    *,
    allowed_tools: set[str] | None = None,
    known_agents: set[str] | None = None,
    task_tools: dict[str, list[str]] | None = None,
) -> list[str]:
    """Validate structural DAG invariants plus planning quality and safety boundaries.

    Returns an empty list when the plan is valid.
    """
    errors = list(validate_plan_dag(plan))

    for task in plan.tasks:
        if not task.title.strip():
            errors.append(f"task {task.id!r} has empty title")
        if not task.acceptance_criteria or not any(c.strip() for c in task.acceptance_criteria):
            errors.append(f"task {task.id!r} is missing acceptance criteria")
        if task.risk_tier in (RiskTier.HIGH, RiskTier.CRITICAL) and not task.requires_approval:
            errors.append(f"task {task.id!r} has risk_tier={task.risk_tier.value!r} but requires_approval=False")
        if known_agents is not None and task.owner_agent not in known_agents:
            errors.append(f"task {task.id!r} assigns unknown agent {task.owner_agent!r}")
        if task.max_retries < 0:
            errors.append(f"task {task.id!r} has negative max_retries")

    if allowed_tools is not None and task_tools:
        for tid, tools in task_tools.items():
            for tool in tools:
                if tool not in allowed_tools:
                    errors.append(f"task {tid!r} requires unavailable or disallowed tool {tool!r}")

    res = plan.estimated_resources
    if res:
        max_conc = res.get("max_concurrent")
        if max_conc is not None and (not isinstance(max_conc, int) or max_conc < 1):
            errors.append(f"estimated_resources.max_concurrent must be an int >= 1, got {max_conc!r}")
        ram_gb = res.get("ram_gb")
        if ram_gb is not None and (not isinstance(ram_gb, (int, float)) or ram_gb < 0):
            errors.append(f"estimated_resources.ram_gb must be a number >= 0, got {ram_gb!r}")

    return errors


def topological_order(plan: ProjectPlan) -> list[str]:
    """Return a deterministic topological ordering of task IDs (Kahn's algorithm)."""
    errors = validate_plan_dag(plan)
    if errors:
        raise PlannerError("invalid project plan DAG: " + "; ".join(errors))

    indegree: dict[str, int] = {t.id: 0 for t in plan.tasks}
    dependents: dict[str, list[str]] = {t.id: [] for t in plan.tasks}
    for task in plan.tasks:
        for dep in task.depends_on:
            indegree[task.id] += 1
            dependents[dep].append(task.id)

    queue: deque[str] = deque(sorted(tid for tid, deg in indegree.items() if deg == 0))
    order: list[str] = []
    while queue:
        current = queue.popleft()
        order.append(current)
        for nxt in sorted(dependents[current]):
            indegree[nxt] -= 1
            if indegree[nxt] == 0:
                queue.append(nxt)

    if len(order) != len(plan.tasks):
        raise PlannerError("dependency cycle prevented topological sort")
    return order


def summarize_plan_context(plan: ProjectPlan, *, max_tasks: int = 25) -> dict[str, Any]:
    """Produce a bounded, LLM-friendly snapshot suitable for plans with hundreds of subtasks."""
    limit = max(1, int(max_tasks))
    status_by_id = {t.id: t.status for t in plan.tasks}
    counts: dict[str, int] = {}
    blockers: list[dict[str, str]] = []
    ready_ids: list[str] = []
    active_window: list[dict[str, Any]] = []

    for task in plan.tasks:
        counts[task.status.value] = counts.get(task.status.value, 0) + 1
        if task.status in (TaskStatus.BLOCKED, TaskStatus.FAILED):
            blockers.append({"id": task.id, "title": task.title, "status": task.status.value, "error": task.error})
        is_ready = task.status in (TaskStatus.PENDING, TaskStatus.READY) and all(
            status_by_id.get(dep) == TaskStatus.DONE for dep in task.depends_on
        )
        if is_ready:
            ready_ids.append(task.id)
        if task.status != TaskStatus.DONE and len(active_window) < limit:
            active_window.append(
                {
                    "id": task.id,
                    "milestone_id": task.milestone_id,
                    "title": task.title,
                    "owner_agent": task.owner_agent,
                    "status": task.status.value,
                    "depends_on": list(task.depends_on),
                    "requires_approval": task.requires_approval,
                }
            )

    milestone_summaries = []
    task_map = {t.id: t for t in plan.tasks}
    for ms in plan.milestones:
        done = sum(1 for tid in ms.task_ids if tid in task_map and task_map[tid].status == TaskStatus.DONE)
        milestone_summaries.append({"id": ms.id, "title": ms.title, "total": len(ms.task_ids), "done": done})

    pending_total = sum(1 for t in plan.tasks if t.status != TaskStatus.DONE)
    return {
        "project_id": plan.project_id,
        "goal": plan.objective.goal,
        "mode": plan.objective.mode.value,
        "risk_tier": plan.objective.risk_tier.value,
        "total_tasks": len(plan.tasks),
        "task_counts": counts,
        "milestones": milestone_summaries,
        "ready_task_ids": ready_ids[:limit],
        "blockers": blockers[:limit],
        "active_tasks": active_window,
        "active_tasks_truncated": pending_total > len(active_window),
        "missing_questions": list(plan.objective.missing_questions),
        "estimated_resources": dict(plan.estimated_resources),
    }
