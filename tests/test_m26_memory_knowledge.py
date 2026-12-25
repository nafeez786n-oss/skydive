"""Tests for M26 memory provenance, deduplication, expiry, cross-project isolation, and retrieval eval."""

from __future__ import annotations

from freefall.memory import (
    MemoryCategory,
    MemoryStore,
    add_deduped,
    evaluate_retrieval,
    purge_expired,
    summarize_project_memory,
)


def test_m26_dedup_provenance_expiry_isolation_and_eval() -> None:
    with MemoryStore() as mem:
        e1, created1 = add_deduped(
            mem,
            MemoryCategory.PROJECT_KNOWLEDGE,
            "Database",
            "Use SQLite",
            project_id="proj-a",
            source="arch_doc",
        )
        assert created1 is True and "src:arch_doc" in e1.tags

        e1_upd, created2 = add_deduped(
            mem,
            MemoryCategory.PROJECT_KNOWLEDGE,
            "database",
            "Use SQLite WAL",
            project_id="proj-a",
            source="audit",
        )
        assert created2 is False and e1_upd.id == e1.id and "WAL" in e1_upd.content

        # Project B private note must NEVER leak into Project A summary
        add_deduped(mem, MemoryCategory.PROJECT_KNOWLEDGE, "PrivateB", "Only for B", project_id="proj-b")
        add_deduped(mem, MemoryCategory.PREFERENCE, "GlobalPref", "Be concise", user_approved=True)
        add_deduped(mem, MemoryCategory.EXECUTION_TEMP, "Scratch", "Hidden temp", project_id="proj-a")

        summary_a = summarize_project_memory(mem, "proj-a")
        assert "SQLite WAL" in summary_a
        assert "Be concise" in summary_a
        assert "Only for B" not in summary_a
        assert "Hidden temp" not in summary_a

        # TTL expiry
        exp_e, _ = add_deduped(
            mem,
            MemoryCategory.PROJECT_KNOWLEDGE,
            "TempNote",
            "expires soon",
            project_id="proj-a",
            expires_at=100.0,
        )
        assert purge_expired(mem, now=50.0) == 0
        assert purge_expired(mem, now=150.0) == 1
        assert mem.get(exp_e.id) is None

        # Retrieval evaluation
        metrics = evaluate_retrieval(mem, [("SQLite", "proj-a", {e1.id})])
        assert metrics["hit_rate"] == 1.0 and metrics["avg_recall"] == 1.0
