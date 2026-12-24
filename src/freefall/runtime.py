"""Unified SKYDIVE runtime façade, CLI subcommands, and RPC handler.

Wires together ProjectStore, MemoryStore, PermissionManager, ResourceGuard,
ModelRegistry/ModelRouter, ToolRegistry, AgentCoordinator, ProjectPlanner,
ProjectOrchestrator, VoiceController, and diagnostics behind one entry point
while leaving legacy `freefall` flows intact.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any

from .agents import AgentCoordinator
from .config import Config, ConfigError, load_config
from .core.contracts import ExecutionMode
from .diagnostics import DiagnosticReport, run_diagnostics
from .live.voice_control import VoiceController
from .memory import MemoryCategory, MemoryStore
from .n8n import StdlibN8nClient
from .orchestrator import ProjectOrchestrator
from .permissions import PermissionManager, PermissionPolicy
from .planner import ProjectPlanner
from .projects import ProjectStore
from .resources import ResourceGuard
from .routing import ModelRegistry, ModelRouter
from .tools import ToolRegistry


def _parse_mode(raw: str) -> ExecutionMode:
    norm = raw.strip().lower().replace("-", "_").replace(" ", "_")
    for mode in ExecutionMode:
        if mode.value == norm:
            return mode
    raise ValueError(f"invalid execution mode {raw!r}; expected one of {[m.value for m in ExecutionMode]}")


class SkydiveRuntime:
    """Single lifecycle owner for SKYDIVE's persistent project, memory, and agent subsystems."""

    def __init__(
        self,
        data_dir: str | Path | None = None,
        *,
        policy: PermissionPolicy | None = None,
        mode: ExecutionMode = ExecutionMode.SUPERVISED,
    ) -> None:
        base = Path(data_dir).expanduser() if data_dir is not None else (Path.home() / ".freefall")
        self.data_dir = base
        self.mode = mode
        self.projects = ProjectStore(base / "projects.sqlite")
        self.memory = MemoryStore(base / "memory.sqlite")
        self.permissions = PermissionManager(policy=policy, store=self.projects)
        self.resources = ResourceGuard()
        self.model_registry = ModelRegistry()
        self.router = ModelRouter(self.model_registry, resource_guard=self.resources)
        self.tools = ToolRegistry(permissions=self.permissions)
        self.agents = AgentCoordinator(self.tools, mode=mode)
        self.planner = ProjectPlanner()
        self.orchestrator = ProjectOrchestrator(self.projects)
        self.voice = VoiceController(self.permissions, store=self.projects, mode=mode)

    def close(self) -> None:
        self.projects.close()
        self.memory.close()

    def __enter__(self) -> SkydiveRuntime:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def plan_project(
        self,
        goal: str,
        *,
        workspace: str = "",
        mode: ExecutionMode | None = None,
        project_id: str | None = None,
    ) -> dict[str, Any]:
        plan = self.planner.build_plan(
            goal,
            workspace=workspace,
            mode=mode or self.mode,
            project_id=project_id,
            store=self.projects,
            memory=self.memory,
        )
        return self.projects.project_summary(plan.project_id)

    def list_projects(self) -> list[dict[str, Any]]:
        return self.projects.list_projects()

    def project_status(self, project_id: str) -> dict[str, Any]:
        return self.projects.project_summary(project_id)

    def pending_approvals(self, project_id: str) -> list[dict[str, Any]]:
        return self.projects.pending_approvals(project_id)

    def resolve_approval(self, approval_id: str, approved: bool, reason: str = "") -> None:
        self.projects.resolve_approval(approval_id, approved=approved, reason=reason)

    def doctor(self, *, n8n_url: str = "", n8n_api_key: str = "") -> DiagnosticReport:
        n8n_client = StdlibN8nClient(n8n_url, n8n_api_key) if (n8n_url and n8n_api_key) else None
        return run_diagnostics(
            projects_db=self.data_dir / "projects.sqlite",
            memory_db=self.data_dir / "memory.sqlite",
            resource_guard=self.resources,
            n8n_client=n8n_client,
            disk_path=str(self.data_dir if self.data_dir.exists() else Path.home()),
        )

    def handle_rpc(self, event: dict[str, Any]) -> dict[str, Any]:
        """Handle structured `project.*` / `skydive.*` requests from WebSocket or IPC callers."""
        etype = str(event.get("type", ""))
        if etype == "project.plan":
            goal = str(event.get("goal", "")).strip()
            workspace = str(event.get("workspace", "")).strip()
            mode = _parse_mode(str(event.get("mode", self.mode.value)))
            return {"ok": True, "project": self.plan_project(goal, workspace=workspace, mode=mode)}
        if etype == "project.list":
            return {"ok": True, "projects": self.list_projects()}
        if etype == "project.status":
            pid = str(event.get("project_id", "")).strip()
            return {"ok": True, "project": self.project_status(pid), "approvals": self.pending_approvals(pid)}
        if etype == "project.approve":
            aid = str(event.get("approval_id", "")).strip()
            self.resolve_approval(aid, True, str(event.get("reason", "")))
            return {"ok": True, "approval_id": aid, "status": "approved"}
        if etype == "project.deny":
            aid = str(event.get("approval_id", "")).strip()
            self.resolve_approval(aid, False, str(event.get("reason", "")))
            return {"ok": True, "approval_id": aid, "status": "denied"}
        if etype == "skydive.doctor":
            return {"ok": True, "report": self.doctor().to_dict()}
        raise ValueError(f"unknown skydive event: {etype!r}")


