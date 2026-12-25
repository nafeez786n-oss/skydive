"""Tests for M20 AgentCoordinator handoff artifacts, circular delegation guards, and timeouts."""

from __future__ import annotations

import time

import pytest

from freefall.agents import AgentCoordinator, DelegationError, HandoffArtifact
from freefall.core.contracts import AgentSpec, TaskNode, VerificationResult
from freefall.orchestrator import TaskOutcome
from freefall.tools import ToolRegistry


def test_m20_handoff_cycle_depth_and_timeout_guards() -> None:
    specs = {
        "planner": AgentSpec(name="planner", role="plan", allowed_tools=[], timeout_s=0.2),
        "coder": AgentSpec(name="coder", role="code", allowed_tools=[], timeout_s=0.15),
    }
    coord = AgentCoordinator(ToolRegistry(), specs=specs, max_delegation_depth=2)
    coord.record_handoff(HandoffArtifact("planner", "coder", "t1", "summary", "docs/plan.md", summary="spec ready"))

    seen: list[HandoffArtifact] = []

    def coder_fn(pid, task, ctx, tools, allowed):
        seen.extend(ctx["handoffs"])
        if task.id == "slow":
            time.sleep(0.5)
        return TaskOutcome(succeeded=True, summary="ok", verification=VerificationResult(passed=True, summary="ok"))

    coord.register_handler("coder", coder_fn)
    out = coord.delegate("planner", "coder", "p1", TaskNode(id="t1", title="Build", owner_agent="coder"), {})
    assert out.succeeded is True
    assert len(seen) == 1 and seen[0].ref == "docs/plan.md"

    with pytest.raises(DelegationError, match="circular delegation"):
        coord.delegate(
            "planner",
            "coder",
            "p1",
            TaskNode(id="t1", title="Build", owner_agent="coder"),
            {},
            call_stack=("coder", "planner"),
        )

    with pytest.raises(DelegationError, match="depth limit"):
        coord.delegate(
            "planner", "coder", "p1", TaskNode(id="t1", title="Build", owner_agent="coder"), {}, call_stack=("a", "b")
        )

    timed_out = coord.execute("p1", TaskNode(id="slow", title="Slow", owner_agent="coder"), {})
    assert timed_out.succeeded is False and "timed out" in timed_out.error
