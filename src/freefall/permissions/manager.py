"""Centralized Permission & Safety Manager for SKYDIVE (M6).

One decision point shared by voice, GUI, CLI, MCP, and every agent. Wraps
existing `safety.killswitch.KillSwitch`, `safety.egress.check`, and
`safety.acting.acting` while enforcing the 4 blueprint execution modes,
consequential approval boundaries, workspace/host/tool/budget limits,
untrusted-content isolation, and unified scrubbed audit logging.
"""

from __future__ import annotations

import threading
import time
from collections import deque
from contextlib import AbstractContextManager
from typing import Any

from ..core.contracts import (
    AuditEvent,
    ExecutionMode,
    PermissionDecision,
    PermissionOutcome,
    PermissionRequest,
    RiskTier,
    TaskNode,
)
from ..projects import ProjectStore
from ..redact import redact
from ..safety import KillSwitch
from ..safety.acting import acting as _acting_lock
from ..safety.egress import check as _egress_check
from .policy import (
    CONSEQUENTIAL_CATEGORIES,
    MUTATING_CATEGORIES,
    PERMISSION_ESCALATION_CATEGORIES,
    READ_ONLY_CATEGORIES,
    PermissionPolicy,
    host_allowed,
    path_within_workspaces,
)
from .untrusted import detect_injection_signals


class _OrchestratorGateAdapter:
    """Adapts PermissionManager to M5's ApprovalGate protocol."""

    def __init__(self, manager: PermissionManager, mode: ExecutionMode, agent: str = "") -> None:
        self._manager = manager
        self._mode = mode
        self._agent = agent

    def check(self, project_id: str, task: TaskNode) -> PermissionDecision:
        category = "deploy" if task.requires_approval else "exec"
        req = PermissionRequest(
            action=task.id,
            category=category,
            summary=task.title,
            mode=self._mode,
            project_id=project_id,
            task_id=task.id,
            agent=self._agent or task.owner_agent,
            risk_tier=task.risk_tier,
        )
        return self._manager.check(req).decision


