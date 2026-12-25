"""Persistent SQLite WAL project state store (milestones, DAG tasks, decisions,
deliverables, verifications, checkpoints, approvals, and audit trail).

Pure Python standard library (sqlite3). Disk stores enforce owner-only 0700
directory / 0600 file permissions and scrub secrets/typed values before write.
"""

from __future__ import annotations

import json
import os
import sqlite3
import time
import uuid
from dataclasses import asdict
from pathlib import Path
from typing import Any

from ..core.contracts import (
    AuditEvent,
    Checkpoint,
    Deliverable,
    ExecutionMode,
    Milestone,
    Objective,
    PermissionDecision,
    ProjectPlan,
    RiskTier,
    TaskNode,
    TaskStatus,
    VerificationResult,
    validate_plan_dag,
)
from ..redact import redact
from ..typed_text import scrub as scrub_typed

SCHEMA = """
CREATE TABLE IF NOT EXISTS projects (
  id TEXT PRIMARY KEY,
  goal TEXT NOT NULL,
  objective_json TEXT NOT NULL,
  mode TEXT NOT NULL,
  status TEXT NOT NULL,
  workspace TEXT NOT NULL DEFAULT '',
  estimated_resources_json TEXT NOT NULL DEFAULT '{}',
  created_at REAL NOT NULL,
  updated_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS milestones (
  project_id TEXT NOT NULL,
  id TEXT NOT NULL,
  title TEXT NOT NULL,
  description TEXT NOT NULL DEFAULT '',
  task_ids_json TEXT NOT NULL DEFAULT '[]',
  acceptance_json TEXT NOT NULL DEFAULT '[]',
  position INTEGER NOT NULL DEFAULT 0,
  PRIMARY KEY (project_id, id),
  FOREIGN KEY (project_id) REFERENCES projects(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS tasks (
  project_id TEXT NOT NULL,
  id TEXT NOT NULL,
  milestone_id TEXT NOT NULL DEFAULT '',
  title TEXT NOT NULL,
  description TEXT NOT NULL DEFAULT '',
  owner_agent TEXT NOT NULL DEFAULT 'planner',
  depends_on_json TEXT NOT NULL DEFAULT '[]',
  write_scope_json TEXT NOT NULL DEFAULT '[]',
  acceptance_json TEXT NOT NULL DEFAULT '[]',
  status TEXT NOT NULL,
  retries INTEGER NOT NULL DEFAULT 0,
  max_retries INTEGER NOT NULL DEFAULT 2,
  risk_tier TEXT NOT NULL DEFAULT 'low',
  requires_approval INTEGER NOT NULL DEFAULT 0,
  error TEXT NOT NULL DEFAULT '',
  verification_json TEXT,
  updated_at REAL NOT NULL,
  PRIMARY KEY (project_id, id),
  FOREIGN KEY (project_id) REFERENCES projects(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS decisions (
  id TEXT PRIMARY KEY,
  project_id TEXT NOT NULL,
  task_id TEXT NOT NULL DEFAULT '',
  summary TEXT NOT NULL,
  rationale TEXT NOT NULL DEFAULT '',
  created_at REAL NOT NULL,
  FOREIGN KEY (project_id) REFERENCES projects(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS deliverables (
  id TEXT PRIMARY KEY,
  project_id TEXT NOT NULL,
  task_id TEXT NOT NULL DEFAULT '',
  kind TEXT NOT NULL,
  path_or_ref TEXT NOT NULL,
  description TEXT NOT NULL DEFAULT '',
  sha256 TEXT NOT NULL DEFAULT '',
  verified INTEGER NOT NULL DEFAULT 0,
  created_at REAL NOT NULL,
  FOREIGN KEY (project_id) REFERENCES projects(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS checkpoints (
  id TEXT PRIMARY KEY,
  project_id TEXT NOT NULL,
  task_id TEXT NOT NULL DEFAULT '',
  state_summary TEXT NOT NULL DEFAULT '',
  external_effects_json TEXT NOT NULL DEFAULT '[]',
  git_ref TEXT NOT NULL DEFAULT '',
  metadata_json TEXT NOT NULL DEFAULT '{}',
  created_at REAL NOT NULL,
  FOREIGN KEY (project_id) REFERENCES projects(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS approvals (
  id TEXT PRIMARY KEY,
  project_id TEXT NOT NULL,
  task_id TEXT NOT NULL DEFAULT '',
  action TEXT NOT NULL,
  category TEXT NOT NULL,
  summary TEXT NOT NULL,
  risk_tier TEXT NOT NULL DEFAULT 'medium',
  status TEXT NOT NULL CHECK (status IN ('pending','approved','denied')),
  decision_reason TEXT NOT NULL DEFAULT '',
  requested_at REAL NOT NULL,
  resolved_at REAL,
  FOREIGN KEY (project_id) REFERENCES projects(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS audit_events (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  project_id TEXT NOT NULL,
  task_id TEXT NOT NULL DEFAULT '',
  agent TEXT NOT NULL,
  tool TEXT NOT NULL,
  permission_decision TEXT NOT NULL,
  input_summary TEXT NOT NULL DEFAULT '',
  output_summary TEXT NOT NULL DEFAULT '',
  result TEXT NOT NULL DEFAULT 'ok',
  verification TEXT NOT NULL DEFAULT '',
  error TEXT NOT NULL DEFAULT '',
  recovery_attempt INTEGER NOT NULL DEFAULT 0,
  checkpoint_id TEXT NOT NULL DEFAULT '',
  timestamp REAL NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_tasks_project_status ON tasks(project_id, status);
CREATE INDEX IF NOT EXISTS idx_checkpoints_project_time ON checkpoints(project_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_approvals_project_status ON approvals(project_id, status);
CREATE INDEX IF NOT EXISTS idx_audit_project_task ON audit_events(project_id, task_id, id);
"""


