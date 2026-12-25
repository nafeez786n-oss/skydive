"""ToolRegistry bridge, action timeline, and OS permission status for computer control (M22)."""

from __future__ import annotations

import sys
import threading
import time
from dataclasses import dataclass, field
from typing import Any

from ..core.contracts import ExecutionMode, RiskTier
from ..permissions import PermissionManager
from ..tools import RegisteredTool, ToolRegistry
from .verifier import ComputerUseBackend, VerifiedAction, VerifiedActor


@dataclass(frozen=True)
class ActionTimelineEntry:
    timestamp: float
    kind: str
    target: str
    outcome: str
    via: str
    attempts: int
    evidence: str


@dataclass
class ComputerControlBridge:
    """Connects a ComputerUseBackend + VerifiedActor to ToolRegistry with an action timeline."""

    backend: ComputerUseBackend
    permissions: PermissionManager
    mode: ExecutionMode = ExecutionMode.SUPERVISED
    model_supports_raw_coords: bool = False
    _lock: threading.Lock = field(default_factory=threading.Lock)
    _timeline: list[ActionTimelineEntry] = field(default_factory=list)

    def timeline(self) -> list[ActionTimelineEntry]:
        with self._lock:
            return list(self._timeline)

    def _record(self, action: VerifiedAction, outcome: str, via: str, attempts: int, evidence: str) -> None:
        with self._lock:
            self._timeline.append(
                ActionTimelineEntry(
                    timestamp=time.time(),
                    kind=action.kind,
                    target=action.target_query or action.key or action.text[:40],
                    outcome=outcome,
                    via=via,
                    attempts=attempts,
                    evidence=evidence,
                )
            )

    def register_tools(self, registry: ToolRegistry) -> list[str]:
        actor = VerifiedActor(
            self.backend,
            permissions=self.permissions,
            mode=self.mode,
            model_supports_raw_coords=self.model_supports_raw_coords,
        )

        def _observe(_args: dict[str, Any]) -> dict[str, Any]:
            st = self.backend.observe()
            return {
                "app_name": st.app_name,
                "window_title": st.window_title,
                "element_count": len(st.elements),
                "dialogs": list(st.dialogs),
                "text_summary": st.text_summary,
            }

        def _run(kind: str, args: dict[str, Any]) -> dict[str, Any]:
            act = VerifiedAction(
                kind=kind,
                target_query=str(args.get("target", "")),
                role=str(args.get("role", "")),
                text=str(args.get("text", "")),
                key=str(args.get("key", "")),
                expected_app=str(args.get("expected_app", "")),
                expect_text=str(args.get("expect_text", "")),
                expect_element=str(args.get("expect_element", "")),
                expect_change=bool(args.get("expect_change", True)),
                allow_raw_coords=bool(args.get("allow_raw_coords", False)),
                risk_tier=RiskTier.LOW if kind != "type" else RiskTier.MEDIUM,
                category="exec",
            )
            res = actor.run_action(act)
            self._record(act, res.outcome.value, res.via, res.attempts, res.evidence)
            return {
                "ok": res.outcome.value == "verified",
                "outcome": res.outcome.value,
                "via": res.via,
                "attempts": res.attempts,
                "evidence": res.evidence,
                "detected_dialogs": res.detected_dialogs,
                "focus_lost": res.focus_lost,
            }

        names = ["ui_observe", "ui_click", "ui_type", "ui_press", "ui_verify"]
        registry.register(
            RegisteredTool("ui_observe", "Observe active app/window/AX tree", "read", _observe), replace=True
        )
        registry.register(
            RegisteredTool(
                "ui_click",
                "AX-first click with post-action verification",
                "exec",
                lambda a: _run("click", a),
                parameters={"required": ["target"], "properties": {"target": {"type": "string"}}},
            ),
            replace=True,
        )
        registry.register(
            RegisteredTool(
                "ui_type",
                "Type text with focus/dialog checks",
                "exec",
                lambda a: _run("type", a),
                risk_tier=RiskTier.MEDIUM,
                parameters={"required": ["text"], "properties": {"text": {"type": "string"}}},
            ),
            replace=True,
        )
        registry.register(
            RegisteredTool(
                "ui_press",
                "Press key/shortcut with post-action check",
                "exec",
                lambda a: _run("press", a),
                parameters={"required": ["key"], "properties": {"key": {"type": "string"}}},
            ),
            replace=True,
        )
        registry.register(RegisteredTool("ui_verify", "Re-observe current UI state", "read", _observe), replace=True)
        return names


def os_permission_status() -> dict[str, str]:
    """Honest status report for macOS Screen Recording, Accessibility, and Automation."""
    if sys.platform != "darwin":
        return {
            "platform": sys.platform,
            "screen_recording": "requires_macos",
            "accessibility": "requires_macos",
            "automation": "requires_macos",
        }
    return {
        "platform": sys.platform,
        "screen_recording": "check_via_macos_client",
        "accessibility": "check_via_macos_client",
        "automation": "check_via_macos_client",
    }
