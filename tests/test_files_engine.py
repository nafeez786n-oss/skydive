"""Tests for SKYDIVE M13 WorkspaceFiles engine (search, docs, backup/restore, organize, integrity)."""

from __future__ import annotations

from pathlib import Path

import pytest

from freefall.core.contracts import ExecutionMode
from freefall.files import FileEngineError, WorkspaceFiles, diff_texts, render_html_report
from freefall.permissions import PermissionManager, PermissionPolicy


def test_workspace_files_write_backup_restore_diff_and_search(tmp_path: Path) -> None:
    mgr = PermissionManager(policy=PermissionPolicy(allowed_workspaces=(str(tmp_path),)))
    wf = WorkspaceFiles(tmp_path, permissions=mgr, mode=ExecutionMode.AUTONOMOUS_PROJECT)

    i1 = wf.write_text("notes.md", "v1 hello skydive\n")
    assert i1.exists is True and i1.size_bytes > 0 and len(i1.sha256) == 64

    with pytest.raises(FileEngineError, match="refusing to overwrite"):
        wf.write_text("notes.md", "v2")

    with pytest.raises(FileEngineError, match="escapes workspace"):
        wf.write_text("../escape.md", "nope")

    bak = wf.backup("notes.md")
    wf.write_text("notes.md", "v2 updated skydive\n", overwrite=True)
    assert "-v1 hello skydive" in diff_texts("v1 hello skydive\n", "v2 updated skydive\n")

    wf.write_csv("table.csv", [{"name": "alpha", "score": 10}])
    wf.write_json("meta.json", {"ok": True})
    assert "notes.md" in wf.search("updated")
    assert "<h1>Report</h1>" in render_html_report("Report", [("S1", "<safe>")])
    assert "&lt;safe&gt;" in render_html_report("Report", [("S1", "<safe>")])

    wf.restore(bak, "notes.md")
    assert (tmp_path / "notes.md").read_text(encoding="utf-8") == "v1 hello skydive\n"


def test_workspace_organize_dry_run_and_apply(tmp_path: Path) -> None:
    (tmp_path / "report.pdf").write_bytes(b"pdf")
    (tmp_path / "data.csv").write_bytes(b"a,b\n1,2\n")
    (tmp_path / "keep.txt").write_bytes(b"stay")

    wf = WorkspaceFiles(tmp_path)
    plan = wf.plan_organize_by_extension({".pdf": "docs", "csv": "sheets"})
    assert len(plan.actions) == 2
    assert plan.skipped == ["keep.txt"]

    # Dry run must NOT move any files
    wf.apply_organize_plan(plan, dry_run=True)
    assert (tmp_path / "report.pdf").exists()

    applied = wf.apply_organize_plan(plan, dry_run=False)
    assert len(applied) == 2
    assert (tmp_path / "docs" / "report.pdf").exists()
    assert (tmp_path / "sheets" / "data.csv").exists()
    assert (tmp_path / "keep.txt").exists()
