"""Code indexing, dependency mapping, diff secret scanning, and non-destructive rollback (M23)."""

from __future__ import annotations

import ast
import os
import re
from dataclasses import dataclass, field
from pathlib import Path

from .engine import DevEngine, DevEngineError

_SKIP_DIRS = frozenset({".git", ".venv", "venv", "node_modules", "__pycache__", "dist", "build", "target"})
_SECRET_LINE_RE = re.compile(
    r"(sk-[A-Za-z0-9_-]{12,}|ghp_[A-Za-z0-9]{20,}|AIza[0-9A-Za-z_-]{30,}|"
    r"AKIA[0-9A-Z]{16}|-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----|"
    r"(?:api[_-]?key|password|secret|access[_-]?token)\s*[:=]\s*['\"][^'\"]{8,}['\"])",
    re.I,
)


@dataclass(frozen=True)
class IndexedFile:
    rel_path: str
    language: str
    lines: int
    symbols: tuple[str, ...] = ()
    imports: tuple[str, ...] = ()


@dataclass
class CodeIndex:
    root: str
    files: list[IndexedFile] = field(default_factory=list)

    def search(self, query: str) -> list[IndexedFile]:
        needle = query.strip().lower()
        if not needle:
            return list(self.files)
        return [
            f
            for f in self.files
            if needle in f.rel_path.lower()
            or any(needle in s.lower() for s in f.symbols)
            or any(needle in imp.lower() for imp in f.imports)
        ]

    def dependency_map(self) -> dict[str, list[str]]:
        return {f.rel_path: sorted(set(f.imports)) for f in self.files if f.imports}


def build_code_index(workspace: str | Path, *, max_files: int = 300) -> CodeIndex:
    root = Path(workspace).expanduser().resolve(strict=False)
    index = CodeIndex(root=str(root))
    count = 0
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        dirnames[:] = sorted(d for d in dirnames if d not in _SKIP_DIRS)
        for fname in sorted(filenames):
            if count >= max_files:
                return index
            path = Path(dirpath) / fname
            rel = str(path.relative_to(root))
            if fname.endswith(".py"):
                try:
                    src = path.read_text(encoding="utf-8", errors="ignore")
                    tree = ast.parse(src)
                except (OSError, SyntaxError):
                    continue
                symbols: list[str] = []
                imports: list[str] = []
                for node in ast.walk(tree):
                    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                        symbols.append(node.name)
                    elif isinstance(node, ast.Import):
                        imports.extend(alias.name for alias in node.names)
                    elif isinstance(node, ast.ImportFrom) and node.module:
                        imports.append(node.module)
                index.files.append(
                    IndexedFile(
                        rel, "python", src.count("\n") + 1, tuple(sorted(set(symbols))), tuple(sorted(set(imports)))
                    )
                )
                count += 1
            elif fname.endswith((".js", ".ts", ".jsx", ".tsx")):
                try:
                    src = path.read_text(encoding="utf-8", errors="ignore")
                except OSError:
                    continue
                imports = re.findall(r"""(?:from|require\()\s*['"]([^'"]+)['"]""", src)
                exports = re.findall(
                    r"""export\s+(?:async\s+)?(?:function|class|const)\s+([A-Za-z_][A-Za-z0-9_]*)""", src
                )
                index.files.append(
                    IndexedFile(
                        rel,
                        "javascript/typescript",
                        src.count("\n") + 1,
                        tuple(sorted(set(exports))),
                        tuple(sorted(set(imports))),
                    )
                )
                count += 1
    return index


def scan_diff_for_secrets(diff_text: str) -> list[str]:
    """Return human-readable findings for newly added diff lines resembling secrets (values redacted)."""
    findings: list[str] = []
    current_file = ""
    for line in diff_text.splitlines():
        if line.startswith("+++ b/"):
            current_file = line[6:].strip()
            continue
        if line.startswith("+") and not line.startswith("+++"):
            if _SECRET_LINE_RE.search(line[1:]):
                findings.append(f"potential secret added in {current_file or 'unknown file'}")
    return findings


def safe_rollback_branch(engine: DevEngine, target_ref: str, *, branch_name: str | None = None) -> str:
    """Non-destructive rollback: creates a new branch at `target_ref` (never destroys commits or runs reset --hard)."""
    ref = target_ref.strip()
    if not ref or ref.startswith("-"):
        raise DevEngineError(f"invalid git ref {target_ref!r}")
    name = branch_name or f"rollback-{re.sub(r'[^A-Za-z0-9._-]+', '-', ref)[:24]}"
    res = engine.run_checked(["git", "checkout", "-b", name, ref])
    if not res.ok:
        raise DevEngineError(f"rollback branch creation failed: {res.stderr or res.stdout}")
    return name
