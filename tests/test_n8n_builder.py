"""Mocked n8n API tests for SKYDIVE M12 including Test B (build, validate, test, repair, doc, approval gate)."""

from __future__ import annotations

from typing import Any

import pytest

from freefall.core.contracts import ExecutionMode, Milestone, Objective, ProjectPlan, TaskNode
from freefall.n8n import N8nError, N8nExecutionResult, N8nWorkflowBuilder, validate_workflow
from freefall.permissions import PermissionManager
from freefall.projects import ProjectStore


class MockN8nClient:
    def __init__(self) -> None:
        self.workflows: dict[str, dict[str, Any]] = {}
        self.active: dict[str, bool] = {}
        self.runs = 0

    def get_version(self) -> str:
        return "1.82.0"

    def list_node_types(self) -> set[str]:
        return {"n8n-nodes-base.webhook", "n8n-nodes-base.set", "n8n-nodes-base.slack"}

    def create_workflow(self, workflow: dict[str, Any]) -> dict[str, Any]:
        assert workflow.get("active") is False  # Always imported inactive
        wid = f"wf-{len(self.workflows) + 1}"
        wf = dict(workflow, id=wid)
        self.workflows[wid] = wf
        self.active[wid] = False
        return wf

    def update_workflow(self, workflow_id: str, workflow: dict[str, Any]) -> dict[str, Any]:
        assert workflow.get("active") is False
        self.workflows[workflow_id] = dict(workflow, id=workflow_id)
        return self.workflows[workflow_id]

    def execute_test(self, workflow_id: str, payload: dict[str, Any]) -> N8nExecutionResult:
        self.runs += 1
        wf = self.workflows[workflow_id]
        # Fail on first attempt when Set node is missing normalized field
        set_node = next(n for n in wf["nodes"] if n["name"] == "Normalize")
        if not set_node.get("parameters", {}).get("fixed"):
            return N8nExecutionResult(
                execution_id=f"ex-{self.runs}",
                workflow_id=workflow_id,
                succeeded=False,
                status="error",
                logs=("Normalize: missing required field 'email'",),
                error="missing field email",
            )
        return N8nExecutionResult(
            execution_id=f"ex-{self.runs}",
            workflow_id=workflow_id,
            succeeded=True,
            status="success",
            logs=(f"Processed {payload.get('email')}",),
            output_data={"ok": True},
        )

    def set_active(self, workflow_id: str, active: bool) -> dict[str, Any]:
        self.active[workflow_id] = active
        return {"id": workflow_id, "active": active}


def test_validate_workflow_rejects_bad_nodes_secrets_and_expressions() -> None:
    supported = {"n8n-nodes-base.webhook"}
    bad = {
        "name": "Bad",
        "nodes": [
            {
                "name": "Hook",
                "type": "n8n-nodes-base.unknown",
                "parameters": {"expr": "={{ $json.x", "key": "sk-fake1234567890"},
            },
            {"name": "CredNode", "type": "n8n-nodes-base.webhook", "credentials": {"slackApi": {"apiKey": "leaked"}}},
        ],
        "connections": {"Hook": {"main": [[{"node": "Ghost"}]]}},
    }
    rep = validate_workflow(bad, supported_nodes=supported)
    assert rep.valid is False
    assert any("unsupported type" in e for e in rep.errors)
    assert any("hardcoded or fabricated secret" in e for e in rep.errors)
    assert any("unbalanced n8n expression" in e for e in rep.errors)
    assert any("embeds raw secret" in e for e in rep.errors)
    assert any("unknown target" in e for e in rep.errors)


def test_test_b_n8n_build_repair_docs_and_prod_approval_gate() -> None:
    """Test B (Blueprint section 20, mocked n8n API): design/validate -> import inactive ->
    test -> diagnose & repair -> pass -> docs -> halt at approval gate before prod activation."""
    wf = {
        "name": "Lead Intake",
        "active": True,  # Builder MUST force inactive on import
        "nodes": [
            {"name": "Webhook", "type": "n8n-nodes-base.webhook", "parameters": {}},
            {"name": "Normalize", "type": "n8n-nodes-base.set", "parameters": {"fixed": False}},
            {
                "name": "Notify",
                "type": "n8n-nodes-base.slack",
                "parameters": {},
                "credentials": {"slackApi": {"id": "ref-only", "name": "Workspace Slack"}},
            },
        ],
        "connections": {
            "Webhook": {"main": [[{"node": "Normalize"}]]},
            "Normalize": {"main": [[{"node": "Notify"}]]},
        },
    }

    def repair(current: dict[str, Any], result: N8nExecutionResult) -> dict[str, Any]:
        fixed = dict(current)
        fixed["nodes"] = [
            dict(n, parameters={"fixed": True}) if n["name"] == "Normalize" else n for n in current["nodes"]
        ]
        return fixed

    client = MockN8nClient()
    with ProjectStore() as store:
        store.save_plan(
            ProjectPlan(
                project_id="test-b",
                objective=Objective(id="o-b", goal="Lead intake n8n automation"),
                milestones=[Milestone(id="m1", title="n8n", task_ids=["t-act"])],
                tasks=[TaskNode(id="t-act", title="Activate", milestone_id="m1", acceptance_criteria=["approved"])],
            )
        )
        mgr = PermissionManager(store=store)
        builder = N8nWorkflowBuilder(
            client,
            permissions=mgr,
            mode=ExecutionMode.AUTONOMOUS_PROJECT,
            project_id="test-b",
            task_id="t-act",
        )
        report = builder.build_and_test(wf, test_payload={"email": "lead@example.test"}, repair_fn=repair)
        assert report.n8n_version == "1.82.0"
        assert report.active is False
        assert report.repair_attempts == 1
        assert report.execution is not None and report.execution.succeeded is True
        assert report.validation.required_credentials == ("slackApi",)
        assert "Required Credentials" in report.documentation
        assert client.active[report.workflow_id] is False

        # Production activation MUST fail before human approval
        with pytest.raises(N8nError, match="blocked pending approval"):
            builder.activate_production(report.workflow_id, workflow_name="Lead Intake")
        assert client.active[report.workflow_id] is False

        # Explicit approval permits activation
        aid = store.request_approval(
            "test-b",
            action=f"n8n_activate_{report.workflow_id}",
            category="prod_automation",
            summary="Activate Lead Intake",
            task_id="t-act",
        )
        store.resolve_approval(aid, approved=True, reason="Test evidence reviewed")
        builder.activate_production(report.workflow_id, workflow_name="Lead Intake")
        assert client.active[report.workflow_id] is True

        # Safe disable & duplicate (inactive)
        builder.disable(report.workflow_id)
        assert client.active[report.workflow_id] is False
        dup = builder.duplicate(wf, "Lead Intake Copy")
        assert dup["active"] is False and dup["id"] != report.workflow_id
