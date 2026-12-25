"""Fail-closed permission wrapper, parameter-bound approvals, and idempotency ledger (M27)."""

from __future__ import annotations

import hashlib
import json
import threading
import time
from dataclasses import dataclass, field
from typing import Any

from ..core.contracts import PermissionDecision, PermissionOutcome, PermissionRequest
from ..redact import redact


def canonical_action_digest(action: str, target: str = "", params: dict[str, Any] | None = None) -> str:
    """Compute a deterministic SHA-256 digest binding an approval to exact action + parameters."""
    payload = {"action": action.strip(), "target": target.strip(), "params": params or {}}
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def verify_approval_binding(
    *,
    approved_digest: str,
    action: str,
    target: str = "",
    params: dict[str, Any] | None = None,
    requested_by_agent: str = "",
    approved_by: str = "",
) -> tuple[bool, str]:
    """Verify exact parameter binding AND prevent an agent from approving its own action."""
    if requested_by_agent and approved_by and approved_by.strip().lower() == requested_by_agent.strip().lower():
        return False, f"agent {requested_by_agent!r} cannot approve its own action"
    if not approved_digest:
        return False, "approval record is missing parameter digest"
    actual = canonical_action_digest(action, target=target, params=params)
    if actual != approved_digest:
        return False, "approval parameters changed since approval was granted"
    return True, "approval matches exact action and parameters"


def fail_closed_check(
    manager: Any,
    req: PermissionRequest,
    **kwargs: Any,
) -> PermissionOutcome:
    """Invoke `manager.check(req)` and fail CLOSED (`DENY`) if the permission service fails."""
    if manager is None:
        return PermissionOutcome(
            decision=PermissionDecision.DENY,
            reason="permission service unavailable; failing closed",
            rule="fail_closed_unavailable",
            requires_human=True,
        )
    try:
        outcome = manager.check(req, **kwargs)
    except Exception as exc:  # noqa: BLE001 — security boundary must always fail closed
        return PermissionOutcome(
            decision=PermissionDecision.DENY,
            reason=f"permission check error ({redact(type(exc).__name__)}); failing closed",
            rule="fail_closed_error",
            requires_human=True,
        )
    if not isinstance(outcome, PermissionOutcome):
        return PermissionOutcome(
            decision=PermissionDecision.DENY,
            reason="permission service returned invalid outcome; failing closed",
            rule="fail_closed_invalid",
            requires_human=True,
        )
    return outcome


@dataclass
class IdempotencyLedger:
    """Thread-safe ledger preventing duplicate side-effecting executions."""

    _lock: threading.Lock = field(default_factory=threading.Lock)
    _seen: dict[str, tuple[float, Any]] = field(default_factory=dict)

    def has_completed(self, key: str) -> bool:
        with self._lock:
            return key in self._seen

    def get(self, key: str) -> Any | None:
        with self._lock:
            entry = self._seen.get(key)
            return entry[1] if entry is not None else None

    def record(self, key: str, result: Any) -> bool:
        """Record `key` if absent. Returns True if newly recorded, False if duplicate."""
        with self._lock:
            if key in self._seen:
                return False
            self._seen[key] = (time.time(), result)
            return True
