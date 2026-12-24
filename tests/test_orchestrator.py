"""Tests for SKYDIVE M5 orchestrator, write-scope batching, retries, approvals, and Test C recovery."""

from __future__ import annotations

import threading
import time
from pathlib import Path
from typing import Any

from freefall.core.contracts import (
    Checkpoint,
    Deliverable,
    Milestone,
    Objective,
    PermissionDecision,
    ProjectPlan,
    RiskTier,
    TaskNode,
    TaskStatus,
    VerificationResult,
)
from freefall.orchestrator import (
    ProbeResult,
    ProbeStatus,
    ProjectOrchestrator,
    TaskOutcome,
    effective_scopes,
    normalize_scope,
    recover_project,
    scopes_overlap,
    select_parallel_batch,
)
from freefall.projects import ProjectStore


def _ok_outcome(summary: str = "verified", **kwargs: Any) -> TaskOutcome:
    return TaskOutcome(
        succeeded=True,
        summary=summary,
        verification=VerificationResult(passed=True, summary=summary),
        **kwargs,
    )


def test_write_scope_normalization_and_parallel_batching() -> None:
    assert normalize_scope("backend/") == "backend"
    assert normalize_scope("./src/api/") == "src/api"
    assert normalize_scope("") == "*"
    assert normalize_scope("../outside") == "*"

    assert scopes_overlap(["src"], ["src/api"]) is True
    assert scopes_overlap(["backend"], ["frontend"]) is False
    assert scopes_overlap([], ["frontend"]) is False
    assert scopes_overlap(["*"], ["frontend"]) is True

    t_back = TaskNode(id="b", title="back", owner_agent="coder", write_scope=["backend/"], acceptance_criteria=["ok"])
    t_back2 = TaskNode(
        id="b2", title="back api", owner_agent="coder", write_scope=["backend/api"], acceptance_criteria=["ok"]
    )
    t_front = TaskNode(
        id="f", title="front", owner_agent="coder", write_scope=["frontend/"], acceptance_criteria=["ok"]
    )
    t_read = TaskNode(id="r", title="read", owner_agent="research", acceptance_criteria=["ok"])
    t_gate = TaskNode(
        id="g",
        title="deploy",
        owner_agent="qa",
        requires_approval=True,
        risk_tier=RiskTier.HIGH,
        acceptance_criteria=["ok"],
    )

    assert effective_scopes(t_read) == []
    assert effective_scopes(TaskNode(id="u", title="unscoped", owner_agent="coder", acceptance_criteria=["ok"])) == [
        "*"
    ]

    batch = select_parallel_batch([t_back, t_back2, t_front, t_read], max_concurrent=3)
    assert [t.id for t in batch] == ["b", "f", "r"]

    # Approval-gated task is never mixed into a batch with other tasks
    assert [t.id for t in select_parallel_batch([t_gate, t_front], max_concurrent=3)] == ["g"]
    assert [t.id for t in select_parallel_batch([t_front, t_gate], max_concurrent=3)] == ["f"]


def test_orchestrator_runs_disjoint_tasks_in_parallel_and_records_checkpoints() -> None:
    plan = ProjectPlan(
        project_id="par",
        objective=Objective(id="o1", goal="Parallel build"),
        milestones=[Milestone(id="m1", title="M1", task_ids=["t1", "t2", "t3"])],
        tasks=[
            TaskNode(
                id="t1",
                title="Backend",
                milestone_id="m1",
                owner_agent="coder",
                write_scope=["backend/"],
                acceptance_criteria=["ok"],
            ),
            TaskNode(
                id="t2",
                title="Frontend",
                milestone_id="m1",
                owner_agent="coder",
                write_scope=["frontend/"],
                acceptance_criteria=["ok"],
            ),
            TaskNode(
                id="t3",
                title="Integration",
                milestone_id="m1",
                owner_agent="tester",
                depends_on=["t1", "t2"],
                write_scope=["tests/"],
                acceptance_criteria=["ok"],
            ),
        ],
        estimated_resources={"max_concurrent": 2},
    )

    barrier = threading.Barrier(2, timeout=2.0)
    calls: list[str] = []

    class ParallelExec:
        def execute(self, project_id: str, task: TaskNode, context: dict[str, Any]) -> TaskOutcome:
            calls.append(task.id)
            if task.id in ("t1", "t2"):
                # Proves both disjoint tasks truly run concurrently
                barrier.wait()
            return _ok_outcome(
                f"{task.id} done",
                deliverables=[Deliverable(id=f"d-{task.id}", kind="file", path_or_ref=f"{task.id}.txt", verified=True)],
            )

    with ProjectStore() as store:
        store.save_plan(plan)
        orch = ProjectOrchestrator(store)
        report = orch.run("par", executor=ParallelExec(), max_concurrent=2)

        assert report.status == "completed"
        assert set(report.completed_tasks) == {"t1", "t2", "t3"}
        assert calls[-1] == "t3"
        assert report.checkpoints_created == 6  # pre + post for each of 3 tasks
        assert store.project_summary("par")["deliverable_count"] == 3
        assert len(store.audit_events("par")) == 3


