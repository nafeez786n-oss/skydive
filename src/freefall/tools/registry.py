"""Least-privilege tool, plugin, and MCP integration registry for SKYDIVE (M10)."""

from __future__ import annotations

import threading
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutureTimeout
from dataclasses import dataclass, field
from typing import Any

from ..core.contracts import ExecutionMode, PermissionDecision, PermissionRequest, RiskTier
from ..permissions import PermissionManager, UntrustedSource, wrap_untrusted
from ..redact import redact

_JSON_TYPES: dict[str, type | tuple[type, ...]] = {
    "string": str,
    "integer": int,
    "number": (int, float),
    "boolean": bool,
    "array": list,
    "object": dict,
}


def validate_tool_args(schema: dict[str, Any], args: dict[str, Any]) -> list[str]:
    """Validate `args` against a JSON-schema-style dict (`required`, `properties`)."""
    if not schema:
        return []
    errors: list[str] = []
    for req in schema.get("required", []):
        if req not in args:
            errors.append(f"missing required parameter {req!r}")
    props = schema.get("properties", {})
    if isinstance(props, dict):
        for key, spec in props.items():
            if key not in args or not isinstance(spec, dict):
                continue
            want = spec.get("type")
            val = args[key]
            if want == "integer" and isinstance(val, bool):
                errors.append(f"parameter {key!r} must be integer, not boolean")
            elif want == "number" and isinstance(val, bool):
                errors.append(f"parameter {key!r} must be number, not boolean")
            elif want in _JSON_TYPES and not isinstance(val, _JSON_TYPES[want]):
                errors.append(f"parameter {key!r} expected type {want}, got {type(val).__name__}")
    return errors


class ToolRegistryError(ValueError):
    """Unknown tool, duplicate registration, or permission denial."""


@dataclass(frozen=True)
class RegisteredTool:
    name: str
    description: str
    category: str  # read | inspect | search | write | exec | deploy | prod_automation | other
    handler: Callable[[dict[str, Any]], Any]
    risk_tier: RiskTier = RiskTier.LOW
    source: str = "builtin"  # builtin | plugin | mcp | api
    untrusted_output: bool = False
    parameters: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class ToolCallResult:
    ok: bool
    tool: str
    output: Any = None
    error: str = ""
    permission_decision: PermissionDecision = PermissionDecision.ALLOW
    wrapped_output: str = ""
    dry_run: bool = False


class ToolRegistry:
    """Central registry gating every tool/MCP call through PermissionManager."""

    def __init__(self, *, permissions: PermissionManager | None = None) -> None:
        self._tools: dict[str, RegisteredTool] = {}
        self.permissions = permissions

    def register(self, tool: RegisteredTool, *, replace: bool = False) -> None:
        name = tool.name.strip()
        if not name:
            raise ToolRegistryError("tool name must be non-empty")
        if name in self._tools and not replace:
            raise ToolRegistryError(f"tool {name!r} is already registered")
        self._tools[name] = tool

    def unregister(self, name: str) -> bool:
        return self._tools.pop(name.strip(), None) is not None

    def get(self, name: str) -> RegisteredTool | None:
        return self._tools.get(name.strip())

    def list_tools(self, *, source: str | None = None) -> list[RegisteredTool]:
        tools = list(self._tools.values())
        if source is not None:
            tools = [t for t in tools if t.source == source]
        return sorted(tools, key=lambda t: t.name)

    def invoke(
        self,
        name: str,
        args: dict[str, Any] | None = None,
        *,
        allowed_tools: frozenset[str] | set[str] | None = None,
        mode: ExecutionMode = ExecutionMode.SUPERVISED,
        agent: str = "",
        project_id: str = "",
        task_id: str = "",
        target: str = "",
        from_untrusted: bool = False,
        channel: str = "agent",
        dry_run: bool = False,
        timeout_s: float | None = None,
        cancel_event: threading.Event | None = None,
    ) -> ToolCallResult:
        if cancel_event is not None and cancel_event.is_set():
            return ToolCallResult(
                ok=False, tool=name, error="cancelled before execution", permission_decision=PermissionDecision.DENY
            )
        tool = self.get(name)
        if tool is None:
            return ToolCallResult(
                ok=False,
                tool=name,
                error=f"unknown tool {name!r}",
                permission_decision=PermissionDecision.DENY,
            )

        clean_args = dict(args or {})
        schema_errors = validate_tool_args(tool.parameters, clean_args)
        if schema_errors:
            return ToolCallResult(
                ok=False,
                tool=tool.name,
                error="invalid tool arguments: " + "; ".join(schema_errors),
                permission_decision=PermissionDecision.DENY,
            )

        # Least-privilege per-agent allowlist
        if allowed_tools is not None and tool.name not in allowed_tools:
            return ToolCallResult(
                ok=False,
                tool=tool.name,
                error=f"agent {agent!r} is not permitted to invoke tool {tool.name!r}",
                permission_decision=PermissionDecision.DENY,
            )

        if dry_run:
            return ToolCallResult(
                ok=True,
                tool=tool.name,
                output={
                    "dry_run": True,
                    "tool": tool.name,
                    "category": tool.category,
                    "risk_tier": tool.risk_tier.value,
                },
                dry_run=True,
            )

        if self.permissions is not None:
            outcome = self.permissions.check(
                PermissionRequest(
                    action=tool.name,
                    category=tool.category,
                    summary=f"{tool.name} ({tool.source})",
                    mode=mode,
                    project_id=project_id,
                    task_id=task_id,
                    agent=agent or "unknown",
                    target=target,
                    risk_tier=tool.risk_tier,
                    details={"args": clean_args},
                ),
                from_untrusted=from_untrusted,
                channel=channel,
            )
            if outcome.decision != PermissionDecision.ALLOW:
                return ToolCallResult(
                    ok=False,
                    tool=tool.name,
                    error=outcome.reason,
                    permission_decision=outcome.decision,
                )

        try:
            if timeout_s is not None and timeout_s > 0:
                with ThreadPoolExecutor(max_workers=1) as pool:
                    fut = pool.submit(tool.handler, clean_args)
                    try:
                        output = fut.result(timeout=timeout_s)
                    except FutureTimeout:
                        return ToolCallResult(
                            ok=False, tool=tool.name, error=f"tool {tool.name!r} timed out after {timeout_s}s"
                        )
            else:
                output = tool.handler(clean_args)
        except Exception as exc:  # noqa: BLE001 — isolate tool crashes cleanly
            return ToolCallResult(
                ok=False,
                tool=tool.name,
                error=redact(f"{type(exc).__name__}: {exc}"),
            )

        wrapped = ""
        if tool.untrusted_output or tool.source == "mcp":
            wrapped = wrap_untrusted(str(output), source=UntrustedSource.TOOL_OUTPUT, label=tool.name)
        return ToolCallResult(ok=True, tool=tool.name, output=output, wrapped_output=wrapped)
