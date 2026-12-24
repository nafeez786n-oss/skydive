"""Tests for SKYDIVE M3 persistent project state and category-separated memory stores."""

from __future__ import annotations

import stat
from pathlib import Path

import pytest

from freefall.core.contracts import (
    AuditEvent,
    Checkpoint,
    Deliverable,
    ExecutionMode,
    Milestone,
    Objective,
    PermissionDecision,
    ProjectPlan,
    RiskTier,
    TaskNode,
    TaskStatus,
    VerificationResult,
)
from freefall.memory import MemoryCategory, MemoryError, MemoryStore
from freefall.projects import ProjectStore, ProjectStoreError


def _sample_plan(project_id: str = "proj-1") -> ProjectPlan:
    obj = Objective(
        id="obj-1",
        goal="Build task tracker web app",
        constraints=["no paid APIs"],
        deliverables=["repo", "docs"],
        missing_questions=["Which auth provider?"],
        workspace="/tmp/workspace",
        mode=ExecutionMode.SUPERVISED,
        risk_tier=RiskTier.MEDIUM,
        created_at=1_700_000_000.0,
    )
    t1 = TaskNode(
        id="t1",
        title="Scaffold backend",
        milestone_id="m1",
        owner_agent="coder",
        write_scope=["backend/"],
        acceptance_criteria=["pytest passes"],
        risk_tier=RiskTier.LOW,
        deliverables=[
            Deliverable(
                id="del-1",
                kind="file",
                path_or_ref="backend/app.py",
                description="Main API module",
                sha256="abc123",
                verified=True,
            )
        ],
        verification=VerificationResult(
            passed=True,
            summary="unit tests ok",
            checks=["pytest"],
            evidence={"passed": 5},
            checked_at=1_700_000_010.0,
        ),
    )
    t2 = TaskNode(
        id="t2",
        title="Build frontend",
        milestone_id="m1",
        owner_agent="coder",
        depends_on=["t1"],
        requires_approval=True,
        risk_tier=RiskTier.HIGH,
    )
    t3 = TaskNode(
        id="t3",
        title="Write README",
        milestone_id="m2",
        owner_agent="docs",
        depends_on=["t2"],
    )
    return ProjectPlan(
        project_id=project_id,
        objective=obj,
        milestones=[
            Milestone(id="m1", title="MVP", task_ids=["t1", "t2"], acceptance_criteria=["app boots"]),
            Milestone(id="m2", title="Docs", task_ids=["t3"], acceptance_criteria=["README complete"]),
        ],
        tasks=[t1, t2, t3],
        decisions=[{"summary": "Use SQLite", "rationale": "Zero external deps", "task_id": "t1"}],
        estimated_resources={"ram_gb": 2.0, "max_concurrent": 1},
    )


def test_project_plan_roundtrip_and_idempotent_resave() -> None:
    with ProjectStore() as store:
        plan = _sample_plan()
        store.save_plan(plan)

        loaded = store.load_plan("proj-1")
        assert loaded.project_id == "proj-1"
        assert loaded.objective.goal == "Build task tracker web app"
        assert loaded.objective.mode == ExecutionMode.SUPERVISED
        assert loaded.objective.risk_tier == RiskTier.MEDIUM
        assert [m.id for m in loaded.milestones] == ["m1", "m2"]
        assert [t.id for t in loaded.tasks] == ["t1", "t2", "t3"]
        assert loaded.tasks[0].deliverables[0].id == "del-1"
        assert loaded.tasks[0].verification is not None
        assert loaded.tasks[0].verification.passed is True
        assert loaded.tasks[1].requires_approval is True
        assert loaded.estimated_resources == {"ram_gb": 2.0, "max_concurrent": 1}
        assert len(loaded.decisions) == 1
        assert loaded.decisions[0]["summary"] == "Use SQLite"

        # Re-saving the loaded plan must not duplicate decisions
        store.save_plan(loaded)
        reloaded = store.load_plan("proj-1")
        assert len(reloaded.decisions) == 1
        assert reloaded.decisions[0]["id"] == loaded.decisions[0]["id"]
        assert reloaded.decisions[0]["created_at"] == loaded.decisions[0]["created_at"]

        projects = store.list_projects()
        assert len(projects) == 1
        assert projects[0]["id"] == "proj-1"


def test_project_store_rejects_cyclic_dag() -> None:
    plan = _sample_plan()
    plan.tasks[0].depends_on = ["t3"]
    with ProjectStore() as store:
        with pytest.raises(ProjectStoreError, match="invalid project plan"):
            store.save_plan(plan)
        assert store.list_projects() == []


