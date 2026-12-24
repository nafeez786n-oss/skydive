"""Multi-source research engine, citations, and disagreement detection for SKYDIVE (M8)."""

from .engine import Citation, Disagreement, ResearchEngine, ResearchReport, SearchProvider, detect_disagreements

__all__ = [
    "Citation",
    "Disagreement",
    "ResearchEngine",
    "ResearchReport",
    "SearchProvider",
    "detect_disagreements",
]
