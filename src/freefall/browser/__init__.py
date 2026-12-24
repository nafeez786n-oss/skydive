"""Authorized browser backend and safe download primitives for SKYDIVE (M8)."""

from .backend import BrowserBackend, BrowserError, DownloadResult, PageSnapshot, StdlibBrowserBackend

__all__ = [
    "BrowserBackend",
    "BrowserError",
    "DownloadResult",
    "PageSnapshot",
    "StdlibBrowserBackend",
]
