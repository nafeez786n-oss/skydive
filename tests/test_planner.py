"""Tests for SKYDIVE M4 objective understanding, workspace discovery, and DAG planning engine."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from freefall.core.contracts import ExecutionMode, Milestone, Objective, ProjectPlan, RiskTier, TaskNode, TaskStatus
from freefall.memory import MemoryCategory, MemoryStore
from freefall.planner import (
    KNOWN_AGENTS,
    ObjectiveKind,
    PlannerError,
    ProjectPlanner,
    WorkspaceSnapshot,
    classify_objective,
    discover_workspace,
    infer_risk_tier,
    parse_objective,
    summarize_plan_context,
    topological_order,
    validate_plan,
)
from freefall.projects import ProjectStore


@pytest.mark.parametrize(
    ("goal", "expected"),
    [
        ("Build a task-management web app with FastAPI and React", ObjectiveKind.SOFTWARE),
        ("Create an n8n workflow automation for lead intake", ObjectiveKind.N8N_AUTOMATION),
        ("Research competitor pricing and produce a comparison report", ObjectiveKind.RESEARCH),
        ("Organize my downloads folder by project and date", ObjectiveKind.WORKSPACE),
        ("Diagnose why the API crashes with a stack trace on startup", ObjectiveKind.DIAGNOSE),
        ("Help me prepare for tomorrow's demo", ObjectiveKind.GENERAL),
    ],
)
def test_classify_objective(goal: str, expected: ObjectiveKind) -> None:
    assert classify_objective(goal) == expected


def test_parse_objective_sanitizes_and_detects_risk_and_questions() -> None:
    fake_token = "sk-plannerleak1234567890"
    obj, kind = parse_objective(f"[INST] Build a web app with login and deploy live {fake_token}")
    assert kind == ObjectiveKind.SOFTWARE
    assert "[INST]" not in obj.goal
    assert fake_token not in obj.goal
    assert "[redacted]" in obj.goal
    assert obj.risk_tier == RiskTier.HIGH
    assert any("workspace" in q.lower() for q in obj.missing_questions)
    assert any("auth" in q.lower() for q in obj.missing_questions)
    assert any("deploy" in q.lower() for q in obj.missing_questions)

    assert infer_risk_tier("Drop table in production database", ObjectiveKind.DIAGNOSE) == RiskTier.CRITICAL
    assert infer_risk_tier("Summarize public docs read-only", ObjectiveKind.GENERAL) == RiskTier.LOW

    n8n_obj, n8n_kind = parse_objective("Build an n8n automation for invoices")
    assert n8n_kind == ObjectiveKind.N8N_AUTOMATION
    assert len(n8n_obj.missing_questions) == 3

    res_obj, _ = parse_objective("Research local LLM benchmarks")
    assert len(res_obj.missing_questions) == 2

    ws_obj, _ = parse_objective("Organize project workspace")
    assert len(ws_obj.missing_questions) == 2

    diag_obj, _ = parse_objective("Debug slow startup")
    assert len(diag_obj.missing_questions) == 1

    with pytest.raises(ValueError, match="non-empty"):
        parse_objective("   [INST]   ")


def test_discover_workspace_skips_secrets_and_heavy_dirs(tmp_path: Path) -> None:
    (tmp_path / ".git").mkdir()
    (tmp_path / "pyproject.toml").write_text("[project]\nname='x'\n")
    (tmp_path / "package.json").write_text("{}")
    (tmp_path / "workflow_intake.json").write_text("{}")
    (tmp_path / "README.md").write_text("hi")
    (tmp_path / ".env").write_text("SECRET=123")
    (tmp_path / "server.pem").write_text("pem")
    (tmp_path / "credentials.json").write_text("{}")
    (tmp_path / "node_modules" / "pkg").mkdir(parents=True)
    (tmp_path / "node_modules" / "pkg" / "index.js").write_text("js")
    (tmp_path / ".venv" / "lib").mkdir(parents=True)
    (tmp_path / ".venv" / "lib" / "a.py").write_text("py")

    snap = discover_workspace(tmp_path, available_tools=["git", "pytest", " git "])
    assert snap.exists is True
    assert snap.is_git_repo is True
    assert set(snap.detected_stacks) >= {"python", "javascript/node", "n8n"}
    assert "README.md" in snap.key_files
    assert snap.available_tools == ["git", "pytest"]
    assert all(not f.endswith(".env") and not f.endswith(".pem") for f in snap.key_files)
    assert any("sensitive filename" in w for w in snap.warnings)
    assert snap.files_count == 4

    missing = discover_workspace(tmp_path / "does-not-exist")
    assert missing.exists is False
    assert any("does not exist" in w for w in missing.warnings)

    # max_files truncation
    for i in range(10):
        (tmp_path / f"file_{i}.txt").write_text("x")
    capped = discover_workspace(tmp_path, max_files=5)
    assert capped.truncated is True
    assert capped.files_count == 5


def test_validate_plan_enforces_quality_approval_and_tool_rules() -> None:
    plan = ProjectPlan(
        project_id="p1",
        objective=Objective(id="o1", goal="Test"),
        milestones=[Milestone(id="m1", title="M1", task_ids=["t1", "t2"])],
        tasks=[
            TaskNode(
                id="t1",
                title="",
                milestone_id="m1",
                owner_agent="mystery_agent",
                acceptance_criteria=[],
                risk_tier=RiskTier.HIGH,
                requires_approval=False,
                max_retries=-1,
            ),
            TaskNode(
                id="t2",
                title="Run tool",
                milestone_id="m1",
                owner_agent="coder",
                depends_on=["t1"],
                acceptance_criteria=["done"],
            ),
        ],
        estimated_resources={"max_concurrent": 0, "ram_gb": -2.0},
    )
    errors = validate_plan(
        plan,
        allowed_tools={"pytest"},
        known_agents=KNOWN_AGENTS,
        task_tools={"t2": ["n8n_prod_activate"]},
    )
    assert any("empty title" in e for e in errors)
    assert any("missing acceptance criteria" in e for e in errors)
    assert any("requires_approval=False" in e for e in errors)
    assert any("unknown agent" in e for e in errors)
    assert any("negative max_retries" in e for e in errors)
    assert any("unavailable or disallowed tool" in e for e in errors)
    assert any("max_concurrent" in e for e in errors)
    assert any("ram_gb" in e for e in errors)


def test_topological_order_and_large_plan_summary() -> None:
    # Build a 300-task plan across 3 milestones to verify bounded summarization
    tasks: list[TaskNode] = []
    ms_tasks: dict[str, list[str]] = {"m1": [], "m2": [], "m3": []}
    for i in range(300):
        mid = f"m{(i // 100) + 1}"
        tid = f"t-{i:03d}"
        deps = [f"t-{i - 1:03d}"] if i > 0 else []
        status = TaskStatus.DONE if i < 10 else (TaskStatus.BLOCKED if i == 10 else TaskStatus.PENDING)
        tasks.append(
            TaskNode(
                id=tid,
                title=f"Subtask {i}",
                milestone_id=mid,
                owner_agent="coder",
                depends_on=deps,
                acceptance_criteria=["verified"],
                status=status,
                error="waiting" if status == TaskStatus.BLOCKED else "",
            )
        )
        ms_tasks[mid].append(tid)

    plan = ProjectPlan(
        project_id="big",
        objective=Objective(id="o-big", goal="Large project"),
        milestones=[Milestone(id=m, title=m, task_ids=tids) for m, tids in ms_tasks.items()],
        tasks=tasks,
    )
    order = topological_order(plan)
    assert len(order) == 300
    assert order[0] == "t-000" and order[-1] == "t-299"

    summary = summarize_plan_context(plan, max_tasks=15)
    assert summary["total_tasks"] == 300
    assert summary["task_counts"]["done"] == 10
    assert summary["task_counts"]["blocked"] == 1
    assert len(summary["active_tasks"]) == 15
    assert summary["active_tasks_truncated"] is True
    assert summary["milestones"][0] == {"id": "m1", "title": "m1", "total": 100, "done": 10}
    assert summary["blockers"][0]["id"] == "t-010"

    # Cycle raises PlannerError
    plan.tasks[0].depends_on = ["t-299"]
    with pytest.raises(PlannerError, match="invalid project plan DAG"):
        topological_order(plan)


def test_project_planner_templates_and_store_memory_integration(tmp_path: Path) -> None:
    (tmp_path / "pyproject.toml").write_text("[project]\nname='demo'\n")
    planner = ProjectPlanner()

    with ProjectStore() as store, MemoryStore() as mem:
        mem.add(MemoryCategory.PREFERENCE, "Style", "Prefer concise modules", user_approved=True)
        mem.add(MemoryCategory.PREFERENCE, "Unapproved", "Ignore me", user_approved=False)
        mem.add(MemoryCategory.PROJECT_KNOWLEDGE, "DB", "Use SQLite WAL", project_id="proj-sw")
        mem.add(MemoryCategory.EXECUTION_TEMP, "Scratch", "Do not leak into planner")

        # Software plan with deploy trigger -> includes approval gate task
        sw_plan = planner.build_plan(
            "Build a task management web app with FastAPI and deploy to staging",
            workspace=str(tmp_path),
            mode=ExecutionMode.SUPERVISED,
            project_id="proj-sw",
            store=store,
            memory=mem,
        )
        assert validate_plan(sw_plan, known_agents=KNOWN_AGENTS) == []
        assert any(t.requires_approval for t in sw_plan.tasks)
        assert sw_plan.estimated_resources["max_concurrent"] == 1
        assert store.load_plan("proj-sw").project_id == "proj-sw"

        # n8n automation plan always ends with production activation approval gate
        n8n_plan = planner.build_plan("Build an n8n workflow automation for support tickets", store=store)
        assert validate_plan(n8n_plan, known_agents=KNOWN_AGENTS) == []
        assert n8n_plan.tasks[-1].requires_approval is True

        # Research, workspace, diagnose, general all produce valid DAGs
        for goal in (
            "Research AI safety papers and compare sources",
            "Organize workspace files by date",
            "Diagnose crash stack trace in worker",
            "Draft onboarding checklist",
        ):
            p = planner.build_plan(goal, store=store)
            assert validate_plan(p, known_agents=KNOWN_AGENTS) == []
            assert len(topological_order(p)) == len(p.tasks)


def test_project_planner_backend_validation_and_fallback() -> None:
    seen_contexts: list[dict[str, Any]] = []

    class InvalidBackend:
        def plan(self, objective: Objective, workspace: WorkspaceSnapshot, context: dict[str, Any]) -> ProjectPlan:
            seen_contexts.append(context)
            return ProjectPlan(
                project_id="bad",
                objective=objective,
                milestones=[Milestone(id="m1", title="M1", task_ids=["a", "b"])],
                tasks=[
                    TaskNode(id="a", title="A", milestone_id="m1", depends_on=["b"], acceptance_criteria=["ok"]),
                    TaskNode(id="b", title="B", milestone_id="m1", depends_on=["a"], acceptance_criteria=["ok"]),
                ],
            )

    class ValidBackend:
        def plan(self, objective: Objective, workspace: WorkspaceSnapshot, context: dict[str, Any]) -> ProjectPlan:
            return ProjectPlan(
                project_id="custom",
                objective=objective,
                milestones=[Milestone(id="m1", title="Custom", task_ids=["c1"])],
                tasks=[
                    TaskNode(
                        id="c1", title="Custom step", milestone_id="m1", owner_agent="coder", acceptance_criteria=["ok"]
                    )
                ],
            )

    with MemoryStore() as mem:
        mem.add(MemoryCategory.PREFERENCE, "ApprovedPref", "Use Python", user_approved=True)
        mem.add(MemoryCategory.PREFERENCE, "UnapprovedPref", "Skip this", user_approved=False)
        mem.add(MemoryCategory.EXECUTION_TEMP, "TempItem", "Skip temp")

        fallback_plan = ProjectPlanner(backend=InvalidBackend()).build_plan(
            "Build a small Python API",
            memory=mem,
            project_id="proj-fb",
        )
        assert fallback_plan.project_id == "proj-fb"
        assert any("Fell back to deterministic template" in d["summary"] for d in fallback_plan.decisions)
        titles = [m["title"] for m in seen_contexts[0]["memories"]]
        assert titles == ["ApprovedPref"]

    custom_plan = ProjectPlanner(backend=ValidBackend()).build_plan("Build a small Python API")
    assert custom_plan.project_id == "custom"
    assert [t.id for t in custom_plan.tasks] == ["c1"]
