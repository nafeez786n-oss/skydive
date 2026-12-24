"""Post-action verification & safe recovery controller for computer-use actions (M7).

Never clicks repeatedly when an action outcome is uncertain: always re-observes
before retrying, prefers semantic AX grounding over raw coordinates, detects
unexpected dialogs and focus loss, and routes permission checks through M6's
`PermissionManager` when provided.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from enum import Enum
from typing import Protocol

from ..core.contracts import ExecutionMode, PermissionDecision, PermissionRequest, RiskTier
from ..permissions import PermissionManager
from .perception import (
    ScreenState,
    detect_focus_loss,
    detect_unexpected_dialogs,
    find_semantic_element,
    state_changed,
)

# Dialog titles that indicate authentication, OS security prompts, or anti-bot
# challenges: SKYDIVE must never attempt to click through or bypass these.
_PROTECTED_DIALOG_RE = re.compile(
    r"\b(password|passkey|touch\s?id|keychain|captcha|verify you are human|two[- ]factor|2fa|mfa|permission|allow access|system settings)\b",
    re.I,
)


class ActionOutcome(str, Enum):
    VERIFIED = "verified"
    NO_CHANGE = "no_change"
    UNEXPECTED_DIALOG = "unexpected_dialog"
    PROTECTED_DIALOG = "protected_dialog"
    FOCUS_LOST = "focus_lost"
    ELEMENT_NOT_FOUND = "element_not_found"
    DENIED = "denied"


@dataclass(frozen=True)
class VerifiedAction:
    kind: str  # click | type | press | scroll | wait
    target_query: str = ""
    role: str = ""
    text: str = ""
    key: str = ""
    expected_app: str = ""
    expect_change: bool = True
    expect_text: str = ""
    expect_element: str = ""
    allow_raw_coords: bool = False
    fallback_coords: tuple[int, int] | None = None
    risk_tier: RiskTier = RiskTier.LOW
    category: str = "exec"


@dataclass
class VerifiedActionResult:
    outcome: ActionOutcome
    attempts: int
    via: str  # ax | raw_coords | none
    evidence: str
    detected_dialogs: list[str] = field(default_factory=list)
    focus_lost: bool = False
    before_state: ScreenState | None = None
    after_state: ScreenState | None = None


class ComputerUseBackend(Protocol):
    """Observation + execution adapter (implemented by macOS client or fixture harness)."""

    def observe(self) -> ScreenState: ...

    def perform(
        self,
        action: VerifiedAction,
        *,
        coords: tuple[int, int] | None,
        element_id: str | None,
    ) -> None: ...


class VerifiedActor:
    """Observes, grounds, gates, executes, and verifies UI actions without blind repeats."""

    def __init__(
        self,
        backend: ComputerUseBackend,
        *,
        permissions: PermissionManager | None = None,
        mode: ExecutionMode = ExecutionMode.SUPERVISED,
        model_supports_raw_coords: bool = False,
        max_retries: int = 1,
        project_id: str = "",
        task_id: str = "",
    ) -> None:
        self.backend = backend
        self.permissions = permissions
        self.mode = mode
        self.model_supports_raw_coords = model_supports_raw_coords
        self.max_retries = max(0, int(max_retries))
        self.project_id = project_id
        self.task_id = task_id

    def _matches_expectation(
        self,
        action: VerifiedAction,
        before: ScreenState,
        after: ScreenState,
    ) -> tuple[bool, str]:
        if action.expect_text:
            needle = action.expect_text.lower()
            hay = " ".join([after.text_summary, *(e.label for e in after.elements), *(e.value for e in after.elements)])
            if needle in hay.lower():
                return True, f"observed expected text {action.expect_text!r}"
            return False, f"expected text {action.expect_text!r} not observed"
        if action.expect_element:
            if find_semantic_element(after, action.expect_element) is not None:
                return True, f"observed expected element {action.expect_element!r}"
            return False, f"expected element {action.expect_element!r} not observed"
        if action.expect_change:
            if state_changed(before, after):
                return True, "observed screen/UI state change after action"
            return False, "no screen or semantic state change detected"
        return True, "action executed without required post-change assertion"

    def run_action(self, action: VerifiedAction) -> VerifiedActionResult:
        if self.permissions is not None:
            decision = self.permissions.check(
                PermissionRequest(
                    action=f"ui_{action.kind}",
                    category=action.category,
                    summary=f"{action.kind} {action.target_query or action.key or action.text[:40]}",
                    mode=self.mode,
                    project_id=self.project_id,
                    task_id=self.task_id,
                    agent="computer_use",
                    risk_tier=action.risk_tier,
                )
            )
            if decision.decision != PermissionDecision.ALLOW:
                return VerifiedActionResult(
                    outcome=ActionOutcome.DENIED,
                    attempts=0,
                    via="none",
                    evidence=decision.reason,
                )

        max_attempts = 1 + self.max_retries
        before: ScreenState | None = None
        after: ScreenState | None = None
        last_evidence = ""
        via = "none"

        for attempt in range(1, max_attempts + 1):
            before = self.backend.observe()

            # Check for protected/unexpected dialogs BEFORE acting
            pre_dialogs = [d for d in before.dialogs if _PROTECTED_DIALOG_RE.search(d)]
            if pre_dialogs:
                return VerifiedActionResult(
                    outcome=ActionOutcome.PROTECTED_DIALOG,
                    attempts=attempt - 1,
                    via="none",
                    evidence=f"protected dialog requires user action: {pre_dialogs[0]}",
                    detected_dialogs=pre_dialogs,
                    before_state=before,
                )

            coords: tuple[int, int] | None = None
            element_id: str | None = None
            if action.kind in {"click", "double", "right_click", "scroll"}:
                el = (
                    find_semantic_element(before, action.target_query, role=action.role)
                    if action.target_query
                    else None
                )
                if el is not None:
                    element_id = el.id
                    coords = el.center
                    via = "ax"
                elif action.allow_raw_coords and self.model_supports_raw_coords and action.fallback_coords is not None:
                    coords = action.fallback_coords
                    via = "raw_coords"
                else:
                    return VerifiedActionResult(
                        outcome=ActionOutcome.ELEMENT_NOT_FOUND,
                        attempts=attempt - 1,
                        via="none",
                        evidence=f"semantic element {action.target_query!r} not found and raw coords disallowed",
                        before_state=before,
                    )
            else:
                via = "ax"

            self.backend.perform(action, coords=coords, element_id=element_id)
            after = self.backend.observe()

            # 1. Detect unexpected or protected dialogs immediately (do NOT blindly retry)
            new_dialogs = detect_unexpected_dialogs(before, after)
            if new_dialogs:
                is_protected = any(_PROTECTED_DIALOG_RE.search(d) for d in new_dialogs)
                return VerifiedActionResult(
                    outcome=ActionOutcome.PROTECTED_DIALOG if is_protected else ActionOutcome.UNEXPECTED_DIALOG,
                    attempts=attempt,
                    via=via,
                    evidence=f"dialog appeared after action: {', '.join(new_dialogs)}",
                    detected_dialogs=new_dialogs,
                    before_state=before,
                    after_state=after,
                )

            # 2. Detect focus loss immediately (do NOT blindly click/type into wrong app)
            if detect_focus_loss(before, after, expected_app=action.expected_app):
                return VerifiedActionResult(
                    outcome=ActionOutcome.FOCUS_LOST,
                    attempts=attempt,
                    via=via,
                    evidence=f"focus moved from {before.app_name!r} to {after.app_name!r}",
                    focus_lost=True,
                    before_state=before,
                    after_state=after,
                )

            # 3. Verify expected outcome
            ok, last_evidence = self._matches_expectation(action, before, after)
            if ok:
                return VerifiedActionResult(
                    outcome=ActionOutcome.VERIFIED,
                    attempts=attempt,
                    via=via,
                    evidence=last_evidence,
                    before_state=before,
                    after_state=after,
                )

        return VerifiedActionResult(
            outcome=ActionOutcome.NO_CHANGE,
            attempts=max_attempts,
            via=via,
            evidence=last_evidence or "action produced no verified result",
            before_state=before,
            after_state=after,
        )
