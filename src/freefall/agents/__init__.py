"""Specialized agent contracts and Orchestrator coordinator for SKYDIVE (M10)."""

from .coordinator import DEFAULT_AGENT_SPECS, AgentCoordinator, AgentHandler

__all__ = [
    "AgentCoordinator",
    "AgentHandler",
    "DEFAULT_AGENT_SPECS",
]
