"""Controlled autonomous software development engine for SKYDIVE (M11).

Uses isolated Git branches, no shell=True execution, workspace containment,
dependency risk evaluation, diff inspection, and real verification output.
Deployment/push operations ALWAYS require explicit approval via PermissionManager.
"""

from __future__ import annotations

import hashlib
import re
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

from ..core.contracts import ExecutionMode, PermissionDecision, PermissionRequest, RiskTier
from ..permissions import PermissionManager, path_within_workspaces
from ..redact import redact

_ALLOWED_BINARIES = frozenset(
    {
        "git",
        "python",
        "python3",
        "pytest",
        "ruff",
        "mypy",
        "node",
        "npm",
        "npx",
        "cargo",
        "go",
    }
)
_BLOCKED_GIT_SUBCOMMANDS = frozenset({"push"})
_SUSPICIOUS_DEP_RE = re.compile(r"(^https?://|^git\+|@file:|^\.\./|;|\||&&)", re.I)


class DevEngineError(ValueError):
    """Unsafe command, workspace escape, blocked push, or git failure."""


@dataclass(frozen=True)
class CommandResult:
    cmd: tuple[str, ...]
    returncode: int
    stdout: str
    stderr: str
    ok: bool


@dataclass(frozen=True)
class DependencyAssessment:
    package: str
    risk: RiskTier
    allowed: bool
    reasons: tuple[str, ...] = ()


@dataclass
class DevProjectReport:
    workspace: str
    branch: str = ""
    git_commit: str = ""
    files_written: list[str] = field(default_factory=list)
    test_result: CommandResult | None = None
    warnings: list[str] = field(default_factory=list)


def evaluate_dependency(package: str, *, allow_unpinned: bool = False) -> DependencyAssessment:
    """Basic static risk evaluation before proposing a dependency install."""
    pkg = package.strip()
    reasons: list[str] = []
    if not pkg:
        return DependencyAssessment(package=pkg, risk=RiskTier.CRITICAL, allowed=False, reasons=("empty package name",))
    if _SUSPICIOUS_DEP_RE.search(pkg):
        return DependencyAssessment(
            package=pkg,
            risk=RiskTier.CRITICAL,
            allowed=False,
            reasons=("direct URL, git+, local path, or shell metacharacter rejected",),
        )
    if any(op in pkg for op in ("==", ">=", "@")):
        risk = RiskTier.LOW
    else:
        risk = RiskTier.MEDIUM
        reasons.append("dependency is unpinned; pin an exact version before installing")
        if not allow_unpinned:
            return DependencyAssessment(package=pkg, risk=risk, allowed=False, reasons=tuple(reasons))
    return DependencyAssessment(package=pkg, risk=risk, allowed=True, reasons=tuple(reasons))


class DevEngine:
    """Executes controlled repo edits, Git checkpoints, and verification inside one workspace."""

    def __init__(
        self,
        workspace: str | Path,
        *,
        permissions: PermissionManager | None = None,
        mode: ExecutionMode = ExecutionMode.SUPERVISED,
        project_id: str = "",
        task_id: str = "",
    ) -> None:
        self.workspace = Path(workspace).expanduser().resolve(strict=False)
        self.permissions = permissions
        self.mode = mode
        self.project_id = project_id
        self.task_id = task_id

    def _check_path(self, rel_path: str) -> Path:
        if Path(rel_path).is_absolute():
            raise DevEngineError(f"absolute paths are not allowed: {rel_path!r}")
        full = (self.workspace / rel_path).resolve(strict=False)
        if not path_within_workspaces(str(full), (str(self.workspace),)):
            raise DevEngineError(f"path escapes workspace: {rel_path!r}")
        return full

    def write_file(self, rel_path: str, content: str) -> tuple[Path, str]:
        target = self._check_path(rel_path)
        if self.permissions is not None:
            out = self.permissions.check(
                PermissionRequest(
                    action="dev_write_file",
                    category="write",
                    summary=f"Write {rel_path}",
                    mode=self.mode,
                    project_id=self.project_id,
                    task_id=self.task_id,
                    agent="coder",
                    target=str(target),
                    risk_tier=RiskTier.LOW,
                ),
                channel="dev",
            )
            if out.decision != PermissionDecision.ALLOW:
                raise DevEngineError(f"write denied: {out.reason}")
        target.parent.mkdir(parents=True, exist_ok=True)
        data = content.encode("utf-8")
        target.write_bytes(data)
        return target, hashlib.sha256(data).hexdigest()

    def run_checked(self, argv: list[str], *, timeout_s: float = 60.0) -> CommandResult:
        if not argv:
            raise DevEngineError("empty command")
        exe = Path(argv[0]).name
        if exe not in _ALLOWED_BINARIES:
            raise DevEngineError(f"disallowed executable {exe!r}")
        if exe == "git" and len(argv) > 1 and argv[1] in _BLOCKED_GIT_SUBCOMMANDS:
            raise DevEngineError("git push requires explicit human approval and cannot run automatically")

        if self.permissions is not None:
            category = (
                "read"
                if exe in {"pytest", "ruff", "mypy"}
                or (exe == "git" and len(argv) > 1 and argv[1] in {"status", "diff", "log"})
                else "exec"
            )
            out = self.permissions.check(
                PermissionRequest(
                    action=f"dev_{exe}",
                    category=category,
                    summary=f"{exe} {' '.join(argv[1:3])}",
                    mode=self.mode,
                    project_id=self.project_id,
                    task_id=self.task_id,
                    agent="coder",
                    target=str(self.workspace),
                    risk_tier=RiskTier.LOW,
                ),
                channel="dev",
            )
            if out.decision != PermissionDecision.ALLOW:
                raise DevEngineError(f"command denied: {out.reason}")

        proc = subprocess.run(
            argv,
            cwd=str(self.workspace),
            shell=False,
            capture_output=True,
            text=True,
            timeout=timeout_s,
            check=False,
        )
        return CommandResult(
            cmd=tuple(argv),
            returncode=proc.returncode,
            stdout=redact(proc.stdout[-8000:]),
            stderr=redact(proc.stderr[-8000:]),
            ok=(proc.returncode == 0),
        )

    def ensure_git_branch(self, branch_name: str) -> str:
        safe = re.sub(r"[^A-Za-z0-9._/-]+", "-", branch_name).strip("-/")
        if not safe:
            raise DevEngineError("invalid branch name")
        self.workspace.mkdir(parents=True, exist_ok=True)
        if not (self.workspace / ".git").exists():
            self.run_checked(["git", "init", "-b", safe])
            self.run_checked(["git", "config", "user.name", "SKYDIVE"])
            self.run_checked(["git", "config", "user.email", "skydive@local.invalid"])
            return safe
        res = self.run_checked(["git", "checkout", "-B", safe])
        if not res.ok:
            raise DevEngineError(f"failed to switch to branch {safe!r}: {res.stderr}")
        return safe

    def git_diff(self) -> str:
        res = self.run_checked(["git", "diff"])
        return res.stdout

    def git_checkpoint(self, message: str) -> str:
        add_res = self.run_checked(["git", "add", "-A"])
        if not add_res.ok:
            raise DevEngineError(f"git add failed: {add_res.stderr}")
        c_res = self.run_checked(["git", "commit", "-m", message])
        if not c_res.ok:
            raise DevEngineError(f"git commit failed: {c_res.stderr or c_res.stdout}")
        rev = self.run_checked(["git", "rev-parse", "--short", "HEAD"])
        return rev.stdout.strip()
