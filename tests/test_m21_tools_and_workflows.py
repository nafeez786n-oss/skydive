"""Tests for M21 ToolRegistry schema validation, dry-run, timeouts, cancel, and WorkflowRunner."""

from __future__ import annotations

import threading
import time

from freefall.core.contracts import ExecutionMode
from freefall.permissions import PermissionManager
from freefall.tools import RegisteredTool, ToolRegistry, WorkflowDefinition, WorkflowRunner, WorkflowStep


def test_m21_schema_validation_dry_run_timeout_and_cancel() -> None:
    reg = ToolRegistry(permissions=PermissionManager())
    reg.register(
        RegisteredTool(
            name="echo",
            description="Echo",
            category="read",
            parameters={"required": ["msg"], "properties": {"msg": {"type": "string"}, "count": {"type": "integer"}}},
            handler=lambda a: a["msg"] * a.get("count", 1),
        )
    )
    reg.register(
        RegisteredTool(name="slow", description="Slow", category="read", handler=lambda a: (time.sleep(0.4), "done")[1])
    )

    assert not reg.invoke("echo", {}).ok
    assert not reg.invoke("echo", {"msg": "hi", "count": True}).ok  # bool rejected as integer
    assert reg.invoke("echo", {"msg": "hi", "count": 2}).output == "hihi"
    assert reg.invoke("echo", {"msg": "hi"}, dry_run=True).dry_run is True
    assert "timed out" in reg.invoke("slow", {}, timeout_s=0.1).error

    ev = threading.Event()
    ev.set()
    assert "cancelled" in reg.invoke("echo", {"msg": "hi"}, cancel_event=ev).error


def test_m21_workflow_conditions_retries_and_approval_gate() -> None:
    attempts = 0

    def flaky(_args):
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise RuntimeError("transient")
        return "ok"

    reg = ToolRegistry(permissions=PermissionManager())
    reg.register(RegisteredTool("flaky", "Flaky", "read", flaky))
    reg.register(RegisteredTool("noop", "Noop", "read", lambda a: "ran"))

    wf = WorkflowDefinition(
        id="wf1",
        name="Demo",
        trigger="manual",
        steps=(
            WorkflowStep(id="s1", tool="flaky", max_retries=1),
            WorkflowStep(id="s2", tool="noop", condition=lambda st: st.get("skip_s2") is True),
            WorkflowStep(id="s3", tool="noop", requires_approval=True),
        ),
    )
    runner = WorkflowRunner(reg, mode=ExecutionMode.SUPERVISED)
    paused = runner.run(wf)
    assert paused.status == "waiting_approval" and paused.failed_step == "s3"
    assert paused.skipped_steps == ["s2"]
    assert paused.step_outputs["s1"] == "ok"

    done = runner.run(wf, approved_steps={"s3"})
    assert done.status == "completed" and done.step_outputs["s3"] == "ran"