def test_orchestrator_enforces_verification_and_retries_with_backoff() -> None:
    plan = ProjectPlan(
        project_id="retry",
        objective=Objective(id="o1", goal="Retry demo"),
        milestones=[Milestone(id="m1", title="M1", task_ids=["t1", "t2"])],
        tasks=[
            TaskNode(id="t1", title="Flaky", milestone_id="m1", max_retries=2, acceptance_criteria=["ok"]),
            TaskNode(id="t2", title="Unverified", milestone_id="m1", max_retries=0, acceptance_criteria=["ok"]),
        ],
    )

    attempts: dict[str, int] = {"t1": 0, "t2": 0}
    sleeps: list[float] = []

    class FlakyExec:
        def execute(self, project_id: str, task: TaskNode, context: dict[str, Any]) -> TaskOutcome:
            attempts[task.id] += 1
            if task.id == "t1":
                if attempts["t1"] == 1:
                    return TaskOutcome(succeeded=False, error="transient timeout", retryable=True)
                return _ok_outcome("recovered on attempt 2")
            # Succeeded flag True, but NO verification -> must NOT be marked DONE
            return TaskOutcome(succeeded=True, summary="claimed done", verification=None)

    with ProjectStore() as store:
        store.save_plan(plan)
        report = ProjectOrchestrator(store, require_verification=True).run(
            "retry", executor=FlakyExec(), backoff_base_s=0.5, sleep_fn=sleeps.append
        )
        assert report.status == "failed"
        assert attempts["t1"] == 2
        assert sleeps == [0.5]
        assert "t1" in report.completed_tasks
        assert "t2" in report.failed_tasks
        t2 = store.get_task("retry", "t2")
        assert t2 is not None and t2.status == TaskStatus.FAILED
        assert "missing required verification" in t2.error


def test_orchestrator_refuses_blind_retry_after_side_effect_failure() -> None:
    plan = ProjectPlan(
        project_id="fx",
        objective=Objective(id="o1", goal="Side effect safety"),
        milestones=[Milestone(id="m1", title="M1", task_ids=["t1"])],
        tasks=[
            TaskNode(
                id="t1", title="Create remote workflow", milestone_id="m1", max_retries=3, acceptance_criteria=["ok"]
            )
        ],
    )
    calls = 0

    class SideEffectExec:
        def execute(self, project_id: str, task: TaskNode, context: dict[str, Any]) -> TaskOutcome:
            nonlocal calls
            calls += 1
            return TaskOutcome(
                succeeded=False,
                error="response lost",
                external_effects=["POST /workflows -> 201?"],
                retryable=True,
            )

    with ProjectStore() as store:
        store.save_plan(plan)
        report = ProjectOrchestrator(store).run("fx", executor=SideEffectExec())
        assert calls == 1  # Never retried blindly!
        assert report.status == "blocked"
        t1 = store.get_task("fx", "t1")
        assert t1 is not None and t1.status == TaskStatus.BLOCKED
        assert "external side effects recorded" in t1.error


