"""Dependency-aware, checkpointing ProjectOrchestrator for SKYDIVE (M5).

All SQLite writes happen on the orchestrator thread while independent tasks
with disjoint write scopes run in a bounded `ThreadPoolExecutor`.
"""

from __future__ import annotations

import threading
import time
import uuid
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Any, Protocol

from ..core.contracts import (
    AuditEvent,
    Checkpoint,
    Deliverable,
    PermissionDecision,
    TaskNode,
    TaskStatus,
    VerificationResult,
)
from ..projects import ProjectStore
from .recovery import ExternalStateProbe, RecoveryReport, recover_project
from .scopes import select_parallel_batch


@dataclass
class TaskOutcome:
    succeeded: bool
    summary: str = ""
    deliverables: list[Deliverable] = field(default_factory=list)
    verification: VerificationResult | None = None
    external_effects: list[str] = field(default_factory=list)
    error: str = ""
    retryable: bool = True
    git_ref: str = ""


class TaskExecutor(Protocol):
    """Executes a single TaskNode and returns its outcome + verification evidence."""

    def execute(self, project_id: str, task: TaskNode, context: dict[str, Any]) -> TaskOutcome: ...


class ApprovalGate(Protocol):
    """Lightweight permission hook (implemented fully by M6 permissions manager)."""

    def check(self, project_id: str, task: TaskNode) -> PermissionDecision: ...


@dataclass
class RunReport:
    project_id: str
    status: str  # completed | waiting_approval | blocked | failed | paused | cancelled
    completed_tasks: list[str] = field(default_factory=list)
    failed_tasks: list[str] = field(default_factory=list)
    blocked_tasks: list[str] = field(default_factory=list)
    waiting_approval_tasks: list[str] = field(default_factory=list)
    retried_tasks: list[str] = field(default_factory=list)
    checkpoints_created: int = 0
    cancelled: bool = False
    recovery: RecoveryReport | None = None
    summary: str = ""


class _DefaultApprovalGate:
    def check(self, project_id: str, task: TaskNode) -> PermissionDecision:
        return PermissionDecision.CONFIRM if task.requires_approval else PermissionDecision.ALLOW


