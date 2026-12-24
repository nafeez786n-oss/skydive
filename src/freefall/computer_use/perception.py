"""Structured UI perception, semantic element grounding, and state-change checks (M7).

Prefers accessibility/semantic UI element info over fragile coordinate guessing.
"""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class UIElement:
    id: str
    role: str
    label: str
    bounds: tuple[int, int, int, int]  # (x, y, width, height)
    value: str = ""
    enabled: bool = True
    focused: bool = False

    @property
    def center(self) -> tuple[int, int]:
        x, y, w, h = self.bounds
        return (x + w // 2, y + h // 2)


@dataclass(frozen=True)
class ScreenState:
    app_name: str
    window_title: str = ""
    elements: tuple[UIElement, ...] = ()
    dialogs: tuple[str, ...] = ()
    text_summary: str = ""
    frame_hash: str = ""
    timestamp: float = 0.0
    metadata: dict[str, str] = field(default_factory=dict)


_DIALOG_ROLES = frozenset({"dialog", "alert", "sheet", "modal", "popover_alert"})


def find_semantic_element(
    state: ScreenState,
    query: str,
    *,
    role: str = "",
) -> UIElement | None:
    """Locate the best matching enabled accessibility element for `query`.

    Scoring order:
    1. Exact case-insensitive label match (optionally constrained by role)
    2. Prefix match
    3. Substring match in label or value
    """
    needle = query.strip().lower()
    if not needle:
        return None
    want_role = role.strip().lower()

    candidates = [e for e in state.elements if e.enabled and (not want_role or e.role.lower() == want_role)]
    for el in candidates:
        if el.label.strip().lower() == needle:
            return el
    for el in candidates:
        if el.label.strip().lower().startswith(needle):
            return el
    for el in candidates:
        if needle in el.label.lower() or (el.value and needle in el.value.lower()):
            return el
    return None


def detect_unexpected_dialogs(before: ScreenState, after: ScreenState) -> list[str]:
    """Return titles/labels of dialogs or alert sheets that appeared in `after`."""
    prev = {d.strip().lower() for d in before.dialogs if d.strip()}
    prev_el = {e.label.strip().lower() for e in before.elements if e.role.lower() in _DIALOG_ROLES and e.label.strip()}
    found: list[str] = []
    for title in after.dialogs:
        if title.strip() and title.strip().lower() not in prev:
            found.append(title.strip())
    for el in after.elements:
        if el.role.lower() in _DIALOG_ROLES and el.label.strip():
            low = el.label.strip().lower()
            if low not in prev_el and el.label.strip() not in found:
                found.append(el.label.strip())
    return found


def detect_focus_loss(before: ScreenState, after: ScreenState, *, expected_app: str = "") -> bool:
    """Return True if focus shifted away from the expected or previously active app/window."""
    target_app = expected_app.strip().lower() or before.app_name.strip().lower()
    if target_app and after.app_name.strip().lower() != target_app:
        return True
    if not expected_app and before.window_title and after.window_title:
        if before.window_title.strip().lower() != after.window_title.strip().lower():
            return False  # window title often changes legitimately (e.g. tab/doc switch)
    return False


def state_changed(before: ScreenState, after: ScreenState) -> bool:
    """Return True when meaningful visual or semantic state changed between observations."""
    if before.frame_hash and after.frame_hash and before.frame_hash != after.frame_hash:
        return True
    if before.app_name != after.app_name or before.window_title != after.window_title:
        return True
    if before.text_summary != after.text_summary:
        return True
    if before.dialogs != after.dialogs:
        return True
    if before.elements != after.elements:
        return True
    return False
