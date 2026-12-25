"""Model capability registry, task-based routing, health checks, and usage tracking for SKYDIVE (M9)."""

from .discovery import discover_ollama_models, discover_openai_compatible_models
from .registry import ModelHealth, ModelRegistry, ModelRouter, RouteResult, RoutingError, TaskRequirement, UsageRecord

__all__ = [
    "ModelHealth",
    "ModelRegistry",
    "ModelRouter",
    "RouteResult",
    "RoutingError",
    "TaskRequirement",
    "UsageRecord",
    "discover_ollama_models",
    "discover_openai_compatible_models",
]