def test_orchestrator_approval_pause_and_resume() -> None:
    plan = ProjectPlan(
        project_id="apr",
        objective=Objective(id="o1", goal="Deploy flow"),
        milestones=[Milestone(id="m1", title="M1", task_ids=["t1", "t2"])],
        tasks=[
            TaskNode(id="t1", title="Build", milestone_id="m1", acceptance_criteria=["ok"]),
            TaskNode(
                id="t2",
                title="Deploy prod",
                milestone_id="m1",
                depends_on=["t1"],
                requires_approval=True,
                risk_tier=RiskTier.HIGH,
                acceptance_criteria=["approved"],
            ),
        ],
    )
    executed: list[str] = []

    class SimpleExec:
        def execute(self, project_id: str, task: TaskNode, context: dict[str, Any]) -> TaskOutcome:
            executed.append(task.id)
            return _ok_outcome(f"{task.id} ok")

    with ProjectStore() as store:
        store.save_plan(plan)
        orch = ProjectOrchestrator(store)
        first = orch.run("apr", executor=SimpleExec())
        assert first.status == "waiting_approval"
        assert executed == ["t1"]
        pending = store.pending_approvals("apr")
        assert len(pending) == 1

        # Approve and resume -> t1 must NOT re-run; t2 executes once
        store.resolve_approval(pending[0]["id"], approved=True, reason="LGTM")
        second = orch.run("apr", executor=SimpleExec())
        assert second.status == "completed"
        assert executed == ["t1", "t2"]


def test_orchestrator_deny_gate_and_cancel_signal() -> None:
    plan = ProjectPlan(
        project_id="deny",
        objective=Objective(id="o1", goal="Blocked"),
        milestones=[Milestone(id="m1", title="M1", task_ids=["t1"])],
        tasks=[TaskNode(id="t1", title="Forbidden", milestone_id="m1", acceptance_criteria=["ok"])],
    )

    class DenyGate:
        def check(self, project_id: str, task: TaskNode) -> PermissionDecision:
            return PermissionDecision.DENY

    class NeverExec:
        def execute(self, project_id: str, task: TaskNode, context: dict[str, Any]) -> TaskOutcome:
            raise AssertionError("must not execute")

    with ProjectStore() as store:
        store.save_plan(plan)
        orch = ProjectOrchestrator(store)
        rep = orch.run("deny", executor=NeverExec(), approval_gate=DenyGate())
        assert rep.status == "blocked"
        assert rep.blocked_tasks == ["t1"]

        orch.cancel()
        cancelled = orch.run("deny", executor=NeverExec())
        assert cancelled.status == "cancelled"
        assert cancelled.cancelled is True


