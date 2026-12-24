"""Dependency-aware orchestrator, checkpoints, and restart recovery for SKYDIVE (M5)."""

from .engine import ApprovalGate, ProjectOrchestrator, RunReport, TaskExecutor, TaskOutcome
from .recovery import ExternalStateProbe, ProbeResult, ProbeStatus, RecoveryReport, recover_project
from .scopes import READ_ONLY_AGENTS, effective_scopes, normalize_scope, scopes_overlap, select_parallel_batch

__all__ = [
    "ApprovalGate",
    "ExternalStateProbe",
    "ProbeResult",
    "ProbeStatus",
    "ProjectOrchestrator",
    "READ_ONLY_AGENTS",
    "RecoveryReport",
    "RunReport",
    "TaskExecutor",
    "TaskOutcome",
    "effective_scopes",
    "normalize_scope",
    "recover_project",
    "scopes_overlap",
    "select_parallel_batch",
]
