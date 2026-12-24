"""Authorized file, document, backup, diff, and integrity engine for SKYDIVE (M13).

Pure Python standard library (csv, difflib, hashlib, html, json, pathlib, shutil).
"""

from __future__ import annotations

import csv
import difflib
import hashlib
import html
import io
import json
import shutil
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ..core.contracts import ExecutionMode, PermissionDecision, PermissionRequest, RiskTier
from ..permissions import PermissionManager, path_within_workspaces


class FileEngineError(ValueError):
    """Workspace escape, overwrite refusal, missing backup, or denied operation."""


@dataclass(frozen=True)
class FileIntegrity:
    path: str
    exists: bool
    size_bytes: int
    sha256: str


@dataclass(frozen=True)
class MoveAction:
    src: str
    dst: str


@dataclass
class OrganizePlan:
    actions: list[MoveAction] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def diff_texts(old: str, new: str, *, from_name: str = "before", to_name: str = "after") -> str:
    return "".join(difflib.unified_diff(old.splitlines(True), new.splitlines(True), fromfile=from_name, tofile=to_name))


def render_csv(rows: list[dict[str, Any]], *, fieldnames: list[str] | None = None) -> str:
    if not rows and not fieldnames:
        return ""
    cols = fieldnames or list(rows[0].keys())
    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=cols)
    writer.writeheader()
    for row in rows:
        writer.writerow({k: row.get(k, "") for k in cols})
    return buf.getvalue()


def render_html_report(title: str, sections: list[tuple[str, str]]) -> str:
    body = [f"<h1>{html.escape(title)}</h1>"]
    for heading, content in sections:
        body.append(f"<section><h2>{html.escape(heading)}</h2><p>{html.escape(content)}</p></section>")
    return f"<!doctype html><html><head><meta charset='utf-8'><title>{html.escape(title)}</title></head><body>{''.join(body)}</body></html>\n"


class WorkspaceFiles:
    """Safe workspace-scoped file & deliverable manager with backups and integrity checks."""

    def __init__(
        self,
        root: str | Path,
        *,
        permissions: PermissionManager | None = None,
        mode: ExecutionMode = ExecutionMode.SUPERVISED,
        backup_dir: str | Path | None = None,
    ) -> None:
        self.root = Path(root).expanduser().resolve(strict=False)
        self.permissions = permissions
        self.mode = mode
        self.backup_dir = Path(backup_dir).resolve(strict=False) if backup_dir else (self.root / ".skydive_backups")

    def _resolve(self, rel_path: str) -> Path:
        if Path(rel_path).is_absolute():
            raise FileEngineError(f"absolute paths disallowed: {rel_path!r}")
        full = (self.root / rel_path).resolve(strict=False)
        if not path_within_workspaces(str(full), (str(self.root),)):
            raise FileEngineError(f"path escapes workspace: {rel_path!r}")
        return full

    def _check_perm(self, action: str, category: str, target: Path, risk: RiskTier = RiskTier.LOW) -> None:
        if self.permissions is None:
            return
        out = self.permissions.check(
            PermissionRequest(
                action=action,
                category=category,
                summary=f"{action} {target.name}",
                mode=self.mode,
                agent="docs",
                target=str(target),
                risk_tier=risk,
            ),
            channel="files",
        )
        if out.decision != PermissionDecision.ALLOW:
            raise FileEngineError(f"file operation denied: {out.reason}")

    def search(self, query: str, *, suffixes: tuple[str, ...] = (".md", ".txt", ".json", ".csv", ".py")) -> list[str]:
        needle = query.strip().lower()
        hits: list[str] = []
        for path in sorted(self.root.rglob("*")):
            if not path.is_file() or self.backup_dir in path.parents:
                continue
            if suffixes and path.suffix.lower() not in suffixes:
                continue
            rel = str(path.relative_to(self.root))
            if not needle or needle in rel.lower():
                hits.append(rel)
                continue
            try:
                if needle in path.read_text(encoding="utf-8", errors="ignore").lower():
                    hits.append(rel)
            except OSError:
                continue
        return hits

    def backup(self, rel_path: str) -> Path:
        src = self._resolve(rel_path)
        if not src.is_file():
            raise FileEngineError(f"cannot backup missing file: {rel_path!r}")
        stamp = f"{int(time.time() * 1000)}"
        dst = self.backup_dir / f"{stamp}_{src.name}.bak"
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)
        return dst

    def restore(self, backup_path: Path, rel_path: str) -> Path:
        if not backup_path.is_file():
            raise FileEngineError(f"backup not found: {backup_path}")
        dst = self._resolve(rel_path)
        self._check_perm("file_restore", "write", dst)
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(backup_path, dst)
        return dst

    def write_text(
        self, rel_path: str, content: str, *, backup_existing: bool = True, overwrite: bool = False
    ) -> FileIntegrity:
        dst = self._resolve(rel_path)
        self._check_perm("file_write", "write", dst)
        if dst.exists():
            if not overwrite:
                raise FileEngineError(f"refusing to overwrite existing file: {rel_path!r}")
            if backup_existing:
                self.backup(rel_path)
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_text(content, encoding="utf-8")
        return self.verify_integrity(rel_path)

    def write_json(self, rel_path: str, data: Any, *, overwrite: bool = False) -> FileIntegrity:
        return self.write_text(rel_path, json.dumps(data, indent=2) + "\n", overwrite=overwrite)

    def write_csv(self, rel_path: str, rows: list[dict[str, Any]], *, overwrite: bool = False) -> FileIntegrity:
        return self.write_text(rel_path, render_csv(rows), overwrite=overwrite)

    def verify_integrity(self, rel_path: str) -> FileIntegrity:
        full = self._resolve(rel_path)
        if not full.is_file():
            return FileIntegrity(path=str(full), exists=False, size_bytes=0, sha256="")
        return FileIntegrity(
            path=str(full),
            exists=True,
            size_bytes=full.stat().st_size,
            sha256=sha256_file(full),
        )

    def plan_organize_by_extension(self, rules: dict[str, str]) -> OrganizePlan:
        """Dry-run preview mapping file extensions (e.g. `.pdf`) to relative folders."""
        norm_rules = {k.lower() if k.startswith(".") else f".{k.lower()}": v.strip("/") for k, v in rules.items()}
        plan = OrganizePlan()
        for entry in sorted(self.root.iterdir()):
            if not entry.is_file():
                continue
            folder = norm_rules.get(entry.suffix.lower())
            if not folder:
                plan.skipped.append(entry.name)
                continue
            dst_rel = f"{folder}/{entry.name}"
            self._resolve(dst_rel)
            plan.actions.append(MoveAction(src=entry.name, dst=dst_rel))
        return plan

    def apply_organize_plan(self, plan: OrganizePlan, *, dry_run: bool = True) -> list[MoveAction]:
        if dry_run:
            return list(plan.actions)
        applied: list[MoveAction] = []
        for act in plan.actions:
            src = self._resolve(act.src)
            dst = self._resolve(act.dst)
            self._check_perm("file_move", "move", dst, risk=RiskTier.LOW)
            if dst.exists():
                raise FileEngineError(f"refusing to overwrite destination: {act.dst!r}")
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(src), str(dst))
            applied.append(act)
        return applied
