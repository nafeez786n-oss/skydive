"""Tests for SKYDIVE M11 DevEngine including Test A (task-management web app with DB, auth, UI, tests, git checkpoint)."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from freefall.core.contracts import ExecutionMode
from freefall.dev import DevEngine, DevEngineError, evaluate_dependency
from freefall.permissions import PermissionManager, PermissionPolicy


def test_dependency_evaluation_and_safety_guards(tmp_path: Path) -> None:
    assert evaluate_dependency("pytest==9.0.0").allowed is True
    assert evaluate_dependency("pytest").allowed is False
    assert evaluate_dependency("git+https://evil.test/pkg.git").allowed is False
    assert evaluate_dependency("pkg; rm -rf /").allowed is False

    mgr = PermissionManager(policy=PermissionPolicy(allowed_workspaces=(str(tmp_path),)))
    eng = DevEngine(tmp_path, permissions=mgr, mode=ExecutionMode.AUTONOMOUS_PROJECT)

    with pytest.raises(DevEngineError, match="escapes workspace"):
        eng.write_file("../escape.txt", "nope")
    with pytest.raises(DevEngineError, match="absolute paths"):
        eng.write_file("/tmp/nope.txt", "nope")
    with pytest.raises(DevEngineError, match="disallowed executable"):
        eng.run_checked(["rm", "-rf", "/"])
    with pytest.raises(DevEngineError, match="git push requires explicit human approval"):
        eng.run_checked(["git", "push", "origin", "main"])


def test_test_a_complete_task_management_app_build_and_verify(tmp_path: Path) -> None:
    """Test A (Blueprint section 20): build a real task-management web app with backend,
    SQLite DB, password-hashed auth, HTML frontend, tests, README, git checkpoint, and run pytest."""
    mgr = PermissionManager(policy=PermissionPolicy(allowed_workspaces=(str(tmp_path),)))
    eng = DevEngine(tmp_path, permissions=mgr, mode=ExecutionMode.AUTONOMOUS_PROJECT)
    branch = eng.ensure_git_branch("feat/task-manager")
    assert branch == "feat/task-manager"

    app_code = '''"""Minimal task-management backend with SQLite persistence and salted PBKDF2 auth."""
import hashlib
import hmac
import secrets
import sqlite3


class TaskApp:
    def __init__(self, db_path=":memory:"):
        self.db = sqlite3.connect(db_path)
        self.db.row_factory = sqlite3.Row
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS users (username TEXT PRIMARY KEY, salt TEXT NOT NULL, pw_hash TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS sessions (token TEXT PRIMARY KEY, username TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS tasks (id INTEGER PRIMARY KEY AUTOINCREMENT, owner TEXT NOT NULL, title TEXT NOT NULL, done INTEGER DEFAULT 0);
        """)

    def _hash_pw(self, password: str, salt: str) -> str:
        return hashlib.pbkdf2_hmac("sha256", password.encode(), salt.encode(), 50_000).hex()

    def register(self, username: str, password: str) -> None:
        salt = secrets.token_hex(16)
        with self.db:
            self.db.execute("INSERT INTO users VALUES (?, ?, ?)", (username, salt, self._hash_pw(password, salt)))

    def login(self, username: str, password: str) -> str | None:
        row = self.db.execute("SELECT salt, pw_hash FROM users WHERE username=?", (username,)).fetchone()
        if not row or not hmac.compare_digest(self._hash_pw(password, row["salt"]), row["pw_hash"]):
            return None
        token = secrets.token_urlsafe(24)
        with self.db:
            self.db.execute("INSERT INTO sessions VALUES (?, ?)", (token, username))
        return token

    def add_task(self, token: str, title: str) -> int:
        user = self._auth(token)
        with self.db:
            cur = self.db.execute("INSERT INTO tasks (owner, title) VALUES (?, ?)", (user, title))
        return int(cur.lastrowid or 0)

    def complete_task(self, token: str, task_id: int) -> None:
        user = self._auth(token)
        with self.db:
            cur = self.db.execute("UPDATE tasks SET done=1 WHERE id=? AND owner=?", (task_id, user))
        if cur.rowcount == 0:
            raise PermissionError("task not found for user")

    def list_tasks(self, token: str) -> list[dict]:
        user = self._auth(token)
        return [dict(r) for r in self.db.execute("SELECT id, title, done FROM tasks WHERE owner=?", (user,))]

    def _auth(self, token: str) -> str:
        row = self.db.execute("SELECT username FROM sessions WHERE token=?", (token,)).fetchone()
        if not row:
            raise PermissionError("unauthorized")
        return str(row["username"])
'''

    html_ui = "<!doctype html><html><head><title>Task Manager</title></head><body><h1>Tasks</h1><ul id='tasks'></ul></body></html>\n"
    readme = "# Task Manager App\nRun tests with `pytest -q`.\n"
    test_code = """import pytest
from app import TaskApp

def test_auth_and_task_lifecycle():
    app = TaskApp()
    app.register("alice", "correct-horse-battery-staple")
    assert app.login("alice", "wrong") is None
    tok = app.login("alice", "correct-horse-battery-staple")
    assert tok is not None
    tid = app.add_task(tok, "Ship MVP")
    assert app.list_tasks(tok)[0]["done"] == 0
    app.complete_task(tok, tid)
    assert app.list_tasks(tok)[0]["done"] == 1
    with pytest.raises(PermissionError):
        app.list_tasks("bad-token")
"""

    eng.write_file("app.py", app_code)
    eng.write_file("static/index.html", html_ui)
    eng.write_file("README.md", readme)
    eng.write_file("test_app.py", test_code)

    test_res = eng.run_checked([sys.executable, "-m", "pytest", "-q"])
    assert test_res.ok is True, test_res.stdout + test_res.stderr
    assert "1 passed" in test_res.stdout

    sha = eng.git_checkpoint("feat: initial task manager app with auth, db, ui, and tests")
    assert len(sha) >= 7
