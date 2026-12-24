"""End-to-end integration tests for SkydiveRuntime, CLI subcommands, and Session RPC wiring."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from freefall.cli import main as cli_main
from freefall.runtime import SkydiveRuntime


def test_skydive_runtime_lifecycle_and_rpc(tmp_path: Path) -> None:
    with SkydiveRuntime(tmp_path) as rt:
        summary = rt.plan_project("Build a task management web app with FastAPI", workspace=str(tmp_path))
        pid = summary["project_id"]
        assert len(rt.list_projects()) == 1
        assert rt.project_status(pid)["project_id"] == pid

        aid = rt.projects.request_approval(pid, action="deploy", category="deploy", summary="Deploy staging")
        assert len(rt.pending_approvals(pid)) == 1
        res = rt.handle_rpc({"type": "project.approve", "approval_id": aid, "reason": "ok"})
        assert res["status"] == "approved"
        assert rt.pending_approvals(pid) == []

        doc = rt.handle_rpc({"type": "skydive.doctor"})
        assert doc["ok"] is True
        assert doc["report"]["healthy"] is True

        with pytest.raises(ValueError, match="unknown skydive event"):
            rt.handle_rpc({"type": "project.invalid"})


def test_cli_project_memory_and_skydive_doctor(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    cfg_path = tmp_path / "config.toml"
    cfg_path.write_text(f'data_dir = "{tmp_path / "data"}"\n')

    # project plan + list + status
    assert cli_main(["project", "--config", str(cfg_path), "--json", "plan", "Research local models"]) == 0
    planned = json.loads(capsys.readouterr().out)
    pid = planned["project_id"]

    assert cli_main(["project", "--config", str(cfg_path), "--json", "list"]) == 0
    listed = json.loads(capsys.readouterr().out)
    assert [p["id"] for p in listed] == [pid]

    assert cli_main(["project", "--config", str(cfg_path), "--json", "status", pid]) == 0
    status = json.loads(capsys.readouterr().out)
    assert status["project"]["project_id"] == pid

    # memory add + search + export + delete
    assert (
        cli_main(
            [
                "memory",
                "--config",
                str(cfg_path),
                "--json",
                "add",
                "preference",
                "Tone",
                "Keep replies concise",
                "--approved",
            ]
        )
        == 0
    )
    added = json.loads(capsys.readouterr().out)
    mid = added["id"]

    assert cli_main(["memory", "--config", str(cfg_path), "--json", "search", "concise"]) == 0
    hits = json.loads(capsys.readouterr().out)
    assert len(hits) == 1 and hits[0]["id"] == mid

    assert cli_main(["memory", "--config", str(cfg_path), "--json", "delete", mid]) == 0
    assert json.loads(capsys.readouterr().out)["deleted"] is True

    # skydive doctor
    assert cli_main(["skydive", "--config", str(cfg_path), "--json", "doctor"]) == 0
    doc = json.loads(capsys.readouterr().out)
    assert doc["healthy"] is True


def test_runtime_rpc_end_to_end(tmp_path: Path) -> None:
    with SkydiveRuntime(tmp_path / "data") as rt:
        plan_res = rt.handle_rpc({"type": "project.plan", "goal": "Build an n8n workflow"})
        assert plan_res["ok"] is True
        pid = plan_res["project"]["project_id"]

        list_res = rt.handle_rpc({"type": "project.list"})
        assert list_res["ok"] is True and [p["id"] for p in list_res["projects"]] == [pid]

        status_res = rt.handle_rpc({"type": "project.status", "project_id": pid})
        assert status_res["ok"] is True and status_res["project"]["project_id"] == pid

        aid = rt.projects.request_approval(pid, action="activate", category="prod_automation", summary="Activate")
        deny_res = rt.handle_rpc({"type": "project.deny", "approval_id": aid, "reason": "wait"})
        assert deny_res == {"ok": True, "approval_id": aid, "status": "denied"}

        doc_res = rt.handle_rpc({"type": "skydive.doctor"})
        assert doc_res["ok"] is True and doc_res["report"]["healthy"] is True
