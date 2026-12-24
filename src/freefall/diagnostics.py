"""Structured diagnostics and health checks for SKYDIVE subsystems (M16)."""

from __future__ import annotations

import json
import platform
import stat
import sys
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from .memory import MemoryStore
from .n8n import N8nClient
from .projects import ProjectStore
from .redact import redact
from .resources import ResourceGuard, sample_system_resources


@dataclass(frozen=True)
class DiagnosticCheck:
    name: str
    status: str  # ok | warn | fail | skip
    detail: str


@dataclass
class DiagnosticReport:
    checks: list[DiagnosticCheck] = field(default_factory=list)
    resources: dict[str, Any] = field(default_factory=dict)
    generated_at: float = field(default_factory=time.time)

    @property
    def healthy(self) -> bool:
        return all(c.status != "fail" for c in self.checks)

    def to_dict(self) -> dict[str, Any]:
        return {
            "healthy": self.healthy,
            "generated_at": self.generated_at,
            "resources": dict(self.resources),
            "checks": [asdict(c) for c in self.checks],
        }

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), indent=2)

    def to_markdown(self) -> str:
        lines = [
            f"# SKYDIVE Diagnostic Report (`healthy={self.healthy}`)",
            "",
            "| Check | Status | Detail |",
            "|---|---|---|",
        ]
        for c in self.checks:
            lines.append(f"| {c.name} | `{c.status}` | {redact(c.detail)} |")
        return "\n".join(lines) + "\n"


def _check_sqlite_store(name: str, path: Path | None, opener) -> DiagnosticCheck:
    if path is None:
        return DiagnosticCheck(name=name, status="skip", detail="not configured")
    try:
        with opener(path):
            pass
        mode = stat.S_IMODE(path.stat().st_mode)
        if mode & 0o077:
            return DiagnosticCheck(name=name, status="warn", detail=f"permissions too broad: {oct(mode)}")
        return DiagnosticCheck(name=name, status="ok", detail=f"accessible ({oct(mode)})")
    except Exception as exc:  # noqa: BLE001 — report failure cleanly in doctor output
        return DiagnosticCheck(name=name, status="fail", detail=redact(f"{type(exc).__name__}: {exc}"))


def run_diagnostics(
    *,
    projects_db: str | Path | None = None,
    memory_db: str | Path | None = None,
    resource_guard: ResourceGuard | None = None,
    n8n_client: N8nClient | None = None,
    disk_path: str = ".",
) -> DiagnosticReport:
    report = DiagnosticReport()
    py_ok = sys.version_info >= (3, 11)
    report.checks.append(
        DiagnosticCheck(
            name="python",
            status="ok" if py_ok else "warn",
            detail=f"{platform.python_version()} ({platform.machine()})",
        )
    )
    report.checks.append(_check_sqlite_store("projects_db", Path(projects_db) if projects_db else None, ProjectStore))
    report.checks.append(_check_sqlite_store("memory_db", Path(memory_db) if memory_db else None, MemoryStore))

    snap = sample_system_resources(disk_path)
    guard = resource_guard or ResourceGuard()
    report.resources = {
        "available_ram_gb": snap.available_ram_gb,
        "total_ram_gb": snap.total_ram_gb,
        "cpu_load_pct": snap.cpu_load_pct,
        "disk_free_gb": snap.disk_free_gb,
        "thermal_state": snap.thermal_state,
        "loaded_local_models": guard.loaded_models(),
    }
    ram_status = "ok"
    if snap.available_ram_gb > 0 and snap.available_ram_gb < guard.budget.min_free_ram_gb:
        ram_status = "warn"
    report.checks.append(
        DiagnosticCheck(
            name="resources",
            status=ram_status,
            detail=f"ram_free={snap.available_ram_gb:.1f}GB cpu={snap.cpu_load_pct:.0f}% disk_free={snap.disk_free_gb:.1f}GB",
        )
    )

    if n8n_client is None:
        report.checks.append(DiagnosticCheck(name="n8n", status="skip", detail="no n8n instance configured"))
    else:
        try:
            ver = n8n_client.get_version()
            report.checks.append(DiagnosticCheck(name="n8n", status="ok", detail=f"reachable (version {redact(ver)})"))
        except Exception as exc:  # noqa: BLE001
            report.checks.append(
                DiagnosticCheck(name="n8n", status="fail", detail=redact(f"{type(exc).__name__}: {exc}"))
            )

    return report