class ProjectOrchestrator:
    """Runs a persisted ProjectPlan with checkpoints, bounded concurrency, and recovery."""

    def __init__(self, store: ProjectStore, *, require_verification: bool = True) -> None:
        self.store = store
        self.require_verification = require_verification
        self._cancel_event = threading.Event()
        self._pause_event = threading.Event()

    def cancel(self) -> None:
        self._cancel_event.set()

    def pause(self) -> None:
        self._pause_event.set()

    def reset_signals(self) -> None:
        self._cancel_event.clear()
        self._pause_event.clear()

    def _record_ckpt(
        self,
        project_id: str,
        task_id: str,
        summary: str,
        *,
        external_effects: list[str] | None = None,
        git_ref: str = "",
        prefix: str = "cp",
    ) -> str:
        cp_id = f"{prefix}-{uuid.uuid4().hex[:10]}"
        self.store.record_checkpoint(
            Checkpoint(
                id=cp_id,
                project_id=project_id,
                task_id=task_id,
                state_summary=summary,
                external_effects=list(external_effects or []),
                git_ref=git_ref,
                created_at=time.time(),
            )
        )
        return cp_id

    def _check_gate(
        self,
        project_id: str,
        task: TaskNode,
        gate: ApprovalGate,
    ) -> PermissionDecision:
        appr = self.store.latest_approval(project_id, task.id)
        if appr is not None:
            if appr["status"] == "approved":
                return PermissionDecision.ALLOW
            if appr["status"] == "denied":
                return PermissionDecision.DENY
            return PermissionDecision.CONFIRM
        return gate.check(project_id, task)

    def _handle_outcome(
        self,
        project_id: str,
        task: TaskNode,
        outcome: TaskOutcome,
        *,
        report: RunReport,
        backoff_base_s: float,
        sleep_fn: Callable[[float], None],
    ) -> None:
        # Never mark a task DONE without passing verification (blueprint section 18)
        ver = outcome.verification
        verified_ok = bool(ver.passed) if ver is not None else (not self.require_verification)
        effective_error = outcome.error
        if outcome.succeeded and not verified_ok:
            effective_error = (
                f"verification failed: {ver.summary}" if ver is not None else "missing required verification result"
            )

        if outcome.succeeded and verified_ok:
            for d in outcome.deliverables:
                self.store.record_deliverable(project_id, d, task_id=task.id)
            cp_id = self._record_ckpt(
                project_id,
                task.id,
                f"completed: {outcome.summary or task.title}",
                external_effects=outcome.external_effects,
                git_ref=outcome.git_ref,
                prefix="cp-post",
            )
            report.checkpoints_created += 1
            self.store.update_task_status(
                project_id,
                task.id,
                TaskStatus.DONE,
                error="",
                verification=ver,
            )
            report.completed_tasks.append(task.id)
            self.store.record_audit(
                AuditEvent(
                    project_id=project_id,
                    task_id=task.id,
                    agent=task.owner_agent,
                    tool="executor",
                    permission_decision=PermissionDecision.ALLOW,
                    output_summary=outcome.summary,
                    result="ok",
                    verification=ver.summary if ver else "unverified (require_verification=False)",
                    checkpoint_id=cp_id,
                )
            )
            return

        # Failure path: refuse blind retries when external side effects were emitted
        if outcome.external_effects:
            msg = f"{effective_error or 'task failed'} (external side effects recorded; refusing blind retry)"
            cp_id = self._record_ckpt(
                project_id,
                task.id,
                f"blocked after side effects: {msg}",
                external_effects=outcome.external_effects,
                git_ref=outcome.git_ref,
                prefix="cp-err",
            )
            report.checkpoints_created += 1
            self.store.update_task_status(project_id, task.id, TaskStatus.BLOCKED, error=msg, verification=ver)
            report.blocked_tasks.append(task.id)
            self.store.record_audit(
                AuditEvent(
                    project_id=project_id,
                    task_id=task.id,
                    agent=task.owner_agent,
                    tool="executor",
                    permission_decision=PermissionDecision.ALLOW,
                    result="error",
                    error=msg,
                    checkpoint_id=cp_id,
                )
            )
            return

        if outcome.retryable and task.retries < task.max_retries:
            attempt = task.retries + 1
            if backoff_base_s > 0:
                sleep_fn(backoff_base_s * (2 ** (attempt - 1)))
            self.store.update_task_status(
                project_id,
                task.id,
                TaskStatus.READY,
                error=effective_error or "retrying after failure",
                verification=ver,
                retries=attempt,
            )
            report.retried_tasks.append(task.id)
            self.store.record_audit(
                AuditEvent(
                    project_id=project_id,
                    task_id=task.id,
                    agent=task.owner_agent,
                    tool="executor",
                    permission_decision=PermissionDecision.ALLOW,
                    result="error",
                    error=effective_error or "retrying after failure",
                    recovery_attempt=attempt,
                )
            )
            return

        final_status = TaskStatus.FAILED if task.retries >= task.max_retries else TaskStatus.BLOCKED
        self.store.update_task_status(
            project_id,
            task.id,
            final_status,
            error=effective_error or "task failed",
            verification=ver,
        )
        if final_status == TaskStatus.FAILED:
            report.failed_tasks.append(task.id)
        else:
            report.blocked_tasks.append(task.id)
        self.store.record_audit(
            AuditEvent(
                project_id=project_id,
                task_id=task.id,
                agent=task.owner_agent,
                tool="executor",
                permission_decision=PermissionDecision.ALLOW,
                result="error",
                error=effective_error or "task failed",
                recovery_attempt=task.retries,
            )
        )

    def run(
        self,
        project_id: str,
        *,
        executor: TaskExecutor,
        max_concurrent: int | None = None,
        probe: ExternalStateProbe | None = None,
        approval_gate: ApprovalGate | None = None,
        backoff_base_s: float = 0.0,
        sleep_fn: Callable[[float], None] = time.sleep,
        max_iterations: int = 1000,
    ) -> RunReport:
        """Execute ready DAG tasks until complete, blocked, paused, cancelled, or awaiting approval."""
        gate = approval_gate or _DefaultApprovalGate()
        report = RunReport(project_id=project_id, status="completed")

        # 1. Recover any tasks left interrupted or resolved approvals
        plan = self.store.load_plan(project_id)
        needs_recovery = any(
            t.status in (TaskStatus.RUNNING, TaskStatus.VERIFYING, TaskStatus.WAITING_APPROVAL) for t in plan.tasks
        )
        if needs_recovery:
            rec = recover_project(self.store, project_id, probe=probe)
            report.recovery = rec
            report.completed_tasks.extend(rec.reconciled_done)
            report.blocked_tasks.extend(rec.blocked_unknown)

        conc = max(
            1,
            int(max_concurrent)
            if max_concurrent is not None
            else int(plan.estimated_resources.get("max_concurrent", 1)),
        )

        iterations = 0
        while iterations < max_iterations:
            iterations += 1
            if self._cancel_event.is_set():
                report.status = "cancelled"
                report.cancelled = True
                break
            if self._pause_event.is_set():
                report.status = "paused"
                break

            ready = self.store.ready_tasks(project_id)
            if not ready:
                break

            runnable: list[TaskNode] = []
            for task in ready:
                decision = self._check_gate(project_id, task, gate)
                if decision == PermissionDecision.CONFIRM:
                    if self.store.latest_approval(project_id, task.id) is None:
                        self.store.request_approval(
                            project_id,
                            action=task.id,
                            category="task_gate",
                            summary=task.title,
                            task_id=task.id,
                            risk_tier=task.risk_tier,
                        )
                    self.store.update_task_status(
                        project_id, task.id, TaskStatus.WAITING_APPROVAL, error="awaiting human approval"
                    )
                    report.waiting_approval_tasks.append(task.id)
                    self.store.record_audit(
                        AuditEvent(
                            project_id=project_id,
                            task_id=task.id,
                            agent=task.owner_agent,
                            tool="approval_gate",
                            permission_decision=PermissionDecision.CONFIRM,
                            input_summary=task.title,
                            result="waiting",
                        )
                    )
                elif decision == PermissionDecision.DENY:
                    self.store.update_task_status(
                        project_id, task.id, TaskStatus.BLOCKED, error="denied by approval gate"
                    )
                    report.blocked_tasks.append(task.id)
                    self.store.record_audit(
                        AuditEvent(
                            project_id=project_id,
                            task_id=task.id,
                            agent=task.owner_agent,
                            tool="approval_gate",
                            permission_decision=PermissionDecision.DENY,
                            input_summary=task.title,
                            result="denied",
                        )
                    )
                else:
                    runnable.append(task)

            if not runnable:
                break

            batch = select_parallel_batch(runnable, max_concurrent=conc)
            context = self.store.project_summary(project_id)

            # Pre-task checkpoint and RUNNING transition strictly on main thread
            for task in batch:
                self._record_ckpt(
                    project_id,
                    task.id,
                    f"starting: {task.title}",
                    prefix="cp-pre",
                )
                report.checkpoints_created += 1
                self.store.update_task_status(project_id, task.id, TaskStatus.RUNNING, error="")

            outcomes: list[tuple[TaskNode, TaskOutcome]] = []
            if len(batch) == 1:
                t = batch[0]
                try:
                    out = executor.execute(project_id, t, context)
                except Exception as exc:  # noqa: BLE001 — isolate task crashes into TaskOutcome
                    out = TaskOutcome(succeeded=False, error=f"{type(exc).__name__}: {exc}")
                outcomes.append((t, out))
            else:
                with ThreadPoolExecutor(max_workers=len(batch)) as pool:
                    futures = [(t, pool.submit(executor.execute, project_id, t, context)) for t in batch]
                    for t, fut in futures:
                        try:
                            out = fut.result()
                        except Exception as exc:  # noqa: BLE001
                            out = TaskOutcome(succeeded=False, error=f"{type(exc).__name__}: {exc}")
                        outcomes.append((t, out))

            for t, out in outcomes:
                self._handle_outcome(
                    project_id,
                    t,
                    out,
                    report=report,
                    backoff_base_s=backoff_base_s,
                    sleep_fn=sleep_fn,
                )

        if report.status not in ("cancelled", "paused"):
            final_plan = self.store.load_plan(project_id)
            statuses = [t.status for t in final_plan.tasks]
            if all(s == TaskStatus.DONE for s in statuses):
                report.status = "completed"
            elif any(s == TaskStatus.WAITING_APPROVAL for s in statuses):
                report.status = "waiting_approval"
            elif any(s == TaskStatus.FAILED for s in statuses):
                report.status = "failed"
            elif any(s == TaskStatus.BLOCKED for s in statuses):
                report.status = "blocked"
            else:
                report.status = "blocked"

        report.summary = (
            f"status={report.status} done={len(report.completed_tasks)} "
            f"failed={len(report.failed_tasks)} blocked={len(report.blocked_tasks)} "
            f"waiting_approval={len(report.waiting_approval_tasks)} "
            f"checkpoints={report.checkpoints_created}"
        )
        return report
