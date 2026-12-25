"""Persistent, searchable SQLite WAL memory store with clear category separation.

Categories (blueprint section 11):
- preference: user-approved preferences
- project_knowledge: facts scoped to a project_id
- task_history: completed task summaries
- decision: design/execution decisions and rationale
- procedure: reusable step-by-step procedures
- execution_temp: temporary scratch state (safe to purge anytime)

Supports inspect, search, edit, export, and delete. Disk files use 0600 inside
0700 parent directories. Secrets/passwords are rejected or scrubbed.
"""

from __future__ import annotations

import os
import re
import sqlite3
import time
import uuid
from dataclasses import asdict, dataclass
from enum import Enum
from pathlib import Path
from typing import Any

from ..redact import redact
from ..typed_text import scrub as scrub_typed

SCHEMA = """
CREATE TABLE IF NOT EXISTS memories (
  id TEXT PRIMARY KEY,
  category TEXT NOT NULL,
  project_id TEXT NOT NULL DEFAULT '',
  title TEXT NOT NULL,
  content TEXT NOT NULL,
  tags TEXT NOT NULL DEFAULT '',
  user_approved INTEGER NOT NULL DEFAULT 0,
  created_at REAL NOT NULL,
  updated_at REAL NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_memories_cat_proj ON memories(category, project_id, updated_at DESC);
"""

_SECRET_HINT = re.compile(
    r"\b(?:api[_ -]?key|secret|password|passcode|passphrase|access[_ -]?token|private[_ -]?key)\b",
    re.I,
)


class MemoryCategory(str, Enum):
    PREFERENCE = "preference"
    PROJECT_KNOWLEDGE = "project_knowledge"
    TASK_HISTORY = "task_history"
    DECISION = "decision"
    PROCEDURE = "procedure"
    EXECUTION_TEMP = "execution_temp"


class MemoryError(ValueError):
    """Rejected secret, invalid category, or unknown memory entry."""


@dataclass
class MemoryEntry:
    id: str
    category: MemoryCategory
    title: str
    content: str
    project_id: str = ""
    tags: str = ""
    user_approved: bool = False
    created_at: float = 0.0
    updated_at: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["category"] = self.category.value
        return d


def _scrub(text: str) -> str:
    return redact(scrub_typed(str(text)))


def _check_not_secret(title: str, content: str) -> None:
    if _SECRET_HINT.search(title) or _SECRET_HINT.search(content):
        raise MemoryError("refusing to store possible credential or secret in memory")


