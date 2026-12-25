"""Least-privilege tool, plugin, and MCP integration registry for SKYDIVE (M10)."""

from .builtins import register_builtin_tools
from .registry import RegisteredTool, ToolCallResult, ToolRegistry, ToolRegistryError, validate_tool_args
from .workflows import WorkflowDefinition, WorkflowRunner, WorkflowRunResult, WorkflowStep

__all__ = [
    "RegisteredTool",
    "ToolCallResult",
    "ToolRegistry",
    "ToolRegistryError",
    "WorkflowDefinition",
    "WorkflowRunResult",
    "WorkflowRunner",
    "WorkflowStep",
    "register_builtin_tools",
    "validate_tool_args",
]
