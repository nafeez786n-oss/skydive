"""Least-privilege tool, plugin, and MCP integration registry for SKYDIVE (M10)."""

from .registry import RegisteredTool, ToolCallResult, ToolRegistry, ToolRegistryError

__all__ = [
    "RegisteredTool",
    "ToolCallResult",
    "ToolRegistry",
    "ToolRegistryError",
]
