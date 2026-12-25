"""Multi-source research engine, citations, and disagreement detection for SKYDIVE (M8)."""

from .engine import Citation, Disagreement, ResearchEngine, ResearchReport, SearchProvider, detect_disagreements
from .evidence import classify_citation_confidence, extract_document_text

__all__ = [
    "Citation",
    "Disagreement",
    "ResearchEngine",
    "ResearchReport",
    "SearchProvider",
    "classify_citation_confidence",
    "detect_disagreements",
    "extract_document_text",
]
