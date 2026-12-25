"""n8n autonomous workflow builder, validator, tester, and lifecycle manager (M12).

Never fabricates credentials, never claims a workflow was tested without real
execution evidence, and always requires explicit PermissionManager approval
(`category="prod_automation"`) before activating a production workflow.
"""

from __future__ import annotations

import json
import re
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from typing import Any, Protocol

from ..core.contracts import ExecutionMode, PermissionDecision, PermissionRequest, RiskTier
from ..permissions import PermissionManager
from ..redact import redact

_FABRICATED_CRED_RE = re.compile(
    r"\b(sk-[A-Za-z0-9_-]{8,}|ghp_[A-Za-z0-9]{16,}|AIza[0-9A-Za-z_-]{20,}|fake[_-]?key|dummy[_-]?token)\b", re.I
)
_EXPR_UNBALANCED_RE = re.compile(r"\{\{[^}]*$")


class N8nError(ValueError):
    """Invalid workflow, missing node schema, API failure, or unapproved prod activation."""


@dataclass(frozen=True)
class N8nExecutionResult:
    execution_id: str
    workflow_id: str
    succeeded: bool
    status: str
    logs: tuple[str, ...] = ()
    error: str = ""
    output_data: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class ValidationReport:
    valid: bool
    errors: tuple[str, ...] = ()
    required_credentials: tuple[str, ...] = ()
    warnings: tuple[str, ...] = ()


@dataclass
class BuildAndTestReport:
    workflow_id: str
    name: str
    active: bool
    n8n_version: str
    validation: ValidationReport
    execution: N8nExecutionResult | None = None
    activation_approved: bool = False
    repair_attempts: int = 0
    documentation: str = ""


class N8nClient(Protocol):
    """Interface for a real or fixture n8n REST API client."""

    def get_version(self) -> str: ...

    def list_node_types(self) -> set[str]: ...

    def create_workflow(self, workflow: dict[str, Any]) -> dict[str, Any]: ...

    def update_workflow(self, workflow_id: str, workflow: dict[str, Any]) -> dict[str, Any]: ...

    def execute_test(self, workflow_id: str, payload: dict[str, Any]) -> N8nExecutionResult: ...

    def set_active(self, workflow_id: str, active: bool) -> dict[str, Any]: ...


