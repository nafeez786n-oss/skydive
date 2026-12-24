"""Voice command routing and mute control enforcing M6 permission rules (M14).

Voice commands (stop, pause, resume, status, approve, deny, correction) never
bypass the centralized `PermissionManager` used by GUI, CLI, and MCP.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from enum import Enum

from ..audio.utterance import is_stop
from ..brain.prompt import plain_note
from ..core.contracts import ExecutionMode, PermissionDecision, PermissionRequest, RiskTier
from ..permissions import PermissionManager
from ..projects import ProjectStore


class VoiceIntent(str, Enum):
    STOP = "stop"
    PAUSE = "pause"
    RESUME = "resume"
    STATUS = "status"
    APPROVE = "approve"
    DENY = "deny"
    MUTE = "mute"
    UNMUTE = "unmute"
    CORRECTION = "correction"


@dataclass(frozen=True)
class VoiceCommandResult:
    intent: VoiceIntent
    handled: bool
    message: str
    permission_decision: PermissionDecision = PermissionDecision.ALLOW
    note: str = ""


_PAUSE_RE = re.compile(r"^\s*(?:pause|hold on|wait a second)\s*[.!?]*$", re.I)
_RESUME_RE = re.compile(r"^\s*(?:resume|continue|carry on|go ahead)\s*[.!?]*$", re.I)
_STATUS_RE = re.compile(r"^\s*(?:status|what(?:'s| is) (?:the )?(?:status|progress)|progress)\s*[.!?]*$", re.I)
_APPROVE_RE = re.compile(r"^\s*(?:approve|yes approve|confirm)\b", re.I)
_DENY_RE = re.compile(r"^\s*(?:deny|reject|do not approve|don't approve)\b", re.I)
_MUTE_RE = re.compile(r"^\s*(?:mute(?: mic(?:rophone)?)?)\s*[.!?]*$", re.I)
_UNMUTE_RE = re.compile(r"^\s*(?:unmute(?: mic(?:rophone)?)?)\s*[.!?]*$", re.I)


def classify_voice_command(text: str) -> VoiceIntent:
    clean = plain_note(text)
    if is_stop(clean):
        return VoiceIntent.STOP
    if _MUTE_RE.match(clean):
        return VoiceIntent.MUTE
    if _UNMUTE_RE.match(clean):
        return VoiceIntent.UNMUTE
    if _PAUSE_RE.match(clean):
        return VoiceIntent.PAUSE
    if _RESUME_RE.match(clean):
        return VoiceIntent.RESUME
    if _STATUS_RE.match(clean):
        return VoiceIntent.STATUS
    if _APPROVE_RE.match(clean):
        return VoiceIntent.APPROVE
    if _DENY_RE.match(clean):
        return VoiceIntent.DENY
    return VoiceIntent.CORRECTION


class VoiceController:
    """Routes spoken commands through the exact same PermissionManager & ProjectStore."""

    def __init__(
        self,
        permissions: PermissionManager,
        *,
        store: ProjectStore | None = None,
        mode: ExecutionMode = ExecutionMode.SUPERVISED,
    ) -> None:
        self.permissions = permissions
        self.store = store
        self.mode = mode
        self.mic_muted = False
        self.paused = False

    def handle(
        self,
        transcript: str,
        *,
        project_id: str = "",
        from_untrusted: bool = False,
    ) -> VoiceCommandResult:
        clean = plain_note(transcript)
        intent = classify_voice_command(clean)

        # Emergency stop always executes immediately (even during stop/pause)
        if intent == VoiceIntent.STOP:
            self.permissions.emergency_stop("Voice stop command")
            return VoiceCommandResult(intent=intent, handled=True, message="Stopped.")

        if intent == VoiceIntent.MUTE:
            self.mic_muted = True
            return VoiceCommandResult(intent=intent, handled=True, message="Microphone muted.")
        if intent == VoiceIntent.UNMUTE:
            self.mic_muted = False
            return VoiceCommandResult(intent=intent, handled=True, message="Microphone unmuted.")

        if intent == VoiceIntent.PAUSE:
            self.paused = True
            return VoiceCommandResult(intent=intent, handled=True, message="Paused.")
        if intent == VoiceIntent.RESUME:
            if self.permissions.stopped:
                return VoiceCommandResult(
                    intent=intent,
                    handled=False,
                    message="Cannot resume while emergency stop is active.",
                    permission_decision=PermissionDecision.DENY,
                )
            self.paused = False
            return VoiceCommandResult(intent=intent, handled=True, message="Resumed.")

        if intent == VoiceIntent.STATUS:
            if self.store is not None and project_id:
                s = self.store.project_summary(project_id)
                return VoiceCommandResult(
                    intent=intent,
                    handled=True,
                    message=f"Project {project_id}: {s['task_counts']}, pending approvals={s['pending_approvals']}",
                )
            return VoiceCommandResult(intent=intent, handled=True, message="No active project selected.")

        if intent in (VoiceIntent.APPROVE, VoiceIntent.DENY):
            # Voice cannot approve consequential actions if from untrusted audio/text
            if from_untrusted:
                return VoiceCommandResult(
                    intent=intent,
                    handled=False,
                    message="Untrusted content cannot approve or deny actions.",
                    permission_decision=PermissionDecision.DENY,
                )
            if self.store is None or not project_id:
                return VoiceCommandResult(intent=intent, handled=False, message="No pending project approval.")
            pending = self.store.pending_approvals(project_id)
            if not pending:
                return VoiceCommandResult(intent=intent, handled=False, message="No pending approval requests.")
            # Record audit through PermissionManager on channel="voice"
            appr = pending[0]
            self.permissions.check(
                PermissionRequest(
                    action=f"voice_{intent.value}",
                    category="read",
                    summary=f"Voice {intent.value} for {appr['action']}",
                    mode=self.mode,
                    project_id=project_id,
                    task_id=str(appr.get("task_id", "")),
                    agent="voice",
                    risk_tier=RiskTier.LOW,
                ),
                channel="voice",
            )
            approved = intent == VoiceIntent.APPROVE
            self.store.resolve_approval(str(appr["id"]), approved=approved, reason=f"voice: {clean}")
            return VoiceCommandResult(
                intent=intent,
                handled=True,
                message=f"{'Approved' if approved else 'Denied'} {appr['action']}.",
            )

        # Mid-task correction: sanitized plain note (never bypasses safety checks)
        out = self.permissions.check(
            PermissionRequest(
                action="voice_correction",
                category="read",
                summary=clean,
                mode=self.mode,
                project_id=project_id,
                agent="voice",
                risk_tier=RiskTier.LOW,
            ),
            from_untrusted=from_untrusted,
            channel="voice",
        )
        return VoiceCommandResult(
            intent=intent,
            handled=(out.decision == PermissionDecision.ALLOW),
            message="Correction noted." if out.decision == PermissionDecision.ALLOW else out.reason,
            permission_decision=out.decision,
            note=clean,
        )
