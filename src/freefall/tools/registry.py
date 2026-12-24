"""Least-privilege tool, plugin, and MCP integration registry for SKYDIVE (M10)."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from ..core.contracts import ExecutionMode, PermissionDecision, PermissionRequest, RiskTier
from ..permissions import PermissionManager, UntrustedSource, wrap_untrusted
from ..redact import redact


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
    ) -> ToolCallResult:
        tool = self.get(name)
        if tool is None:
            return ToolCallResult(
                ok=False,
                tool=name,
                error=f"unknown tool {name!r}",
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
            output = tool.handler(dict(args or {}))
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
