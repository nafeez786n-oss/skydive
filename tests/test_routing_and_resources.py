"""Tests for SKYDIVE M9 model capability registry, task router, and M5 16 GB resource guard."""

from __future__ import annotations

import pytest

from freefall.catalog import Catalog, Model
from freefall.core.contracts import ModelCapabilities, ResourceSnapshot
from freefall.resources import ResourceBudget, ResourceGuard, sample_system_resources
from freefall.routing import ModelHealth, ModelRegistry, ModelRouter, RoutingError, TaskRequirement


def _registry() -> ModelRegistry:
    reg = ModelRegistry()
    reg.register(
        ModelCapabilities(
            spec="ollama:qwen3-8b",
            local=True,
            text=True,
            vision=False,
            tools=True,
            coding=True,
            context_window=32_000,
            estimated_ram_gb=5.5,
        )
    )
    reg.register(
        ModelCapabilities(
            spec="ollama:qwen3-vl-8b",
            local=True,
            text=True,
            vision=True,
            tools=True,
            coding=False,
            context_window=16_000,
            estimated_ram_gb=6.0,
        )
    )
    reg.register(
        ModelCapabilities(
            spec="openai:gpt-5",
            local=False,
            text=True,
            vision=True,
            tools=True,
            coding=True,
            context_window=128_000,
            estimated_ram_gb=0.0,
            cost_in_per_1m=2.0,
            cost_out_per_1m=8.0,
        )
    )
    reg.register(
        ModelCapabilities(
            spec="anthropic:claude-code",
            local=False,
            text=True,
            vision=True,
            tools=True,
            coding=True,
            context_window=200_000,
            cost_in_per_1m=3.0,
            cost_out_per_1m=15.0,
        )
    )
    return reg


def test_capability_matching_never_assigns_text_only_to_vision() -> None:
    router = ModelRouter(_registry())
    res = router.route(
        TaskRequirement(
            task_kind="computer_use",
            needs_vision=True,
            needs_tools=True,
            preferred_specs=("ollama:qwen3-8b", "ollama:qwen3-vl-8b"),
        )
    )
    assert res.spec == "ollama:qwen3-vl-8b"
    assert res.is_local is True
    assert res.execution_label == "local"


def test_local_only_enforcement_never_routes_remote() -> None:
    router = ModelRouter(_registry())
    # No local model has 128k context -> must raise, NOT silently pick openai:gpt-5
    with pytest.raises(RoutingError, match="no eligible model"):
        router.route(TaskRequirement(task_kind="analysis", min_context=128_000, local_only=True))

    # Same with allow_cloud=False
    with pytest.raises(RoutingError, match="no eligible model"):
        router.route(TaskRequirement(task_kind="analysis", min_context=128_000, allow_cloud=False))

    # When cloud IS allowed, execution_label MUST be "remote" (never "local")
    remote = router.route(TaskRequirement(task_kind="analysis", min_context=128_000, allow_cloud=True))
    assert remote.spec == "openai:gpt-5"
    assert remote.is_local is False
    assert remote.execution_label == "remote"


def test_health_check_and_fallback_chain() -> None:
    router = ModelRouter(_registry())
    router.set_health(ModelHealth(spec="openai:gpt-5", healthy=False, detail="HTTP 503"))
    res = router.route(
        TaskRequirement(
            task_kind="coding",
            needs_coding=True,
            min_context=100_000,
            preferred_specs=("openai:gpt-5",),
            fallback_specs=("anthropic:claude-code",),
        )
    )
    assert res.spec == "anthropic:claude-code"
    assert res.used_fallback is True
    assert res.execution_label == "remote"


def test_m5_resource_guard_caps_large_models_and_throttles_pressure() -> None:
    guard = ResourceGuard(
        ResourceBudget(
            max_local_large_models=1,
            large_model_threshold_gb=4.0,
            min_free_ram_gb=3.0,
            max_io_tasks=2,
            idle_evict_s=300.0,
        )
    )
    healthy = ResourceSnapshot(available_ram_gb=10.0, total_ram_gb=16.0, cpu_load_pct=20.0, thermal_state="nominal")
    guard.record_model_loaded("ollama:qwen3-8b", 5.5, now=100.0)

    # Second large local model refused while first is active (t=150)
    d_active = guard.can_load_local_model("ollama:qwen3-vl-8b", 6.0, snapshot=healthy, now=150.0)
    assert d_active.allowed is False
    assert d_active.prefer_cloud is True

    # Router falls back cleanly to permitted cloud model when local RAM cap hits
    router = ModelRouter(_registry(), resource_guard=guard)
    routed = router.route(
        TaskRequirement(
            task_kind="vision", needs_vision=True, preferred_specs=("ollama:qwen3-vl-8b",), allow_cloud=True
        ),
        snapshot=healthy,
        now=150.0,
    )
    assert routed.is_local is False and routed.execution_label == "remote"

    # When local_only=True, router raises instead of leaking to cloud
    with pytest.raises(RoutingError, match="resource limit"):
        router.route(
            TaskRequirement(task_kind="vision", needs_vision=True, local_only=True),
            snapshot=healthy,
            now=150.0,
        )

    # After idle window (t=500), first model becomes idle-evictable and second model fits
    d_idle = guard.can_load_local_model("ollama:qwen3-vl-8b", 6.0, snapshot=healthy, now=500.0)
    assert d_idle.allowed is True
    assert d_idle.evict_models == ("ollama:qwen3-8b",)
    assert guard.evict_idle(now=500.0) == ["ollama:qwen3-8b"]
    assert guard.loaded_models() == []

    # Thermal/RAM pressure blocks large loads and throttles IO concurrency to 1
    hot = ResourceSnapshot(available_ram_gb=10.0, total_ram_gb=16.0, cpu_load_pct=30.0, thermal_state="serious")
    assert guard.can_load_local_model("ollama:qwen3-vl-8b", 6.0, snapshot=hot).allowed is False
    assert guard.concurrency_limit("io", snapshot=hot) == 1
    assert guard.concurrency_limit("io", snapshot=healthy) == 2

    low_ram = ResourceSnapshot(available_ram_gb=4.0, total_ram_gb=16.0, cpu_load_pct=10.0, thermal_state="nominal")
    assert guard.can_load_local_model("ollama:qwen3-vl-8b", 6.0, snapshot=low_ram).allowed is False

    # Portable snapshot sampler works on this VM
    snap = sample_system_resources(".")
    assert snap.disk_free_gb > 0


def test_catalog_import_and_usage_accounting() -> None:
    cat = Catalog(
        vendor="openrouter",
        models=[
            Model(id="acme/vision-pro", name="Vision Pro", vision=True, tools=True, context=64_000),
            Model(id="acme/text-lite", name="Text Lite", vision=False, tools=False, context=16_000),
        ],
        fetched_at=1_700_000_000.0,
        source="cache",
    )
    reg = _registry()
    assert reg.register_from_catalog(cat, local=False) == 2
    vp = reg.get("openrouter:acme/vision-pro")
    assert vp is not None and vp.vision is True and vp.tools is True and vp.local is False

    router = ModelRouter(reg)
    router.record_usage("ollama:qwen3-8b", input_tokens=10_000, output_tokens=2_000)
    router.record_usage("openai:gpt-5", input_tokens=500_000, output_tokens=100_000)
    summary = router.usage_summary()
    assert summary["local_calls"] == 1
    assert summary["remote_calls"] == 1
    assert summary["total_cost_usd"] == pytest.approx(1.8)  # 0.5*2 + 0.1*8 = 1.8
