"""Model capability registry, task-based router, health checks, and usage tracking (M9)."""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field
from typing import Any, Protocol

from ..catalog import Catalog
from ..core.contracts import ModelCapabilities, ResourceSnapshot
from ..resources import ResourceGuard


class RoutingError(ValueError):
    """Raised when no registered healthy model satisfies task requirements and locality rules."""


@dataclass(frozen=True)
class TaskRequirement:
    task_kind: str = "general"
    needs_vision: bool = False
    needs_tools: bool = False
    needs_coding: bool = False
    needs_realtime_audio: bool = False
    min_context: int = 0
    local_only: bool = False
    allow_cloud: bool = True
    preferred_specs: tuple[str, ...] = ()
    fallback_specs: tuple[str, ...] = ()


@dataclass(frozen=True)
class ModelHealth:
    spec: str
    healthy: bool
    detail: str = ""
    latency_ms: float = 0.0
    checked_at: float = field(default_factory=time.time)


@dataclass(frozen=True)
class RouteResult:
    spec: str
    capabilities: ModelCapabilities
    is_local: bool
    used_fallback: bool
    reason: str
    execution_label: str  # "local" ONLY when capabilities.local is True, else "remote"


@dataclass(frozen=True)
class UsageRecord:
    spec: str
    is_local: bool
    input_tokens: int
    output_tokens: int
    cost_usd: float
    timestamp: float = field(default_factory=time.time)


class HealthChecker(Protocol):
    def check(self, spec: str) -> ModelHealth: ...


class ModelRegistry:
    """In-memory capability registry indexed by provider:model spec."""

    def __init__(self) -> None:
        self._models: dict[str, ModelCapabilities] = {}

    def register(self, caps: ModelCapabilities) -> None:
        if not caps.spec.strip():
            raise RoutingError("model spec must be non-empty")
        self._models[caps.spec.strip()] = caps

    def register_from_catalog(self, catalog: Catalog, *, local: bool = False) -> int:
        count = 0
        for m in catalog.models:
            self.register(m.to_capabilities(catalog.vendor, local=local))
            count += 1
        return count

    def get(self, spec: str) -> ModelCapabilities | None:
        return self._models.get(spec.strip())

    def list_models(self) -> list[ModelCapabilities]:
        return list(self._models.values())

    def satisfies(self, caps: ModelCapabilities, req: TaskRequirement) -> tuple[bool, str]:
        if req.needs_vision and not caps.vision:
            return False, "lacks vision capability"
        if req.needs_tools and not caps.tools:
            return False, "lacks tool-use capability"
        if req.needs_coding and not caps.coding:
            return False, "lacks coding capability"
        if req.needs_realtime_audio and not caps.realtime_audio:
            return False, "lacks realtime audio capability"
        if req.min_context > 0 and caps.context_window < req.min_context:
            return False, f"context_window {caps.context_window} < {req.min_context}"
        if (req.local_only or not req.allow_cloud) and not caps.local:
            return False, "remote model disallowed by local-only policy"
        return True, "ok"


