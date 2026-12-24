"""Read-only workspace & capability discovery for SKYDIVE's planner (M4).

Inspects directory structure without executing code, without following symlinks
outside the workspace root, and without reading file contents or secret files.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

_SKIP_DIRS = frozenset(
    {
        ".git",
        ".hg",
        ".svn",
        ".venv",
        "venv",
        "node_modules",
        "__pycache__",
        ".mypy_cache",
        ".pytest_cache",
        ".ruff_cache",
        "target",
        "dist",
        "build",
        ".build",
        ".next",
        ".scratch",
    }
)

_STACK_MARKERS: dict[str, str] = {
    "pyproject.toml": "python",
    "requirements.txt": "python",
    "setup.py": "python",
    "package.json": "javascript/node",
    "tsconfig.json": "typescript",
    "Cargo.toml": "rust",
    "Package.swift": "swift",
    "go.mod": "go",
    "Dockerfile": "docker",
    "docker-compose.yml": "docker-compose",
    "docker-compose.yaml": "docker-compose",
    "Makefile": "make",
}

_KEY_FILE_NAMES = frozenset(_STACK_MARKERS) | {
    "README.md",
    "README",
    "SECURITY.md",
    "next.config.js",
    "next.config.mjs",
    "next.config.ts",
    "vite.config.ts",
    "vite.config.js",
}


def _is_sensitive_filename(name: str) -> bool:
    low = name.lower()
    return (
        low == ".env"
        or low.startswith(".env.")
        or low.endswith((".pem", ".key", ".p12", ".pfx", ".keystore"))
        or low in {"id_rsa", "id_ed25519", "credentials.json", "secrets.json", "secrets.yaml"}
    )


@dataclass
class WorkspaceSnapshot:
    root: str = ""
    exists: bool = False
    is_git_repo: bool = False
    files_count: int = 0
    truncated: bool = False
    detected_stacks: list[str] = field(default_factory=list)
    key_files: list[str] = field(default_factory=list)
    available_tools: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    def summary(self) -> dict[str, object]:
        return {
            "root": self.root,
            "exists": self.exists,
            "is_git_repo": self.is_git_repo,
            "files_count": self.files_count,
            "truncated": self.truncated,
            "detected_stacks": list(self.detected_stacks),
            "key_files": list(self.key_files[:30]),
            "available_tools": list(self.available_tools),
            "warnings": list(self.warnings),
        }


def discover_workspace(
    root: str | Path | None = None,
    *,
    available_tools: list[str] | None = None,
    max_files: int = 500,
    max_depth: int = 4,
) -> WorkspaceSnapshot:
    """Safely inspect `root` (read-only metadata only; never reads file contents)."""
    tools = sorted({t.strip() for t in (available_tools or []) if t.strip()})
    if root is None or not str(root).strip():
        return WorkspaceSnapshot(available_tools=tools)

    raw_path = Path(root).expanduser()
    try:
        resolved_root = raw_path.resolve(strict=False)
    except OSError as exc:
        return WorkspaceSnapshot(
            root=str(raw_path),
            available_tools=tools,
            warnings=[f"unable to resolve workspace path: {exc}"],
        )

    if not resolved_root.exists():
        return WorkspaceSnapshot(
            root=str(resolved_root),
            exists=False,
            available_tools=tools,
            warnings=["workspace directory does not exist yet"],
        )

    if not resolved_root.is_dir():
        return WorkspaceSnapshot(
            root=str(resolved_root),
            exists=True,
            available_tools=tools,
            warnings=["workspace path is not a directory"],
        )

    is_git = (resolved_root / ".git").exists()
    stacks: set[str] = set()
    key_files: list[str] = []
    warnings: list[str] = []
    files_count = 0
    truncated = False
    sensitive_skipped = 0

    limit = max(1, int(max_files))
    depth_limit = max(0, int(max_depth))

    for dirpath, dirnames, filenames in os.walk(resolved_root, followlinks=False):
        current = Path(dirpath)
        try:
            rel_dir = current.relative_to(resolved_root)
            depth = 0 if rel_dir == Path(".") else len(rel_dir.parts)
        except ValueError:
            dirnames[:] = []
            continue

        # Prune heavy/hidden build dirs and enforce max_depth
        if depth >= depth_limit:
            dirnames[:] = []
        else:
            dirnames[:] = sorted(d for d in dirnames if d not in _SKIP_DIRS)

        for fname in sorted(filenames):
            if _is_sensitive_filename(fname):
                sensitive_skipped += 1
                continue
            files_count += 1
            rel_file = str((current / fname).relative_to(resolved_root))
            if fname in _STACK_MARKERS:
                stacks.add(_STACK_MARKERS[fname])
            if fname.endswith(".n8n.json") or (fname.startswith("workflow") and fname.endswith(".json")):
                stacks.add("n8n")
                key_files.append(rel_file)
            elif fname in _KEY_FILE_NAMES and depth <= 2:
                key_files.append(rel_file)

            if files_count >= limit:
                truncated = True
                dirnames[:] = []
                break
        if truncated:
            break

    if sensitive_skipped:
        warnings.append(f"skipped {sensitive_skipped} sensitive filename(s) during discovery")
    if truncated:
        warnings.append(f"file scan stopped at max_files={limit}")

    return WorkspaceSnapshot(
        root=str(resolved_root),
        exists=True,
        is_git_repo=is_git,
        files_count=files_count,
        truncated=truncated,
        detected_stacks=sorted(stacks),
        key_files=key_files[:50],
        available_tools=tools,
        warnings=warnings,
    )
