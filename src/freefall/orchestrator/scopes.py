"""Write-scope normalization and conflict-free parallel batch selection (M5)."""

from __future__ import annotations

import posixpath

from ..core.contracts import TaskNode

READ_ONLY_AGENTS: frozenset[str] = frozenset({"planner", "research", "security", "qa"})


def normalize_scope(scope: str) -> str:
    """Normalize a relative path prefix for deterministic overlap checks."""
    cleaned = scope.strip().replace("\\", "/")
    if not cleaned or cleaned in {".", "./", "*"}:
        return "*"
    norm = posixpath.normpath(cleaned).lstrip("/")
    if norm in {"", ".", ".."} or norm.startswith("../"):
        return "*"
    return norm.rstrip("/")


def effective_scopes(task: TaskNode) -> list[str]:
    """Return normalized write scopes for `task`.

    Tasks with no declared write_scope are non-conflicting only for known
    read-only agents; otherwise they acquire an exclusive root lock (`*`).
    """
    if task.write_scope:
        return sorted({normalize_scope(s) for s in task.write_scope})
    if task.owner_agent in READ_ONLY_AGENTS:
        return []
    return ["*"]


def _path_overlaps(a: str, b: str) -> bool:
    if a == "*" or b == "*":
        return True
    return a == b or a.startswith(b + "/") or b.startswith(a + "/")


def scopes_overlap(a: list[str], b: list[str]) -> bool:
    """Return True if any normalized scope in `a` collides with any in `b`."""
    if not a or not b:
        return False
    return any(_path_overlaps(x, y) for x in a for y in b)


def select_parallel_batch(
    ready: list[TaskNode],
    *,
    max_concurrent: int = 1,
    active_scopes: list[list[str]] | None = None,
) -> list[TaskNode]:
    """Select up to `max_concurrent` tasks with mutually disjoint write scopes.

    Approval-gated tasks are never combined into a batch with other tasks.
    """
    limit = max(1, int(max_concurrent))
    selected: list[TaskNode] = []
    reserved: list[list[str]] = [list(s) for s in (active_scopes or [])]

    for task in ready:
        if len(selected) >= limit:
            break
        if task.requires_approval:
            if not selected:
                selected.append(task)
            break
        t_scopes = effective_scopes(task)
        if any(scopes_overlap(t_scopes, other) for other in reserved):
            continue
        selected.append(task)
        reserved.append(t_scopes)
        if "*" in t_scopes:
            break
    return selected
