"""Document extraction and rate-limited evidence helpers for ResearchEngine (M25)."""

from __future__ import annotations

import csv
import io
import json
from html.parser import HTMLParser
from pathlib import Path


class _SimpleTextHTML(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self._skip = 0

    def handle_starttag(self, tag: str, attrs) -> None:
        if tag.lower() in {"script", "style"}:
            self._skip += 1

    def handle_endtag(self, tag: str) -> None:
        if tag.lower() in {"script", "style"} and self._skip > 0:
            self._skip -= 1

    def handle_data(self, data: str) -> None:
        if self._skip == 0:
            self.parts.append(data)


def extract_document_text(path: str | Path, *, max_bytes: int = 512_000) -> tuple[str, str]:
    """Extract plain text from supported local documents (`.txt`, `.md`, `.csv`, `.json`, `.html`).

    Returns `(text, note)`. For binary formats like PDF without an installed PDF
    parser, returns `("", "unsupported_binary_pdf_requires_parser")` honestly.
    """
    p = Path(path).expanduser().resolve(strict=False)
    if not p.is_file():
        raise FileNotFoundError(f"document not found: {p}")
    suffix = p.suffix.lower()
    if suffix == ".pdf":
        return "", "pdf extraction requires an optional PDF parser package (not installed)"
    raw = p.read_bytes()[:max_bytes].decode("utf-8", errors="replace")
    if suffix in {".txt", ".md"}:
        return raw.strip(), "plain_text"
    if suffix == ".json":
        obj = json.loads(raw)
        return json.dumps(obj, indent=2), "json"
    if suffix == ".csv":
        rows = list(csv.reader(io.StringIO(raw)))
        return "\n".join(" | ".join(r) for r in rows), "csv"
    if suffix in {".html", ".htm"}:
        parser = _SimpleTextHTML()
        parser.feed(raw)
        parser.close()
        return " ".join("".join(parser.parts).split()), "html"
    return "", f"unsupported document extension {suffix!r}"


def classify_citation_confidence(*, injection_signals: tuple[str, ...], in_disagreement: bool) -> str:
    """Distinguish verified evidence from uncertain or injection-flagged sources."""
    if injection_signals:
        return "untrusted_injection_flagged"
    if in_disagreement:
        return "uncertain_conflicting"
    return "verified"