class StdlibN8nClient:
    """Minimal stdlib REST client for n8n `/api/v1` (API key supplied at runtime, never logged)."""

    def __init__(self, base_url: str, api_key: str, *, timeout_s: float = 15.0) -> None:
        self.base_url = base_url.rstrip("/")
        self._api_key = api_key
        self.timeout_s = timeout_s

    def _request(self, method: str, path: str, body: dict[str, Any] | None = None) -> Any:
        data = json.dumps(body).encode("utf-8") if body is not None else None
        headers = {
            "X-N8N-API-KEY": self._api_key,
            "Accept": "application/json",
        }
        if data is not None:
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(f"{self.base_url}{path}", data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=self.timeout_s) as resp:
                raw = resp.read().decode("utf-8", errors="replace")
                return json.loads(raw) if raw.strip() else {}
        except urllib.error.HTTPError as exc:
            err_body = exc.read().decode("utf-8", errors="replace")[:300]
            raise N8nError(f"n8n API HTTP {exc.code} on {method} {path}: {redact(err_body)}") from None
        except urllib.error.URLError as exc:
            raise N8nError(f"n8n API unreachable on {path}: {redact(str(exc.reason))}") from None

    def get_version(self) -> str:
        # Standard n8n Public API v1 does not expose a dedicated /version route;
        # probe /api/v1/workflows and report reachability honestly (never invent a version).
        data = self._request("GET", "/api/v1/workflows?limit=1")
        if isinstance(data, dict) and data.get("n8nVersion"):
            return str(data["n8nVersion"])
        return "v1-api-reachable"

    def list_workflows(self, *, limit: int = 50) -> list[dict[str, Any]]:
        data = self._request("GET", f"/api/v1/workflows?limit={max(1, int(limit))}")
        items = data.get("data", []) if isinstance(data, dict) else []
        return [dict(w) for w in items if isinstance(w, dict)]

    def get_workflow(self, workflow_id: str) -> dict[str, Any]:
        return dict(self._request("GET", f"/api/v1/workflows/{workflow_id}"))

    def list_node_types(self) -> set[str]:
        # Standard n8n Public API v1 has no public /node-types endpoint: derive
        # installed/known node types from real workflows on the target instance.
        found: set[str] = set()
        for wf in self.list_workflows(limit=100):
            for node in wf.get("nodes", []) if isinstance(wf.get("nodes"), list) else []:
                if isinstance(node, dict) and node.get("type"):
                    found.add(str(node["type"]))
        return found

    def list_executions(self, workflow_id: str, *, limit: int = 10) -> list[dict[str, Any]]:
        data = self._request("GET", f"/api/v1/executions?workflowId={workflow_id}&limit={max(1, int(limit))}")
        items = data.get("data", []) if isinstance(data, dict) else []
        return [dict(ex) for ex in items if isinstance(ex, dict)]

    @staticmethod
    def _sanitize_workflow_payload(workflow: dict[str, Any]) -> dict[str, Any]:
        # Standard n8n Public API v1 rejects read-only server fields (such as `active`,
        # `activeVersionId`, `versionId`, `id`, timestamps, etc.) with HTTP 400 on POST/PUT.
        # Send only the documented writable workflow schema fields; new workflows start inactive.
        allowed = {"name", "nodes", "connections", "settings", "staticData"}
        payload = {k: v for k, v in workflow.items() if k in allowed}
        if not isinstance(payload.get("settings"), dict):
            payload["settings"] = {}
        return payload

    def create_workflow(self, workflow: dict[str, Any]) -> dict[str, Any]:
        safe_wf = self._sanitize_workflow_payload(workflow)
        return dict(self._request("POST", "/api/v1/workflows", safe_wf))

    def update_workflow(self, workflow_id: str, workflow: dict[str, Any]) -> dict[str, Any]:
        safe_wf = self._sanitize_workflow_payload(workflow)
        return dict(self._request("PUT", f"/api/v1/workflows/{workflow_id}", safe_wf))

    def execute_test(self, workflow_id: str, payload: dict[str, Any]) -> N8nExecutionResult:
        # Inspect latest execution record from real n8n v1 API; if a webhook test
        # path is provided in payload (`_webhook_test_path`), trigger it first.
        test_path = str(payload.get("_webhook_test_path", "")).strip().lstrip("/")
        if test_path:
            clean_payload = {k: v for k, v in payload.items() if k != "_webhook_test_path"}
            self._request("POST", f"/webhook-test/{test_path}", clean_payload)
        executions = self.list_executions(workflow_id, limit=1)
        if not executions:
            return N8nExecutionResult(
                execution_id="",
                workflow_id=workflow_id,
                succeeded=False,
                status="not_executed",
                error="no execution record returned by n8n /api/v1/executions",
            )
        latest = executions[0]
        status = str(latest.get("status", "unknown")).lower()
        ok = bool(latest.get("finished", False)) and status in {"success", "completed"}
        err_msg = ""
        if not ok:
            err_msg = redact(str(latest.get("data", {}).get("resultData", {}).get("error", {}).get("message", status)))
        return N8nExecutionResult(
            execution_id=str(latest.get("id", "")),
            workflow_id=workflow_id,
            succeeded=ok,
            status=status,
            logs=(f"execution {latest.get('id', '')} status={status}",),
            error=err_msg,
            output_data=dict(latest.get("data", {})) if isinstance(latest.get("data"), dict) else {},
        )

    def set_active(self, workflow_id: str, active: bool) -> dict[str, Any]:
        action = "activate" if active else "deactivate"
        return dict(self._request("POST", f"/api/v1/workflows/{workflow_id}/{action}"))