# ----------------------------------------------------------------------- CLI
def _cfg(args: argparse.Namespace) -> Config:
    return load_config(path=getattr(args, "config", None))


def _print_out(data: Any, as_json: bool) -> None:
    if as_json:
        print(json.dumps(data, indent=2))
    elif isinstance(data, str):
        print(data)
    else:
        print(json.dumps(data, indent=2))


def cmd_project(args: argparse.Namespace) -> int:
    cfg = _cfg(args)
    as_json = bool(getattr(args, "json", False))
    with SkydiveRuntime(cfg.data_dir) as rt:
        match args.project_cmd or "list":
            case "plan":
                mode = _parse_mode(args.mode)
                summary = rt.plan_project(args.goal, workspace=args.workspace or "", mode=mode)
                _print_out(summary, as_json)
            case "status":
                _print_out(
                    {"project": rt.project_status(args.project_id), "approvals": rt.pending_approvals(args.project_id)},
                    as_json,
                )
            case "approvals":
                _print_out(rt.pending_approvals(args.project_id), as_json)
            case "approve":
                rt.resolve_approval(args.approval_id, True, args.reason or "")
                _print_out({"ok": True, "approval_id": args.approval_id, "status": "approved"}, as_json)
            case "deny":
                rt.resolve_approval(args.approval_id, False, args.reason or "")
                _print_out({"ok": True, "approval_id": args.approval_id, "status": "denied"}, as_json)
            case _:
                _print_out(rt.list_projects(), as_json)
    return 0


def cmd_memory(args: argparse.Namespace) -> int:
    cfg = _cfg(args)
    as_json = bool(getattr(args, "json", False))
    with SkydiveRuntime(cfg.data_dir) as rt:
        match args.memory_cmd or "list":
            case "add":
                cat = MemoryCategory(args.category)
                entry = rt.memory.add(
                    cat,
                    args.title,
                    args.content,
                    project_id=args.project_id or "",
                    tags=args.tags or "",
                    user_approved=bool(args.approved),
                )
                _print_out(entry.to_dict(), as_json)
            case "search":
                opt_cat: MemoryCategory | None = MemoryCategory(args.category) if args.category else None
                rows = [
                    e.to_dict()
                    for e in rt.memory.search(args.query, category=opt_cat, project_id=args.project_id or None)
                ]
                _print_out(rows, as_json)
            case "delete":
                deleted = rt.memory.delete(args.memory_id)
                _print_out({"deleted": deleted, "id": args.memory_id}, as_json)
                return 0 if deleted else 1
            case "clear-temp":
                n = rt.memory.clear_temp(project_id=args.project_id or None)
                _print_out({"cleared": n}, as_json)
            case "export":
                _print_out(rt.memory.export_all(project_id=args.project_id or None), as_json)
            case _:
                list_cat: MemoryCategory | None = (
                    MemoryCategory(args.category) if getattr(args, "category", None) else None
                )
                _print_out([e.to_dict() for e in rt.memory.search(category=list_cat)], as_json)
    return 0


