"""Natural-language objective parsing, risk classification, and missing-info detection (M4)."""

from __future__ import annotations

import re
import uuid
from enum import Enum

from ..brain.prompt import plain_note
from ..core.contracts import ExecutionMode, Objective, RiskTier
from ..redact import redact


class ObjectiveKind(str, Enum):
    SOFTWARE = "software"
    N8N_AUTOMATION = "n8n_automation"
    RESEARCH = "research"
    WORKSPACE = "workspace"
    DIAGNOSE = "diagnose"
    GENERAL = "general"


_KIND_PATTERNS: list[tuple[ObjectiveKind, re.Pattern[str]]] = [
    (
        ObjectiveKind.N8N_AUTOMATION,
        re.compile(r"\bn8n\b|\bworkflow automation\b|\bbusiness automation\b|\bwebhook\b", re.I),
    ),
    (
        ObjectiveKind.DIAGNOSE,
        re.compile(
            r"\b(diagnos\w*|debug\w*|investigat\w*|troubleshoot\w*|stack ?trace|root cause|crash\w*|fix bug)\b", re.I
        ),
    ),
    (
        ObjectiveKind.WORKSPACE,
        re.compile(
            r"\b(organi[sz]e\w*|sort files|clean ?up (?:folder|workspace|directory)|rename files|archive files)\b", re.I
        ),
    ),
    (
        ObjectiveKind.RESEARCH,
        re.compile(
            r"\b(research\w*|compare sources|market analysis|report|spreadsheet|presentation|literature review)\b", re.I
        ),
    ),
    (
        ObjectiveKind.SOFTWARE,
        re.compile(
            r"\b(build|create|develop|implement|scaffold)\b.{0,40}\b(app|application|website|web app|api|backend|frontend|service|tool|cli|package|database|project)\b"
            r"|\b(full[- ]stack|nextjs|next\.js|react|fastapi|django|flask|swiftui|sqlite|postgres)\b",
            re.I,
        ),
    ),
]

_CRITICAL_RISK_RE = re.compile(
    r"\b(payment|purchase|buy|wire transfer|production database|drop table|delete all|wipe|rotate keys?|change security)\b",
    re.I,
)
_HIGH_RISK_RE = re.compile(
    r"\b(deploy|publish|activate production|production workflow|send email|send message|post publicly|share private|credentials?|oauth)\b",
    re.I,
)
_LOW_RISK_RE = re.compile(
    r"\b(research|summari[sz]e|compare|draft|outline|plan|inspect|read[- ]only|audit)\b",
    re.I,
)

_DEFAULT_DELIVERABLES: dict[ObjectiveKind, list[str]] = {
    ObjectiveKind.SOFTWARE: ["source code", "automated tests", "documentation"],
    ObjectiveKind.N8N_AUTOMATION: ["validated n8n workflow", "test execution evidence", "credential checklist & docs"],
    ObjectiveKind.RESEARCH: ["structured research report", "source citations with URLs & timestamps"],
    ObjectiveKind.WORKSPACE: ["dry-run organization plan", "backup manifest", "verified workspace summary"],
    ObjectiveKind.DIAGNOSE: ["root-cause analysis", "minimal verified fix", "regression test evidence"],
    ObjectiveKind.GENERAL: ["completion report", "verified deliverables"],
}


def _clean_text(text: str) -> str:
    return redact(plain_note(text))


def classify_objective(goal: str) -> ObjectiveKind:
    """Deterministically classify a goal string into an ObjectiveKind."""
    cleaned = _clean_text(goal)
    for kind, pattern in _KIND_PATTERNS:
        if pattern.search(cleaned):
            return kind
    return ObjectiveKind.GENERAL


def infer_risk_tier(goal: str, kind: ObjectiveKind) -> RiskTier:
    """Estimate inherent risk tier from the objective description."""
    if _CRITICAL_RISK_RE.search(goal):
        return RiskTier.CRITICAL
    if _HIGH_RISK_RE.search(goal):
        return RiskTier.HIGH
    if kind in (ObjectiveKind.SOFTWARE, ObjectiveKind.N8N_AUTOMATION, ObjectiveKind.WORKSPACE, ObjectiveKind.DIAGNOSE):
        return RiskTier.MEDIUM
    if _LOW_RISK_RE.search(goal):
        return RiskTier.LOW
    return RiskTier.MEDIUM


