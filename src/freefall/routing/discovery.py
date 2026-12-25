"""Runtime model discovery for local Ollama and OpenAI-compatible servers (M19)."""

from __future__ import annotations

import json
import urllib.error
import urllib.request
from typing import Any
from urllib.parse import urlsplit

from ..core.contracts import ModelCapabilities
from .registry import ModelHealth, ModelRegistry, ModelRouter

_VISION_HINTS = ("vl", "vision", "llava", "pixtral", "moondream", "gemma3", "minicpm-v")
_CODING_HINTS = ("code", "coder", "deepseek-coder", "qwen", "devstral", "codestral")


def _infer_caps(name: str, *, vendor: str, local: bool, size_bytes: int = 0) -> ModelCapabilities:
    low = name.lower()
    ram_gb = round((size_bytes / (1024**3)) * 1.25, 2) if size_bytes > 0 else 4.0
    spec = name if ":" in name and vendor == "openai-compatible" else f"{vendor}:{name}"
    return ModelCapabilities(
        spec=spec,
        local=local,
        text=True,
        vision=any(h in low for h in _VISION_HINTS),
        tools=True,
        coding=any(h in low for h in _CODING_HINTS),
        context_window=32_000,
        estimated_ram_gb=ram_gb if local else 0.0,
    )


def discover_ollama_models(
    base_url: str = "http://127.0.0.1:11434",
    *,
    registry: ModelRegistry | None = None,
    router: ModelRouter | None = None,
    timeout_s: float = 3.0,
) -> list[ModelCapabilities]:
    """Query a local Ollama server's `/api/tags` endpoint and register discovered models."""
    url = f"{base_url.rstrip('/')}/api/tags"
    parsed = urlsplit(url)
    is_local = (parsed.hostname or "").lower() in {"127.0.0.1", "localhost", "::1"}
    try:
        with urllib.request.urlopen(url, timeout=timeout_s) as resp:
            data = json.loads(resp.read().decode("utf-8", errors="replace"))
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, OSError):
        return []

    items = data.get("models", []) if isinstance(data, dict) else []
    discovered: list[ModelCapabilities] = []
    for item in items:
        if not isinstance(item, dict) or not item.get("name"):
            continue
        caps = _infer_caps(
            str(item["name"]),
            vendor="ollama",
            local=is_local,
            size_bytes=int(item.get("size") or 0),
        )
        discovered.append(caps)
        if registry is not None:
            registry.register(caps)
        if router is not None:
            router.set_health(ModelHealth(spec=caps.spec, healthy=True, detail="ollama /api/tags"))
    return discovered


def discover_openai_compatible_models(
    base_url: str,
    *,
    vendor: str = "openai-compatible",
    api_key: str = "",
    registry: ModelRegistry | None = None,
    router: ModelRouter | None = None,
    timeout_s: float = 5.0,
) -> list[ModelCapabilities]:
    """Query an OpenAI-compatible `/v1/models` endpoint and register discovered models."""
    root = base_url.rstrip("/")
    url = f"{root}/models" if root.endswith("/v1") else f"{root}/v1/models"
    parsed = urlsplit(url)
    is_local = (parsed.hostname or "").lower() in {"127.0.0.1", "localhost", "::1"}
    headers: dict[str, str] = {"Accept": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    req = urllib.request.Request(url, headers=headers, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=timeout_s) as resp:
            data: Any = json.loads(resp.read().decode("utf-8", errors="replace"))
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, OSError):
        return []

    items = data.get("data", []) if isinstance(data, dict) else []
    discovered: list[ModelCapabilities] = []
    for item in items:
        if not isinstance(item, dict) or not item.get("id"):
            continue
        caps = _infer_caps(str(item["id"]), vendor=vendor, local=is_local)
        discovered.append(caps)
        if registry is not None:
            registry.register(caps)
        if router is not None:
            router.set_health(ModelHealth(spec=caps.spec, healthy=True, detail=f"{vendor} /v1/models"))
    return discovered
