"""Least-privilege tool, plugin, and MCP integration registry for SKYDIVE (M10)."""

from .builtins import register_builtin_tools
from .registry import RegisteredTool, ToolCallResult, ToolRegistry, ToolRegistryError

__all__ = [
    "RegisteredTool",
    "ToolCallResult",
    "ToolRegistry",
    "ToolRegistryError",
    "register_builtin_tools",
]