def test_project_store_save_plan_is_atomic_on_collision() -> None:
    with ProjectStore() as store:
        store.save_plan(_sample_plan("proj-1"))

        bad_plan = _sample_plan("proj-2")
        # del-1 already belongs to proj-1; save_plan must roll back proj-2 completely
        with pytest.raises(ProjectStoreError, match="already belongs to another project"):
            store.save_plan(bad_plan)

        assert [p["id"] for p in store.list_projects()] == ["proj-1"]
        with pytest.raises(ProjectStoreError, match="unknown project"):
            store.load_plan("proj-2")


def test_project_store_cross_project_decision_collision_rejected() -> None:
    with ProjectStore() as store:
        p1 = _sample_plan("proj-1")
        store.save_plan(p1)
        existing_dec = store.load_plan("proj-1").decisions[0]

        p2 = _sample_plan("proj-2")
        p2.tasks[0].deliverables[0].id = "del-2"
        p2.decisions = [{"id": existing_dec["id"], "summary": "hijack", "rationale": "x"}]
        with pytest.raises(ProjectStoreError, match="already belongs to another project"):
            store.save_plan(p2)

        assert store.load_plan("proj-1").decisions[0]["summary"] == "Use SQLite"


def test_ready_tasks_status_updates_and_summary() -> None:
    with ProjectStore() as store:
        store.save_plan(_sample_plan())
        assert [t.id for t in store.ready_tasks("proj-1")] == ["t1"]

        store.update_task_status(
            "proj-1",
            "t1",
            TaskStatus.DONE,
            verification=VerificationResult(passed=True, summary="all green"),
            retries=1,
        )
        t1 = store.get_task("proj-1", "t1")
        assert t1 is not None and t1.status == TaskStatus.DONE and t1.retries == 1
        assert [t.id for t in store.ready_tasks("proj-1")] == ["t2"]

        store.update_task_status("proj-1", "t2", TaskStatus.BLOCKED, error="needs approval")
        assert store.ready_tasks("proj-1") == []

        aid = store.request_approval("proj-1", "deploy", "deploy", "Deploy staging", task_id="t2")
        assert len(store.pending_approvals("proj-1")) == 1

        store.record_checkpoint(
            Checkpoint(
                id="cp-1",
                project_id="proj-1",
                task_id="t1",
                state_summary="backend done",
                external_effects=["created local branch"],
                git_ref="abc1234",
                metadata={"note": "safe"},
                created_at=1_700_000_020.0,
            )
        )
        latest = store.latest_checkpoint("proj-1")
        assert latest is not None and latest.id == "cp-1" and latest.git_ref == "abc1234"

        summary = store.project_summary("proj-1")
        assert summary["task_counts"] == {"done": 1, "blocked": 1, "pending": 1}
        assert summary["ready_task_ids"] == []
        assert summary["pending_approvals"] == 1
        assert summary["latest_checkpoint_id"] == "cp-1"
        assert summary["deliverable_count"] == 1
        assert summary["blockers"][0]["task_id"] == "t2"

        store.resolve_approval(aid, approved=True, reason="looks good")
        assert store.pending_approvals("proj-1") == []

        with pytest.raises(ProjectStoreError, match="unknown task"):
            store.update_task_status("proj-1", "missing", TaskStatus.DONE)
        with pytest.raises(ProjectStoreError, match="unknown approval"):
            store.resolve_approval("missing", approved=False)


def test_audit_events_and_secret_scrubbing() -> None:
    fake_token = "sk-testtoken1234567890abcdef"
    with ProjectStore() as store:
        store.save_plan(_sample_plan())
        store.record_decision("proj-1", f"Avoid leaking {fake_token}", rationale=f"key={fake_token}")
        store.record_audit(
            AuditEvent(
                project_id="proj-1",
                task_id="t1",
                agent="coder",
                tool="shell",
                permission_decision=PermissionDecision.ALLOW,
                input_summary=f"export API={fake_token}",
                output_summary="ok",
                result="ok",
                checkpoint_id="cp-1",
            )
        )
        store.record_audit(
            AuditEvent(
                project_id="proj-1",
                task_id="t2",
                agent="planner",
                tool="deploy",
                permission_decision=PermissionDecision.CONFIRM,
                input_summary="deploy prod",
                result="waiting",
            )
        )

        dec_text = store.load_plan("proj-1").decisions[-1]["summary"]
        assert fake_token not in dec_text
        assert "[redacted]" in dec_text

        all_events = store.audit_events("proj-1")
        assert len(all_events) == 2
        assert fake_token not in all_events[0]["input_summary"]
        assert "[redacted]" in all_events[0]["input_summary"]

        t1_events = store.audit_events("proj-1", task_id="t1")
        assert len(t1_events) == 1
        assert t1_events[0]["agent"] == "coder"


