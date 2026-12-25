"""Tests for M23 code indexing, dependency mapping, diff secret scanning, and non-destructive rollback."""

from __future__ import annotations

from pathlib import Path

from freefall.dev import DevEngine, build_code_index, safe_rollback_branch, scan_diff_for_secrets


def test_m23_code_index_secret_scan_and_safe_rollback(tmp_path: Path) -> None:
    eng = DevEngine(tmp_path)
    eng.ensure_git_branch("main")
    eng.write_file("api.py", "import sqlite3\n\ndef fetch_items():\n    return []\n")
    eng.write_file("web.ts", "import { render } from './ui'\nexport function boot() {}\n")
    c1 = eng.git_checkpoint("init")

    idx = build_code_index(tmp_path)
    assert len(idx.search("fetch_items")) == 1
    assert idx.dependency_map()["api.py"] == ["sqlite3"]
    assert idx.dependency_map()["web.ts"] == ["./ui"]

    # Diff secret scanner catches added credentials without echoing the secret
    secret = "sk-diffsecret1234567890abcdef"
    fake_diff = f"+++ b/config.py\n+API_KEY = '{secret}'\n"
    findings = scan_diff_for_secrets(fake_diff)
    assert len(findings) == 1 and secret not in findings[0]

    # Non-destructive rollback creates a new branch at c1 without deleting main
    eng.write_file("api.py", "def changed():\n    pass\n")
    eng.git_checkpoint("second")
    rb = safe_rollback_branch(eng, c1, branch_name="rollback-test")
    assert rb == "rollback-test"
    assert "fetch_items" in (tmp_path / "api.py").read_text(encoding="utf-8")
