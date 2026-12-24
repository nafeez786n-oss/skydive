"""Crash/restart recovery and external-state reconciliation (M5).

Follows blueprint section 11: never assume an interrupted external action
succeeded or failed blindly. Verify via `ExternalStateProbe` before retrying;
block with a clear reason if external state cannot be verified.
"""

from __future__ import annotations

import time
import uuid
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Protocol

from ..core.contracts import (
    AuditEvent,
    Checkpoint,
    PermissionDecision,
    RiskTier,
    TaskNode,
    TaskStatus,
    VerificationResult,
)
from ..projects import ProjectStore


class ProbeStatus(str, Enum):
    NOT_APPLIED = "not_applied"
    APPLIED = "applied"
    UNKNOWN = "unknown"
    CHANGED = "changed"


@dataclass
class ProbeResult:
    status: ProbeStatus
    summary: str
    evidence: dict[str, Any] = field(default_factory=dict)


class ExternalStateProbe(Protocol):
    """Checks real external state before retrying an interrupted task."""

    def verify_task_effect(
        self,
        project_id: str,
        task: TaskNode,
        checkpoint: Checkpoint | None,
    ) -> ProbeResult: ...


@dataclass
class RecoveryReport:
    project_id: str
    checkpoint_id: str | None = None
    reconciled_done: list[str] = field(default_factory=list)
    reset_to_ready: list[str] = field(default_factory=list)
    blocked_unknown: list[str] = field(default_factory=list)
    resumed_from_approval: list[str] = field(default_factory=list)
    denied_approvals: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)


def recover_project(
    store: ProjectStore,
    project_id: str,
    *,
    probe: ExternalStateProbe | None = None,
) -> RecoveryReport:
    """Inspect persistent state after an interruption and reconcile safely."""
    plan = store.load_plan(project_id)
    latest_cp = store.latest_checkpoint(project_id)
    report = RecoveryReport(project_id=project_id, checkpoint_id=latest_cp.id if latest_cp else None)

    for task in plan.tasks:
        if task.status in (TaskStatus.RUNNING, TaskStatus.VERIFYING):
            task_cp = store.latest_checkpoint(project_id, task_id=task.id) or latest_cp
            has_recorded_effects = bool(task_cp and task_cp.task_id == task.id and task_cp.external_effects)

            if probe is not None:
                res = probe.verify_task_effect(project_id, task, task_cp)
                if res.status == ProbeStatus.APPLIED:
                    store.update_task_status(
                        project_id,
                        task.id,
                        TaskStatus.DONE,
                        verification=VerificationResult(
                            passed=True,
                            summary=f"recovered as already applied: {res.summary}",
                            checks=["external_state_probe"],
                            evidence=dict(res.evidence),
                        ),
                    )
                    report.reconciled_done.append(task.id)
                    store.record_audit(
                        AuditEvent(
                            project_id=project_id,
                            task_id=task.id,
                            agent=task.owner_agent,
                            tool="recovery_probe",
                            permission_decision=PermissionDecision.ALLOW,
                            output_summary=res.summary,
                            result="ok",
                            verification="external state verified applied",
                            checkpoint_id=task_cp.id if task_cp else "",
                        )
                    )
                elif res.status == ProbeStatus.NOT_APPLIED:
                    store.update_task_status(project_id, task.id, TaskStatus.READY, error="")
                    report.reset_to_ready.append(task.id)
                    store.record_audit(
                        AuditEvent(
                            project_id=project_id,
                            task_id=task.id,
                            agent=task.owner_agent,
                            tool="recovery_probe",
                            permission_decision=PermissionDecision.ALLOW,
                            output_summary=res.summary,
                            result="ok",
                            verification="external state verified not applied; safe to retry",
                            checkpoint_id=task_cp.id if task_cp else "",
                        )
                    )
                else:
                    msg = f"interrupted external state is {res.status.value}: {res.summary}; refusing blind retry"
                    store.update_task_status(project_id, task.id, TaskStatus.BLOCKED, error=msg)
                    report.blocked_unknown.append(task.id)
                    store.record_audit(
                        AuditEvent(
                            project_id=project_id,
                            task_id=task.id,
                            agent=task.owner_agent,
                            tool="recovery_probe",
                            permission_decision=PermissionDecision.DENY,
                            output_summary=res.summary,
                            result="error",
                            error=msg,
                            checkpoint_id=task_cp.id if task_cp else "",
                        )
                    )
            elif has_recorded_effects or task.risk_tier != RiskTier.LOW:
                msg = (
                    "interrupted task may have external side effects and no probe verified state; refusing blind retry"
                )
                store.update_task_status(project_id, task.id, TaskStatus.BLOCKED, error=msg)
                report.blocked_unknown.append(task.id)
                report.notes.append(f"blocked {task.id}: unverified external state")
                store.record_audit(
                    AuditEvent(
                        project_id=project_id,
                        task_id=task.id,
                        agent=task.owner_agent,
                        tool="recovery",
                        permission_decision=PermissionDecision.DENY,
                        result="error",
                        error=msg,
                        checkpoint_id=task_cp.id if task_cp else "",
                    )
                )
            else:
                store.update_task_status(project_id, task.id, TaskStatus.READY, error="")
                report.reset_to_ready.append(task.id)
                report.notes.append(f"reset low-risk interrupted task {task.id} to READY")

        elif task.status == TaskStatus.WAITING_APPROVAL:
            appr = store.latest_approval(project_id, task.id)
            if appr and appr["status"] == "approved":
                store.update_task_status(project_id, task.id, TaskStatus.READY, error="")
                report.resumed_from_approval.append(task.id)
            elif appr and appr["status"] == "denied":
                reason = appr.get("decision_reason") or "approval denied"
                store.update_task_status(project_id, task.id, TaskStatus.CANCELLED, error=reason)
                report.denied_approvals.append(task.id)

    if any(
        [
            report.reconciled_done,
            report.reset_to_ready,
            report.blocked_unknown,
            report.resumed_from_approval,
            report.denied_approvals,
        ]
    ):
        cp_id = f"cp-rec-{uuid.uuid4().hex[:10]}"
        store.record_checkpoint(
            Checkpoint(
                id=cp_id,
                project_id=project_id,
                state_summary=(
                    f"recovery: done={len(report.reconciled_done)} ready={len(report.reset_to_ready)} "
                    f"blocked={len(report.blocked_unknown)} approved={len(report.resumed_from_approval)} "
                    f"denied={len(report.denied_approvals)}"
                ),
                created_at=time.time(),
            )
        )
        report.checkpoint_id = cp_id

    return report
