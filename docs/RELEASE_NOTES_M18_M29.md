# SKYDIVE Release Notes — Milestones M18–M29

Branch: `skydive-mode` (no merge into `main`; no unapproved push).

## Highlights
- **M18 — Unified Runtime & Gateway:** Auto-registered 16 real built-in tools & 11 real agent handlers in `SkydiveRuntime`, added `run_project`/`pause`/`resume`/`cancel`/`recover`/`control_center_snapshot`, CLI `project run|recover`, and loopback Bearer-token `SkydiveGateway` (with `check_same_thread=False` SQLite fix caught by tests).
- **M19 — AI Brain & Model Intelligence:** Added `discover_ollama_models()`, `discover_openai_compatible_models()`, `OllamaPlannerBackend` (clearly labeled fallback on outage), and `replan_project()` preserving `DONE` tasks.
- **M20 — Agent Workforce:** Added `HandoffArtifact`, `DelegationError` circular-delegation & depth guards, and per-agent timeout enforcement on `AgentCoordinator`.
- **M21 — Universal Tools & Workflows:** Added JSON-schema `validate_tool_args()`, `dry_run`, timeout, cancellation, and reusable `WorkflowRunner` (`WorkflowDefinition`, conditions, retries, approval gates).
- **M22 — Computer Control:** Added `ComputerControlBridge` registering `ui_observe`/`ui_click`/`ui_type`/`ui_press`/`ui_verify` with an action timeline and honest `os_permission_status()`.
- **M23 — Dev Intelligence:** Added AST/JS `build_code_index()`, `dependency_map()`, `scan_diff_for_secrets()`, and non-destructive `safe_rollback_branch()`.
- **M24 — n8n v1 API Alignment:** Aligned `StdlibN8nClient` with standard n8n Public API v1 (`/api/v1/workflows`, `/api/v1/executions`, `/webhook-test/`, `/activate`, `/deactivate`), added `export_workflow_backup()`, and tested against a loopback v1 fixture.
- **M25 — Research & Evidence:** Added `extract_document_text()` (honest PDF note), `classify_citation_confidence()`, and `min_delay_s` rate limiting in `ResearchEngine`.
- **M26 — Memory & Knowledge:** Added `add_deduped()` with provenance (`src:...`) & expiry (`exp:...`), `purge_expired()`, strictly isolated `summarize_project_memory()`, and `evaluate_retrieval()`.
- **M27 — Safety & Recovery Hardening:** Added `canonical_action_digest()`, `verify_approval_binding()` (prevents parameter swaps & agent self-approval), `fail_closed_check()`, and `IdempotencyLedger`.
- **M28 — Desktop Control Center:** Added authenticated loopback `SkydiveGatewayClient.swift` + `ControlCenterHostView` and mounted `"Control Center…"` in `app/Sources/FreefallApp/main.swift` (static checks passed; **compile pending on macOS**).
- **M29 — Acceptance & Release Proof:** Added `tests/test_m29_acceptance.py` and `docs/CAPABILITY_MATRIX.md`.

## Setup & Verification on macOS
```bash
# Python
uv venv .venv && uv pip install --python .venv/bin/python -e ".[dev]"
.venv/bin/python -m freefall skydive doctor

# macOS Swift app (required to verify M2, M7, M15, M28 Swift edits)
cd app && ./scripts/test.sh && make app
```

## Optional Real Services
- **Ollama (local models):** Install Ollama and pull a model (e.g. `ollama pull qwen2.5-coder:7b`).
- **n8n (real instance):** Set `N8N_BASE_URL` and `N8N_API_KEY` in env/Keychain; run `.venv/bin/python -m freefall skydive doctor --n8n-url "$N8N_BASE_URL"`.
- **Rollback:** Check out previous checkpoint commit on a new branch (`git checkout -b rollback-<sha> <sha>`).
