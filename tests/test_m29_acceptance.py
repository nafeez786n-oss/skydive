"""M29 Final Acceptance Challenge executed through the public SkydiveRuntime & SkydiveGateway APIs.

Note: n8n workflow execution uses a local fixture (`MockN8n`); real n8n instance
integration is NOT RUN in this VM because N8N_BASE_URL / N8N_API_KEY are unset.
"""

from __future__ import annotations

import json
import sys
import urllib.request
from pathlib import Path
from typing import Any

import pytest

from freefall.core.contracts import (
    ExecutionMode,
    Milestone,
    Objective,
    PermissionDecision,
    PermissionRequest,
    ProjectPlan,
    RiskTier,
    TaskNode,
    TaskStatus,
)
from freefall.dev import DevEngine, build_code_index, scan_diff_for_secrets
from freefall.gateway import SkydiveGateway
from freefall.memory import MemoryCategory, add_deduped, summarize_project_memory
from freefall.n8n import N8nError, N8nExecutionResult, N8nWorkflowBuilder
from freefall.n8n.builder import export_workflow_backup
from freefall.orchestrator import select_parallel_batch
from freefall.permissions import IdempotencyLedger, canonical_action_digest, fail_closed_check, verify_approval_binding
from freefall.planner import OllamaPlannerBackend
from freefall.runtime import SkydiveRuntime


def _post_rpc(url: str, token: str, payload: dict[str, Any]) -> dict[str, Any]:
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json", "Authorization": f"Bearer {token}"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=5) as resp:
        return json.loads(resp.read().decode())


class _FixtureN8n:
    def __init__(self) -> None:
        self.workflows: dict[str, dict[str, Any]] = {}
        self.active: dict[str, bool] = {}

    def get_version(self) -> str:
        return "fixture-v1"

    def list_node_types(self) -> set[str]:
        return {"n8n-nodes-base.webhook", "n8n-nodes-base.httpRequest"}

    def create_workflow(self, wf: dict[str, Any]) -> dict[str, Any]:
        assert wf.get("active") is False
        wid = "wf-accept-1"
        self.workflows[wid] = dict(wf, id=wid)
        self.active[wid] = False
        return self.workflows[wid]

    def update_workflow(self, wid: str, wf: dict[str, Any]) -> dict[str, Any]:
        assert wf.get("active") is False
        self.workflows[wid] = dict(wf, id=wid)
        return self.workflows[wid]

    def execute_test(self, wid: str, payload: dict[str, Any]) -> N8nExecutionResult:
        return N8nExecutionResult("ex-1", wid, True, "success", logs=(f"notified {payload.get('task')}",))

    def set_active(self, wid: str, active: bool) -> dict[str, Any]:
        self.active[wid] = active
        return {"id": wid, "active": active}


