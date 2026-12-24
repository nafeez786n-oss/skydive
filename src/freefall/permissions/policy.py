"""Permission policies, consequential action categories, and workspace containment (M6)."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

# Blueprint section 16: actions that ALWAYS require explicit human approval
# (even in Autonomous Project mode) and are refused in Guide / Dry Run modes.
CONSEQUENTIAL_CATEGORIES: frozenset[str] = frozenset(
    {
        "send",
        "purchase",
        "publish",
        "prod_automation",
        "delete",
        "share",
        "security",
        "infra",
        "deploy",
        "credential",
    }
)

READ_ONLY_CATEGORIES: frozenset[str] = frozenset({"read", "inspect", "search", "plan"})

MUTATING_CATEGORIES: frozenset[str] = frozenset({"write", "edit", "create", "move", "delete", "exec", "install"})

PERMISSION_ESCALATION_CATEGORIES: frozenset[str] = frozenset({"permission_change", "grant_permission", "policy_change"})


@dataclass(frozen=True)
class PermissionPolicy:
    """Bounds enforced uniformly across Guide, Dry Run, Supervised, and Autonomous Project modes."""

    allowed_workspaces: tuple[str, ...] = ()
    allowed_tools: frozenset[str] | None = None
    allowed_hosts: frozenset[str] = frozenset()
    max_steps: int = 200
    max_budget_usd: float | None = None
    max_runtime_s: float | None = None


def path_within_workspaces(target: str, workspaces: tuple[str, ...]) -> bool:
    """Return True iff `target` resolves inside at least one authorized workspace root.

    Uses `resolve(strict=False)` + `is_relative_to()` to block `../` traversal
    and symlink escapes.
    """
    if not target.strip() or not workspaces:
        return False
    try:
        resolved_target = Path(target).expanduser().resolve(strict=False)
    except OSError:
        return False
    for ws in workspaces:
        if not ws.strip():
            continue
        try:
            resolved_ws = Path(ws).expanduser().resolve(strict=False)
            if resolved_target.is_relative_to(resolved_ws):
                return True
        except (OSError, ValueError):
            continue
    return False


def host_allowed(host: str, allowed_hosts: frozenset[str]) -> bool:
    """Return True if `host` matches an exact entry or subdomain rule (`.example.com`)."""
    if not allowed_hosts:
        return True
    cleaned = host.strip().lower().rstrip(".")
    if not cleaned:
        return False
    for entry in allowed_hosts:
        norm = entry.strip().lower().rstrip(".")
        if norm == "*":
            return True
        if norm.startswith(".") and (cleaned == norm[1:] or cleaned.endswith(norm)):
            return True
        if cleaned == norm:
            return True
    return False