class ProjectStoreError(ValueError):
    """Invalid project plan, unknown record, or unsafe storage path."""


def _clean(text: str) -> str:
    return redact(scrub_typed(str(text)))


def _clean_obj(value: Any) -> Any:
    if isinstance(value, str):
        return _clean(value)
    if isinstance(value, list):
        return [_clean_obj(v) for v in value]
    if isinstance(value, dict):
        return {str(k): _clean_obj(v) for k, v in value.items()}
    return value


def _ensure_private_db(path: Path) -> None:
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    if not path.exists():
        fd = os.open(path, os.O_CREAT | os.O_RDWR, 0o600)
        os.close(fd)
    else:
        info = path.stat()
        if info.st_uid == os.getuid() and info.st_mode & 0o077:
            path.chmod(0o600)


class ProjectStore:
    def __init__(self, path: str | Path = ":memory:") -> None:
        self.on_disk = str(path) != ":memory:"
        self.path = Path(path).expanduser() if self.on_disk else None
        if self.path is not None:
            _ensure_private_db(self.path)
        self.db = sqlite3.connect(str(self.path) if self.path else ":memory:", check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA foreign_keys = ON")
        if self.on_disk:
            self.db.execute("PRAGMA journal_mode = WAL")
        self.db.executescript(SCHEMA)

    def close(self) -> None:
        self.db.close()

    def __enter__(self) -> ProjectStore:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    # ------------------------------------------------------------- projects
    def save_plan(self, plan: ProjectPlan) -> None:
        errors = validate_plan_dag(plan)
        if errors:
            raise ProjectStoreError("invalid project plan: " + "; ".join(errors))
        now = time.time()
        obj = plan.objective
        obj_payload = asdict(obj)
        obj_payload["mode"] = obj.mode.value
        obj_payload["risk_tier"] = obj.risk_tier.value
        with self.db:
            self.db.execute(
                """
                INSERT INTO projects (id, goal, objective_json, mode, status, workspace,
                                      estimated_resources_json, created_at, updated_at)
                VALUES (?, ?, ?, ?, 'active', ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                  goal=excluded.goal,
                  objective_json=excluded.objective_json,
                  mode=excluded.mode,
                  workspace=excluded.workspace,
                  estimated_resources_json=excluded.estimated_resources_json,
                  updated_at=excluded.updated_at
                """,
                (
                    plan.project_id,
                    _clean(obj.goal),
                    json.dumps(_clean_obj(obj_payload)),
                    obj.mode.value,
                    _clean(obj.workspace),
                    json.dumps(_clean_obj(plan.estimated_resources)),
                    obj.created_at,
                    now,
                ),
            )
            self.db.execute("DELETE FROM milestones WHERE project_id = ?", (plan.project_id,))
            for pos, ms in enumerate(plan.milestones):
                self.db.execute(
                    """
                    INSERT INTO milestones (project_id, id, title, description, task_ids_json, acceptance_json, position)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        plan.project_id,
                        ms.id,
                        _clean(ms.title),
                        _clean(ms.description),
                        json.dumps(ms.task_ids),
                        json.dumps(_clean_obj(ms.acceptance_criteria)),
                        pos,
                    ),
                )
            for t in plan.tasks:
                ver_json = json.dumps(_clean_obj(asdict(t.verification))) if t.verification else None
                self.db.execute(
                    """
                    INSERT INTO tasks (project_id, id, milestone_id, title, description, owner_agent,
                                       depends_on_json, write_scope_json, acceptance_json, status,
                                       retries, max_retries, risk_tier, requires_approval, error,
                                       verification_json, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(project_id, id) DO UPDATE SET
                      milestone_id=excluded.milestone_id,
                      title=excluded.title,
                      description=excluded.description,
                      owner_agent=excluded.owner_agent,
                      depends_on_json=excluded.depends_on_json,
                      write_scope_json=excluded.write_scope_json,
                      acceptance_json=excluded.acceptance_json,
                      status=excluded.status,
                      retries=excluded.retries,
                      max_retries=excluded.max_retries,
                      risk_tier=excluded.risk_tier,
                      requires_approval=excluded.requires_approval,
                      error=excluded.error,
                      verification_json=excluded.verification_json,
                      updated_at=excluded.updated_at
                    """,
                    (
                        plan.project_id,
                        t.id,
                        t.milestone_id,
                        _clean(t.title),
                        _clean(t.description),
                        t.owner_agent,
                        json.dumps(t.depends_on),
                        json.dumps(_clean_obj(t.write_scope)),
                        json.dumps(_clean_obj(t.acceptance_criteria)),
                        t.status.value,
                        t.retries,
                        t.max_retries,
                        t.risk_tier.value,
                        1 if t.requires_approval else 0,
                        _clean(t.error),
                        ver_json,
                        now,
                    ),
                )
                for d in t.deliverables:
                    self._upsert_deliverable(plan.project_id, d, task_id=t.id, now=now)
            for dec in plan.decisions:
                self._upsert_decision(
                    plan.project_id,
                    summary=str(dec.get("summary", "")),
                    rationale=str(dec.get("rationale", "")),
                    task_id=str(dec.get("task_id", "")),
                    decision_id=str(dec["id"]) if dec.get("id") else None,
                    created_at=float(dec["created_at"]) if dec.get("created_at") is not None else now,
                )

    def load_plan(self, project_id: str) -> ProjectPlan:
        row = self.db.execute("SELECT * FROM projects WHERE id = ?", (project_id,)).fetchone()
        if row is None:
            raise ProjectStoreError(f"unknown project {project_id!r}")
        obj_d = json.loads(row["objective_json"])
        obj = Objective(
            id=obj_d["id"],
            goal=obj_d["goal"],
            constraints=obj_d.get("constraints", []),
            deliverables=obj_d.get("deliverables", []),
            missing_questions=obj_d.get("missing_questions", []),
            workspace=obj_d.get("workspace", ""),
            mode=ExecutionMode(obj_d.get("mode", ExecutionMode.SUPERVISED.value)),
            risk_tier=RiskTier(obj_d.get("risk_tier", RiskTier.MEDIUM.value)),
            created_at=float(obj_d.get("created_at", row["created_at"])),
        )
        milestones = [
            Milestone(
                id=m["id"],
                title=m["title"],
                description=m["description"],
                task_ids=json.loads(m["task_ids_json"]),
                acceptance_criteria=json.loads(m["acceptance_json"]),
            )
            for m in self.db.execute(
                "SELECT * FROM milestones WHERE project_id = ? ORDER BY position, id", (project_id,)
            )
        ]
        delivs_by_task: dict[str, list[Deliverable]] = {}
        for d in self.db.execute("SELECT * FROM deliverables WHERE project_id = ? ORDER BY created_at", (project_id,)):
            delivs_by_task.setdefault(d["task_id"], []).append(
                Deliverable(
                    id=d["id"],
                    kind=d["kind"],
                    path_or_ref=d["path_or_ref"],
                    description=d["description"],
                    sha256=d["sha256"],
                    verified=bool(d["verified"]),
                )
            )
        tasks: list[TaskNode] = []
        for t in self.db.execute("SELECT * FROM tasks WHERE project_id = ? ORDER BY id", (project_id,)):
            ver = None
            if t["verification_json"]:
                vd = json.loads(t["verification_json"])
                ver = VerificationResult(**vd)
            tasks.append(
                TaskNode(
                    id=t["id"],
                    title=t["title"],
                    milestone_id=t["milestone_id"],
                    description=t["description"],
                    owner_agent=t["owner_agent"],
                    depends_on=json.loads(t["depends_on_json"]),
                    write_scope=json.loads(t["write_scope_json"]),
                    acceptance_criteria=json.loads(t["acceptance_json"]),
                    status=TaskStatus(t["status"]),
                    retries=t["retries"],
                    max_retries=t["max_retries"],
                    risk_tier=RiskTier(t["risk_tier"]),
                    requires_approval=bool(t["requires_approval"]),
                    deliverables=delivs_by_task.get(t["id"], []),
                    verification=ver,
                    error=t["error"],
                )
            )
        decisions = [
            dict(
                id=d["id"],
                task_id=d["task_id"],
                summary=d["summary"],
                rationale=d["rationale"],
                created_at=d["created_at"],
            )
            for d in self.db.execute("SELECT * FROM decisions WHERE project_id = ? ORDER BY created_at", (project_id,))
        ]
        return ProjectPlan(
            project_id=row["id"],
            objective=obj,
            milestones=milestones,
            tasks=tasks,
            decisions=decisions,
            estimated_resources=json.loads(row["estimated_resources_json"]),
        )

    def list_projects(self) -> list[dict[str, Any]]:
        rows = self.db.execute(
            "SELECT id, goal, mode, status, workspace, created_at, updated_at FROM projects ORDER BY updated_at DESC"
        ).fetchall()
        return [dict(r) for r in rows]

    # ---------------------------------------------------------------- tasks
    def get_task(self, project_id: str, task_id: str) -> TaskNode | None:
        plan = self.load_plan(project_id)
        return next((t for t in plan.tasks if t.id == task_id), None)

    def ready_tasks(self, project_id: str) -> list[TaskNode]:
        """Tasks in PENDING/READY whose dependencies are all DONE."""
        plan = self.load_plan(project_id)
        status_by_id = {t.id: t.status for t in plan.tasks}
        return [
            t
            for t in plan.tasks
            if t.status in (TaskStatus.PENDING, TaskStatus.READY)
            and all(status_by_id.get(dep) == TaskStatus.DONE for dep in t.depends_on)
        ]

    def update_task_status(
        self,
        project_id: str,
        task_id: str,
        status: TaskStatus,
        *,
        error: str = "",
        verification: VerificationResult | None = None,
        retries: int | None = None,
    ) -> None:
        now = time.time()
        sets = ["status = ?", "error = ?", "updated_at = ?"]
        params: list[Any] = [status.value, _clean(error), now]
        if verification is not None:
            sets.append("verification_json = ?")
            params.append(json.dumps(_clean_obj(asdict(verification))))
        if retries is not None:
            sets.append("retries = ?")
            params.append(int(retries))
        params.extend([project_id, task_id])
        with self.db:
            cur = self.db.execute(f"UPDATE tasks SET {', '.join(sets)} WHERE project_id = ? AND id = ?", params)
            if cur.rowcount == 0:
                raise ProjectStoreError(f"unknown task {task_id!r} in project {project_id!r}")
            self.db.execute("UPDATE projects SET updated_at = ? WHERE id = ?", (now, project_id))

    # ----------------------------------- decisions / deliverables / ckpts
    def _upsert_decision(
        self,
        project_id: str,
        summary: str,
        rationale: str = "",
        task_id: str = "",
        *,
        decision_id: str | None = None,
        created_at: float | None = None,
    ) -> str:
        did = decision_id or f"dec-{uuid.uuid4().hex[:12]}"
        ts = time.time() if created_at is None else created_at
        cur = self.db.execute(
            """
            INSERT INTO decisions (id, project_id, task_id, summary, rationale, created_at)
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(id) DO UPDATE SET
              task_id=excluded.task_id,
              summary=excluded.summary,
              rationale=excluded.rationale
            WHERE decisions.project_id = excluded.project_id
            """,
            (did, project_id, task_id, _clean(summary), _clean(rationale), ts),
        )
        if cur.rowcount == 0:
            raise ProjectStoreError(f"decision id {did!r} already belongs to another project")
        return did

    def _upsert_deliverable(
        self,
        project_id: str,
        d: Deliverable,
        *,
        task_id: str = "",
        now: float | None = None,
    ) -> None:
        ts = time.time() if now is None else now
        cur = self.db.execute(
            """
            INSERT INTO deliverables (id, project_id, task_id, kind, path_or_ref, description, sha256, verified, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(id) DO UPDATE SET
              task_id=excluded.task_id,
              kind=excluded.kind,
              path_or_ref=excluded.path_or_ref,
              description=excluded.description,
              sha256=excluded.sha256,
              verified=excluded.verified
            WHERE deliverables.project_id = excluded.project_id
            """,
            (
                d.id,
                project_id,
                task_id,
                d.kind,
                _clean(d.path_or_ref),
                _clean(d.description),
                d.sha256,
                1 if d.verified else 0,
                ts,
            ),
        )
        if cur.rowcount == 0:
            raise ProjectStoreError(f"deliverable id {d.id!r} already belongs to another project")

    def record_decision(self, project_id: str, summary: str, rationale: str = "", task_id: str = "") -> str:
        with self.db:
            return self._upsert_decision(project_id, summary, rationale, task_id)

    def record_deliverable(self, project_id: str, d: Deliverable, task_id: str = "") -> None:
        with self.db:
            self._upsert_deliverable(project_id, d, task_id=task_id)

    def record_checkpoint(self, cp: Checkpoint) -> str:
        with self.db:
            self.db.execute(
                """
                INSERT INTO checkpoints (id, project_id, task_id, state_summary, external_effects_json,
                                         git_ref, metadata_json, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    cp.id,
                    cp.project_id,
                    cp.task_id,
                    _clean(cp.state_summary),
                    json.dumps(_clean_obj(cp.external_effects)),
                    _clean(cp.git_ref),
                    json.dumps(_clean_obj(cp.metadata)),
                    cp.created_at,
                ),
            )
        return cp.id

    def latest_checkpoint(self, project_id: str, *, task_id: str | None = None) -> Checkpoint | None:
        if task_id is None:
            row = self.db.execute(
                "SELECT * FROM checkpoints WHERE project_id = ? ORDER BY created_at DESC, rowid DESC LIMIT 1",
                (project_id,),
            ).fetchone()
        else:
            row = self.db.execute(
                "SELECT * FROM checkpoints WHERE project_id = ? AND task_id = ? ORDER BY created_at DESC, rowid DESC LIMIT 1",
                (project_id, task_id),
            ).fetchone()
        if row is None:
            return None
        return Checkpoint(
            id=row["id"],
            project_id=row["project_id"],
            task_id=row["task_id"],
            state_summary=row["state_summary"],
            external_effects=json.loads(row["external_effects_json"]),
            git_ref=row["git_ref"],
            metadata=json.loads(row["metadata_json"]),
            created_at=row["created_at"],
        )

    # ------------------------------------------------------------ approvals
    def request_approval(
        self,
        project_id: str,
        action: str,
        category: str,
        summary: str,
        *,
        task_id: str = "",
        risk_tier: RiskTier = RiskTier.HIGH,
    ) -> str:
        aid = f"apr-{uuid.uuid4().hex[:12]}"
        with self.db:
            self.db.execute(
                """
                INSERT INTO approvals (id, project_id, task_id, action, category, summary, risk_tier, status, requested_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, 'pending', ?)
                """,
                (aid, project_id, task_id, _clean(action), category, _clean(summary), risk_tier.value, time.time()),
            )
        return aid

    def resolve_approval(self, approval_id: str, approved: bool, reason: str = "") -> None:
        status = "approved" if approved else "denied"
        with self.db:
            cur = self.db.execute(
                "UPDATE approvals SET status = ?, decision_reason = ?, resolved_at = ? WHERE id = ?",
                (status, _clean(reason), time.time(), approval_id),
            )
            if cur.rowcount == 0:
                raise ProjectStoreError(f"unknown approval {approval_id!r}")

    def pending_approvals(self, project_id: str) -> list[dict[str, Any]]:
        rows = self.db.execute(
            "SELECT * FROM approvals WHERE project_id = ? AND status = 'pending' ORDER BY requested_at",
            (project_id,),
        ).fetchall()
        return [dict(r) for r in rows]

    def latest_approval(self, project_id: str, task_id: str) -> dict[str, Any] | None:
        row = self.db.execute(
            "SELECT * FROM approvals WHERE project_id = ? AND task_id = ? ORDER BY requested_at DESC, rowid DESC LIMIT 1",
            (project_id, task_id),
        ).fetchone()
        return dict(row) if row is not None else None

    # ---------------------------------------------------------------- audit
    def record_audit(self, event: AuditEvent) -> int:
        with self.db:
            cur = self.db.execute(
                """
                INSERT INTO audit_events (project_id, task_id, agent, tool, permission_decision,
                                          input_summary, output_summary, result, verification, error,
                                          recovery_attempt, checkpoint_id, timestamp)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    event.project_id,
                    event.task_id,
                    event.agent,
                    event.tool,
                    event.permission_decision.value
                    if isinstance(event.permission_decision, PermissionDecision)
                    else str(event.permission_decision),
                    _clean(event.input_summary),
                    _clean(event.output_summary),
                    event.result,
                    _clean(event.verification),
                    _clean(event.error),
                    event.recovery_attempt,
                    event.checkpoint_id,
                    event.timestamp,
                ),
            )
        return int(cur.lastrowid or 0)

    def audit_events(self, project_id: str, *, task_id: str | None = None, limit: int = 100) -> list[dict[str, Any]]:
        if task_id is None:
            rows = self.db.execute(
                "SELECT * FROM audit_events WHERE project_id = ? ORDER BY id DESC LIMIT ?", (project_id, limit)
            ).fetchall()
        else:
            rows = self.db.execute(
                "SELECT * FROM audit_events WHERE project_id = ? AND task_id = ? ORDER BY id DESC LIMIT ?",
                (project_id, task_id, limit),
            ).fetchall()
        return [dict(r) for r in rows][::-1]

    # -------------------------------------------------------------- summary
    def project_summary(self, project_id: str) -> dict[str, Any]:
        """Concise structured snapshot so planners never depend on raw chat history."""
        plan = self.load_plan(project_id)
        counts: dict[str, int] = {}
        blockers: list[dict[str, str]] = []
        for t in plan.tasks:
            counts[t.status.value] = counts.get(t.status.value, 0) + 1
            if t.status in (TaskStatus.BLOCKED, TaskStatus.FAILED):
                blockers.append({"task_id": t.id, "title": t.title, "status": t.status.value, "error": t.error})
        cp = self.latest_checkpoint(project_id)
        return {
            "project_id": plan.project_id,
            "goal": plan.objective.goal,
            "mode": plan.objective.mode.value,
            "task_counts": counts,
            "ready_task_ids": [t.id for t in self.ready_tasks(project_id)],
            "pending_approvals": len(self.pending_approvals(project_id)),
            "blockers": blockers,
            "latest_checkpoint_id": cp.id if cp else None,
            "deliverable_count": sum(len(t.deliverables) for t in plan.tasks),
        }