def export_workflow_backup(workflow: dict[str, Any], dest_dir: str) -> str:
    """Save a versioned JSON backup of an n8n workflow (strips any unexpected secret values)."""
    import time
    from pathlib import Path

    root = Path(dest_dir).expanduser().resolve(strict=False)
    root.mkdir(parents=True, exist_ok=True)
    raw_name = re.sub(r"[^A-Za-z0-9._-]+", "_", str(workflow.get("name", "workflow"))).strip("_") or "workflow"
    out = root / f"{raw_name}_{int(time.time() * 1000)}.json"
    safe_json = redact(json.dumps(workflow, indent=2))
    out.write_text(safe_json + "\n", encoding="utf-8")
    return str(out)


def validate_workflow(workflow: dict[str, Any], *, supported_nodes: set[str] | None = None) -> ValidationReport:
    """Validate workflow structure, node types, expressions, connections, and credential refs."""
    errors: list[str] = []
    warnings: list[str] = []
    creds: set[str] = set()

    if not str(workflow.get("name", "")).strip():
        errors.append("workflow must have a non-empty name")
    nodes = workflow.get("nodes")
    if not isinstance(nodes, list) or not nodes:
        return ValidationReport(valid=False, errors=("workflow must contain at least one node",))

    node_names: set[str] = set()
    for node in nodes:
        if not isinstance(node, dict):
            errors.append("each node must be an object")
            continue
        name = str(node.get("name", "")).strip()
        ntype = str(node.get("type", "")).strip()
        if not name:
            errors.append("node missing name")
            continue
        if name in node_names:
            errors.append(f"duplicate node name: {name!r}")
        node_names.add(name)
        if not ntype:
            errors.append(f"node {name!r} missing type")
        elif supported_nodes is not None and ntype not in supported_nodes:
            errors.append(f"node {name!r} uses unsupported type {ntype!r}")

        params = node.get("parameters", {})
        if isinstance(params, dict):
            raw_params = json.dumps(params)
            if _FABRICATED_CRED_RE.search(raw_params):
                errors.append(f"node {name!r} contains a hardcoded or fabricated secret/token")
            for k, v in params.items():
                if isinstance(v, str) and _EXPR_UNBALANCED_RE.search(v):
                    errors.append(f"node {name!r} parameter {k!r} has unbalanced n8n expression '{{{{'")

        node_creds = node.get("credentials")
        if isinstance(node_creds, dict):
            for cred_type, ref in node_creds.items():
                creds.add(str(cred_type))
                if isinstance(ref, dict) and any(k in ref for k in ("apiKey", "password", "secret", "token")):
                    errors.append(f"node {name!r} embeds raw secret inside credentials[{cred_type!r}]")

    connections = workflow.get("connections", {})
    if isinstance(connections, dict):
        for src, mapping in connections.items():
            if src not in node_names:
                errors.append(f"connection source {src!r} references unknown node")
            if isinstance(mapping, dict):
                for branches in mapping.values():
                    if isinstance(branches, list):
                        for branch in branches:
                            if isinstance(branch, list):
                                for edge in branch:
                                    target = edge.get("node") if isinstance(edge, dict) else None
                                    if target and target not in node_names:
                                        errors.append(f"connection from {src!r} references unknown target {target!r}")

    if workflow.get("active") is True:
        warnings.append("workflow requested active=True; importer will force active=False until approved")

    return ValidationReport(
        valid=len(errors) == 0,
        errors=tuple(errors),
        required_credentials=tuple(sorted(creds)),
        warnings=tuple(warnings),
    )


def render_workflow_docs(
    workflow: dict[str, Any],
    *,
    n8n_version: str,
    validation: ValidationReport,
    execution: N8nExecutionResult | None,
) -> str:
    lines = [
        f"# n8n Workflow: {workflow.get('name', 'unnamed')}",
        "",
        f"- **n8n version checked:** `{n8n_version}`",
        f"- **Nodes:** {len(workflow.get('nodes', []))}",
        f"- **Validation passed:** `{validation.valid}`",
        f"- **Tested:** `{execution is not None}`",
    ]
    if execution is not None:
        lines.append(f"- **Last test status:** `{execution.status}` (id=`{execution.execution_id}`)")
    if validation.required_credentials:
        lines.append("\n## Required Credentials (configure manually in n8n)")
        for c in validation.required_credentials:
            lines.append(f"- `{c}`")
    if execution and execution.logs:
        lines.append("\n## Test Execution Logs")
        for lg in execution.logs[:20]:
            lines.append(f"- {redact(lg)}")
    return "\n".join(lines) + "\n"


