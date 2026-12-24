"""Resource-aware scheduler & memory/thermal guard for Apple Silicon 16 GB M5 Air (M9)."""

from __future__ import annotations

import os
import shutil
import threading
import time
from dataclasses import dataclass

from ..core.contracts import ResourceSnapshot


@dataclass(frozen=True)
class ResourceBudget:
    """Default bounds tuned for an Apple Silicon MacBook Air M5 (16 GB unified memory)."""

    max_local_large_models: int = 1
    large_model_threshold_gb: float = 4.0
    min_free_ram_gb: float = 3.0
    max_heavy_tasks: int = 1
    max_io_tasks: int = 2
    idle_evict_s: float = 300.0
    max_cpu_load_pct: float = 90.0


@dataclass(frozen=True)
class ResourceDecision:
    allowed: bool
    reason: str
    degraded: bool = False
    evict_models: tuple[str, ...] = ()
    prefer_cloud: bool = False


def sample_system_resources(disk_path: str = ".") -> ResourceSnapshot:
    """Best-effort stdlib system resource snapshot (Linux /proc + portable fallbacks)."""
    total_gb = 0.0
    avail_gb = 0.0
    meminfo = "/proc/meminfo"
    if os.path.exists(meminfo):
        try:
            vals: dict[str, int] = {}
            with open(meminfo, encoding="utf-8") as fh:
                for line in fh:
                    parts = line.split()
                    if len(parts) >= 2 and parts[0] in {"MemTotal:", "MemAvailable:"}:
                        vals[parts[0]] = int(parts[1])
            total_gb = vals.get("MemTotal:", 0) / (1024 * 1024)
            avail_gb = vals.get("MemAvailable:", 0) / (1024 * 1024)
        except (OSError, ValueError):
            pass

    cpu_pct = 0.0
    try:
        load1, _, _ = os.getloadavg()
        cpus = max(1, os.cpu_count() or 1)
        cpu_pct = min(100.0, (load1 / cpus) * 100.0)
    except OSError:
        pass

    disk_free_gb = 0.0
    try:
        disk_free_gb = shutil.disk_usage(disk_path).free / (1024**3)
    except OSError:
        pass

    return ResourceSnapshot(
        available_ram_gb=round(avail_gb, 2),
        total_ram_gb=round(total_gb, 2),
        cpu_load_pct=round(cpu_pct, 1),
        disk_free_gb=round(disk_free_gb, 2),
        thermal_state="nominal",
    )


class ResourceGuard:
    """Prevents overloading unified memory, CPU, or thermals on constrained laptops."""

    def __init__(self, budget: ResourceBudget | None = None) -> None:
        self.budget = budget or ResourceBudget()
        self._lock = threading.Lock()
        # spec -> (estimated_ram_gb, last_used_monotonic_or_epoch)
        self._loaded: dict[str, tuple[float, float]] = {}

    def record_model_loaded(self, spec: str, estimated_ram_gb: float, *, now: float | None = None) -> None:
        ts = time.time() if now is None else now
        with self._lock:
            self._loaded[spec] = (max(0.0, float(estimated_ram_gb)), ts)

    def touch_model(self, spec: str, *, now: float | None = None) -> None:
        ts = time.time() if now is None else now
        with self._lock:
            if spec in self._loaded:
                ram, _ = self._loaded[spec]
                self._loaded[spec] = (ram, ts)

    def release_model(self, spec: str) -> bool:
        with self._lock:
            return self._loaded.pop(spec, None) is not None

    def loaded_models(self) -> list[str]:
        with self._lock:
            return sorted(self._loaded.keys())

    def evict_idle(self, *, now: float | None = None) -> list[str]:
        ts = time.time() if now is None else now
        evicted: list[str] = []
        with self._lock:
            for spec, (_, last_used) in list(self._loaded.items()):
                if ts - last_used >= self.budget.idle_evict_s:
                    del self._loaded[spec]
                    evicted.append(spec)
        return sorted(evicted)

    def can_load_local_model(
        self,
        spec: str,
        estimated_ram_gb: float,
        snapshot: ResourceSnapshot | None = None,
        *,
        now: float | None = None,
    ) -> ResourceDecision:
        snap = snapshot or sample_system_resources()
        ts = time.time() if now is None else now
        is_large = estimated_ram_gb >= self.budget.large_model_threshold_gb

        if snap.thermal_state == "critical":
            return ResourceDecision(
                allowed=False,
                reason="thermal state is critical; refusing local model load",
                degraded=True,
                prefer_cloud=True,
            )
        if snap.thermal_state == "serious" and is_large:
            return ResourceDecision(
                allowed=False,
                reason="thermal state is serious; deferring large local model",
                degraded=True,
                prefer_cloud=True,
            )

        with self._lock:
            if spec in self._loaded:
                return ResourceDecision(allowed=True, reason=f"local model {spec!r} already loaded")

            loaded_large = [
                (name, last_used)
                for name, (ram, last_used) in self._loaded.items()
                if ram >= self.budget.large_model_threshold_gb
            ]
            idle_evictable = tuple(
                sorted(name for name, last_used in loaded_large if ts - last_used >= self.budget.idle_evict_s)
            )
            active_large_count = len(loaded_large) - len(idle_evictable)

        if is_large and active_large_count >= self.budget.max_local_large_models:
            return ResourceDecision(
                allowed=False,
                reason=(
                    f"max_local_large_models ({self.budget.max_local_large_models}) already loaded; "
                    "unload current model or use an explicitly permitted cloud provider"
                ),
                degraded=True,
                evict_models=idle_evictable,
                prefer_cloud=True,
            )

        if snap.available_ram_gb > 0 and (snap.available_ram_gb - estimated_ram_gb) < self.budget.min_free_ram_gb:
            return ResourceDecision(
                allowed=False,
                reason=(
                    f"insufficient unified memory headroom: {snap.available_ram_gb:.1f} GB free, "
                    f"need {estimated_ram_gb:.1f} GB + {self.budget.min_free_ram_gb:.1f} GB reserve"
                ),
                degraded=True,
                evict_models=idle_evictable,
                prefer_cloud=True,
            )

        if is_large and snap.cpu_load_pct >= self.budget.max_cpu_load_pct:
            return ResourceDecision(
                allowed=False,
                reason=f"CPU load {snap.cpu_load_pct:.0f}% exceeds threshold {self.budget.max_cpu_load_pct:.0f}%",
                degraded=True,
                prefer_cloud=True,
            )

        return ResourceDecision(
            allowed=True,
            reason=f"local model {spec!r} fits within resource budget",
            evict_models=idle_evictable if is_large else (),
        )

    def concurrency_limit(self, task_kind: str, snapshot: ResourceSnapshot | None = None) -> int:
        """Recommended safe concurrency for `heavy` or `io` tasks."""
        snap = snapshot or sample_system_resources()
        under_pressure = snap.thermal_state in {"serious", "critical"} or (
            snap.available_ram_gb > 0 and snap.available_ram_gb < self.budget.min_free_ram_gb
        )
        if task_kind == "heavy":
            return 1 if under_pressure else max(1, self.budget.max_heavy_tasks)
        if under_pressure:
            return 1
        return max(1, self.budget.max_io_tasks)
