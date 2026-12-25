"""Authenticated local JSON-RPC gateway for SKYDIVE (M18).

Runs on loopback TCP (`127.0.0.1`) with mandatory HMAC-verified bearer token
authentication (constant-time `hmac.compare_digest`), completely separate from
`protocol/freefall-protocol.v1.json` so existing v1 clients stay unaffected.
"""

from __future__ import annotations

import hmac
import json
import secrets
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

from .redact import redact

MAX_BODY_BYTES = 1_048_576  # 1 MiB


class SkydiveGateway:
    """Loopback HTTP JSON-RPC server exposing one authoritative SkydiveRuntime."""

    def __init__(
        self,
        runtime: Any,
        *,
        host: str = "127.0.0.1",
        port: int = 0,
        token: str | None = None,
    ) -> None:
        if host not in {"127.0.0.1", "localhost", "::1"}:
            raise ValueError(f"SKYDIVE gateway refuses non-loopback bind host {host!r}")
        if token is not None and len(token) < 32:
            raise ValueError("gateway auth token must be at least 32 characters")
        self.runtime = runtime
        self.token = token or secrets.token_urlsafe(32)
        self._lock = threading.Lock()
        self._server = ThreadingHTTPServer((host, port), self._make_handler())
        self.host = host
        self.port = int(self._server.server_address[1])
        self._thread: threading.Thread | None = None

    @property
    def url(self) -> str:
        return f"http://{self.host}:{self.port}/rpc"

    def _make_handler(self) -> type[BaseHTTPRequestHandler]:
        gw = self

        class _Handler(BaseHTTPRequestHandler):
            def _send_json(self, code: int, payload: dict[str, Any]) -> None:
                body = json.dumps(payload).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self) -> None:  # noqa: N802
                if self.path == "/health":
                    self._send_json(200, {"ok": True, "service": "skydive-gateway"})
                    return
                self._send_json(404, {"ok": False, "error": "not found"})

            def do_POST(self) -> None:  # noqa: N802
                if self.path != "/rpc":
                    self._send_json(404, {"ok": False, "error": "not found"})
                    return
                auth = self.headers.get("Authorization", "")
                expected = f"Bearer {gw.token}"
                if not hmac.compare_digest(auth.encode("utf-8"), expected.encode("utf-8")):
                    self._send_json(401, {"ok": False, "error": "unauthorized"})
                    return
                try:
                    length = int(self.headers.get("Content-Length", "0"))
                except ValueError:
                    self._send_json(400, {"ok": False, "error": "invalid Content-Length"})
                    return
                if length <= 0 or length > MAX_BODY_BYTES:
                    self._send_json(
                        413 if length > MAX_BODY_BYTES else 400, {"ok": False, "error": "invalid body size"}
                    )
                    return
                try:
                    event = json.loads(self.rfile.read(length).decode("utf-8"))
                    if not isinstance(event, dict):
                        raise ValueError("request body must be a JSON object")
                except (UnicodeDecodeError, json.JSONDecodeError, ValueError) as exc:
                    self._send_json(400, {"ok": False, "error": redact(str(exc))})
                    return

                try:
                    with gw._lock:
                        result = gw.runtime.handle_rpc(event)
                    self._send_json(200, result)
                except ValueError as exc:
                    self._send_json(400, {"ok": False, "error": redact(str(exc))})
                except Exception as exc:  # noqa: BLE001
                    self._send_json(500, {"ok": False, "error": redact(f"{type(exc).__name__}: {exc}")})

            def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
                return

        return _Handler

    def start(self) -> SkydiveGateway:
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()
        return self

    def close(self) -> None:
        self._server.shutdown()
        self._server.server_close()

    def __enter__(self) -> SkydiveGateway:
        return self.start()

    def __exit__(self, *_: object) -> None:
        self.close()