def cmd_skydive(args: argparse.Namespace) -> int:
    try:
        cfg = _cfg(args)
    except ConfigError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    n8n_url = getattr(args, "n8n_url", "") or os.environ.get("N8N_BASE_URL", "")
    n8n_key = os.environ.get("N8N_API_KEY", "")
    with SkydiveRuntime(cfg.data_dir) as rt:
        rep = rt.doctor(n8n_url=n8n_url, n8n_api_key=n8n_key)
    if getattr(args, "json", False):
        print(rep.to_json())
    else:
        print(rep.to_markdown())
    return 0 if rep.healthy else 1


def add_cli_parsers(sub: argparse._SubParsersAction[Any]) -> None:
    """Register `project`, `memory`, and `skydive` subcommands on the main CLI parser."""
    proj = sub.add_parser("project", help="plan, inspect, and approve SKYDIVE autonomous projects")
    proj.add_argument("--config", help="TOML config path")
    proj.add_argument("--json", action="store_true", help="emit JSON output")
    psub = proj.add_subparsers(dest="project_cmd")
    pp = psub.add_parser("plan", help="parse an objective and save a validated DAG plan")
    pp.add_argument("goal")
    pp.add_argument("--workspace", default="")
    pp.add_argument("--mode", default=ExecutionMode.SUPERVISED.value)
    psub.add_parser("list", help="list saved projects")
    ps = psub.add_parser("status", help="show project summary and pending approvals")
    ps.add_argument("project_id")
    pa = psub.add_parser("approvals", help="list pending approval requests for a project")
    pa.add_argument("project_id")
    pap = psub.add_parser("approve", help="approve a pending request")
    pap.add_argument("approval_id")
    pap.add_argument("--reason", default="")
    pdy = psub.add_parser("deny", help="deny a pending request")
    pdy.add_argument("approval_id")
    pdy.add_argument("--reason", default="")
    proj.set_defaults(func=cmd_project)

    mem = sub.add_parser("memory", help="inspect, search, add, export, or delete scoped SKYDIVE memories")
    mem.add_argument("--config", help="TOML config path")
    mem.add_argument("--json", action="store_true", help="emit JSON output")
    msub = mem.add_subparsers(dest="memory_cmd")
    ml = msub.add_parser("list", help="list stored memories")
    ml.add_argument("--category", choices=[c.value for c in MemoryCategory])
    ma = msub.add_parser("add", help="store a new non-secret memory entry")
    ma.add_argument("category", choices=[c.value for c in MemoryCategory])
    ma.add_argument("title")
    ma.add_argument("content")
    ma.add_argument("--project-id", default="")
    ma.add_argument("--tags", default="")
    ma.add_argument("--approved", action="store_true")
    ms = msub.add_parser("search", help="search memories by query/category")
    ms.add_argument("query")
    ms.add_argument("--category", choices=[c.value for c in MemoryCategory])
    ms.add_argument("--project-id", default="")
    md = msub.add_parser("delete", help="delete a memory entry by id")
    md.add_argument("memory_id")
    mc = msub.add_parser("clear-temp", help="purge temporary execution memories")
    mc.add_argument("--project-id", default="")
    me = msub.add_parser("export", help="export memories as JSON")
    me.add_argument("--project-id", default="")
    mem.set_defaults(func=cmd_memory)

    sky = sub.add_parser("skydive", help="SKYDIVE subsystem diagnostics")
    sky.add_argument("--config", help="TOML config path")
    sky.add_argument("--json", action="store_true", help="emit JSON output")
    ssub = sky.add_subparsers(dest="skydive_cmd")
    sd = ssub.add_parser("doctor", help="check projects DB, memory DB, M5 resources, and optional n8n instance")
    sd.add_argument("--n8n-url", default="")
    sky.set_defaults(func=cmd_skydive)