def test_m29_final_acceptance_challenge_end_to_end(tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    ws = tmp_path / "task_app"
    ws.mkdir()

    # 1. Cold start + outage fallback clearly not labeled as AI model plan
    offline_backend = OllamaPlannerBackend("missing:0b", base_url="http://127.0.0.1:1", timeout_s=0.3)
    with (
        SkydiveRuntime(
            data_dir, workspace=ws, mode=ExecutionMode.AUTONOMOUS_PROJECT, planner_backend=offline_backend
        ) as rt,
        SkydiveGateway(rt) as gw,
    ):
        # 2. Plan & inspect via authenticated Gateway RPC
        plan_res = _post_rpc(
            gw.url,
            gw.token,
            {
                "type": "project.plan",
                "goal": "Build a task management app and deploy",
                "workspace": str(ws),
                "mode": "autonomous_project",
            },
        )
        assert plan_res["ok"] is True
        pid = plan_res["project"]["project_id"]

        # Record isolated memory with provenance
        add_deduped(
            rt.memory,
            MemoryCategory.PROJECT_KNOWLEDGE,
            "Stack",
            "SQLite + Python stdlib",
            project_id=pid,
            source="acceptance",
        )
        assert "SQLite" in summarize_project_memory(rt.memory, pid)

        # 3. Build real task-management app inside workspace + index + secret scan + pytest + git checkpoint
        eng = DevEngine(ws, permissions=rt.permissions, mode=ExecutionMode.AUTONOMOUS_PROJECT, project_id=pid)
        eng.ensure_git_branch("feat/acceptance-app")
        eng.write_file("tasks.py", "def create_task(title: str) -> dict:\n    return {'title': title, 'done': False}\n")
        eng.write_file(
            "test_tasks.py",
            "from tasks import create_task\ndef test_create():\n    assert create_task('ship')['done'] is False\n",
        )
        eng.write_file("README.md", "# Task App\n")
        assert scan_diff_for_secrets(eng.git_diff()) == []
        assert len(build_code_index(ws).search("create_task")) == 1
        pytest_res = eng.run_checked([sys.executable, "-m", "pytest", "-q"])
        assert pytest_res.ok is True
        sha = eng.git_checkpoint("feat: acceptance task app")
        assert len(sha) >= 7

        # 4. Build, validate, import inactive, test, backup, and gate n8n notification workflow (fixture)
        n8n = _FixtureN8n()
        builder = N8nWorkflowBuilder(
            n8n, permissions=rt.permissions, mode=ExecutionMode.AUTONOMOUS_PROJECT, project_id=pid, task_id="n8n-prod"
        )
        wf_def = {
            "name": "Task Notification",
            "active": True,  # forced False on import
            "nodes": [
                {"name": "TaskHook", "type": "n8n-nodes-base.webhook", "parameters": {}},
                {"name": "Notify", "type": "n8n-nodes-base.httpRequest", "parameters": {}},
            ],
            "connections": {"TaskHook": {"main": [[{"node": "Notify"}]]}},
        }
        wf_report = builder.build_and_test(wf_def, test_payload={"task": "ship"})
        assert wf_report.active is False and wf_report.execution is not None and wf_report.execution.succeeded is True
        bak = export_workflow_backup(wf_def, str(tmp_path / "wf_backups"))
        assert Path(bak).is_file()
        with pytest.raises(N8nError, match="blocked pending approval"):
            builder.activate_production(wf_report.workflow_id, workflow_name="Task Notification")
        assert n8n.active[wf_report.workflow_id] is False

        # 5. Conflicting edits prevented by write-scope batching
        t_a = TaskNode(
            id="a", title="Edit src A", owner_agent="coder", write_scope=["src/"], acceptance_criteria=["ok"]
        )
        t_b = TaskNode(
            id="b", title="Edit src B", owner_agent="coder", write_scope=["src/sub/"], acceptance_criteria=["ok"]
        )
        assert [t.id for t in select_parallel_batch([t_a, t_b], max_concurrent=2)] == ["a"]

        # 6. Param-bound approval, self-approval block, fail-closed, idempotency
        digest = canonical_action_digest("deploy", target="prod", params={"sha": sha})
        assert (
            verify_approval_binding(approved_digest=digest, action="deploy", target="prod", params={"sha": "tampered"})[
                0
            ]
            is False
        )
        assert (
            verify_approval_binding(
                approved_digest=digest,
                action="deploy",
                target="prod",
                params={"sha": sha},
                requested_by_agent="qa",
                approved_by="qa",
            )[0]
            is False
        )
        assert (
            fail_closed_check(
                None,
                PermissionRequest(
                    action="deploy",
                    category="deploy",
                    summary="d",
                    mode=ExecutionMode.AUTONOMOUS_PROJECT,
                    risk_tier=RiskTier.HIGH,
                ),
            ).decision
            == PermissionDecision.DENY
        )
        ledger = IdempotencyLedger()
        assert ledger.record(f"deploy:{sha}", "queued") is True
        assert ledger.record(f"deploy:{sha}", "dup") is False

        # 7. Simulate crash mid-project & restart recovery
        rt.projects.save_plan(
            ProjectPlan(
                project_id="rec-proj",
                objective=Objective(id="o-r", goal="Crash recovery"),
                milestones=[Milestone(id="m1", title="M1", task_ids=["t1"])],
                tasks=[
                    TaskNode(
                        id="t1",
                        title="Midflight",
                        milestone_id="m1",
                        risk_tier=RiskTier.MEDIUM,
                        status=TaskStatus.RUNNING,
                        acceptance_criteria=["ok"],
                    )
                ],
            )
        )
        # Reopen fresh runtime on same DB -> must block unverified midflight side effect
        with SkydiveRuntime(data_dir) as restarted:
            rec = restarted.recover("rec-proj")
            assert rec["blocked_unknown"] == ["t1"]

        # 8. Diagnostics & emergency stop verified via Gateway RPC
        doc_res = _post_rpc(gw.url, gw.token, {"type": "skydive.doctor"})
        assert doc_res["ok"] is True and doc_res["report"]["healthy"] is True

        stop_res = _post_rpc(gw.url, gw.token, {"type": "skydive.stop", "reason": "acceptance complete"})
        assert stop_res["stopped"] is True
        assert rt.permissions.stopped is True
