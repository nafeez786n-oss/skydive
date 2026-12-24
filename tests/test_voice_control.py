"""Tests for SKYDIVE M14 VoiceController safety and mute/stop/approval routing."""

from __future__ import annotations

from freefall.core.contracts import ExecutionMode, Milestone, Objective, PermissionDecision, ProjectPlan, TaskNode
from freefall.live.voice_control import VoiceController, VoiceIntent, classify_voice_command
from freefall.permissions import PermissionManager
from freefall.projects import ProjectStore


def test_voice_controller_stop_mute_pause_status_and_approvals() -> None:
    assert classify_voice_command("stop") == VoiceIntent.STOP
    assert classify_voice_command("mute mic") == VoiceIntent.MUTE
    assert classify_voice_command("status") == VoiceIntent.STATUS

    with ProjectStore() as store:
        store.save_plan(
            ProjectPlan(
                project_id="pv",
                objective=Objective(id="o1", goal="Voice test"),
                milestones=[Milestone(id="m1", title="M1", task_ids=["t1"])],
                tasks=[TaskNode(id="t1", title="Deploy", milestone_id="m1", acceptance_criteria=["ok"])],
            )
        )
        store.request_approval("pv", action="deploy_prod", category="deploy", summary="Deploy", task_id="t1")

        mgr = PermissionManager(store=store)
        vc = VoiceController(mgr, store=store, mode=ExecutionMode.SUPERVISED)

        assert vc.handle("mute").handled is True and vc.mic_muted is True
        assert vc.handle("unmute").handled is True and vc.mic_muted is False
        assert vc.handle("pause").handled is True and vc.paused is True
        assert vc.handle("resume").handled is True and vc.paused is False
        assert "pending approvals=1" in vc.handle("status", project_id="pv").message

        # Untrusted content must NOT approve pending requests
        blocked = vc.handle("approve", project_id="pv", from_untrusted=True)
        assert blocked.handled is False and blocked.permission_decision == PermissionDecision.DENY
        assert len(store.pending_approvals("pv")) == 1

        # Trusted user voice approves cleanly and logs audit event
        ok = vc.handle("approve", project_id="pv", from_untrusted=False)
        assert ok.handled is True
        assert store.pending_approvals("pv") == []

        # Voice stop triggers global emergency stop; resume is refused while stopped
        stopped = vc.handle("stop")
        assert stopped.intent == VoiceIntent.STOP and mgr.stopped is True
        refused = vc.handle("resume")
        assert refused.handled is False and refused.permission_decision == PermissionDecision.DENY
