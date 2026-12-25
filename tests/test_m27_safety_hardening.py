"""Tests for M27 fail-closed permission wrapper, param-bound approvals, self-approval block, and idempotency."""

from __future__ import annotations

from freefall.core.contracts import ExecutionMode, PermissionDecision, PermissionRequest, RiskTier
from freefall.permissions import (
    IdempotencyLedger,
    canonical_action_digest,
    fail_closed_check,
    verify_approval_binding,
)


def test_m27_fail_closed_parameter_binding_and_idempotency() -> None:
    req = PermissionRequest(
        action="send_email",
        category="send",
        summary="Send invoice",
        mode=ExecutionMode.AUTONOMOUS_PROJECT,
        agent="n8n",
        risk_tier=RiskTier.HIGH,
    )

    # Missing or crashing permission service MUST fail closed
    assert fail_closed_check(None, req).decision == PermissionDecision.DENY

    class BrokenManager:
        def check(self, _req, **_kw):
            raise RuntimeError("db offline")

    out = fail_closed_check(BrokenManager(), req)
    assert out.decision == PermissionDecision.DENY and out.rule == "fail_closed_error"

    # Parameter-bound approval rejects tampered args & agent self-approval
    digest = canonical_action_digest("send_email", target="a@example.test", params={"amount": 100})
    ok, _ = verify_approval_binding(
        approved_digest=digest,
        action="send_email",
        target="a@example.test",
        params={"amount": 100},
        requested_by_agent="n8n",
        approved_by="human_user",
    )
    assert ok is True

    tampered, why = verify_approval_binding(
        approved_digest=digest,
        action="send_email",
        target="a@example.test",
        params={"amount": 9999},
        requested_by_agent="n8n",
        approved_by="human_user",
    )
    assert tampered is False and "parameters changed" in why

    self_ok, self_why = verify_approval_binding(
        approved_digest=digest,
        action="send_email",
        target="a@example.test",
        params={"amount": 100},
        requested_by_agent="n8n",
        approved_by="n8n",
    )
    assert self_ok is False and "cannot approve its own action" in self_why

    # Idempotency ledger blocks duplicate side-effect execution
    ledger = IdempotencyLedger()
    assert ledger.record("key-1", {"id": "ex-1"}) is True
    assert ledger.record("key-1", {"id": "ex-2"}) is False
    assert ledger.get("key-1") == {"id": "ex-1"}
