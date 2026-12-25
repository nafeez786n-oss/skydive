"""Specialized agent specs and Orchestrator-coordinated runner for SKYDIVE (M10).

Implements all 11 blueprint section 10 agent roles with explicit least-privilege
tool allowlists, step limits, concurrency limits, and completion criteria.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutureTimeout
from dataclasses import dataclass, field
from typing import Any

from ..core.contracts import AgentSpec, ExecutionMode, TaskNode
from ..orchestrator import TaskOutcome
from ..tools import ToolRegistry

DEFAULT_AGENT_SPECS: dict[str, AgentSpec] = {
    "planner": AgentSpec(
        name="planner",
        role="Decomposes objectives into milestones, DAG tasks, and acceptance criteria",
        allowed_tools=["workspace_inspect", "memory_search", "project_summary"],
        max_concurrent=1,
        max_steps=15,
        completion_criteria=["Valid DAG plan with acceptance criteria saved"],
    ),
    "research": AgentSpec(
        name="research",
        role="Multi-source research with traceable URL/timestamp citations and conflict detection",
        allowed_tools=["browser_fetch", "research_run", "memory_search"],
        max_concurrent=2,
        max_steps=20,
        completion_criteria=["All claims backed by URL + timestamp citations"],
    ),
    "browser": AgentSpec(
        name="browser",
        role="Authorized web navigation and safe workspace-contained downloads",
        allowed_tools=["browser_fetch", "browser_download"],
        max_concurrent=1,
        max_steps=25,
        completion_criteria=["Target page data or checksummed download verified"],
    ),
    "computer_use": AgentSpec(
        name="computer_use",
        role="AX-first semantic UI perception, action execution, and post-action verification",
        allowed_tools=["ui_observe", "ui_click", "ui_type", "ui_press", "ui_verify"],
        max_concurrent=1,
        max_steps=30,
        completion_criteria=["Expected UI state verified without bypassing protected dialogs"],
    ),
    "coder": AgentSpec(
        name="coder",
        role="Implements software changes on isolated branches within declared write_scope",
        allowed_tools=["file_read", "file_write", "git_branch", "git_diff", "shell_check", "workspace_inspect"],
        max_concurrent=1,
        max_steps=40,
        completion_criteria=["Scoped changes applied cleanly with diff recorded"],
    ),
    "tester": AgentSpec(
        name="tester",
        role="Runs formatters, linters, type checks, and test suites; diagnoses stack traces",
        allowed_tools=["file_read", "run_tests", "run_lint", "run_typecheck", "git_diff"],
        max_concurrent=1,
        max_steps=25,
        completion_criteria=["Actual test/lint/typecheck output recorded"],
    ),
    "n8n": AgentSpec(
        name="n8n",
        role="Inspects real n8n node schemas, builds/validates/tests inactive workflows",
        allowed_tools=["n8n_inspect", "n8n_validate", "n8n_import_inactive", "n8n_test_run", "n8n_logs"],
        max_concurrent=1,
        max_steps=30,
        completion_criteria=["Workflow validated and tested inactive; approval requested before prod activation"],
    ),
    "docs": AgentSpec(
        name="docs",
        role="Produces reports, spreadsheets, documentation, and deliverable manifests",
        allowed_tools=["file_read", "file_write", "doc_generate", "file_verify"],
        max_concurrent=2,
        max_steps=20,
        completion_criteria=["Generated deliverables exist with verified checksums"],
    ),
    "data": AgentSpec(
        name="data",
        role="Analyzes structured data, CSV/JSON summaries, and compares research findings",
        allowed_tools=["file_read", "file_write", "data_summarize", "memory_search"],
        max_concurrent=1,
        max_steps=20,
        completion_criteria=["Summary metrics reproducible from cited inputs"],
    ),
    "security": AgentSpec(
        name="security",
        role="Reviews diffs, permissions, secrets hygiene, and dependency risk",
        allowed_tools=["file_read", "git_diff", "security_scan", "dep_evaluate"],
        max_concurrent=1,
        max_steps=20,
        completion_criteria=["Security findings recorded with severity and remediation"],
    ),
    "qa": AgentSpec(
        name="qa",
        role="Checks deliverables against acceptance criteria and records final verification",
        allowed_tools=["file_read", "file_verify", "project_summary", "run_tests"],
        max_concurrent=1,
        max_steps=15,
        completion_criteria=["Explicit pass/fail verification recorded for every deliverable"],
    ),
}

AgentHandler = Callable[[str, TaskNode, dict[str, Any], ToolRegistry, frozenset[str]], TaskOutcome]


@dataclass(frozen=True)
class HandoffArtifact:
    """Typed artifact explicitly passed between specialized agents (M20)."""

    from_agent: str
    to_agent: str
    task_id: str
    kind: str  # file | diff | report | test_result | workflow | summary
    ref: str
    summary: str = ""
    sha256: str = ""
    created_at: float = field(default_factory=time.time)


class DelegationError(ValueError):
    """Circular delegation or exceeded delegation depth limit."""


class AgentCoordinator:
    """Executes Orchestrator tasks via registered specialized agents with handoffs, cycle & timeout guards."""

    def __init__(
        self,
        tools: ToolRegistry,
        *,
        specs: dict[str, AgentSpec] | None = None,
        mode: ExecutionMode = ExecutionMode.SUPERVISED,
        max_delegation_depth: int = 4,
    ) -> None:
        self.tools = tools
        self.specs = dict(specs or DEFAULT_AGENT_SPECS)
        self.mode = mode
        self.max_delegation_depth = max(1, int(max_delegation_depth))
        self._handlers: dict[str, AgentHandler] = {}
        self._handoffs: list[HandoffArtifact] = []
        self._lock = threading.Lock()

    def register_handler(self, agent_name: str, handler: AgentHandler) -> None:
        if agent_name not in self.specs:
            raise ValueError(f"unknown agent spec {agent_name!r}")
        self._handlers[agent_name] = handler

    def allowed_tools_for(self, agent_name: str) -> frozenset[str]:
        spec = self.specs.get(agent_name)
        return frozenset(spec.allowed_tools) if spec else frozenset()

    def record_handoff(self, artifact: HandoffArtifact) -> None:
        with self._lock:
            self._handoffs.append(artifact)

    def handoffs_for(self, *, to_agent: str | None = None, task_id: str | None = None) -> list[HandoffArtifact]:
        with self._lock:
            items = list(self._handoffs)
        if to_agent is not None:
            items = [h for h in items if h.to_agent == to_agent]
        if task_id is not None:
            items = [h for h in items if h.task_id == task_id]
        return items

    def delegate(
        self,
        from_agent: str,
        to_agent: str,
        project_id: str,
        task: TaskNode,
        context: dict[str, Any],
        *,
        call_stack: tuple[str, ...] = (),
    ) -> TaskOutcome:
        """Delegate work from `from_agent` to `to_agent` while blocking cycles & unbounded depth."""
        stack = call_stack or (from_agent,)
        if to_agent in stack:
            raise DelegationError(f"circular delegation blocked: {' -> '.join((*stack, to_agent))}")
        if len(stack) >= self.max_delegation_depth:
            raise DelegationError(
                f"delegation depth limit ({self.max_delegation_depth}) exceeded: {' -> '.join((*stack, to_agent))}"
            )
        next_ctx = dict(context)
        next_ctx["delegation_stack"] = (*stack, to_agent)
        next_ctx["delegated_by"] = from_agent
        return self.execute(project_id, task, next_ctx)

    def execute(self, project_id: str, task: TaskNode, context: dict[str, Any]) -> TaskOutcome:
        spec = self.specs.get(task.owner_agent)
        if spec is None:
            return TaskOutcome(
                succeeded=False,
                error=f"unknown owner_agent {task.owner_agent!r}",
                retryable=False,
            )
        handler = self._handlers.get(task.owner_agent)
        if handler is None:
            return TaskOutcome(
                succeeded=False,
                error=f"no handler registered for agent {task.owner_agent!r}",
                retryable=False,
            )
        allowed = frozenset(spec.allowed_tools)
        enriched = dict(context)
        enriched["agent_spec"] = {
            "name": spec.name,
            "max_steps": spec.max_steps,
            "timeout_s": spec.timeout_s,
            "allowed_tools": sorted(allowed),
        }
        enriched["handoffs"] = self.handoffs_for(to_agent=spec.name)
        if spec.timeout_s and spec.timeout_s > 0:
            with ThreadPoolExecutor(max_workers=1) as pool:
                fut = pool.submit(handler, project_id, task, enriched, self.tools, allowed)
                try:
                    return fut.result(timeout=spec.timeout_s)
                except FutureTimeout:
                    return TaskOutcome(
                        succeeded=False,
                        error=f"agent {spec.name!r} timed out after {spec.timeout_s}s",
                        retryable=False,
                    )
        return handler(project_id, task, enriched, self.tools, allowed)
