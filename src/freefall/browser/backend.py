"""Pluggable browser backend with host allowlisting, SSRF guards, safe downloads,
and strict untrusted-content isolation (M8).

Pure Python standard library (urllib, html.parser, hashlib, ipaddress, socket).
"""

from __future__ import annotations

import hashlib
import ipaddress
import re
import socket
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from html.parser import HTMLParser
from pathlib import Path
from typing import Protocol
from urllib.parse import urljoin, urlsplit

from ..core.contracts import ExecutionMode, PermissionDecision, PermissionRequest, RiskTier
from ..permissions import PermissionManager, UntrustedSource, detect_injection_signals, wrap_untrusted

_ALLOWED_SCHEMES = frozenset({"http", "https"})
_SAFE_FILENAME_RE = re.compile(r"[^A-Za-z0-9._-]+")
_SKIP_HTML_TAGS = frozenset({"script", "style", "noscript", "template", "svg"})


class BrowserError(ValueError):
    """Blocked URL, SSRF violation, oversized response, or download error."""


@dataclass(frozen=True)
class PageSnapshot:
    url: str
    title: str
    text: str
    links: tuple[str, ...]
    status_code: int
    content_type: str
    fetched_at: float
    injection_signals: tuple[str, ...] = ()
    wrapped_text: str = ""
    metadata: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class DownloadResult:
    url: str
    path: str
    sha256: str
    bytes_written: int
    content_type: str
    fetched_at: float


class BrowserBackend(Protocol):
    """Abstract interface for fetching authorized web pages and downloading files."""

    def fetch(self, url: str, *, timeout_s: float = 15.0) -> PageSnapshot: ...

    def download(
        self,
        url: str,
        dest_dir: str | Path,
        *,
        filename: str | None = None,
        timeout_s: float = 30.0,
        overwrite: bool = False,
    ) -> DownloadResult: ...


class _TextExtractor(HTMLParser):
    def __init__(self, base_url: str) -> None:
        super().__init__(convert_charrefs=True)
        self.base_url = base_url
        self._skip_depth = 0
        self._in_title = False
        self.title_parts: list[str] = []
        self.text_parts: list[str] = []
        self.links: list[str] = []
        self._seen_links: set[str] = set()

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        low = tag.lower()
        if low in _SKIP_HTML_TAGS:
            self._skip_depth += 1
            return
        if low == "title" and self._skip_depth == 0:
            self._in_title = True
        if low == "a" and self._skip_depth == 0:
            for k, v in attrs:
                if k.lower() == "href" and v:
                    joined = urljoin(self.base_url, v.strip())
                    if urlsplit(joined).scheme.lower() in _ALLOWED_SCHEMES and joined not in self._seen_links:
                        self._seen_links.add(joined)
                        self.links.append(joined)

    def handle_endtag(self, tag: str) -> None:
        low = tag.lower()
        if low in _SKIP_HTML_TAGS and self._skip_depth > 0:
            self._skip_depth -= 1
            return
        if low == "title":
            self._in_title = False
        if low in {"p", "div", "br", "li", "h1", "h2", "h3", "h4", "tr"} and self._skip_depth == 0:
            self.text_parts.append("\n")

    def handle_data(self, data: str) -> None:
        if self._skip_depth > 0:
            return
        if self._in_title:
            self.title_parts.append(data)
        self.text_parts.append(data)

    def result(self) -> tuple[str, str, tuple[str, ...]]:
        title = " ".join("".join(self.title_parts).split()).strip()
        raw_text = "".join(self.text_parts)
        lines = [" ".join(line.split()) for line in raw_text.splitlines()]
        clean_text = "\n".join(line for line in lines if line)
        return title, clean_text, tuple(self.links[:200])