def test_test_c_interrupted_long_running_project_recovery(tmp_path: Path) -> None:
    """Test C (Blueprint section 20): simulate crash mid-project across DB reopen.

    Verifies:
    - Completed task t1 is NOT repeated.
    - Interrupted side-effecting task t2 is reconciled as APPLIED via ExternalStateProbe
      and NOT re-executed (zero duplicate external side effects!).
    - Interrupted low-risk task t3 (probe=NOT_APPLIED) safely retries and finishes.
    - Interrupted unverified task t4 (probe=UNKNOWN) is BLOCKED instead of retried blindly.
    - Dependent task t5 waits until its deps are done (so remains PENDING because t4 is blocked).
    """
    db_path = tmp_path / "projects.sqlite"
    external_action_log: list[str] = []

    with ProjectStore(db_path) as store:
        plan = ProjectPlan(
            project_id="test-c",
            objective=Objective(id="o-c", goal="Long-running migration"),
            milestones=[Milestone(id="m1", title="Run", task_ids=["t1", "t2", "t3", "t4", "t5"])],
            tasks=[
                TaskNode(
                    id="t1", title="Prepare", milestone_id="m1", acceptance_criteria=["ok"], status=TaskStatus.DONE
                ),
                TaskNode(
                    id="t2",
                    title="Send invoice webhook",
                    milestone_id="m1",
                    depends_on=["t1"],
                    risk_tier=RiskTier.HIGH,
                    requires_approval=True,
                    acceptance_criteria=["sent once"],
                    status=TaskStatus.RUNNING,
                ),
                TaskNode(
                    id="t3",
                    title="Generate local draft",
                    milestone_id="m1",
                    depends_on=["t1"],
                    risk_tier=RiskTier.LOW,
                    acceptance_criteria=["file created"],
                    status=TaskStatus.RUNNING,
                ),
                TaskNode(
                    id="t4",
                    title="Update external CRM",
                    milestone_id="m1",
                    depends_on=["t1"],
                    risk_tier=RiskTier.MEDIUM,
                    acceptance_criteria=["crm updated"],
                    status=TaskStatus.VERIFYING,
                ),
                TaskNode(
                    id="t5",
                    title="Final summary",
                    milestone_id="m1",
                    depends_on=["t2", "t3", "t4"],
                    acceptance_criteria=["summary ready"],
                ),
            ],
        )
        store.save_plan(plan)
        # Seed pre-crash checkpoint with external effect on t2 (already happened before crash)
        store.record_checkpoint(
            Checkpoint(
                id="cp-crash-t2",
                project_id="test-c",
                task_id="t2",
                state_summary="invoking invoice webhook",
                external_effects=["POST https://example.test/invoice"],
                created_at=time.time(),
            )
        )
        external_action_log.append("t2-webhook-before-crash")

    class MockProbe:
        def verify_task_effect(self, project_id: str, task: TaskNode, checkpoint: Checkpoint | None) -> ProbeResult:
            if task.id == "t2":
                return ProbeResult(status=ProbeStatus.APPLIED, summary="invoice #42 exists remotely")
            if task.id == "t3":
                return ProbeResult(status=ProbeStatus.NOT_APPLIED, summary="draft file missing")
            return ProbeResult(status=ProbeStatus.UNKNOWN, summary="CRM API unreachable")

    class ResumeExec:
        def execute(self, project_id: str, task: TaskNode, context: dict[str, Any]) -> TaskOutcome:
            external_action_log.append(f"exec-{task.id}")
            return _ok_outcome(f"{task.id} completed on resume")

    # Simulate process restart by opening a brand-new ProjectStore on the same SQLite file
    with ProjectStore(db_path) as reopened:
        report = ProjectOrchestrator(reopened).run("test-c", executor=ResumeExec(), probe=MockProbe())

        assert report.recovery is not None
        assert report.recovery.reconciled_done == ["t2"]
        assert report.recovery.reset_to_ready == ["t3"]
        assert report.recovery.blocked_unknown == ["t4"]
        assert report.status == "blocked"

        # Crucial Test C assertion: t1 and t2 were NEVER re-executed!
        assert external_action_log == ["t2-webhook-before-crash", "exec-t3"]

        t2 = reopened.get_task("test-c", "t2")
        t3 = reopened.get_task("test-c", "t3")
        t4 = reopened.get_task("test-c", "t4")
        t5 = reopened.get_task("test-c", "t5")
        assert t2 is not None and t2.status == TaskStatus.DONE
        assert t3 is not None and t3.status == TaskStatus.DONE
        assert t4 is not None and t4.status == TaskStatus.BLOCKED
        assert t5 is not None and t5.status == TaskStatus.PENDING


def test_recover_project_blocks_interrupted_side_effect_without_probe() -> None:
    with ProjectStore() as store:
        plan = ProjectPlan(
            project_id="noprobe",
            objective=Objective(id="o1", goal="Crash test"),
            milestones=[Milestone(id="m1", title="M1", task_ids=["t1", "t2"])],
            tasks=[
                TaskNode(
                    id="t1",
                    title="Remote call",
                    milestone_id="m1",
                    risk_tier=RiskTier.MEDIUM,
                    acceptance_criteria=["ok"],
                    status=TaskStatus.RUNNING,
                ),
                TaskNode(
                    id="t2",
                    title="Pure local read",
                    milestone_id="m1",
                    risk_tier=RiskTier.LOW,
                    acceptance_criteria=["ok"],
                    status=TaskStatus.RUNNING,
                ),
            ],
        )
        store.save_plan(plan)
        rec = recover_project(store, "noprobe", probe=None)
        assert rec.blocked_unknown == ["t1"]
        assert rec.reset_to_ready == ["t2"]
