"""Provenance, deduplication, TTL expiry, strict isolation summaries, and retrieval eval (M26)."""

from __future__ import annotations

import re
import time
from typing import Any

from .store import MemoryCategory, MemoryEntry, MemoryStore

_EXP_RE = re.compile(r"(?:^|,)exp:(\d+(?:\.\d+)?)(?:,|$)")


def add_deduped(
    store: MemoryStore,
    category: MemoryCategory,
    title: str,
    content: str,
    *,
    project_id: str = "",
    tags: str = "",
    source: str = "",
    expires_at: float | None = None,
    user_approved: bool = False,
) -> tuple[MemoryEntry, bool]:
    """Insert a memory or update the existing matching `(category, project_id, title)`.

    Returns `(entry, created)`. Also attaches provenance (`src:...`) and optional
    expiry (`exp:...`) markers in tags.
    """
    tag_parts = [t.strip() for t in tags.split(",") if t.strip()]
    if source.strip():
        clean_src = re.sub(r"[^A-Za-z0-9._:/-]+", "_", source.strip())[:60]
        tag_parts = [t for t in tag_parts if not t.startswith("src:")] + [f"src:{clean_src}"]
    if expires_at is not None:
        tag_parts = [t for t in tag_parts if not t.startswith("exp:")] + [f"exp:{float(expires_at):.0f}"]
    merged_tags = ",".join(tag_parts)

    needle = title.strip().lower()
    for existing in store.search(category=category, project_id=project_id, limit=500):
        if existing.title.strip().lower() == needle:
            updated = store.update(
                existing.id,
                content=content,
                tags=merged_tags or existing.tags,
                user_approved=user_approved,
            )
            return updated, False
    created = store.add(
        category,
        title,
        content,
        project_id=project_id,
        tags=merged_tags,
        user_approved=user_approved,
    )
    return created, True


def purge_expired(store: MemoryStore, *, now: float | None = None) -> int:
    """Delete memory entries whose `exp:<epoch>` tag is strictly in the past."""
    ts = time.time() if now is None else now
    removed = 0
    for entry in store.search(limit=5000):
        m = _EXP_RE.search(entry.tags)
        if m and float(m.group(1)) <= ts:
            if store.delete(entry.id):
                removed += 1
    return removed


def summarize_project_memory(store: MemoryStore, project_id: str, *, max_items: int = 10) -> str:
    """Return a strictly project-isolated memory summary (no cross-project leaks, no temp state)."""
    lines: list[str] = []
    prefs = [e for e in store.search(category=MemoryCategory.PREFERENCE, limit=max_items) if e.user_approved]
    proj_items = [
        e
        for e in store.search(project_id=project_id, limit=max_items * 2)
        if e.category != MemoryCategory.EXECUTION_TEMP
    ][:max_items]
    for e in prefs:
        lines.append(f"[preference] {e.title}: {e.content[:180]}")
    for e in proj_items:
        lines.append(f"[{e.category.value}] {e.title}: {e.content[:180]}")
    return "\n".join(lines)


def evaluate_retrieval(
    store: MemoryStore,
    cases: list[tuple[str, str | None, set[str]]],
    *,
    limit: int = 5,
) -> dict[str, Any]:
    """Evaluate recall@k across `(query, project_id, expected_ids)` test cases."""
    if not cases:
        return {"cases": 0, "hit_rate": 0.0, "avg_recall": 0.0}
    hits = 0
    recall_sum = 0.0
    for query, pid, expected in cases:
        found = {e.id for e in store.search(query, project_id=pid, limit=limit)}
        if not expected:
            continue
        matched = found & expected
        if matched:
            hits += 1
        recall_sum += len(matched) / len(expected)
    return {
        "cases": len(cases),
        "hit_rate": round(hits / len(cases), 3),
        "avg_recall": round(recall_sum / len(cases), 3),
    }
