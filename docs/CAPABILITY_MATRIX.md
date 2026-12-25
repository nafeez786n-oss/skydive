# SKYDIVE Capability Matrix (HEAD post-M29)

Honest classification of what SKYDIVE supports, what needs setup/approval, what is experimental, and what is not supported or not verified in this Linux VM.

| Capability | Status | Notes / Verification |
|---|---|---|
| Unified runtime (`SkydiveRuntime`) + CLI (`project`, `memory`, `skydive doctor`) | **Supported** | Tested in `test_m18_runtime_integration.py`, `test_runtime_and_cli.py`, `test_m29_acceptance.py` |
| Authenticated loopback RPC gateway (`SkydiveGateway`) | **Supported** | Bearer-token `hmac.compare_digest` auth, non-loopback bind refused, 401/200 tested |
| Persistent SQLite WAL project & memory stores (`0700`/`0600`) | **Supported** | Dedup, provenance, TTL expiry, strict cross-project isolation, retrieval eval tested |
| DAG planning, write-scope batching, checkpoints & crash recovery | **Supported** | Tested across DB reopen; refuses blind retry of unverified side effects |
| Fail-closed 4-mode permission manager, param-bound approvals, idempotency | **Supported** | Tested across Guide/Dry Run/Supervised/Autonomous Project + prompt-injection tests |
| Built-in tool registry (16 tools) + 11 agent handlers + reusable `WorkflowRunner` | **Supported** | Schema validation, dry-run, timeout, cancel, handoff artifacts, cycle/depth guards tested |
| Software development engine (`DevEngine` + code index + secret scan + safe rollback) | **Supported** | Isolated Git branches, `shell=False`, blocked `git push`, real `pytest` runs tested |
| Local Ollama discovery & `OllamaPlannerBackend` | **Requires Setup** | Tested against loopback HTTP fixture server; **live Ollama daemon NOT RUN** (`ollama` absent on VM) |
| Authorized browser & research engine | **Supported (HTTP)** | SSRF/redirect guards, SHA-256 downloads, citations, rate limit, conflict labels tested on loopback fixture. JS rendering (Playwright/CDP) and live search APIs **not configured** |
| PDF text extraction | **Not Supported (stdlib)** | Returns honest note asking for an optional PDF parser package |
| n8n Public API v1 builder/validator/backup | **Requires Setup & Approval** | Standard v1 endpoints verified against loopback fixture; **live n8n instance NOT RUN** (`N8N_BASE_URL`/`N8N_API_KEY` unset). Prod activation always approval-gated |
| Voice command safety router (`VoiceController`) | **Supported (logic)** | Stop/mute/pause/resume/status/approval/correction routed through `PermissionManager` |
| Computer-use perception, verification & `ComputerControlBridge` | **Experimental / Needs macOS** | Logic tested on fixture backend; real macOS Screen Recording/Accessibility/Automation requires Mac |
| macOS SwiftUI `ControlCenterView` & `SkydiveGatewayClient` | **Pending Mac Build** | Static bracket/string/comment checks passed; **`swiftc` unavailable on Linux VM — compile/test on macOS** |
| Legacy `protocol/freefall-protocol.v1.json` WebSocket server & MCP | **Supported** | Preserved untouched (`10/10 test_protocol_spec`, `30/30 test_server`) |