class PermissionManager:
    """Single centralized authority for execution mode, safety, and audit decisions."""

    def __init__(
        self,
        *,
        policy: PermissionPolicy | None = None,
        store: ProjectStore | None = None,
        kill_switch: KillSwitch | None = None,
        max_audit_buffer: int = 1000,
    ) -> None:
        self.policy = policy or PermissionPolicy()
        self.store = store
        self.kill_switch = kill_switch or KillSwitch()
        self._lock = threading.Lock()
        self._audit_buffer: deque[AuditEvent] = deque(maxlen=max(1, int(max_audit_buffer)))
        self._steps_used = 0
        self._spent_usd = 0.0
        self._started_at = time.monotonic()

    def emergency_stop(self, reason: str = "Emergency stop triggered") -> None:
        self.kill_switch.trigger(redact(reason))

    @property
    def stopped(self) -> bool:
        return self.kill_switch.stopped

    def audit_log(self, *, limit: int = 100) -> list[AuditEvent]:
        with self._lock:
            return list(self._audit_buffer)[-max(1, int(limit)) :]

    def check_provider_egress(self, kind: str, spec: object, cfg: Any) -> str:
        """Delegate provider/decider egress verification to existing safety.egress.check."""
        return _egress_check(kind, spec, cfg)

    def acting_lock(self) -> AbstractContextManager[None]:
        """Delegate exclusive acting lock to existing safety.acting.acting."""
        return _acting_lock()

    def as_approval_gate(self, mode: ExecutionMode, *, agent: str = "") -> _OrchestratorGateAdapter:
        """Return an M5-compatible ApprovalGate bound to this manager."""
        return _OrchestratorGateAdapter(self, mode, agent=agent)

    def _has_matching_approval(self, req: PermissionRequest) -> bool:
        if self.store is None or not req.project_id or not req.task_id:
            return False
        appr = self.store.latest_approval(req.project_id, req.task_id)
        if not appr or appr["status"] != "approved":
            return False
        recorded_action = str(appr.get("action", "")).strip()
        return not recorded_action or recorded_action in {req.action, req.task_id}

    def _record_audit(self, req: PermissionRequest, outcome: PermissionOutcome, signals: list[str]) -> None:
        err = f"injection_signals={','.join(signals)}" if signals else ""
        result = (
            "denied"
            if outcome.decision == PermissionDecision.DENY
            else ("waiting" if outcome.decision == PermissionDecision.CONFIRM else "ok")
        )
        event = AuditEvent(
            project_id=req.project_id,
            task_id=req.task_id,
            agent=req.agent or "unknown",
            tool=req.action,
            permission_decision=outcome.decision,
            input_summary=redact(req.summary),
            output_summary=redact(f"[{outcome.rule}] {outcome.reason}"),
            result=result,
            error=err,
            timestamp=outcome.checked_at,
        )
        with self._lock:
            self._audit_buffer.append(event)
        if self.store is not None and req.project_id:
            self.store.record_audit(event)

    def check(
        self,
        req: PermissionRequest,
        *,
        cost_usd: float = 0.0,
        from_untrusted: bool = False,
        channel: str = "",
    ) -> PermissionOutcome:
        """Evaluate `req` against stop state, untrusted isolation, mode, and policy limits."""
        del channel  # Reserved for channel-specific annotations (voice/GUI/CLI/MCP share identical rules!)
        signals = detect_injection_signals(req.summary)
        cat = req.category.strip().lower()
        expand_flag = bool(req.details.get("expand_permissions"))

        def finish(
            decision: PermissionDecision,
            reason: str,
            rule: str,
            *,
            requires_human: bool = False,
        ) -> PermissionOutcome:
            outcome = PermissionOutcome(
                decision=decision,
                reason=reason,
                rule=rule,
                requires_human=requires_human,
            )
            self._record_audit(req, outcome, signals)
            return outcome

        # 1. Global emergency stop applies across every mode and channel
        if self.kill_switch.stopped:
            why = self.kill_switch.reason or "emergency stop active"
            return finish(PermissionDecision.DENY, f"blocked by emergency stop: {why}", "emergency_stop")

        # 2. Untrusted content can NEVER expand permissions or trigger non-read-only actions
        if expand_flag or cat in PERMISSION_ESCALATION_CATEGORIES:
            if from_untrusted:
                return finish(
                    PermissionDecision.DENY,
                    "untrusted content cannot grant or expand permissions",
                    "untrusted_permission_escalation",
                    requires_human=True,
                )
            return finish(
                PermissionDecision.CONFIRM,
                "permission/policy changes require explicit human approval",
                "permission_change",
                requires_human=True,
            )

        if from_untrusted and cat not in READ_ONLY_CATEGORIES:
            return finish(
                PermissionDecision.DENY,
                "untrusted content cannot authorize actions directly",
                "untrusted_cannot_act",
                requires_human=True,
            )

        # 3. Mode check for read-only vs non-read-only
        if req.mode == ExecutionMode.GUIDE and cat not in READ_ONLY_CATEGORIES:
            return finish(
                PermissionDecision.DENY,
                "Guide mode only recommends actions and performs no changes",
                "mode_guide",
            )

        if req.mode == ExecutionMode.DRY_RUN and cat not in READ_ONLY_CATEGORIES:
            return finish(
                PermissionDecision.DENY,
                "Dry Run mode previews actions without executing changes",
                "mode_dry_run",
            )

        # 4. Least-privilege tool allowlist (applies whenever configured)
        if self.policy.allowed_tools is not None and cat not in READ_ONLY_CATEGORIES:
            if req.action not in self.policy.allowed_tools:
                return finish(
                    PermissionDecision.DENY,
                    f"tool/action {req.action!r} is outside allowed_tools",
                    "tool_not_allowed",
                )

        # 5. Host allowlist check
        host = str(req.details.get("host", "")).strip()
        if host and self.policy.allowed_hosts and not host_allowed(host, self.policy.allowed_hosts):
            return finish(
                PermissionDecision.DENY,
                f"host {host!r} is outside allowed_hosts",
                "host_not_allowed",
            )

        # 6. Workspace containment for mutating actions when workspaces are configured
        if cat in MUTATING_CATEGORIES and req.target and self.policy.allowed_workspaces:
            if not path_within_workspaces(req.target, self.policy.allowed_workspaces):
                return finish(
                    PermissionDecision.DENY,
                    f"target {req.target!r} is outside authorized workspaces",
                    "workspace_boundary",
                )

        # 7. Consequential categories ALWAYS require explicit approval unless pre-approved for this task
        if cat in CONSEQUENTIAL_CATEGORIES:
            if self._has_matching_approval(req):
                pass  # Explicitly approved by human for this exact project/task
            else:
                return finish(
                    PermissionDecision.CONFIRM,
                    f"category {cat!r} requires explicit human approval",
                    "consequential_category",
                    requires_human=True,
                )

        # 8. Remaining mode-specific risk rules
        if cat in READ_ONLY_CATEGORIES:
            decision, reason, rule, human = (
                PermissionDecision.ALLOW,
                "read-only action permitted",
                "read_only",
                False,
            )
        elif req.mode == ExecutionMode.SUPERVISED:
            if req.risk_tier in (RiskTier.MEDIUM, RiskTier.HIGH, RiskTier.CRITICAL):
                if self._has_matching_approval(req):
                    decision, reason, rule, human = (
                        PermissionDecision.ALLOW,
                        "approved by human for this task",
                        "explicit_approval",
                        False,
                    )
                else:
                    decision, reason, rule, human = (
                        PermissionDecision.CONFIRM,
                        f"Supervised mode requests confirmation for {req.risk_tier.value}-risk action",
                        "supervised_risk",
                        True,
                    )
            else:
                decision, reason, rule, human = (
                    PermissionDecision.ALLOW,
                    "low-risk action permitted in Supervised mode",
                    "supervised_low_risk",
                    False,
                )
        else:
            # AUTONOMOUS_PROJECT (already cleared consequential, workspace, tool, and host bounds)
            if req.risk_tier == RiskTier.CRITICAL and not self._has_matching_approval(req):
                decision, reason, rule, human = (
                    PermissionDecision.CONFIRM,
                    "critical-risk action requires explicit human approval",
                    "critical_risk",
                    True,
                )
            else:
                decision, reason, rule, human = (
                    PermissionDecision.ALLOW,
                    "permitted within Autonomous Project bounds",
                    "autonomous_bounded",
                    False,
                )

        # 9. Atomic step, budget, and runtime bounds check + increment (never call finish() while holding _lock)
        limit_denial: tuple[str, str] | None = None
        if decision == PermissionDecision.ALLOW:
            with self._lock:
                if self._steps_used >= self.policy.max_steps:
                    limit_denial = (f"max_steps limit ({self.policy.max_steps}) reached", "step_limit")
                elif (
                    self.policy.max_budget_usd is not None
                    and (self._spent_usd + max(0.0, cost_usd)) > self.policy.max_budget_usd
                ):
                    limit_denial = (
                        f"budget limit (${self.policy.max_budget_usd:.2f}) would be exceeded",
                        "budget_limit",
                    )
                elif (
                    self.policy.max_runtime_s is not None
                    and (time.monotonic() - self._started_at) > self.policy.max_runtime_s
                ):
                    limit_denial = (
                        f"runtime limit ({self.policy.max_runtime_s:.1f}s) exceeded",
                        "runtime_limit",
                    )
                else:
                    self._steps_used += 1
                    self._spent_usd += max(0.0, cost_usd)

        if limit_denial is not None:
            return finish(PermissionDecision.DENY, limit_denial[0], limit_denial[1])
        return finish(decision, reason, rule, requires_human=human)