def test_project_store_disk_persistence_and_permissions(tmp_path: Path) -> None:
    db_dir = tmp_path / "private_dir"
    db_path = db_dir / "projects.sqlite"
    with ProjectStore(db_path) as store:
        store.save_plan(_sample_plan())
        store.record_checkpoint(Checkpoint(id="cp-disk", project_id="proj-1", state_summary="saved"))

    assert stat.S_IMODE(db_dir.stat().st_mode) == 0o700
    assert stat.S_IMODE(db_path.stat().st_mode) == 0o600

    with ProjectStore(db_path) as reopened:
        plan = reopened.load_plan("proj-1")
        assert plan.objective.goal == "Build task tracker web app"
        cp = reopened.latest_checkpoint("proj-1")
        assert cp is not None and cp.id == "cp-disk"


def test_memory_store_categories_search_update_delete_export() -> None:
    with MemoryStore() as mem:
        created = {}
        for cat in MemoryCategory:
            created[cat] = mem.add(
                cat,
                f"Title {cat.value}",
                f"Content for {cat.value}",
                project_id="p1" if cat == MemoryCategory.PROJECT_KNOWLEDGE else "",
                tags=f"tag-{cat.value}",
                user_approved=(cat == MemoryCategory.PREFERENCE),
            )

        assert len(mem.export_all()) == len(MemoryCategory)
        assert len(mem.search(category=MemoryCategory.PREFERENCE)) == 1
        assert len(mem.search(project_id="p1")) == 1
        assert len(mem.search("tag-procedure")) == 1

        updated = mem.update(created[MemoryCategory.DECISION].id, content="Revised decision", tags="v2")
        assert updated.content == "Revised decision"
        assert updated.tags == "v2"

        assert mem.clear_temp() == 1
        assert mem.search(category=MemoryCategory.EXECUTION_TEMP) == []
        assert len(mem.export_all()) == len(MemoryCategory) - 1

        assert mem.clear_category(MemoryCategory.PROJECT_KNOWLEDGE, project_id="other") == 0
        assert mem.clear_category(MemoryCategory.PROJECT_KNOWLEDGE, project_id="p1") == 1

        assert mem.delete(created[MemoryCategory.TASK_HISTORY].id) is True
        assert mem.delete("mem-nonexistent") is False

        with pytest.raises(MemoryError, match="unknown memory"):
            mem.update("mem-nonexistent", content="nope")


def test_memory_store_rejects_secrets_and_empty_updates() -> None:
    fake_token = "sk-memorysecret1234567890"
    with MemoryStore() as mem:
        with pytest.raises(MemoryError, match="possible credential or secret"):
            mem.add(MemoryCategory.PREFERENCE, "My API key", "value hidden")
        with pytest.raises(MemoryError, match="possible credential or secret"):
            mem.add(MemoryCategory.PROCEDURE, "Login", "Enter password here")
        with pytest.raises(MemoryError, match="must be non-empty"):
            mem.add(MemoryCategory.DECISION, "   ", "body")

        entry = mem.add(MemoryCategory.DECISION, "Token policy", f"Rotate {fake_token}", reject_secrets=False)
        assert fake_token not in entry.content
        assert "[redacted]" in entry.content

        with pytest.raises(MemoryError, match="possible credential or secret"):
            mem.update(entry.id, content="store my passphrase safely")
        with pytest.raises(MemoryError, match="must be non-empty"):
            mem.update(entry.id, title="   ")


def test_memory_store_disk_persistence_and_permissions(tmp_path: Path) -> None:
    db_dir = tmp_path / "mem_dir"
    db_path = db_dir / "memory.sqlite"
    with MemoryStore(db_path) as mem:
        entry = mem.add(MemoryCategory.PREFERENCE, "Editor", "Use VS Code", user_approved=True)
        entry_id = entry.id

    assert stat.S_IMODE(db_dir.stat().st_mode) == 0o700
    assert stat.S_IMODE(db_path.stat().st_mode) == 0o600

    with MemoryStore(db_path) as reopened:
        got = reopened.get(entry_id)
        assert got is not None
        assert got.title == "Editor"
        assert got.user_approved is True