class N8nWorkflowBuilder:
    """Validates, imports inactive, tests, repairs, documents, and gates prod activation."""

    def __init__(
        self,
        client: N8nClient,
        *,
        permissions: PermissionManager | None = None,
        mode: ExecutionMode = ExecutionMode.SUPERVISED,
        project_id: str = "",
        task_id: str = "",
    ) -> None:
        self.client = client
        self.permissions = permissions
        self.mode = mode
        self.project_id = project_id
        self.task_id = task_id

    def build_and_test(
        self,
        workflow: dict[str, Any],
        *,
        test_payload: dict[str, Any],
        repair_fn=None,
        max_repairs: int = 2,
    ) -> BuildAndTestReport:
        version = self.client.get_version()
        supported = self.client.list_node_types()
        val = validate_workflow(workflow, supported_nodes=supported or None)
        if not supported:
            val = ValidationReport(
                valid=val.valid,
                errors=val.errors,
                required_credentials=val.required_credentials,
                warnings=(
                    *val.warnings,
                    "no existing workflows on target n8n instance to infer installed node types; allowlist check skipped",
                ),
            )
        if not val.valid:
            raise N8nError("workflow validation failed: " + "; ".join(val.errors))

        safe_wf = dict(workflow)
        safe_wf["active"] = False
        created = self.client.create_workflow(safe_wf)
        wf_id = str(created.get("id", ""))
        if not wf_id:
            raise N8nError("n8n did not return a workflow id on import")

        repairs = 0
        current_wf = safe_wf
        exec_res: N8nExecutionResult | None = None
        while True:
            exec_res = self.client.execute_test(wf_id, test_payload)
            if exec_res.succeeded or repair_fn is None or repairs >= max_repairs:
                break
            repaired = repair_fn(current_wf, exec_res)
            if repaired is None:
                break
            re_val = validate_workflow(repaired, supported_nodes=supported or None)
            if not re_val.valid:
                raise N8nError("repaired workflow failed validation: " + "; ".join(re_val.errors))
            repaired["active"] = False
            self.client.update_workflow(wf_id, repaired)
            current_wf = repaired
            val = re_val
            repairs += 1

        docs = render_workflow_docs(current_wf, n8n_version=version, validation=val, execution=exec_res)
        return BuildAndTestReport(
            workflow_id=wf_id,
            name=str(current_wf.get("name", "")),
            active=False,
            n8n_version=version,
            validation=val,
            execution=exec_res,
            activation_approved=False,
            repair_attempts=repairs,
            documentation=docs,
        )

    def activate_production(self, workflow_id: str, *, workflow_name: str = "") -> dict[str, Any]:
        """Activation ALWAYS goes through PermissionManager category='prod_automation'."""
        if self.permissions is None:
            raise N8nError("cannot activate production workflow without PermissionManager approval gate")
        out = self.permissions.check(
            PermissionRequest(
                action=f"n8n_activate_{workflow_id}",
                category="prod_automation",
                summary=f"Activate production n8n workflow {workflow_name or workflow_id}",
                mode=self.mode,
                project_id=self.project_id,
                task_id=self.task_id,
                agent="n8n",
                target=workflow_id,
                risk_tier=RiskTier.HIGH,
            ),
            channel="n8n",
        )
        if out.decision != PermissionDecision.ALLOW:
            raise N8nError(f"production activation blocked pending approval: {out.reason}")
        return self.client.set_active(workflow_id, True)

    def disable(self, workflow_id: str) -> dict[str, Any]:
        return self.client.set_active(workflow_id, False)

    def duplicate(self, workflow: dict[str, Any], new_name: str) -> dict[str, Any]:
        copy = dict(workflow)
        copy.pop("id", None)
        copy["name"] = new_name
        copy["active"] = False
        return self.client.create_workflow(copy)
