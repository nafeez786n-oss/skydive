"""M24 n8n Public API v1 contract test against a loopback HTTP fixture server (NOT a real n8n instance)."""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from freefall.n8n import StdlibN8nClient
from freefall.n8n.builder import export_workflow_backup


def test_m24_stdlib_n8n_client_uses_standard_v1_endpoints(tmp_path: Path) -> None:
    seen: list[tuple[str, str]] = []
    workflows: dict[str, dict[str, Any]] = {
        "existing-1": {
            "id": "existing-1",
            "name": "Existing",
            "nodes": [{"name": "Hook", "type": "n8n-nodes-base.webhook"}],
        }
    }

    class Handler(BaseHTTPRequestHandler):
        def _reply(self, code: int, body: dict[str, Any]) -> None:
            raw = json.dumps(body).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self) -> None:
            seen.append(("GET", self.path))
            if self.headers.get("X-N8N-API-KEY") != "test-api-key":
                self._reply(401, {"message": "unauthorized"})
                return
            if self.path.startswith("/api/v1/workflows"):
                self._reply(200, {"data": list(workflows.values())})
                return
            if self.path.startswith("/api/v1/executions"):
                self._reply(200, {"data": [{"id": "ex-9", "finished": True, "status": "success", "data": {}}]})
                return
            self._reply(404, {})

        def do_POST(self) -> None:
            seen.append(("POST", self.path))
            length = int(self.headers.get("Content-Length", "0"))
            body = json.loads(self.rfile.read(length).decode() or "{}")
            if self.path == "/api/v1/workflows":
                if "active" in body:
                    self._reply(400, {"message": "request/body/active is read-only"})
                    return
                workflows["wf-9"] = dict(body, id="wf-9", active=False)
                self._reply(200, workflows["wf-9"])
                return
            if self.path == "/webhook-test/task-notify":
                self._reply(200, {"received": True})
                return
            if self.path == "/api/v1/workflows/wf-9/deactivate":
                self._reply(200, {"id": "wf-9", "active": False})
                return
            self._reply(404, {})

        def log_message(self, format: str, *args) -> None:  # noqa: A002
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        client = StdlibN8nClient(f"http://127.0.0.1:{server.server_address[1]}", "test-api-key")
        assert client.get_version() == "v1-api-reachable"
        assert "n8n-nodes-base.webhook" in client.list_node_types()
        created = client.create_workflow({"name": "Task Notify", "active": True, "nodes": []})
        assert created["id"] == "wf-9" and created["active"] is False
        ex = client.execute_test("wf-9", {"_webhook_test_path": "task-notify", "task": "ship"})
        assert ex.succeeded is True and ex.execution_id == "ex-9"
        client.set_active("wf-9", False)
        assert ("POST", "/webhook-test/task-notify") in seen
        assert ("GET", "/api/v1/executions?workflowId=wf-9&limit=1") in seen
        bak = export_workflow_backup(created, str(tmp_path / "backups"))
        assert Path(bak).is_file()
    finally:
        server.shutdown()
        server.server_close()
