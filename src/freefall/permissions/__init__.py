"""Centralized permission, safety, untrusted-data framing, and audit manager for SKYDIVE (M6)."""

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
    "MUTATING_CATEGORIES",
    "PERMISSION_ESCALATION_CATEGORIES",
    "PermissionManager",
    "PermissionPolicy",
    "READ_ONLY_CATEGORIES",
    "UntrustedSource",
    "can_expand_permissions",
    "detect_injection_signals",
    "host_allowed",
    "path_within_workspaces",
    "wrap_untrusted",
]
