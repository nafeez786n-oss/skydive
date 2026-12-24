"""Stable domain contracts for SKYDIVE's autonomous project architecture.

All dataclasses are JSON-serializable via `to_dict()` / `dataclasses.asdict()`
so persistent stores (M3), planner (M4), orchestrator/recovery (M5),
permissions (M6), routing (M9), agents (M10), and observability (M16) share
one typed vocabulary without coupling to implementation modules.
"""

from __future__ import annotations

import time
from dataclasses import asdict, dataclass, field
from enum import Enum
from typing import Any


class ExecutionMode(str, Enum):
    GUIDE = "guide"
    DRY_RUN = "dry_run"
    SUPERVISED = "supervised"
    AUTONOMOUS_PROJECT = "autonomous_project"


class RiskTier(str, Enum):
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"
    CRITICAL = "critical"


class PermissionDecision(str, Enum):
    ALLOW = "allow"
    CONFIRM = "confirm"
    DENY = "deny"


class TaskStatus(str, Enum):
    PENDING = "pending"
    READY = "ready"
    RUNNING = "running"
    WAITING_APPROVAL = "waiting_approval"
    BLOCKED = "blocked"
    VERIFYING = "verifying"
    DONE = "done"
    FAILED = "failed"
    CANCELLED = "cancelled"


@dataclass
class Deliverable:
    id: str
    kind: str  # file | repo | workflow | report | spreadsheet | presentation | url | other
    path_or_ref: str
    description: str = ""
    sha256: str = ""
    verified: bool = False


@dataclass
class VerificationResult:
    passed: bool
    summary: str
    checks: list[str] = field(default_factory=list)
    evidence: dict[str, Any] = field(default_factory=dict)
    checked_at: float = field(default_factory=time.time)


@dataclass
class TaskNode:
    id: str
    title: str
    milestone_id: str = ""
    description: str = ""
    owner_agent: str = "planner"
    depends_on: list[str] = field(default_factory=list)
    write_scope: list[str] = field(default_factory=list)
    acceptance_criteria: list[str] = field(default_factory=list)
    status: TaskStatus = TaskStatus.PENDING
    retries: int = 0
    max_retries: int = 2
    risk_tier: RiskTier = RiskTier.LOW
    requires_approval: bool = False
    deliverables: list[Deliverable] = field(default_factory=list)
    verification: VerificationResult | None = None
    error: str = ""


@dataclass
class Milestone:
    id: str
    title: str
    description: str = ""
    task_ids: list[str] = field(default_factory=list)
    acceptance_criteria: list[str] = field(default_factory=list)


@dataclass
class Objective:
    id: str
    goal: str
    constraints: list[str] = field(default_factory=list)
    deliverables: list[str] = field(default_factory=list)
    missing_questions: list[str] = field(default_factory=list)
    workspace: str = ""
    mode: ExecutionMode = ExecutionMode.SUPERVISED
    risk_tier: RiskTier = RiskTier.MEDIUM
    created_at: float = field(default_factory=time.time)


@dataclass
class ProjectPlan:
    project_id: str
    objective: Objective
    milestones: list[Milestone] = field(default_factory=list)
    tasks: list[TaskNode] = field(default_factory=list)
    decisions: list[dict[str, Any]] = field(default_factory=list)
    estimated_resources: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class PermissionRequest:
    action: str
    category: str  # send | purchase | publish | prod_automation | delete | share | security | infra | deploy | credential | exec | other
    summary: str
    mode: ExecutionMode
    project_id: str = ""
    task_id: str = ""
    agent: str = ""
    target: str = ""
    risk_tier: RiskTier = RiskTier.MEDIUM
    details: dict[str, Any] = field(default_factory=dict)


@dataclass
class PermissionOutcome:
    decision: PermissionDecision
    reason: str
    rule: str = ""
    requires_human: bool = False
    checked_at: float = field(default_factory=time.time)


@dataclass
class Checkpoint:
    id: str
    project_id: str
    task_id: str = ""
    state_summary: str = ""
    external_effects: list[str] = field(default_factory=list)
    git_ref: str = ""
    created_at: float = field(default_factory=time.time)
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass
class AuditEvent:
    project_id: str
    task_id: str
    agent: str
    tool: str
    permission_decision: PermissionDecision
    input_summary: str = ""
    output_summary: str = ""
    result: str = "ok"  # ok | error | denied | skipped | waiting
    verification: str = ""
    error: str = ""
    recovery_attempt: int = 0
    checkpoint_id: str = ""
    timestamp: float = field(default_factory=time.time)


@dataclass
class AgentSpec:
    name: str
    role: str
    allowed_tools: list[str] = field(default_factory=list)
    max_concurrent: int = 1
    max_steps: int = 25
    timeout_s: float = 300.0
    completion_criteria: list[str] = field(default_factory=list)


@dataclass
class ModelCapabilities:
    spec: str
    local: bool = False
    text: bool = True
    vision: bool = False
    tools: bool = False
    coding: bool = False
    realtime_audio: bool = False
    context_window: int = 0
    estimated_ram_gb: float = 0.0
    cost_in_per_1m: float = 0.0
    cost_out_per_1m: float = 0.0


@dataclass
class ResourceSnapshot:
    available_ram_gb: float = 0.0
    total_ram_gb: float = 0.0
    cpu_load_pct: float = 0.0
    disk_free_gb: float = 0.0
    loaded_local_models: list[str] = field(default_factory=list)
    active_heavy_tasks: int = 0
    thermal_state: str = "nominal"  # nominal | fair | serious | critical


def validate_plan_dag(plan: ProjectPlan) -> list[str]:
    """Return a list of structural errors in `plan` (empty list == valid DAG).

    Checks:
    - duplicate task IDs
    - duplicate milestone IDs
    - missing task dependency references
    - self-dependencies
    - milestone references to unknown task IDs
    - cycles in task dependencies (DFS three-color check)
    """
    errors: list[str] = []
    task_map: dict[str, TaskNode] = {}
    for task in plan.tasks:
        if not task.id.strip():
            errors.append("task has empty id")
            continue
        if task.id in task_map:
            errors.append(f"duplicate task id: {task.id}")
        task_map[task.id] = task

    milestone_ids: set[str] = set()
    for ms in plan.milestones:
        if not ms.id.strip():
            errors.append("milestone has empty id")
            continue
        if ms.id in milestone_ids:
            errors.append(f"duplicate milestone id: {ms.id}")
        milestone_ids.add(ms.id)
        for tid in ms.task_ids:
            if tid not in task_map:
                errors.append(f"milestone {ms.id!r} references unknown task {tid!r}")

    for task in task_map.values():
        if task.milestone_id and task.milestone_id not in milestone_ids:
            errors.append(f"task {task.id!r} references unknown milestone {task.milestone_id!r}")
        for dep in task.depends_on:
            if dep == task.id:
                errors.append(f"task {task.id!r} depends on itself")
            elif dep not in task_map:
                errors.append(f"task {task.id!r} depends on unknown task {dep!r}")

    # Three-color cycle detection: 0=unvisited, 1=visiting, 2=done
    state: dict[str, int] = {}

    def dfs(tid: str) -> None:
        state[tid] = 1
        for dep in task_map[tid].depends_on:
            if dep not in task_map or dep == tid:
                continue
            color = state.get(dep, 0)
            if color == 1:
                errors.append(f"dependency cycle detected involving {tid!r} -> {dep!r}")
            elif color == 0:
                dfs(dep)
        state[tid] = 2

    for tid in task_map:
        if state.get(tid, 0) == 0:
            dfs(tid)

    return errors
