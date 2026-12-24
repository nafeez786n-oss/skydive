"""Tests for SKYDIVE M7 verified computer-use, dialog/focus recovery, and Live allow_raw_coords gating."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

from freefall.computer_use import (
    ActionOutcome,
    ScreenState,
    UIElement,
    VerifiedAction,
    VerifiedActor,
    detect_focus_loss,
    detect_unexpected_dialogs,
    find_semantic_element,
)
from freefall.config import CWD_CONFIG_UNTRUSTED, Config
from freefall.core.contracts import ExecutionMode, RiskTier
from freefall.live.agent import LiveAgent
from freefall.permissions import PermissionManager


def _state(
    app: str = "FixtureApp",
    *,
    window: str = "Main",
    elements: tuple[UIElement, ...] = (),
    dialogs: tuple[str, ...] = (),
    text: str = "",
    frame_hash: str = "h1",
) -> ScreenState:
    return ScreenState(
        app_name=app,
        window_title=window,
        elements=elements,
        dialogs=dialogs,
        text_summary=text,
        frame_hash=frame_hash,
    )


class FixtureBackend:
    """Controlled mock app simulating AX observations and action outcomes."""

    def __init__(self, states: list[ScreenState]) -> None:
        self._states = list(states)
        self._idx = 0
        self.performed: list[tuple[VerifiedAction, tuple[int, int] | None, str | None]] = []

    def observe(self) -> ScreenState:
        st = self._states[min(self._idx, len(self._states) - 1)]
        if self._idx < len(self._states) - 1:
            self._idx += 1
        return st

    def perform(
        self,
        action: VerifiedAction,
        *,
        coords: tuple[int, int] | None,
        element_id: str | None,
    ) -> None:
        self.performed.append((action, coords, element_id))


def test_semantic_element_priority_and_role_filter() -> None:
    s = _state(
        elements=(
            UIElement(id="e1", role="button", label="Save As...", bounds=(0, 0, 100, 30)),
            UIElement(id="e2", role="button", label="Save", bounds=(110, 0, 80, 30)),
            UIElement(id="e3", role="textfield", label="Save", bounds=(0, 40, 200, 30), enabled=False),
            UIElement(id="e4", role="textfield", label="Notes", value="draft save", bounds=(0, 80, 200, 30)),
        )
    )
    assert find_semantic_element(s, "save") == s.elements[1]  # exact beats prefix
    assert find_semantic_element(s, "save", role="textfield") == s.elements[3]  # skips disabled exact match
    assert find_semantic_element(s, "missing") is None


def test_dialog_and_focus_loss_detection() -> None:
    before = _state("Notes", window="Doc 1", frame_hash="a")
    after_dialog = _state(
        "Notes",
        window="Doc 1",
        dialogs=("Unsaved Changes",),
        elements=(UIElement(id="d1", role="alert", label="Overwrite file?", bounds=(10, 10, 200, 100)),),
        frame_hash="b",
    )
    assert detect_unexpected_dialogs(before, after_dialog) == ["Unsaved Changes", "Overwrite file?"]

    after_doc = _state("Notes", window="Doc 2", frame_hash="b")
    assert detect_focus_loss(before, after_doc) is False

    after_other = _state("Terminal", window="bash", frame_hash="c")
    assert detect_focus_loss(before, after_other) is True


def test_verified_actor_ax_click_and_post_verification() -> None:
    btn = UIElement(id="btn-submit", role="button", label="Submit", bounds=(100, 200, 80, 40))
    backend = FixtureBackend(
        [
            _state(elements=(btn,), text="Ready", frame_hash="f1"),
            _state(elements=(), text="Submitted successfully", frame_hash="f2"),
        ]
    )
    actor = VerifiedActor(backend, permissions=PermissionManager(), mode=ExecutionMode.SUPERVISED)
    res = actor.run_action(VerifiedAction(kind="click", target_query="Submit", role="button", expect_text="Submitted"))
    assert res.outcome == ActionOutcome.VERIFIED
    assert res.via == "ax"
    assert res.attempts == 1
    assert backend.performed[0][1] == (140, 220)
    assert backend.performed[0][2] == "btn-submit"


def test_verified_actor_raw_coords_gated_by_flag_and_capability() -> None:
    empty = _state(elements=(), frame_hash="f1")
    after = _state(elements=(), text="Clicked canvas", frame_hash="f2")

    # Disallowed when allow_raw_coords=False
    b1 = FixtureBackend([empty, after])
    r1 = VerifiedActor(b1, model_supports_raw_coords=True).run_action(
        VerifiedAction(kind="click", target_query="canvas dot", allow_raw_coords=False, fallback_coords=(50, 60))
    )
    assert r1.outcome == ActionOutcome.ELEMENT_NOT_FOUND
    assert b1.performed == []

    # Disallowed when model_supports_raw_coords=False even if action requests it
    b2 = FixtureBackend([empty, after])
    r2 = VerifiedActor(b2, model_supports_raw_coords=False).run_action(
        VerifiedAction(kind="click", target_query="canvas dot", allow_raw_coords=True, fallback_coords=(50, 60))
    )
    assert r2.outcome == ActionOutcome.ELEMENT_NOT_FOUND
    assert b2.performed == []

    # Allowed when BOTH opt-in flag and capability are True
    b3 = FixtureBackend([empty, after])
    r3 = VerifiedActor(b3, model_supports_raw_coords=True).run_action(
        VerifiedAction(
            kind="click",
            target_query="canvas dot",
            allow_raw_coords=True,
            fallback_coords=(50, 60),
            expect_text="Clicked canvas",
        )
    )
    assert r3.outcome == ActionOutcome.VERIFIED
    assert r3.via == "raw_coords"
    assert b3.performed[0][1] == (50, 60)


def test_verified_actor_stops_on_unexpected_protected_dialog_and_focus_loss() -> None:
    btn = UIElement(id="b1", role="button", label="Continue", bounds=(10, 10, 50, 20))

    # Unexpected modal dialog stops immediately (no repeat clicks)
    b_modal = FixtureBackend([_state(elements=(btn,)), _state(dialogs=("Confirm Export",), frame_hash="f2")])
    r_modal = VerifiedActor(b_modal, max_retries=3).run_action(VerifiedAction(kind="click", target_query="Continue"))
    assert r_modal.outcome == ActionOutcome.UNEXPECTED_DIALOG
    assert r_modal.attempts == 1
    assert r_modal.detected_dialogs == ["Confirm Export"]

    # Protected auth/CAPTCHA dialog BEFORE acting refuses to act at all
    b_prot_pre = FixtureBackend([_state(elements=(btn,), dialogs=("Verify you are human - CAPTCHA",))])
    r_prot_pre = VerifiedActor(b_prot_pre).run_action(VerifiedAction(kind="click", target_query="Continue"))
    assert r_prot_pre.outcome == ActionOutcome.PROTECTED_DIALOG
    assert b_prot_pre.performed == []

    # Protected Keychain/password dialog AFTER acting stops immediately
    b_prot_post = FixtureBackend(
        [_state(elements=(btn,)), _state(dialogs=("Keychain Password Required",), frame_hash="f2")]
    )
    r_prot_post = VerifiedActor(b_prot_post, max_retries=3).run_action(
        VerifiedAction(kind="click", target_query="Continue")
    )
    assert r_prot_post.outcome == ActionOutcome.PROTECTED_DIALOG
    assert r_prot_post.attempts == 1

    # Focus loss stops immediately
    b_focus = FixtureBackend([_state("FixtureApp", elements=(btn,)), _state("OtherApp", frame_hash="f2")])
    r_focus = VerifiedActor(b_focus, max_retries=3).run_action(
        VerifiedAction(kind="click", target_query="Continue", expected_app="FixtureApp")
    )
    assert r_focus.outcome == ActionOutcome.FOCUS_LOST
    assert r_focus.focus_lost is True
    assert r_focus.attempts == 1


def test_verified_actor_bounded_retry_on_no_change_and_permission_deny() -> None:
    btn = UIElement(id="b1", role="button", label="Refresh", bounds=(0, 0, 50, 20))
    same = _state(elements=(btn,), frame_hash="same")
    b = FixtureBackend([same, same, same, same])
    res = VerifiedActor(b, max_retries=1).run_action(
        VerifiedAction(kind="click", target_query="Refresh", expect_change=True)
    )
    assert res.outcome == ActionOutcome.NO_CHANGE
    assert res.attempts == 2
    assert len(b.performed) == 2

    # Guide mode denies clicking completely
    denied = VerifiedActor(b, permissions=PermissionManager(), mode=ExecutionMode.GUIDE).run_action(
        VerifiedAction(kind="click", target_query="Refresh", risk_tier=RiskTier.LOW)
    )
    assert denied.outcome == ActionOutcome.DENIED
    assert len(b.performed) == 2


def test_config_and_live_agent_allow_raw_coords_gating() -> None:
    cfg = Config()
    assert cfg.allow_raw_coords is False
    assert "allow_raw_coords" in CWD_CONFIG_UNTRUSTED

    frame = SimpleNamespace(width=1000, height=800)
    session = Mock()
    session.ring.newest.return_value = frame
    resolver = Mock()
    resolver.find = AsyncMock(return_value=None)

    # Default (allow_raw_coords=False) rejects raw coordinates
    b_plain = Mock(vision_coords=True)
    agent_off = LiveAgent(session, b_plain, resolver, Mock(), allow_raw_coords=False)
    resolved, err = asyncio.run(agent_off._resolve_line("click 500 300"))
    assert resolved is None and err is not None and "not raw coordinates" in err

    # allow_raw_coords=True with NON-capable backend STILL rejects
    b_incapable = Mock(vision_coords=False, computer_use=False)
    agent_no_cap = LiveAgent(session, b_incapable, resolver, Mock(), allow_raw_coords=True)
    resolved2, err2 = asyncio.run(agent_no_cap._resolve_line("click 500 300"))
    assert resolved2 is None and err2 is not None and "not raw coordinates" in err2

    # allow_raw_coords=True with capable backend allows in-bounds coordinates
    b_cap = Mock(vision_coords=True, computer_use=False)
    agent_on = LiveAgent(session, b_cap, resolver, Mock(), allow_raw_coords=True)
    resolved3, err3 = asyncio.run(agent_on._resolve_line("click 500 300"))
    assert err3 is None and resolved3 == "click 500 300"

    # Out-of-bounds coordinates are still rejected by parse_line()
    resolved4, err4 = asyncio.run(agent_on._resolve_line("click 5000 300"))
    assert resolved4 is None and err4 is not None