class ModelRouter:
    """Capability-, locality-, health-, and resource-aware model router."""

    def __init__(
        self,
        registry: ModelRegistry,
        *,
        resource_guard: ResourceGuard | None = None,
        health_checker: HealthChecker | None = None,
    ) -> None:
        self.registry = registry
        self.resource_guard = resource_guard
        self.health_checker = health_checker
        self._lock = threading.Lock()
        self._health: dict[str, ModelHealth] = {}
        self._usage: list[UsageRecord] = []

    def set_health(self, health: ModelHealth) -> None:
        with self._lock:
            self._health[health.spec] = health

    def check_health(self, spec: str) -> ModelHealth:
        if self.health_checker is None:
            h = ModelHealth(spec=spec, healthy=self.registry.get(spec) is not None, detail="registry check")
        else:
            h = self.health_checker.check(spec)
        self.set_health(h)
        return h

    def _is_healthy(self, spec: str) -> tuple[bool, str]:
        with self._lock:
            cached = self._health.get(spec)
        if cached is not None:
            return cached.healthy, cached.detail or ("healthy" if cached.healthy else "unhealthy")
        if self.health_checker is not None:
            h = self.check_health(spec)
            return h.healthy, h.detail
        return True, "assumed healthy"

    def route(
        self,
        req: TaskRequirement,
        *,
        snapshot: ResourceSnapshot | None = None,
        now: float | None = None,
    ) -> RouteResult:
        ordered: list[tuple[str, bool]] = []
        seen: set[str] = set()

        for spec in req.preferred_specs:
            if spec not in seen:
                seen.add(spec)
                ordered.append((spec, False))
        for spec in req.fallback_specs:
            if spec not in seen:
                seen.add(spec)
                ordered.append((spec, True))

        # Auto-candidates: prefer local models first, then lower estimated cost
        auto = sorted(
            self.registry.list_models(),
            key=lambda c: (0 if c.local else 1, c.cost_in_per_1m + c.cost_out_per_1m, c.spec),
        )
        for c in auto:
            if c.spec not in seen:
                seen.add(c.spec)
                ordered.append((c.spec, bool(req.preferred_specs)))

        reasons: list[str] = []
        for spec, is_fallback in ordered:
            caps = self.registry.get(spec)
            if caps is None:
                reasons.append(f"{spec}: not registered")
                continue

            ok, why = self.registry.satisfies(caps, req)
            if not ok:
                reasons.append(f"{spec}: {why}")
                continue

            healthy, h_why = self._is_healthy(spec)
            if not healthy:
                reasons.append(f"{spec}: unhealthy ({h_why})")
                continue

            if caps.local and self.resource_guard is not None:
                res = self.resource_guard.can_load_local_model(
                    caps.spec,
                    caps.estimated_ram_gb,
                    snapshot=snapshot,
                    now=now,
                )
                if not res.allowed:
                    reasons.append(f"{spec}: resource limit ({res.reason})")
                    continue

            # Never claim local execution when a remote provider was selected
            is_local = bool(caps.local)
            label = "local" if is_local else "remote"
            reason = f"selected {label} model {caps.spec!r} for task_kind={req.task_kind!r}"
            if is_fallback:
                reason += " (fallback)"
            return RouteResult(
                spec=caps.spec,
                capabilities=caps,
                is_local=is_local,
                used_fallback=is_fallback,
                reason=reason,
                execution_label=label,
            )

        raise RoutingError("no eligible model available: " + "; ".join(reasons[:8]))

    def record_usage(self, spec: str, input_tokens: int, output_tokens: int) -> UsageRecord:
        caps = self.registry.get(spec)
        if caps is None:
            raise RoutingError(f"unknown model spec {spec!r}")
        in_tok = max(0, int(input_tokens))
        out_tok = max(0, int(output_tokens))
        cost = (in_tok / 1_000_000) * caps.cost_in_per_1m + (out_tok / 1_000_000) * caps.cost_out_per_1m
        rec = UsageRecord(
            spec=spec,
            is_local=bool(caps.local),
            input_tokens=in_tok,
            output_tokens=out_tok,
            cost_usd=round(cost, 8),
        )
        with self._lock:
            self._usage.append(rec)
        return rec

    def usage_summary(self) -> dict[str, Any]:
        with self._lock:
            items = list(self._usage)
        local_calls = sum(1 for u in items if u.is_local)
        remote_calls = sum(1 for u in items if not u.is_local)
        return {
            "total_calls": len(items),
            "local_calls": local_calls,
            "remote_calls": remote_calls,
            "input_tokens": sum(u.input_tokens for u in items),
            "output_tokens": sum(u.output_tokens for u in items),
            "total_cost_usd": round(sum(u.cost_usd for u in items), 6),
        }
