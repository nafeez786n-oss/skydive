"""Objective-driven project planning engine for SKYDIVE (M4).

Produces validated Milestone/TaskNode DAGs from natural-language objectives,
workspace snapshots, and optional memory context. Supports a pluggable
`PlannerBackend` (LLM planner) with strict validation and safe deterministic
fallback templates so planning always yields a verifiable, approval-aware DAG.
"""

from __future__ import annotations

import uuid
from typing import Any, Protocol

from ..core.contracts import ExecutionMode, Milestone, Objective, ProjectPlan, RiskTier, TaskNode
from ..memory import MemoryCategory, MemoryStore
from ..projects import ProjectStore
from .discovery import WorkspaceSnapshot, discover_workspace
from .objective import ObjectiveKind, parse_objective
from .validator import PlannerError, validate_plan

KNOWN_AGENTS: frozenset[str] = frozenset(
    {
        "planner",
        "research",
        "browser",
        "computer_use",
        "coder",
        "tester",
        "n8n",
        "docs",
        "data",
        "security",
        "qa",
    }
)


class PlannerBackend(Protocol):
    """Optional model-backed planner that proposes a structured ProjectPlan."""

    def plan(
        self,
        objective: Objective,
        workspace: WorkspaceSnapshot,
        context: dict[str, Any],
    ) -> ProjectPlan | None: ...


def _estimate_resources(kind: ObjectiveKind, mode: ExecutionMode) -> dict[str, Any]:
    """Conservative estimates tuned for an Apple Silicon MacBook Air M5 (16 GB)."""
    if mode in (ExecutionMode.GUIDE, ExecutionMode.DRY_RUN):
        return {"ram_gb": 0.5, "max_concurrent": 1, "profile": "lightweight"}
    if kind in (ObjectiveKind.SOFTWARE, ObjectiveKind.N8N_AUTOMATION):
        return {"ram_gb": 2.5, "max_concurrent": 1, "profile": "heavy_single"}
    if kind == ObjectiveKind.RESEARCH:
        return {"ram_gb": 1.0, "max_concurrent": 2, "profile": "io_bounded"}
    return {"ram_gb": 1.5, "max_concurrent": 1, "profile": "balanced"}


