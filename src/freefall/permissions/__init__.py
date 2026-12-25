"""Centralized permission, safety, untrusted-data framing, and audit manager for SKYDIVE (M6)."""

from .binding import IdempotencyLedger, canonical_action_digest, fail_closed_check, verify_approval_binding
from .manager import PermissionManager
from .policy import (
    CONSEQUENTIAL_CATEGORIES,
    MUTATING_CATEGORIES,
    PERMISSION_ESCALATION_CATEGORIES,
    READ_ONLY_CATEGORIES,
    PermissionPolicy,
    host_allowed,
    path_within_workspaces,
)
from .untrusted import (
    UntrustedSource,
    can_expand_permissions,
    detect_injection_signals,
    wrap_untrusted,
)

__all__ = [
    "CONSEQUENTIAL_CATEGORIES",
    "IdempotencyLedger",
    "MUTATING_CATEGORIES",
    "PERMISSION_ESCALATION_CATEGORIES",
    "PermissionManager",
    "PermissionPolicy",
    "READ_ONLY_CATEGORIES",
    "UntrustedSource",
    "can_expand_permissions",
    "canonical_action_digest",
    "detect_injection_signals",
    "fail_closed_check",
    "host_allowed",
    "path_within_workspaces",
    "verify_approval_binding",
    "wrap_untrusted",
]
