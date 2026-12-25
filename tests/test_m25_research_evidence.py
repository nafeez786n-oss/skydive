"""Tests for M25 document extraction, citation confidence labeling, and research rate limiting."""

from __future__ import annotations

from pathlib import Path

from freefall.browser import PageSnapshot
from freefall.research import ResearchEngine, classify_citation_confidence, extract_document_text


def test_m25_document_extraction_and_honest_pdf_note(tmp_path: Path) -> None:
    md = tmp_path / "brief.md"
    md.write_text("# Title\nBody text\n", encoding="utf-8")
    text, kind = extract_document_text(md)
    assert kind == "plain_text" and "Body text" in text

    csv_f = tmp_path / "data.csv"
    csv_f.write_text("a,b\n1,2\n", encoding="utf-8")
    ctext, ckind = extract_document_text(csv_f)
    assert ckind == "csv" and "1 | 2" in ctext

    html_f = tmp_path / "page.html"
    html_f.write_text("<html><script>bad()</script><body><p>Hello world</p></body></html>", encoding="utf-8")
    htext, hkind = extract_document_text(html_f)
    assert hkind == "html" and htext == "Hello world"

    pdf_f = tmp_path / "doc.pdf"
    pdf_f.write_bytes(b"%PDF-1.4")
    ptext, pnote = extract_document_text(pdf_f)
    assert ptext == "" and "requires an optional PDF parser" in pnote


def test_m25_confidence_labels_and_rate_limiting() -> None:
    assert (
        classify_citation_confidence(injection_signals=("ignore_instructions",), in_disagreement=False)
        == "untrusted_injection_flagged"
    )
    assert classify_citation_confidence(injection_signals=(), in_disagreement=True) == "uncertain_conflicting"
    assert classify_citation_confidence(injection_signals=(), in_disagreement=False) == "verified"

    class StubBackend:
        def fetch(self, url: str, *, timeout_s: float = 15.0) -> PageSnapshot:
            return PageSnapshot(
                url=url, title=url, text="Fact", links=(), status_code=200, content_type="text/plain", fetched_at=1.0
            )

        def download(self, url, dest_dir, **kw):
            raise NotImplementedError

    sleeps: list[float] = []
    rep = ResearchEngine(StubBackend()).research(
        "q", urls=["https://a.test", "https://b.test", "https://c.test"], min_delay_s=0.25, sleep_fn=sleeps.append
    )
    assert len(rep.citations) == 3
    assert sleeps == [0.25, 0.25]