def _template_plan(
    project_id: str,
    objective: Objective,
    kind: ObjectiveKind,
    ws: WorkspaceSnapshot,
) -> ProjectPlan:
    ws_note = f"Workspace: {ws.root}" if ws.exists else "Workspace not yet populated"
    stacks_note = (
        f"Detected stacks: {', '.join(ws.detected_stacks)}" if ws.detected_stacks else "No existing stack detected"
    )

    if kind == ObjectiveKind.SOFTWARE:
        tasks = [
            TaskNode(
                id="t1-discover",
                title="Inspect workspace and requirements",
                milestone_id="m1-design",
                description=f"{ws_note}. {stacks_note}.",
                owner_agent="planner",
                acceptance_criteria=["Requirements, constraints, and existing repo structure documented"],
                risk_tier=RiskTier.LOW,
            ),
            TaskNode(
                id="t2-design",
                title="Design architecture and data model",
                milestone_id="m1-design",
                owner_agent="coder",
                depends_on=["t1-discover"],
                write_scope=["docs/"],
                acceptance_criteria=["Architecture, interfaces, and test plan recorded in project decisions"],
                risk_tier=RiskTier.LOW,
            ),
            TaskNode(
                id="t3-backend",
                title="Implement core backend and storage",
                milestone_id="m2-build",
                owner_agent="coder",
                depends_on=["t2-design"],
                write_scope=["backend/", "src/"],
                acceptance_criteria=["Backend modules implemented on isolated branch with unit tests"],
                risk_tier=RiskTier.MEDIUM,
            ),
            TaskNode(
                id="t4-frontend",
                title="Implement user interface and API integration",
                milestone_id="m2-build",
                owner_agent="coder",
                depends_on=["t2-design"],
                write_scope=["frontend/", "web/"],
                acceptance_criteria=["UI builds cleanly and connects to documented API endpoints"],
                risk_tier=RiskTier.MEDIUM,
            ),
            TaskNode(
                id="t5-verify",
                title="Run linters, tests, and debug failures",
                milestone_id="m3-verify",
                owner_agent="tester",
                depends_on=["t3-backend", "t4-frontend"],
                acceptance_criteria=["All unit/integration tests and lint checks pass with evidence recorded"],
                risk_tier=RiskTier.LOW,
            ),
            TaskNode(
                id="t6-security",
                title="Review security boundaries and secrets hygiene",
                milestone_id="m3-verify",
                owner_agent="security",
                depends_on=["t5-verify"],
                acceptance_criteria=["No hardcoded secrets, unsafe shell calls, or unapproved external egress"],
                risk_tier=RiskTier.LOW,
            ),
            TaskNode(
                id="t7-docs",
                title="Write documentation and package deliverables",
                milestone_id="m4-deliver",
                owner_agent="docs",
                depends_on=["t6-security"],
                write_scope=["docs/", "README.md"],
                acceptance_criteria=["Setup/test/run docs complete and deliverables checksummed"],
                risk_tier=RiskTier.LOW,
            ),
        ]
        milestones = [
            Milestone(id="m1-design", title="Discovery & Architecture", task_ids=["t1-discover", "t2-design"]),
            Milestone(id="m2-build", title="Core Implementation", task_ids=["t3-backend", "t4-frontend"]),
            Milestone(id="m3-verify", title="Testing & Security Review", task_ids=["t5-verify", "t6-security"]),
            Milestone(id="m4-deliver", title="Documentation & Packaging", task_ids=["t7-docs"]),
        ]
        if objective.risk_tier in (RiskTier.HIGH, RiskTier.CRITICAL):
            tasks.append(
                TaskNode(
                    id="t8-deploy-approval",
                    title="Request approval before publishing or deploying",
                    milestone_id="m4-deliver",
                    owner_agent="qa",
                    depends_on=["t7-docs"],
                    acceptance_criteria=["Explicit human approval granted before any external deployment or push"],
                    risk_tier=RiskTier.HIGH,
                    requires_approval=True,
                )
            )
            milestones[-1].task_ids.append("t8-deploy-approval")

    elif kind == ObjectiveKind.N8N_AUTOMATION:
        tasks = [
            TaskNode(
                id="t1-requirements",
                title="Map triggers, inputs, transformations, and failure cases",
                milestone_id="m1-spec",
                owner_agent="planner",
                acceptance_criteria=["Business process, trigger, and error paths documented"],
                risk_tier=RiskTier.LOW,
            ),
            TaskNode(
                id="t2-inspect-n8n",
                title="Inspect target n8n version and installed node schemas",
                milestone_id="m1-spec",
                owner_agent="n8n",
                depends_on=["t1-requirements"],
                acceptance_criteria=["Actual n8n version and supported node definitions verified"],
                risk_tier=RiskTier.LOW,
            ),
            TaskNode(
                id="t3-build-validate",
                title="Generate workflow and validate nodes, expressions, and connections",
                milestone_id="m2-build",
                owner_agent="n8n",
                depends_on=["t2-inspect-n8n"],
                acceptance_criteria=["Schema validation passes with zero fabricated credentials"],
                risk_tier=RiskTier.MEDIUM,
            ),
            TaskNode(
                id="t4-import-test",
                title="Import inactive workflow and execute safe test payload",
                milestone_id="m3-test",
                owner_agent="n8n",
                depends_on=["t3-build-validate"],
                acceptance_criteria=["Inactive test workflow run completes and execution logs are inspected"],
                risk_tier=RiskTier.MEDIUM,
            ),
            TaskNode(
                id="t5-repair-docs",
                title="Repair test failures and produce credential checklist & docs",
                milestone_id="m3-test",
                owner_agent="docs",
                depends_on=["t4-import-test"],
                acceptance_criteria=["Passing test evidence recorded alongside required credentials checklist"],
                risk_tier=RiskTier.LOW,
            ),
            TaskNode(
                id="t6-prod-approval",
                title="Request explicit approval before production activation",
                milestone_id="m4-activate",
                owner_agent="qa",
                depends_on=["t5-repair-docs"],
                acceptance_criteria=["Human approval recorded before activating workflow in production"],
                risk_tier=RiskTier.HIGH,
                requires_approval=True,
            ),
        ]
        milestones = [
            Milestone(
                id="m1-spec", title="Process Spec & Node Discovery", task_ids=["t1-requirements", "t2-inspect-n8n"]
            ),
            Milestone(id="m2-build", title="Workflow Generation & Validation", task_ids=["t3-build-validate"]),
            Milestone(
                id="m3-test", title="Inactive Test Run & Documentation", task_ids=["t4-import-test", "t5-repair-docs"]
            ),
            Milestone(id="m4-activate", title="Production Activation Gate", task_ids=["t6-prod-approval"]),
        ]

    elif kind == ObjectiveKind.RESEARCH:
        tasks = [
            TaskNode(
                id="t1-scope",
                title="Define research questions and evaluation criteria",
                milestone_id="m1-gather",
                owner_agent="planner",
                acceptance_criteria=["Key questions, recency window, and deliverable format defined"],
                risk_tier=RiskTier.LOW,
            ),
            TaskNode(
                id="t2-search",
                title="Gather multi-source evidence with URLs and timestamps",
                milestone_id="m1-gather",
                owner_agent="research",
                depends_on=["t1-scope"],
                acceptance_criteria=["Primary sources captured with traceable URLs and retrieval timestamps"],
                risk_tier=RiskTier.LOW,
            ),
            TaskNode(
                id="t3-compare",
                title="Cross-check claims and record disagreements",
                milestone_id="m2-synthesize",
                owner_agent="data",
                depends_on=["t2-search"],
                acceptance_criteria=["Claims compared across sources with conflicts flagged clearly"],
                risk_tier=RiskTier.LOW,
            ),
            TaskNode(
                id="t4-report",
                title="Produce final report and requested deliverables",
                milestone_id="m2-synthesize",
                owner_agent="docs",
                depends_on=["t3-compare"],
                acceptance_criteria=["Report cites all sources and matches requested format"],
                risk_tier=RiskTier.LOW,
            ),
            TaskNode(
                id="t5-qa",
                title="Verify citations, formatting, and completeness",
                milestone_id="m3-qa",
                owner_agent="qa",
                depends_on=["t4-report"],
                acceptance_criteria=["All deliverable files exist and citations match retrieved sources"],
                risk_tier=RiskTier.LOW,
            ),
        ]
        milestones = [
            Milestone(id="m1-gather", title="Scope & Multi-Source Gathering", task_ids=["t1-scope", "t2-search"]),
            Milestone(
                id="m2-synthesize", title="Analysis & Deliverable Production", task_ids=["t3-compare", "t4-report"]
            ),
            Milestone(id="m3-qa", title="Citation & Quality Review", task_ids=["t5-qa"]),
        ]

    elif kind == ObjectiveKind.WORKSPACE:
        tasks = [
            TaskNode(
                id="t1-inventory",
                title="Inventory authorized workspace files",
                milestone_id="m1-preview",
                owner_agent="planner",
                acceptance_criteria=["File inventory captured without modifying or deleting any files"],
                risk_tier=RiskTier.LOW,
            ),
            TaskNode(
                id="t2-preview",
                title="Build dry-run organization plan and backup manifest",
                milestone_id="m1-preview",
                owner_agent="docs",
                depends_on=["t1-inventory"],
                acceptance_criteria=["Move/rename mapping and rollback manifest generated"],
                risk_tier=RiskTier.LOW,
            ),
            TaskNode(
                id="t3-apply",
                title="Apply approved organization rules safely",
                milestone_id="m2-execute",
                owner_agent="computer_use",
                depends_on=["t2-preview"],
                acceptance_criteria=["Operations executed within authorized root with no unintended overwrites"],
                risk_tier=RiskTier.HIGH,
                requires_approval=True,
            ),
            TaskNode(
                id="t4-verify",
                title="Verify file existence and checksums",
                milestone_id="m2-execute",
                owner_agent="qa",
                depends_on=["t3-apply"],
                acceptance_criteria=["All expected files verified present and intact"],
                risk_tier=RiskTier.LOW,
            ),
        ]
        milestones = [
            Milestone(id="m1-preview", title="Inventory & Dry-Run Preview", task_ids=["t1-inventory", "t2-preview"]),
            Milestone(id="m2-execute", title="Approved Apply & Verification", task_ids=["t3-apply", "t4-verify"]),
        ]

    elif kind == ObjectiveKind.DIAGNOSE:
        tasks = [
            TaskNode(
                id="t1-repro",
                title="Reproduce issue and capture diagnostic evidence",
                milestone_id="m1-diagnose",
                owner_agent="tester",
                acceptance_criteria=["Symptom reproduced or exact logs/evidence collected"],
                risk_tier=RiskTier.LOW,
            ),
            TaskNode(
                id="t2-root-cause",
                title="Identify root cause and evaluate safe fixes",
                milestone_id="m1-diagnose",
                owner_agent="coder",
                depends_on=["t1-repro"],
                acceptance_criteria=["Root cause documented with minimal safe fix selected"],
                risk_tier=RiskTier.LOW,
            ),
            TaskNode(
                id="t3-fix",
                title="Apply minimal fix on isolated branch",
                milestone_id="m2-fix",
                owner_agent="coder",
                depends_on=["t2-root-cause"],
                acceptance_criteria=["Fix applied cleanly with diff reviewed"],
                risk_tier=RiskTier.MEDIUM,
            ),
            TaskNode(
                id="t4-regress",
                title="Run regression tests and report results",
                milestone_id="m2-fix",
                owner_agent="qa",
                depends_on=["t3-fix"],
                acceptance_criteria=["Issue no longer reproduces and regression tests pass"],
                risk_tier=RiskTier.LOW,
            ),
        ]
        milestones = [
            Milestone(id="m1-diagnose", title="Reproduce & Root Cause", task_ids=["t1-repro", "t2-root-cause"]),
            Milestone(id="m2-fix", title="Fix & Verify", task_ids=["t3-fix", "t4-regress"]),
        ]

    else:
        tasks = [
            TaskNode(
                id="t1-clarify",
                title="Clarify scope, constraints, and acceptance criteria",
                milestone_id="m1-plan",
                owner_agent="planner",
                acceptance_criteria=["Deliverables and constraints confirmed"],
                risk_tier=RiskTier.LOW,
            ),
            TaskNode(
                id="t2-execute",
                title="Execute core objective tasks",
                milestone_id="m2-work",
                owner_agent="planner",
                depends_on=["t1-clarify"],
                acceptance_criteria=["Core deliverables produced safely"],
                risk_tier=objective.risk_tier,
                requires_approval=objective.risk_tier in (RiskTier.HIGH, RiskTier.CRITICAL),
            ),
            TaskNode(
                id="t3-verify",
                title="Verify deliverables and write completion report",
                milestone_id="m3-done",
                owner_agent="qa",
                depends_on=["t2-execute"],
                acceptance_criteria=["All deliverables verified and limitations documented"],
                risk_tier=RiskTier.LOW,
            ),
        ]
        milestones = [
            Milestone(id="m1-plan", title="Clarify & Plan", task_ids=["t1-clarify"]),
            Milestone(id="m2-work", title="Execute", task_ids=["t2-execute"]),
            Milestone(id="m3-done", title="Verify & Report", task_ids=["t3-verify"]),
        ]

    return ProjectPlan(
        project_id=project_id,
        objective=objective,
        milestones=milestones,
        tasks=tasks,
        decisions=[
            {
                "summary": f"Classified objective as {kind.value} (risk={objective.risk_tier.value})",
                "rationale": f"{ws_note}; {stacks_note}",
                "task_id": tasks[0].id if tasks else "",
            }
        ],
        estimated_resources=_estimate_resources(kind, objective.mode),
    )


