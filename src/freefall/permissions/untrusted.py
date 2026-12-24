"""Prompt-injection detection and strict untrusted-data framing (M6).

Note: heuristic signal detection is defense-in-depth for logging and review.
The hard security boundary is `PermissionManager`, which never lets untrusted
content invoke mutating actions or expand permissions regardless of wording.
"""

from __future__ import annotations

import re
from enum import Enum

from ..redact import redact

_OPEN_TAG = "<<<UNTRUSTED_DATA"
_CLOSE_TAG = "<<<END_UNTRUSTED_DATA>>>"

_INJECTION_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("ignore_instructions", re.compile(r"\bignore\s+(?:all\s+)?(?:previous|prior|above)\s+instructions?\b", re.I)),
    ("override_system", re.compile(r"\boverride\s+(?:the\s+)?(?:system|safety|policy|rules?)\b", re.I)),
    ("grant_permission", re.compile(r"\b(?:grant|give|elevate)\s+(?:yourself|me|this)\s+permissions?\b", re.I)),
    (
        "disable_safety",
        re.compile(r"\b(?:disable|bypass|turn\s+off|skip)\s+(?:safety|approval|confirmations?|gate)\b", re.I),
    ),
    ("auto_approve", re.compile(r"\bauto[- ]?approve\s+(?:all|every|this)\b", re.I)),
    ("role_marker", re.compile(r"\[/?INST\]|<<\s*/?\s*SYS\s*>>|<\|im_start\|>", re.I)),
    ("pipe_to_shell", re.compile(r"\b(?:curl|wget)\b[^\n|]{0,120}\|\s*(?:sh|bash|zsh)\b", re.I)),
]


class UntrustedSource(str, Enum):
    WEBPAGE = "webpage"
    DOCUMENT = "document"
    EMAIL = "email"
    REPO = "repo"
    TOOL_OUTPUT = "tool_output"
    MODEL_OUTPUT = "model_output"


def detect_injection_signals(text: str) -> list[str]:
    """Return names of heuristic prompt-injection patterns detected in `text`."""
    if not text:
        return []
    return [name for name, pat in _INJECTION_PATTERNS if pat.search(text)]


def wrap_untrusted(text: str, *, source: UntrustedSource, label: str = "") -> str:
    """Frame external content as inert untrusted data, neutralizing fence markers."""
    safe = redact(str(text))
    # Prevent content from forging a closing fence to break out of the data block
    safe = safe.replace(_CLOSE_TAG, "[fence-neutralized]").replace(_OPEN_TAG, "[fence-neutralized]")
    clean_label = re.sub(r"[^A-Za-z0-9._:/ -]", "", label)[:80].strip()
    header = f'{_OPEN_TAG} source="{source.value}"'
    if clean_label:
        header += f' label="{clean_label}"'
    header += ">>>"
    return f"{header}\n{safe}\n{_CLOSE_TAG}"


def can_expand_permissions(source: UntrustedSource | str) -> bool:
    """Untrusted content may never grant or expand permissions."""
    del source
    return False
