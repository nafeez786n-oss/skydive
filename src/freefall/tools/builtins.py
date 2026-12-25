"""Built-in real, working tools registered into SkydiveRuntime's ToolRegistry (M18).

Every tool performs genuine work inside authorized bounds (no stubs or fake outputs)
and is invoked exclusively through `ToolRegistry.invoke()` -> `PermissionManager`.
"""

from __future__ import annotations

import csv
import io
import json
from pathlib import Path
from typing import Any

from ..browser import StdlibBrowserBackend
from ..core.contracts import RiskTier
from ..dev import DevEngine
from ..files import WorkspaceFiles, render_html_report
from ..memory import MemoryStore
from ..permissions import PermissionManager
from ..planner import discover_workspace
from ..projects import ProjectStore
from ..redact import redact
from ..research import ResearchEngine
from .registry import RegisteredTool, ToolRegistry


def _require_workspace(workspace: str | Path | None, args: dict[str, Any]) -> Path:
    raw = str(args.get("workspace") or workspace or "").strip()
    if not raw:
        raise ValueError("workspace directory is required")
    return Path(raw).expanduser().resolve(strict=False)


def register_builtin_tools(
    registry: ToolRegistry,
    *,
    projects: ProjectStore,
    memory: MemoryStore,
    permissions: PermissionManager,
    default_workspace: str | Path | None = None,
    allow_private_hosts: bool = False,
) -> list[str]:
    """Register all built-in tools into `registry` and return their sorted names."""
    registered: list[str] = []

    def _add(tool: RegisteredTool) -> None:
        registry.register(tool, replace=True)
        registered.append(tool.name)

    def _workspace_inspect(args: dict[str, Any]) -> dict[str, Any]:
        ws = _require_workspace(default_workspace, args)
        return discover_workspace(ws, available_tools=[t.name for t in registry.list_tools()]).summary()

    def _project_summary(args: dict[str, Any]) -> dict[str, Any]:
        pid = str(args.get("project_id", "")).strip()
        if not pid:
            raise ValueError("project_id is required")
        return projects.project_summary(pid)

    def _memory_search(args: dict[str, Any]) -> list[dict[str, Any]]:
        query = str(args.get("query", ""))
        pid = args.get("project_id")
        return [e.to_dict() for e in memory.search(query, project_id=str(pid) if pid else None, limit=20)]

    def _file_read(args: dict[str, Any]) -> str:
        ws = _require_workspace(default_workspace, args)
        rel = str(args.get("path", "")).strip()
        if not rel:
            raise ValueError("path is required")
        wf = WorkspaceFiles(ws, permissions=permissions)
        target = wf._resolve(rel)  # workspace-contained path check
        if not target.is_file():
            raise FileNotFoundError(f"file not found: {rel!r}")
        max_bytes = min(int(args.get("max_bytes", 131072)), 524288)
        raw = target.read_bytes()[:max_bytes].decode("utf-8", errors="replace")
        return redact(raw)

    def _file_write(args: dict[str, Any]) -> dict[str, Any]:
        ws = _require_workspace(default_workspace, args)
        rel = str(args.get("path", "")).strip()
        content = str(args.get("content", ""))
        overwrite = bool(args.get("overwrite", False))
        wf = WorkspaceFiles(ws)
        integrity = wf.write_text(rel, content, overwrite=overwrite)
        return {"path": integrity.path, "size_bytes": integrity.size_bytes, "sha256": integrity.sha256}

    def _file_verify(args: dict[str, Any]) -> dict[str, Any]:
        ws = _require_workspace(default_workspace, args)
        rel = str(args.get("path", "")).strip()
        integrity = WorkspaceFiles(ws).verify_integrity(rel)
        return {
            "path": integrity.path,
            "exists": integrity.exists,
            "size_bytes": integrity.size_bytes,
            "sha256": integrity.sha256,
        }

    def _git_branch(args: dict[str, Any]) -> dict[str, Any]:
        ws = _require_workspace(default_workspace, args)
        name = str(args.get("branch", "")).strip()
        eng = DevEngine(ws)
        return {"branch": eng.ensure_git_branch(name)}

    def _git_diff(args: dict[str, Any]) -> str:
        ws = _require_workspace(default_workspace, args)
        return DevEngine(ws).git_diff()

    def _shell_check(args: dict[str, Any]) -> dict[str, Any]:
        ws = _require_workspace(default_workspace, args)
        argv = args.get("argv")
        if not isinstance(argv, list) or not all(isinstance(x, str) for x in argv):
            raise ValueError("argv must be a list of strings")
        timeout_s = float(args.get("timeout_s", 60.0))
        res = DevEngine(ws).run_checked(argv, timeout_s=timeout_s)
        return {"ok": res.ok, "returncode": res.returncode, "stdout": res.stdout, "stderr": res.stderr}

    def _run_tests(args: dict[str, Any]) -> dict[str, Any]:
        ws = _require_workspace(default_workspace, args)
        target = str(args.get("target", "")).strip()
        argv = ["pytest", "-q", target] if target else ["pytest", "-q"]
        res = DevEngine(ws).run_checked(argv, timeout_s=float(args.get("timeout_s", 120.0)))
        return {"ok": res.ok, "returncode": res.returncode, "stdout": res.stdout, "stderr": res.stderr}

    def _run_lint(args: dict[str, Any]) -> dict[str, Any]:
        ws = _require_workspace(default_workspace, args)
        argv = ["ruff", "check", "."]
        res = DevEngine(ws).run_checked(argv, timeout_s=float(args.get("timeout_s", 60.0)))
        return {"ok": res.ok, "returncode": res.returncode, "stdout": res.stdout, "stderr": res.stderr}

    def _browser_fetch(args: dict[str, Any]) -> dict[str, Any]:
        url = str(args.get("url", "")).strip()
        backend = StdlibBrowserBackend(permissions=permissions, allow_private_hosts=allow_private_hosts)
        snap = backend.fetch(url, timeout_s=float(args.get("timeout_s", 15.0)))
        return {
            "url": snap.url,
            "title": snap.title,
            "status_code": snap.status_code,
            "injection_signals": list(snap.injection_signals),
            "wrapped_text": snap.wrapped_text,
            "links_count": len(snap.links),
        }

    def _browser_download(args: dict[str, Any]) -> dict[str, Any]:
        ws = _require_workspace(default_workspace, args)
        url = str(args.get("url", "")).strip()
        filename = args.get("filename")
        backend = StdlibBrowserBackend(permissions=permissions, allow_private_hosts=allow_private_hosts)
        dl = backend.download(
            url,
            ws,
            filename=str(filename) if filename else None,
            overwrite=bool(args.get("overwrite", False)),
        )
        return {"url": dl.url, "path": dl.path, "sha256": dl.sha256, "bytes_written": dl.bytes_written}

    def _research_run(args: dict[str, Any]) -> dict[str, Any]:
        query = str(args.get("query", "")).strip()
        urls = args.get("urls") or []
        topics = args.get("topics") or []
        backend = StdlibBrowserBackend(permissions=permissions, allow_private_hosts=allow_private_hosts)
        rep = ResearchEngine(backend).research(query, urls=list(urls), topics=list(topics))
        return {
            "query": rep.query,
            "citations": len(rep.citations),
            "disagreements": len(rep.disagreements),
            "warnings": list(rep.warnings),
            "markdown": rep.to_markdown(),
        }

    def _data_summarize(args: dict[str, Any]) -> dict[str, Any]:
        raw = str(args.get("text", ""))
        fmt = str(args.get("format", "json")).lower()
        if fmt == "csv":
            rows = list(csv.DictReader(io.StringIO(raw)))
            return {"format": "csv", "rows": len(rows), "columns": list(rows[0].keys()) if rows else []}
        data = json.loads(raw)
        if isinstance(data, list):
            return {"format": "json", "rows": len(data)}
        if isinstance(data, dict):
            return {"format": "json", "keys": sorted(str(k) for k in data.keys())}
        return {"format": "json", "type": type(data).__name__}

    def _doc_generate(args: dict[str, Any]) -> dict[str, Any]:
        ws = _require_workspace(default_workspace, args)
        rel = str(args.get("path", "")).strip()
        title = str(args.get("title", "Report"))
        sections = args.get("sections") or []
        if rel.lower().endswith(".html"):
            body = render_html_report(title, [(str(h), str(c)) for h, c in sections])
        else:
            lines = [f"# {title}", ""]
            for h, c in sections:
                lines.extend([f"## {h}", str(c), ""])
            body = "\n".join(lines)
        integrity = WorkspaceFiles(ws).write_text(rel, body, overwrite=bool(args.get("overwrite", False)))
        return {"path": integrity.path, "size_bytes": integrity.size_bytes, "sha256": integrity.sha256}

    _add(RegisteredTool("workspace_inspect", "Inspect workspace metadata read-only", "read", _workspace_inspect))
    _add(RegisteredTool("project_summary", "Fetch compact project summary", "read", _project_summary))
    _add(RegisteredTool("memory_search", "Search scoped project/approved memories", "read", _memory_search))
    _add(RegisteredTool("file_read", "Read a file inside the workspace (redacted)", "read", _file_read))
    _add(RegisteredTool("file_write", "Write a file inside the workspace", "write", _file_write, RiskTier.MEDIUM))
    _add(RegisteredTool("file_verify", "Check file existence and SHA-256", "read", _file_verify))
    _add(RegisteredTool("git_branch", "Create or checkout an isolated Git branch", "exec", _git_branch, RiskTier.LOW))
    _add(RegisteredTool("git_diff", "Inspect Git diff inside the workspace", "read", _git_diff))
    _add(RegisteredTool("shell_check", "Run allowlisted non-shell executable", "exec", _shell_check, RiskTier.MEDIUM))
    _add(RegisteredTool("run_tests", "Run pytest inside the workspace", "read", _run_tests))
    _add(RegisteredTool("run_lint", "Run ruff check inside the workspace", "read", _run_lint))
    _add(
        RegisteredTool(
            "browser_fetch", "Fetch authorized HTTP(S) page (untrusted)", "read", _browser_fetch, untrusted_output=True
        )
    )
    _add(
        RegisteredTool(
            "browser_download", "Download authorized file with SHA-256", "write", _browser_download, RiskTier.MEDIUM
        )
    )
    _add(
        RegisteredTool("research_run", "Run multi-source cited research", "read", _research_run, untrusted_output=True)
    )
    _add(RegisteredTool("data_summarize", "Summarize CSV or JSON data structure", "read", _data_summarize))
    _add(RegisteredTool("doc_generate", "Generate Markdown or HTML report", "write", _doc_generate, RiskTier.LOW))
    return sorted(registered)