def _is_non_public_ip(addr: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    return (
        addr.is_private
        or addr.is_loopback
        or addr.is_link_local
        or addr.is_multicast
        or addr.is_reserved
        or addr.is_unspecified
    )


def _check_public_host(host: str) -> None:
    low = host.strip().lower().rstrip(".")
    if low in {"localhost", "ip6-localhost"} or low.endswith((".localhost", ".local")):
        raise BrowserError(f"blocked private/local host: {host!r}")
    try:
        ip = ipaddress.ip_address(low)
    except ValueError:
        try:
            infos = socket.getaddrinfo(low, None, type=socket.SOCK_STREAM)
        except OSError as exc:
            raise BrowserError(f"unable to resolve host {host!r}: {exc}") from exc
        for info in infos:
            ip_str = info[4][0]
            try:
                resolved = ipaddress.ip_address(ip_str)
            except ValueError:
                continue
            if _is_non_public_ip(resolved):
                raise BrowserError(f"host {host!r} resolved to non-public address {ip_str!r}") from None
        return
    if _is_non_public_ip(ip):
        raise BrowserError(f"blocked non-public IP address: {host!r}")


def _sanitize_filename(raw_name: str) -> str:
    base = Path(raw_name).name.strip()
    cleaned = _SAFE_FILENAME_RE.sub("_", base).strip("._")
    if not cleaned:
        cleaned = "download.bin"
    return cleaned[:120]


class _CheckedRedirectHandler(urllib.request.HTTPRedirectHandler):
    def __init__(self, validator) -> None:
        super().__init__()
        self._validator = validator

    def http_error_302(self, req, fp, code, msg, headers):
        loc = headers.get("location") or headers.get("uri")
        if loc:
            self._validator(urljoin(req.full_url, loc.strip()))
        return super().http_error_302(req, fp, code, msg, headers)

    http_error_301 = http_error_302
    http_error_303 = http_error_302
    http_error_307 = http_error_302
    http_error_308 = http_error_302

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        self._validator(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


class StdlibBrowserBackend:
    """Safe stdlib HTTP browser backend with zero extra dependencies."""

    def __init__(
        self,
        *,
        permissions: PermissionManager | None = None,
        mode: ExecutionMode = ExecutionMode.SUPERVISED,
        allow_private_hosts: bool = False,
        max_page_bytes: int = 2_000_000,
        max_download_bytes: int = 20_000_000,
        user_agent: str = "SKYDIVE-Research/0.1",
        project_id: str = "",
        task_id: str = "",
    ) -> None:
        self.permissions = permissions
        self.mode = mode
        self.allow_private_hosts = allow_private_hosts
        self.max_page_bytes = max(1024, int(max_page_bytes))
        self.max_download_bytes = max(1024, int(max_download_bytes))
        self.user_agent = user_agent
        self.project_id = project_id
        self.task_id = task_id

    def _validate_url(self, url: str) -> str:
        parts = urlsplit(url.strip())
        scheme = parts.scheme.lower()
        if scheme not in _ALLOWED_SCHEMES:
            raise BrowserError(f"disallowed URL scheme {scheme!r}; only http/https are supported")
        host = parts.hostname or ""
        if not host:
            raise BrowserError(f"URL is missing host: {url!r}")
        if not self.allow_private_hosts:
            _check_public_host(host)
        if self.permissions is not None:
            out = self.permissions.check(
                PermissionRequest(
                    action="browser_fetch",
                    category="read",
                    summary=f"GET {host}{parts.path[:80]}",
                    mode=self.mode,
                    project_id=self.project_id,
                    task_id=self.task_id,
                    agent="browser",
                    target=url,
                    risk_tier=RiskTier.LOW,
                    details={"host": host},
                ),
                channel="browser",
            )
            if out.decision != PermissionDecision.ALLOW:
                raise BrowserError(f"browser fetch denied: {out.reason}")
        return url.strip()

    def _open(self, url: str, timeout_s: float):
        checked = self._validate_url(url)
        opener = urllib.request.build_opener(_CheckedRedirectHandler(self._validate_url))
        req = urllib.request.Request(checked, headers={"User-Agent": self.user_agent}, method="GET")
        try:
            return opener.open(req, timeout=timeout_s)
        except urllib.error.HTTPError as exc:
            return exc
        except urllib.error.URLError as exc:
            raise BrowserError(f"failed to fetch {checked!r}: {exc.reason}") from exc

    def _read_bounded(self, resp, limit: int) -> bytes:
        chunks: list[bytes] = []
        total = 0
        while True:
            chunk = resp.read(min(65536, limit - total + 1))
            if not chunk:
                break
            total += len(chunk)
            if total > limit:
                raise BrowserError(f"response exceeded maximum allowed size ({limit} bytes)")
            chunks.append(chunk)
        return b"".join(chunks)

    def fetch(self, url: str, *, timeout_s: float = 15.0) -> PageSnapshot:
        fetched_at = time.time()
        with self._open(url, timeout_s) as resp:
            status_code = int(getattr(resp, "status", None) or getattr(resp, "code", None) or 200)
            headers = getattr(resp, "headers", None)
            content_type = str(headers.get("Content-Type", "")) if headers else ""
            final_url = str(resp.geturl() or url)
            raw = self._read_bounded(resp, self.max_page_bytes)

        charset = "utf-8"
        if "charset=" in content_type.lower():
            charset = content_type.lower().split("charset=", 1)[1].split(";", 1)[0].strip() or "utf-8"
        try:
            decoded = raw.decode(charset, errors="replace")
        except LookupError:
            decoded = raw.decode("utf-8", errors="replace")

        if "html" in content_type.lower() or "<html" in decoded[:512].lower():
            parser = _TextExtractor(final_url)
            parser.feed(decoded)
            parser.close()
            title, text, links = parser.result()
        else:
            title = Path(urlsplit(final_url).path).name or final_url
            text = decoded.strip()
            links = ()

        signals = tuple(detect_injection_signals(text))
        wrapped = wrap_untrusted(text, source=UntrustedSource.WEBPAGE, label=final_url)
        return PageSnapshot(
            url=final_url,
            title=title,
            text=text,
            links=links,
            status_code=status_code,
            content_type=content_type,
            fetched_at=fetched_at,
            injection_signals=signals,
            wrapped_text=wrapped,
        )

    def download(
        self,
        url: str,
        dest_dir: str | Path,
        *,
        filename: str | None = None,
        timeout_s: float = 30.0,
        overwrite: bool = False,
    ) -> DownloadResult:
        dest_root = Path(dest_dir).expanduser().resolve(strict=False)
        raw_name = filename or Path(urlsplit(url).path).name or "download.bin"
        safe_name = _sanitize_filename(raw_name)
        dest_path = (dest_root / safe_name).resolve(strict=False)
        if not dest_path.is_relative_to(dest_root):
            raise BrowserError(f"download path escapes destination directory: {raw_name!r}")

        if self.permissions is not None:
            host = urlsplit(url.strip()).hostname or ""
            out = self.permissions.check(
                PermissionRequest(
                    action="browser_download",
                    category="write",
                    summary=f"Download {safe_name} from {host}",
                    mode=self.mode,
                    project_id=self.project_id,
                    task_id=self.task_id,
                    agent="browser",
                    target=str(dest_path),
                    risk_tier=RiskTier.LOW,
                    details={"host": host},
                ),
                channel="browser",
            )
            if out.decision != PermissionDecision.ALLOW:
                raise BrowserError(f"download denied: {out.reason}")

        if dest_path.exists() and not overwrite:
            raise BrowserError(f"refusing to overwrite existing file: {dest_path.name}")

        fetched_at = time.time()
        with self._open(url, timeout_s) as resp:
            status_code = int(getattr(resp, "status", None) or getattr(resp, "code", None) or 200)
            if status_code >= 400:
                raise BrowserError(f"download failed with HTTP {status_code} for {url!r}")
            headers = getattr(resp, "headers", None)
            content_type = str(headers.get("Content-Type", "")) if headers else ""
            final_url = str(resp.geturl() or url)
            data = self._read_bounded(resp, self.max_download_bytes)

        dest_root.mkdir(parents=True, exist_ok=True)
        dest_path.write_bytes(data)
        digest = hashlib.sha256(data).hexdigest()
        return DownloadResult(
            url=final_url,
            path=str(dest_path),
            sha256=digest,
            bytes_written=len(data),
            content_type=content_type,
            fetched_at=fetched_at,
        )
