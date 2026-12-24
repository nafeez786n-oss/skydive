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
        data = self._request("GET", "/api/v1/workflows?limit=1")
        return str(data.get("n8nVersion", "unknown"))

    def list_node_types(self) -> set[str]:
        data = self._request("GET", "/api/v1/node-types")
        items = data.get("data", data) if isinstance(data, dict) else data
        return {str(item.get("name", "")) for item in items if isinstance(item, dict) and item.get("name")}

    def create_workflow(self, workflow: dict[str, Any]) -> dict[str, Any]:
        safe_wf = dict(workflow)
        safe_wf["active"] = False  # Always import inactive first
        return dict(self._request("POST", "/api/v1/workflows", safe_wf))

    def update_workflow(self, workflow_id: str, workflow: dict[str, Any]) -> dict[str, Any]:
        return dict(self._request("PUT", f"/api/v1/workflows/{workflow_id}", workflow))

    def execute_test(self, workflow_id: str, payload: dict[str, Any]) -> N8nExecutionResult:
        res = self._request("POST", f"/api/v1/workflows/{workflow_id}/run", {"payload": payload})
        return N8nExecutionResult(
            execution_id=str(res.get("executionId", "")),
            workflow_id=workflow_id,
            succeeded=bool(res.get("succeeded", False)),
            status=str(res.get("status", "unknown")),
            logs=tuple(redact(str(line)) for line in res.get("logs", [])),
            error=redact(str(res.get("error", ""))),
            output_data=dict(res.get("data", {})) if isinstance(res.get("data"), dict) else {},
        )

    def set_active(self, workflow_id: str, active: bool) -> dict[str, Any]:
        action = "activate" if active else "deactivate"
        return dict(self._request("POST", f"/api/v1/workflows/{workflow_id}/{action}"))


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
        val = validate_workflow(workflow, supported_nodes=supported)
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
            re_val = validate_workflow(repaired, supported_nodes=supported)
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