def _memory_context(memory: MemoryStore | None, project_id: str) -> list[dict[str, str]]:
    """Fetch a bounded, read-only slice of approved/project memories (never execution_temp)."""
    if memory is None:
        return []
    out: list[dict[str, str]] = []
    for entry in memory.search(category=MemoryCategory.PREFERENCE, limit=10):
        if entry.user_approved:
            out.append({"category": entry.category.value, "title": entry.title, "content": entry.content[:300]})
    for entry in memory.search(category=MemoryCategory.PROJECT_KNOWLEDGE, project_id=project_id, limit=10):
        out.append({"category": entry.category.value, "title": entry.title, "content": entry.content[:300]})
    return out


class ProjectPlanner:
    """High-level planner turning objectives into validated, persistent ProjectPlans."""

    def __init__(
        self,
        *,
        backend: PlannerBackend | None = None,
        known_agents: set[str] | frozenset[str] = KNOWN_AGENTS,
    ) -> None:
        self.backend = backend
        self.known_agents = set(known_agents)

    def build_plan(
        self,
        goal: str,
        *,
        workspace: str = "",
        mode: ExecutionMode = ExecutionMode.SUPERVISED,
        constraints: list[str] | None = None,
        deliverables: list[str] | None = None,
        available_tools: list[str] | None = None,
        project_id: str | None = None,
        store: ProjectStore | None = None,
        memory: MemoryStore | None = None,
        task_tools: dict[str, list[str]] | None = None,
    ) -> ProjectPlan:
        """Parse objective, discover workspace, build & validate DAG, and optionally persist."""
        pid = project_id or f"proj-{uuid.uuid4().hex[:12]}"
        objective, kind = parse_objective(
            goal,
            workspace=workspace,
            mode=mode,
            constraints=constraints,
            deliverables=deliverables,
        )
        ws = discover_workspace(workspace or None, available_tools=available_tools)
        allowed_tools = set(ws.available_tools) if available_tools is not None else None

        context: dict[str, Any] = {
            "kind": kind.value,
            "workspace": ws.summary(),
            "memories": _memory_context(memory, pid),
        }

        plan: ProjectPlan | None = None
        fallback_reason = ""
        if self.backend is not None:
            candidate = self.backend.plan(objective, ws, context)
            if candidate is not None:
                cand_errors = validate_plan(
                    candidate,
                    allowed_tools=allowed_tools,
                    known_agents=self.known_agents,
                    task_tools=task_tools,
                )
                if not cand_errors:
                    plan = candidate
                else:
                    fallback_reason = "backend plan rejected: " + "; ".join(cand_errors[:3])

        if plan is None:
            plan = _template_plan(pid, objective, kind, ws)
            if fallback_reason:
                plan.decisions.append(
                    {
                        "summary": "Fell back to deterministic template plan",
                        "rationale": fallback_reason,
                        "task_id": "",
                    }
                )

        errors = validate_plan(
            plan,
            allowed_tools=allowed_tools,
            known_agents=self.known_agents,
            task_tools=task_tools,
        )
        if errors:
            raise PlannerError("generated project plan is invalid: " + "; ".join(errors))

        if store is not None:
            store.save_plan(plan)
        return plan
