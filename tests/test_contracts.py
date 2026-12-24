"""Unit tests for SKYDIVE core domain contracts and DAG validation (M2)."""

from __future__ import annotations

import json

from freefall.core import (
    AgentSpec,
    AuditEvent,
    Checkpoint,
    Deliverable,
    ExecutionMode,
    Milestone,
    ModelCapabilities,
    Objective,
    PermissionDecision,
    PermissionOutcome,
    PermissionRequest,
    ProjectPlan,
    ResourceSnapshot,
    RiskTier,
    TaskNode,
    TaskStatus,
    VerificationResult,
    validate_plan_dag,
)


def _sample_plan() -> ProjectPlan:
    obj = Objective(
        id="obj-1",
        goal="Build a task management web app",
        constraints=["local SQLite", "tests required"],
        deliverables=["frontend", "backend", "docs"],
        mode=ExecutionMode.SUPERVISED,
    )
    t1 = TaskNode(id="t1", title="Design schema", milestone_id="m1", owner_agent="planner")
    t2 = TaskNode(
        id="t2",
        title="Build API",
        milestone_id="m1",
        owner_agent="coding",
        depends_on=["t1"],
        deliverables=[Deliverable(id="d1", kind="file", path_or_ref="api/main.py")],
        verification=VerificationResult(passed=True, summary="pytest ok", checks=["pytest"]),
    )
    t3 = TaskNode(id="t3", title="Run E2E tests", milestone_id="m2", owner_agent="qa", depends_on=["t2"])
    m1 = Milestone(id="m1", title="Core app", task_ids=["t1", "t2"])
    m2 = Milestone(id="m2", title="Verification", task_ids=["t3"])
    return ProjectPlan(project_id="proj-1", objective=obj, milestones=[m1, m2], tasks=[t1, t2, t3])


def test_valid_plan_dag_passes_and_serializes():
    plan = _sample_plan()
    assert validate_plan_dag(plan) == []
    raw = json.dumps(plan.to_dict())
    parsed = json.loads(raw)
    assert parsed["project_id"] == "proj-1"
    assert parsed["objective"]["mode"] == "supervised"
    assert len(parsed["tasks"]) == 3


def test_dag_detects_cycle():
    plan = _sample_plan()
    plan.tasks[0].depends_on = ["t3"]
    errors = validate_plan_dag(plan)
    assert any("cycle" in e for e in errors)


def test_dag_detects_self_dependency_and_unknown_refs():
    obj = Objective(id="obj-2", goal="Test invalid refs")
    t1 = TaskNode(id="t1", title="Self", milestone_id="missing-ms", depends_on=["t1", "missing-task"])
    ms = Milestone(id="m1", title="M1", task_ids=["ghost"])
    plan = ProjectPlan(project_id="proj-2", objective=obj, milestones=[ms], tasks=[t1])
    errors = validate_plan_dag(plan)
    assert any("depends on itself" in e for e in errors)
    assert any("unknown task 'missing-task'" in e for e in errors)
    assert any("unknown milestone 'missing-ms'" in e for e in errors)
    assert any("unknown task 'ghost'" in e for e in errors)


def test_dag_detects_duplicate_ids():
    obj = Objective(id="obj-3", goal="Dupes")
    plan = ProjectPlan(
        project_id="proj-3",
        objective=obj,
        milestones=[Milestone(id="m1", title="A"), Milestone(id="m1", title="B")],
        tasks=[TaskNode(id="t1", title="A"), TaskNode(id="t1", title="B")],
    )
    errors = validate_plan_dag(plan)
    assert any("duplicate task id: t1" in e for e in errors)
    assert any("duplicate milestone id: m1" in e for e in errors)


def test_permission_checkpoint_audit_and_resource_contracts():
    req = PermissionRequest(
        action="activate_workflow",
        category="prod_automation",
        summary="Activate n8n workflow",
        mode=ExecutionMode.AUTONOMOUS_PROJECT,
        project_id="proj-1",
        task_id="t9",
        risk_tier=RiskTier.HIGH,
    )
    outcome = PermissionOutcome(
        decision=PermissionDecision.CONFIRM,
        reason="production automation requires approval",
        rule="prod_automation",
        requires_human=True,
    )
    cp = Checkpoint(id="cp-1", project_id="proj-1", task_id="t2", state_summary="API built")
    audit = AuditEvent(
        project_id="proj-1",
        task_id="t9",
        agent="n8n",
        tool="n8n.activate",
        permission_decision=outcome.decision,
        checkpoint_id=cp.id,
    )
    agent = AgentSpec(name="n8n", role="Automation builder", allowed_tools=["n8n.inspect", "n8n.test"])
    model = ModelCapabilities(spec="ollama:qwen3-vl:4b", local=True, vision=True, estimated_ram_gb=4.5)
    res = ResourceSnapshot(available_ram_gb=10.2, total_ram_gb=16.0, loaded_local_models=[model.spec])

    assert req.risk_tier == RiskTier.HIGH
    assert outcome.requires_human is True
    assert audit.permission_decision == PermissionDecision.CONFIRM
    assert agent.max_concurrent == 1
    assert model.local is True and model.vision is True
    assert res.total_ram_gb == 16.0
    assert TaskStatus.WAITING_APPROVAL.value == "waiting_approval"
