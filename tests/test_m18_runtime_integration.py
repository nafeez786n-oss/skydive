"""Tests for M18 unified SkydiveRuntime integration, built-in tools, real agent handlers, and SkydiveGateway auth."""

from __future__ import annotations

import json
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

import pytest

from freefall.core.contracts import ExecutionMode, Milestone, Objective, ProjectPlan, TaskNode, TaskStatus
from freefall.gateway import SkydiveGateway
from freefall.runtime import SkydiveRuntime


def _rpc(url: str, payload: dict[str, Any], token: str | None = None) -> tuple[int, dict[str, Any]]:
    headers = {"Content-Type": "application/json"}
    if token is not None:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(url, data=json.dumps(payload).encode(), headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            return resp.status, json.loads(resp.read().decode())
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read().decode())


def test_m18_runtime_registers_real_tools_and_handlers_and_executes_task_graph(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "README.md").write_text("hello")

    with SkydiveRuntime(tmp_path / "data", workspace=ws, mode=ExecutionMode.AUTONOMOUS_PROJECT) as rt:
        tool_names = {t.name for t in rt.tools.list_tools()}
        assert {
            "workspace_inspect",
            "project_summary",
            "memory_search",
            "file_read",
            "file_write",
            "run_tests",
        } <= tool_names
        assert len(rt.agents.specs) == 11

        plan = ProjectPlan(
            project_id="m18-run",
            objective=Objective(
                id="o1",
                goal="Inspect workspace and write doc",
                workspace=str(ws),
                mode=ExecutionMode.AUTONOMOUS_PROJECT,
            ),
            milestones=[Milestone(id="m1", title="Run", task_ids=["t1", "t2", "t3"])],
            tasks=[
                TaskNode(
                    id="t1",
                    title="Inspect",
                    milestone_id="m1",
                    owner_agent="planner",
                    acceptance_criteria=["inspected"],
                ),
                TaskNode(
                    id="t2",
                    title="Generate doc",
                    milestone_id="m1",
                    owner_agent="docs",
                    depends_on=["t1"],
                    write_scope=["docs/"],
                    acceptance_criteria=["doc exists"],
                ),
                TaskNode(
                    id="t3",
                    title="QA check",
                    milestone_id="m1",
                    owner_agent="qa",
                    depends_on=["t2"],
                    acceptance_criteria=["no blockers"],
                ),
            ],
        )
        rt.projects.save_plan(plan)
        rep = rt.run_project("m18-run", mode=ExecutionMode.AUTONOMOUS_PROJECT)
        assert rep.status == "completed", rep.summary
        assert (ws / "docs" / "t2.md").is_file()

        snap = rt.control_center_snapshot("m18-run")
        assert snap["project_id"] == "m18-run"
        assert len(snap["tasks"]) == 3
        assert len(snap["tools"]) >= 16

        # Pause / resume / cancel / emergency stop lifecycle
        rt.pause()
        rt.resume()
        rt.cancel()
        assert rt.orchestrator._cancel_event.is_set()
        rt.resume()
        assert not rt.orchestrator._cancel_event.is_set()

        # Recovery reconciles interrupted low-risk task cleanly
        rt.projects.update_task_status("m18-run", "t1", TaskStatus.RUNNING)
        rec = rt.recover("m18-run")
        assert rec["reset_to_ready"] == ["t1"]


def test_m18_gateway_enforces_token_auth_and_non_loopback_refusal(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="non-loopback"):
        SkydiveGateway(None, host="0.0.0.0")

    with SkydiveRuntime(tmp_path / "data", workspace=tmp_path) as rt, SkydiveGateway(rt) as gw:
        # Missing or wrong token rejected with 401
        code_no_auth, _ = _rpc(gw.url, {"type": "project.list"})
        assert code_no_auth == 401
        code_bad_auth, _ = _rpc(gw.url, {"type": "project.list"}, token="wrong-token")
        assert code_bad_auth == 401

        # Valid token executes against the same runtime
        code_plan, plan_res = _rpc(
            gw.url, {"type": "project.plan", "goal": "Draft onboarding checklist"}, token=gw.token
        )
        assert code_plan == 200 and plan_res["ok"] is True
        pid = plan_res["project"]["project_id"]

        code_snap, snap_res = _rpc(gw.url, {"type": "skydive.snapshot", "project_id": pid}, token=gw.token)
        assert code_snap == 200 and snap_res["snapshot"]["project_id"] == pid

        code_tools, tools_res = _rpc(gw.url, {"type": "tools.list"}, token=gw.token)
        assert code_tools == 200 and "workspace_inspect" in tools_res["tools"]

        code_stop, stop_res = _rpc(gw.url, {"type": "skydive.stop", "reason": "test stop"}, token=gw.token)
        assert code_stop == 200 and stop_res["stopped"] is True
        assert rt.permissions.stopped is True
