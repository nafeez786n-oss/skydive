"""Multi-source research engine with citations, disagreement detection, and untrusted isolation (M8)."""

from __future__ import annotations

import re
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Protocol

from ..browser import BrowserBackend, BrowserError, PageSnapshot
from ..redact import redact

_NUMBER_RE = re.compile(r"\b\d+(?:\.\d+)?%?")
_POS_RE = re.compile(r"\b(yes|true|supports?|supported|enabled|free|open[- ]source|available|recommended)\b", re.I)
_NEG_RE = re.compile(
    r"\b(no|false|unsupported|does not support|disabled|paid|closed[- ]source|unavailable|not recommended)\b", re.I
)
_STOPWORDS = frozenset(
    {"the", "and", "for", "with", "that", "this", "from", "are", "was", "have", "has", "not", "into"}
)


@dataclass(frozen=True)
class Citation:
    id: str
    url: str
    title: str
    excerpt: str
    fetched_at: float
    injection_signals: tuple[str, ...] = ()

    @property
    def iso_timestamp(self) -> str:
        return datetime.fromtimestamp(self.fetched_at, tz=timezone.utc).isoformat()


@dataclass(frozen=True)
class Disagreement:
    topic: str
    kind: str  # numeric | polarity
    claims: tuple[tuple[str, str], ...]  # (citation_id, excerpt)


@dataclass
class ResearchReport:
    query: str
    citations: list[Citation] = field(default_factory=list)
    disagreements: list[Disagreement] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    generated_at: float = field(default_factory=time.time)

    def to_markdown(self) -> str:
        ts = datetime.fromtimestamp(self.generated_at, tz=timezone.utc).isoformat()
        lines = [
            f"# Research Report: {redact(self.query)}",
            "",
            f"*Generated: {ts} | Sources verified: {len(self.citations)}*",
            "",
        ]
        if self.warnings:
            lines.append("## Warnings")
            for w in self.warnings:
                lines.append(f"- {redact(w)}")
            lines.append("")

        if self.disagreements:
            lines.append("## Detected Source Disagreements")
            for d in self.disagreements:
                lines.append(f"- **{d.topic}** ({d.kind}):")
                for cid, excerpt in d.claims:
                    lines.append(f"  - [{cid}] {redact(excerpt)}")
            lines.append("")

        lines.append("## Sources & Citations")
        for c in self.citations:
            flag = f" *(injection signals: {', '.join(c.injection_signals)})*" if c.injection_signals else ""
            lines.append(f"- **[{c.id}]** {redact(c.title)} — {c.url} (`{c.iso_timestamp}`){flag}")
            if c.excerpt:
                lines.append(f"  > {redact(c.excerpt)}")
        return "\n".join(lines).strip() + "\n"


class SearchProvider(Protocol):
    """Optional pluggable search provider returning candidate URLs."""

    def search(self, query: str, *, max_results: int = 5) -> list[str]: ...


def _extract_excerpt(text: str, query: str, max_chars: int = 240) -> str:
    clean_lines = [line.strip() for line in text.splitlines() if line.strip()]
    if not clean_lines:
        return ""
    keywords = [w for w in re.findall(r"[a-z0-9]{3,}", query.lower()) if w not in _STOPWORDS]
    best = clean_lines[0]
    best_score = -1
    for line in clean_lines:
        low = line.lower()
        score = sum(1 for kw in keywords if kw in low)
        if score > best_score:
            best_score = score
            best = line
    return best[:max_chars] + ("…" if len(best) > max_chars else "")


