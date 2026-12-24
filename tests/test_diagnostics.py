"""Tests for SKYDIVE M16 diagnostics and health reporting."""

from __future__ import annotations

import json
from pathlib import Path

from freefall.diagnostics import run_diagnostics
from freefall.memory import MemoryStore
from freefall.projects import ProjectStore


def test_run_diagnostics_checks_dbs_resources_and_redacts_errors(tmp_path: Path) -> None:
    pdb = tmp_path / "projects.sqlite"
    mdb = tmp_path / "memory.sqlite"
    with ProjectStore(pdb), MemoryStore(mdb):
        pass

    class FailingN8n:
        def get_version(self) -> str:
            raise RuntimeError("HTTP 401 sk-n8nsecret1234567890")

        def list_node_types(self) -> set[str]:
            return set()

        def create_workflow(self, workflow):
            return {}

        def update_workflow(self, workflow_id, workflow):
            return {}

        def execute_test(self, workflow_id, payload):
            raise NotImplementedError

        def set_active(self, workflow_id, active):
            return {}

    rep = run_diagnostics(projects_db=pdb, memory_db=mdb, n8n_client=FailingN8n())
    assert rep.healthy is False
    by_name = {c.name: c for c in rep.checks}
    assert by_name["projects_db"].status == "ok"
    assert by_name["memory_db"].status == "ok"
    assert by_name["n8n"].status == "fail"
    assert "sk-n8nsecret1234567890" not in by_name["n8n"].detail
    assert "[redacted]" in by_name["n8n"].detail
    assert json.loads(rep.to_json())["healthy"] is False
    assert "# SKYDIVE Diagnostic Report" in rep.to_markdown()
