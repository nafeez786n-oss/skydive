"""Tests for M22 ComputerControlBridge, ToolRegistry integration, action timeline, and OS permission status."""

from __future__ import annotations

from freefall.computer_use import ComputerControlBridge, ScreenState, UIElement, os_permission_status
from freefall.core.contracts import ExecutionMode
from freefall.permissions import PermissionManager
from freefall.tools import ToolRegistry


class _FixtureApp:
    def __init__(self) -> None:
        self.states = [
            ScreenState(
                "Fixture",
                "Main",
                elements=(UIElement("b1", "button", "Run", (10, 10, 40, 20)),),
                text_summary="Idle",
                frame_hash="1",
            ),
            ScreenState("Fixture", "Main", text_summary="Done", frame_hash="2"),
        ]
        self.i = 0

    def observe(self) -> ScreenState:
        return self.states[min(self.i, len(self.states) - 1)]

    def perform(self, action, *, coords, element_id) -> None:
        self.i = min(self.i + 1, len(self.states) - 1)


def test_m22_bridge_tools_timeline_and_emergency_stop() -> None:
    mgr = PermissionManager()
    reg = ToolRegistry(permissions=mgr)
    bridge = ComputerControlBridge(_FixtureApp(), mgr, mode=ExecutionMode.AUTONOMOUS_PROJECT)
    names = bridge.register_tools(reg)
    assert set(names) == {"ui_observe", "ui_click", "ui_type", "ui_press", "ui_verify"}

    obs = reg.invoke("ui_observe", {})
    assert obs.ok and obs.output["app_name"] == "Fixture"

    click = reg.invoke("ui_click", {"target": "Run", "expect_text": "Done"}, mode=ExecutionMode.AUTONOMOUS_PROJECT)
    assert click.ok and click.output["outcome"] == "verified"
    assert len(bridge.timeline()) == 1
    assert bridge.timeline()[0].via == "ax"

    # Emergency stop blocks subsequent UI actions immediately
    mgr.emergency_stop("user takeover")
    stopped = reg.invoke("ui_click", {"target": "Run"}, mode=ExecutionMode.AUTONOMOUS_PROJECT)
    assert stopped.ok is False

    perms = os_permission_status()
    assert perms["screen_recording"] in {"requires_macos", "check_via_macos_client"}