def detect_disagreements(citations: list[Citation], topics: list[str]) -> list[Disagreement]:
    """Compare retrieved citation excerpts across explicit `topics` for numeric or polarity conflicts."""
    disagreements: list[Disagreement] = []
    for raw_topic in topics:
        topic = raw_topic.strip()
        if not topic:
            continue
        needle = topic.lower()
        matched: list[tuple[str, str]] = []
        for c in citations:
            if needle in c.excerpt.lower():
                matched.append((c.id, c.excerpt))
        if len(matched) < 2:
            continue

        nums = {tuple(_NUMBER_RE.findall(ex)) for _, ex in matched if _NUMBER_RE.findall(ex)}
        if len(nums) > 1:
            disagreements.append(Disagreement(topic=topic, kind="numeric", claims=tuple(matched)))
            continue

        has_pos = any(_POS_RE.search(ex) and not _NEG_RE.search(ex) for _, ex in matched)
        has_neg = any(_NEG_RE.search(ex) for _, ex in matched)
        if has_pos and has_neg:
            disagreements.append(Disagreement(topic=topic, kind="polarity", claims=tuple(matched)))
    return disagreements


def _topic_lines_for_comparison(snapshots: list[tuple[str, PageSnapshot]], topics: list[str]) -> list[Citation]:
    """Build topic-focused synthetic citations for disagreement checks when full pages are long."""
    out: list[Citation] = []
    for cid, snap in snapshots:
        for t in topics:
            needle = t.strip().lower()
            if not needle:
                continue
            for line in snap.text.splitlines():
                if needle in line.lower():
                    out.append(
                        Citation(
                            id=cid,
                            url=snap.url,
                            title=snap.title,
                            excerpt=line.strip()[:240],
                            fetched_at=snap.fetched_at,
                            injection_signals=snap.injection_signals,
                        )
                    )
                    break
    return out


class ResearchEngine:
    """Runs authorized multi-source research with traceable citations and untrusted isolation."""

    def __init__(
        self,
        backend: BrowserBackend,
        *,
        search_provider: SearchProvider | None = None,
    ) -> None:
        self.backend = backend
        self.search_provider = search_provider

    def research(
        self,
        query: str,
        *,
        urls: list[str] | None = None,
        max_sources: int = 5,
        topics: list[str] | None = None,
        timeout_s: float = 15.0,
        min_delay_s: float = 0.0,
        sleep_fn=time.sleep,
    ) -> ResearchReport:
        report = ResearchReport(query=query)
        candidates: list[str] = []
        seen: set[str] = set()

        for u in urls or []:
            cleaned = u.strip()
            if cleaned and cleaned not in seen:
                seen.add(cleaned)
                candidates.append(cleaned)

        if self.search_provider is not None and len(candidates) < max_sources:
            for u in self.search_provider.search(query, max_results=max_sources):
                cleaned = u.strip()
                if cleaned and cleaned not in seen:
                    seen.add(cleaned)
                    candidates.append(cleaned)

        snapshots: list[tuple[str, PageSnapshot]] = []
        for idx, url in enumerate(candidates[: max(1, int(max_sources))], start=1):
            if idx > 1 and min_delay_s > 0:
                sleep_fn(min_delay_s)
            try:
                snap = self.backend.fetch(url, timeout_s=timeout_s)
            except BrowserError as exc:
                report.warnings.append(f"skipped {url}: {exc}")
                continue
            if snap.status_code >= 400:
                report.warnings.append(f"HTTP {snap.status_code} from {snap.url}")
                continue
            cid = f"S{idx}"
            excerpt = _extract_excerpt(snap.text, " ".join([query, *(topics or [])]))
            citation = Citation(
                id=cid,
                url=snap.url,
                title=snap.title or snap.url,
                excerpt=excerpt,
                fetched_at=snap.fetched_at,
                injection_signals=snap.injection_signals,
            )
            report.citations.append(citation)
            snapshots.append((cid, snap))
            if snap.injection_signals:
                report.warnings.append(
                    f"source {cid} ({snap.url}) contained untrusted instruction-like patterns: "
                    f"{', '.join(snap.injection_signals)} (treated strictly as data)"
                )

        if topics:
            topic_cites = _topic_lines_for_comparison(snapshots, topics)
            report.disagreements = detect_disagreements(topic_cites, topics)
        return report