def detect_missing_questions(goal: str, kind: ObjectiveKind, workspace: str) -> list[str]:
    """Identify essential clarifying questions before autonomous execution."""
    low = goal.lower()
    questions: list[str] = []

    if kind == ObjectiveKind.SOFTWARE:
        if not workspace:
            questions.append("Which workspace directory should hold the project?")
        if not re.search(
            r"\b(python|node|next\.?js|react|swift|go|rust|fastapi|flask|django|sqlite|postgres|typescript)\b", low
        ):
            questions.append("Do you have a preferred tech stack (language, framework, database)?")
        if re.search(r"\b(auth|login|account|user)\b", low) and not re.search(
            r"\b(local|session|jwt|oauth|firebase|clerk|auth0)\b", low
        ):
            questions.append(
                "Which authentication approach should be used (e.g., local session/JWT vs OAuth provider)?"
            )
        if re.search(r"\b(deploy|host|publish|live)\b", low):
            questions.append(
                "Where should deployment config target (and confirm approval is required before deploying)?"
            )

    elif kind == ObjectiveKind.N8N_AUTOMATION:
        if not re.search(r"\b(https?://|localhost|instance|self[- ]hosted|n8n cloud)\b", low):
            questions.append("What is the n8n test instance URL (API key supplied via env/Keychain, never chat)?")
        if not re.search(r"\b(webhook|schedule|cron|email|form|slack|manual|trigger)\b", low):
            questions.append("What event should trigger the workflow?")
        if not re.search(r"\b(test data|sample|payload|mock|fixture)\b", low):
            questions.append("What safe test payload should be used for inactive test runs?")

    elif kind == ObjectiveKind.RESEARCH:
        if not re.search(r"\b(markdown|pdf|csv|xlsx|spreadsheet|slides|presentation|report|html)\b", low):
            questions.append("Which deliverable format(s) do you want (e.g., Markdown report, CSV, presentation)?")
        if not re.search(r"\b(20\d{2}|recent|last\s+\d+|latest|today)\b", low):
            questions.append("Is there a target time window or recency requirement for sources?")

    elif kind == ObjectiveKind.WORKSPACE:
        if not workspace:
            questions.append("Which exact directory is authorized for organization?")
        if not re.search(r"\b(by date|by type|by project|rule|pattern|folder)\b", low):
            questions.append("What explicit naming or folder-grouping rules should be applied?")

    elif kind == ObjectiveKind.DIAGNOSE:
        if not re.search(r"\b(error|traceback|log|reproduc|symptom|crash|fail)\b", low):
            questions.append("What exact error message, log excerpt, or reproduction steps should be investigated?")

    return questions


def parse_objective(
    goal: str,
    *,
    workspace: str = "",
    mode: ExecutionMode = ExecutionMode.SUPERVISED,
    constraints: list[str] | None = None,
    deliverables: list[str] | None = None,
    objective_id: str | None = None,
) -> tuple[Objective, ObjectiveKind]:
    """Parse a raw natural-language goal into a sanitized Objective and ObjectiveKind."""
    cleaned_goal = _clean_text(goal)
    if not cleaned_goal:
        raise ValueError("objective goal must be non-empty")

    kind = classify_objective(cleaned_goal)
    risk = infer_risk_tier(cleaned_goal, kind)
    clean_ws = _clean_text(workspace) if workspace else ""
    clean_constraints = [_clean_text(c) for c in (constraints or []) if _clean_text(c)]
    clean_deliverables = (
        [_clean_text(d) for d in deliverables if _clean_text(d)] if deliverables else list(_DEFAULT_DELIVERABLES[kind])
    )
    missing = detect_missing_questions(cleaned_goal, kind, clean_ws)

    obj = Objective(
        id=objective_id or f"obj-{uuid.uuid4().hex[:12]}",
        goal=cleaned_goal,
        constraints=clean_constraints,
        deliverables=clean_deliverables,
        missing_questions=missing,
        workspace=clean_ws,
        mode=mode,
        risk_tier=risk,
    )
    return obj, kind