class MemoryStore:
    def __init__(self, path: str | Path = ":memory:") -> None:
        self.on_disk = str(path) != ":memory:"
        self.path = Path(path).expanduser() if self.on_disk else None
        if self.path is not None:
            self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            if not self.path.exists():
                fd = os.open(self.path, os.O_CREAT | os.O_RDWR, 0o600)
                os.close(fd)
            else:
                info = self.path.stat()
                if info.st_uid == os.getuid() and info.st_mode & 0o077:
                    self.path.chmod(0o600)
        self.db = sqlite3.connect(str(self.path) if self.path else ":memory:", check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        if self.on_disk:
            self.db.execute("PRAGMA journal_mode = WAL")
        self.db.executescript(SCHEMA)

    def close(self) -> None:
        self.db.close()

    def __enter__(self) -> MemoryStore:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    @staticmethod
    def _row(r: sqlite3.Row) -> MemoryEntry:
        return MemoryEntry(
            id=r["id"],
            category=MemoryCategory(r["category"]),
            project_id=r["project_id"],
            title=r["title"],
            content=r["content"],
            tags=r["tags"],
            user_approved=bool(r["user_approved"]),
            created_at=r["created_at"],
            updated_at=r["updated_at"],
        )

    def add(
        self,
        category: MemoryCategory,
        title: str,
        content: str,
        *,
        project_id: str = "",
        tags: str = "",
        user_approved: bool = False,
        reject_secrets: bool = True,
    ) -> MemoryEntry:
        if not isinstance(category, MemoryCategory):
            raise MemoryError(f"invalid memory category: {category!r}")
        if reject_secrets:
            _check_not_secret(title, content)
        mid = f"mem-{uuid.uuid4().hex[:12]}"
        now = time.time()
        clean_title = _scrub(title).strip()
        clean_content = _scrub(content).strip()
        if not clean_title or not clean_content:
            raise MemoryError("memory title and content must be non-empty")
        with self.db:
            self.db.execute(
                """
                INSERT INTO memories (id, category, project_id, title, content, tags, user_approved, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    mid,
                    category.value,
                    project_id,
                    clean_title,
                    clean_content,
                    _scrub(tags),
                    1 if user_approved else 0,
                    now,
                    now,
                ),
            )
        return self.get(mid)  # type: ignore[return-value]

    def get(self, memory_id: str) -> MemoryEntry | None:
        row = self.db.execute("SELECT * FROM memories WHERE id = ?", (memory_id,)).fetchone()
        return self._row(row) if row else None

    def search(
        self,
        query: str = "",
        *,
        category: MemoryCategory | None = None,
        project_id: str | None = None,
        limit: int = 50,
    ) -> list[MemoryEntry]:
        clauses: list[str] = []
        params: list[Any] = []
        if category is not None:
            clauses.append("category = ?")
            params.append(category.value)
        if project_id is not None:
            clauses.append("project_id = ?")
            params.append(project_id)
        if query.strip():
            like = f"%{query.strip()}%"
            clauses.append("(title LIKE ? OR content LIKE ? OR tags LIKE ?)")
            params.extend([like, like, like])
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        params.append(int(limit))
        rows = self.db.execute(
            f"SELECT * FROM memories {where} ORDER BY updated_at DESC LIMIT ?",
            params,
        ).fetchall()
        return [self._row(r) for r in rows]

    def update(
        self,
        memory_id: str,
        *,
        title: str | None = None,
        content: str | None = None,
        tags: str | None = None,
        user_approved: bool | None = None,
        reject_secrets: bool = True,
    ) -> MemoryEntry:
        cur_entry = self.get(memory_id)
        if cur_entry is None:
            raise MemoryError(f"unknown memory {memory_id!r}")
        if reject_secrets:
            _check_not_secret(
                cur_entry.title if title is None else title,
                cur_entry.content if content is None else content,
            )
        new_title = cur_entry.title if title is None else _scrub(title).strip()
        new_content = cur_entry.content if content is None else _scrub(content).strip()
        if not new_title or not new_content:
            raise MemoryError("memory title and content must be non-empty")
        new_tags = cur_entry.tags if tags is None else _scrub(tags)
        new_approved = cur_entry.user_approved if user_approved is None else user_approved
        with self.db:
            self.db.execute(
                """
                UPDATE memories SET title = ?, content = ?, tags = ?, user_approved = ?, updated_at = ?
                WHERE id = ?
                """,
                (new_title, new_content, new_tags, 1 if new_approved else 0, time.time(), memory_id),
            )
        return self.get(memory_id)  # type: ignore[return-value]

    def delete(self, memory_id: str) -> bool:
        with self.db:
            cur = self.db.execute("DELETE FROM memories WHERE id = ?", (memory_id,))
        return cur.rowcount > 0

    def clear_category(self, category: MemoryCategory, *, project_id: str | None = None) -> int:
        with self.db:
            if project_id is None:
                cur = self.db.execute("DELETE FROM memories WHERE category = ?", (category.value,))
            else:
                cur = self.db.execute(
                    "DELETE FROM memories WHERE category = ? AND project_id = ?", (category.value, project_id)
                )
        return cur.rowcount

    def clear_temp(self, *, project_id: str | None = None) -> int:
        return self.clear_category(MemoryCategory.EXECUTION_TEMP, project_id=project_id)

    def export_all(self, *, project_id: str | None = None) -> list[dict[str, Any]]:
        entries = self.search(project_id=project_id, limit=10_000)
        return [e.to_dict() for e in entries]
