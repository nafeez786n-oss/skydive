"""Reusable durable workflow runner with conditions, retries, approval gates, and state (M21)."""

from __future__ import annotations

import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from ..core.contracts import ExecutionMode, PermissionDecision
from .registry import ToolRegistry


@dataclass(frozen=True)
class WorkflowStep:
    id: str
    tool: str
    args: dict[str, Any] = field(default_factory=dict)
    condition: Callable[[dict[str, Any]], bool] | None = None
    max_retries: int = 0
    requires_approval: bool = False
    timeout_s: float | None = None


@dataclass(frozen=True)
class WorkflowDefinition:
    id: str
    name: str
    trigger: str  # manual | schedule | webhook | event
    steps: tuple[WorkflowStep, ...]


@dataclass
class WorkflowRunResult:
    workflow_id: str
    status: str  # completed | waiting_approval | failed | cancelled
    step_outputs: dict[str, Any] = field(default_factory=dict)
    skipped_steps: list[str] = field(default_factory=list)
    failed_step: str | None = None
    error: str = ""


class WorkflowRunner:
    """Executes reusable WorkflowDefinitions through ToolRegistry + PermissionManager."""

    def __init__(self, registry: ToolRegistry, *, mode: ExecutionMode = ExecutionMode.SUPERVISED) -> None:
        self.registry = registry
        self.mode = mode

    def run(
        self,
        wf: WorkflowDefinition,
        *,
        initial_state: dict[str, Any] | None = None,
        approved_steps: set[str] | None = None,
        cancel_event: threading.Event | None = None,
        project_id: str = "",
        dry_run: bool = False,
    ) -> WorkflowRunResult:
        state = dict(initial_state or {})
        result = WorkflowRunResult(workflow_id=wf.id, status="completed")
        approved = approved_steps or set()

        for step in wf.steps:
            if cancel_event is not None and cancel_event.is_set():
                result.status = "cancelled"
                result.error = "workflow cancelled"
                return result
            if step.condition is not None and not step.condition(state):
                result.skipped_steps.append(step.id)
                continue
            if step.requires_approval and step.id not in approved and not dry_run:
                result.status = "waiting_approval"
                result.failed_step = step.id
                result.error = f"step {step.id!r} requires explicit approval"
                return result

            last_err = ""
            for _ in range(max(0, step.max_retries) + 1):
                call = self.registry.invoke(
                    step.tool,
                    step.args,
                    mode=self.mode,
                    agent="workflow",
                    project_id=project_id,
                    task_id=step.id,
                    dry_run=dry_run,
                    timeout_s=step.timeout_s,
                    cancel_event=cancel_event,
                )
                if call.ok:
                    result.step_outputs[step.id] = call.output
                    state[step.id] = call.output
                    last_err = ""
                    break
                last_err = call.error
                if call.permission_decision != PermissionDecision.ALLOW:
                    result.status = (
                        "waiting_approval" if call.permission_decision == PermissionDecision.CONFIRM else "failed"
                    )
                    result.failed_step = step.id
                    result.error = last_err
                    return result
            if last_err:
                result.status = "failed"
                result.failed_step = step.id
                result.error = last_err
                return result
        return result
