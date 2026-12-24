# SKYDIVE Implementation Roadmap

**Based on:** [`docs/REPOSITORY_AUDIT.md`](REPOSITORY_AUDIT.md) (baseline `skydive-mode` @ `00aa900`)  
**Principle:** Preserve and build on the strongest existing subsystems (`protocol/freefall-protocol.v1.json`, `safety/gate.py`, `safety/egress.py`, `safety/acting.py`, `server/__init__.py` owner HMAC, `Capture.swift` + `SecureFieldMask.swift`, `Executor.swift`, `providers/`, `decide/`, `mcp/`). No destructive rewrites. Every milestone ends with verified tests and explicit approval before pushes, deployments, or production activations.

**Primary target:** Apple Silicon MacBook Air M5, 16 GB unified memory (macOS 14+).

---

## Guiding Constraints

1. **Keep the app usable at every milestone** — additive modules behind clean protocols/ABCs; never break the existing WebSocket `v1` protocol contract.
2. **Memory & thermal discipline (16 GB M5 Air)** — max 1 large local model loaded at a time, bounded concurrency (default 1 heavy task + up to 2 lightweight I/O tasks), release frames/buffers immediately, prefer small/local for light routing and configured cloud models for heavy coding/research.
3. **Security first** — every new tool, agent, browser step, dev command, file operation, and n8n API call routes through the single centralized permission & audit manager. External content (webpages, emails, docs, tool output, model output) is untrusted data.
4. **Honest verification** — distinguish unit/mocked tests from real macOS/API/n8n integration tests. Never claim a capability works without test evidence.
5. **No silent pushing/rebranding** — preserve `freefall` compatibility aliases until a dedicated, approved branding migration.

---

## Dependency-Aware Milestone Sequence

```text
M1 (Audit - DONE)
 └─► M2 (Stabilize & Interfaces)
      ├─► M3 (Persistent Project State & Recovery)
      │    ├─► M4 (Objective Understanding & Planner)
      │    │    └─► M5 (Orchestrator & Checkpoints)
      │    └─► M13 (Searchable Scoped Memory)
      ├─► M6 (Centralized Permissions & Audit)
      └─► M9 (Model Capability Registry & Router + M5 Resource Guard)
                │
                ▼
      M7 (Verified Computer-Use)   M8 (Browser & Research)   M11 (Dev Engine)   M12 (n8n Builder)   M13 (Files & Docs)
                │                          │                       │                   │                   │
                └──────────────────────────┴───────────────────────┴───────────────────┴───────────────────┘
                                                           │
                                                           ▼
                                       M10 (Specialized Agent Coordination)
                                                           │
                                                           ▼
                                    M14 (Voice & Multimodal) + M15 (Desktop Control Center)
                                                           │
                                                           ▼
                                    M16 (Observability, Performance, Security Hardening)
                                                           │
                                                           ▼
                                    M17 (E2E Demo Tests A–D, Packaging, Release Prep)
```

---

## Detailed Milestones

### M1 — Repository Audit & Baseline *(Complete — awaiting user sign-off)*
- **Deliverables:** `docs/REPOSITORY_AUDIT.md`, `docs/IMPLEMENTATION_ROADMAP.md`.
- **Verified baseline:** 7,438 Python tests collected; 2,290 core tests + 147 live/server/schema tests passed; ruff 2 errors (`tests/test_skydive_parity.py`); mypy 138 errors (report-only).

### M2 — Stabilize Existing Branch & Extract Stable Interfaces
- **Fix immediate defects from `00aa900`:**
  - Fix the 2 ruff errors in `tests/test_skydive_parity.py` (`F401`, `B017`).
  - Sanitize `custom_instructions` via `plain_note()` in `session.py` and `live/agent.py`.
  - Check `is_stop()` inside `LiveAgent.feed_text()` before forwarding to the model.
  - Change `AppState.applySkydivePreset()` so it prompts for Drive consent instead of silently setting `driveConsent = true`.
  - Verify Swift build & tests on macOS (`cd app && ./scripts/test.sh`).
- **Modular seams (no behavior change):**
  - Introduce `src/freefall/core/contracts.py` defining Protocols/dataclasses for `Objective`, `ProjectPlan`, `Milestone`, `TaskNode`, `Deliverable`, `VerificationResult`, `PermissionRequest`, `PermissionDecision`, `Checkpoint`, and `ToolSpec` extensions.
  - Separate `docs/` engineering specs cleanly if GitHub Pages is active.
  - Add pytest markers (`fast`, `slow`, `integration`, `macos`) so milestone verification completes in seconds.
- **Exit criteria:** `ruff check .` = 0 errors; `test_protocol_spec.py` green; macOS Swift build/tests verified (or explicitly blocked if run off-Mac).

### M3 — Persistent Project State & Memory Foundation
- **New package:** `src/freefall/projects/` (SQLite WAL mode in `~/.freefall/projects.sqlite`, owner-only `0600`).
- **Schema:** `projects`, `milestones`, `tasks` (with `depends_on` edges, owner agent, acceptance criteria, status, retries), `decisions`, `artifacts` (files/deliverables + checksums), `verifications`, `checkpoints`, `approvals`, `audit_events`.
- **Upgrade memory (`src/freefall/memory/`):** structured separation across user-approved preferences, project knowledge, task history, decisions, reusable procedures, and ephemeral execution state — with search, edit, export, and delete APIs (bridging existing `Memory.swift`).
- **Exit criteria:** CRUD, schema migration, crash/reopen persistence, secret-scrubbing on writes, and concurrency tests pass.

### M4 — Objective Understanding & Planning Engine
- **New package:** `src/freefall/planner/` (separate from the low-level GUI line loop in `brain/loop.py`).
- **Capabilities:**
  - Parse natural-language objective → structured requirements, constraints, deliverables, missing essential questions, and risk tier.
  - Workspace/tool discovery step before planning.
  - Generate DAG of milestones and small verifiable tasks (supports hundreds of subtasks without blowing context window — planners read summarized project state, not raw history).
  - Plan validation (cycle detection, missing dependencies, impossible tools, approval boundaries).
- **Exit criteria:** Tested against multi-stage fixtures (software app, n8n workflow, research report) including cycle/missing-info handling.

### M5 — Orchestrator, Checkpoints & Recovery Engine
- **New package:** `src/freefall/orchestrator/`.
- **Capabilities:**
  - Dependency-aware scheduler with bounded concurrency (resource-aware for 16 GB M5 Air).
  - Safe parallel execution only for tasks with disjoint write scopes / locks.
  - Atomic checkpoint before/after significant tasks.
  - Failure diagnosis + bounded retry with backoff; escalates blockers cleanly.
  - Restart recovery: inspects last verified checkpoint, checks whether external state changed before retrying any side-effecting step (never assumes an interrupted external action succeeded or failed blindly).
- **Exit criteria:** Passes **Test C (interrupted long-running project)** using mocked crashes/restarts with zero duplicate external side effects.

### M6 — Centralized Permission & Safety Manager
- **New package:** `src/freefall/permissions/` (wraps and unifies existing `safety/gate.py`, `safety/egress.py`, `safety/acting.py`).
- **4 Execution Modes:** `Guide`, `Dry Run`, `Supervised`, `Autonomous Project` (bounded workspace, approved tools/hosts, budget/time/step limits).
- **Explicit approval gates** for: sending messages/email, payments, publishing, activating production automations, deleting important files, sharing private files, security changes, production infra/DB changes, public deploys, and out-of-scope credentials.
- **Prompt-injection defense:** strict untrusted-data framing for all web, document, email, repo, and tool outputs; tool outputs can never expand permissions.
- **Emergency stop & unified audit log** shared by voice, GUI, CLI, MCP, and every agent.
- **Exit criteria:** Passes **Test D (permission enforcement)** + prompt-injection test suite across every execution mode and channel.

### M7 — Advanced Computer-Use Intelligence & Grounding
- Evolve `brain/loop.py` + `live/` + `app/Sources/FreefallClient/`:
  - Optional `allow_raw_coords` fast path in Live mode when the model is verified capable (still gated by safety checks).
  - Post-action verification loop (re-observe before retrying; detect unexpected dialogs/focus loss).
  - Persistent on-screen annotations + default text/background colors in `DrawOverlay.swift` / `SettingsView.swift`.
  - macOS real-device verification of `SecureFieldMask.swift` Chromium AX path and `EventPoster.swift` cursor glide.
- **Exit criteria:** FixtureApp end-to-end verification of press/type/dialog-recovery/verification without blind repeated clicks.

### M8 — Authorized Browser & Research Engine
- **New package:** `src/freefall/browser/` + `src/freefall/research/`.
- **Design:** Optional pluggable backend (e.g., evaluate Playwright/CDP or native macOS browser automation before adding any pinned dependency; keep behind a clean `BrowserBackend` protocol).
- **Capabilities:** multi-source search, navigation, extraction, source comparison/disagreement detection, citation log (URL + timestamp + excerpt), authorized file downloads into project workspace, strict untrusted-content isolation.
- **Exit criteria:** Fixture HTTP server E2E tests covering navigation, extraction, citation tracking, and prompt-injection pages.

### M9 — Model Capability Registry, Router & M5 Resource Manager
- **Extend `catalog.py` + new `src/freefall/routing/` and `src/freefall/resources/`.**
- **Capabilities:**
  - Capability profiles (`vision`, `text`, `tools`, `coding`, `context_window`, `local`, `estimated_ram_gb`, `cost_per_1m`).
  - Task-based routing (text-only models never assigned vision steps); configured fallback chains; health checks; cost/token accounting.
  - **M5 16 GB scheduler:** detects unified memory pressure, CPU/thermal headroom, prevents loading >1 large local model concurrently, enforces idle eviction, and degrades gracefully or routes to an explicitly permitted cloud provider.
  - Never claims local execution when a remote provider was used.
- **Exit criteria:** Unit tests for capability enforcement, fallback, local-only enforcement, and memory-cap throttling.

### M10 — Tool Registry & Specialized Agent Coordination
- **New packages:** `src/freefall/tools/` (outbound MCP client + plugin/tool registry with least-privilege scopes) and `src/freefall/agents/`.
- **Roles:** Planner, Research, Browser, Computer-Use, Coding, Testing & Debugging, n8n Automation, File & Document, Data Analysis, Security Review, QA.
- **Contract per agent:** role, allowed tools, input/output schema, token/time/concurrency budget, completion criteria. Coordinates strictly via persistent project state (`M3`) under `Orchestrator` (`M5`).
- **Exit criteria:** Multi-agent coordination tests verifying no conflicting file edits, no duplicate work, and bounded loops.

### M11 — Autonomous Software Development Engine
- **New package:** `src/freefall/dev/`.
- **Capabilities:** workspace/repo inspection, isolated Git branch/worktree creation, diff inspection before applying risky changes, dependency risk evaluation prior to install, code generation/editing, formatter/linter/type-check/test runner, stack-trace diagnosis & repair loop, regression test runs, documentation & packaging, deploy prep (**requires approval** to push/deploy).
- **Exit criteria:** Passes **Test A (complete task-management web app)** end-to-end on a clean temp workspace with real test/build verification output.

### M12 — n8n Autonomous Automation Builder
- **New package:** `src/freefall/n8n/`.
- **Capabilities:**
  - Connect to a real n8n instance via REST API (URL + API key from env/Keychain; never hardcoded or fabricated).
  - Query actual n8n version and installed node definitions/schemas.
  - Design, generate, and validate node configs, expressions, connections, and credential *references* (never fabricate credentials).
  - Import as **inactive/test workflow**, run with safe test payloads, inspect execution logs, repair errors, re-test until acceptance criteria pass.
  - Generate workflow docs & credential checklist; require **explicit approval** before activating production workflows.
  - Support updating, duplicating, monitoring, troubleshooting, and disabling existing workflows.
- **Exit criteria:** Passes **Test B** against mocked n8n API schema/execution fixtures + documented real-instance integration test procedure.

### M13 — File, Document & Data Production Engine
- **New package:** `src/freefall/files/`.
- **Capabilities:** authorized workspace search & indexing, supported document reading/writing (Markdown, JSON, CSV, HTML, plus optional evaluated libs for XLSX/DOCX/PPTX/PDF), rule-based organization with dry-run preview and pre-modification backups, version diffing, deliverable integrity checks (existence + checksum).
- **Exit criteria:** Round-trip read/write/organize/backup/restore/integrity tests.

### M14 — Voice & Multimodal Improvements
- Preserve existing push-to-talk, local ONNX STT, and Live voice.
- Add Live mic mute toggle in macOS popover, `⌘D` voice ↔ text focus switch, mid-task status/correction/approval/cancel commands over voice (routed through the **exact same** `M6` permission gate — never bypassing confirmations).
- Validate OpenAI Realtime live path when credentials are available.
- **Exit criteria:** Voice stop/interrupt/approval/mute tests + multimodal attachment context tests.

### M15 — Unified Desktop Control Center (macOS SwiftUI)
- Expand `app/Sources/FreefallApp/` (keeping the lightweight menu-bar popover intact):
  - Objective input & active project dashboard.
  - Milestone/task DAG timeline, agent assignments, tool/app activity.
  - Approvals queue, logs/errors, checkpoint & recovery controls.
  - Settings UI for `custom_instructions`, `live_budget_usd`, `Model speed`, persistent annotations & colors, model/provider health, memory inspector/editor/export, and M5 resource gauges.
  - Prominent Pause / Resume / Cancel / Emergency Stop controls.
- **Exit criteria:** Swift unit tests + macOS build & visual QA check (`cd app && ./scripts/test.sh && make app`).

### M16 — Observability, Performance & Security Hardening
- Link every action in `telemetry.py` / SQLite `audit_events` with `project_id`, `task_id`, `agent`, `tool`, `permission_decision`, `input/output summary` (scrubbed), `verification_result`, `error/recovery`, `timestamp`, and `checkpoint_id`.
- Add diagnostic health checks (`freefall doctor` extensions for n8n, browser, memory headroom, projects DB).
- Drive `mypy` error count down from 138 toward 0; enable CI gates on `skydive-mode`; keep `gitleaks`, `pip-audit`, `cargo-deny`, and prompt-injection tests green.
- **Exit criteria:** Full regression suite green, security checklist passed, memory benchmarks recorded on Apple Silicon 16 GB.

### M17 — End-to-End Demonstrations, Documentation & Release Prep
- Run and record honest evidence for **Test A** (software project), **Test B** (n8n automation), **Test C** (interrupted recovery), and **Test D** (permission enforcement).
- Maintain companion docs: `docs/ARCHITECTURE.md`, `docs/SECURITY_MODEL.md`, `docs/TESTING.md`, `docs/PROJECT_STATUS.md`.
- Prepare optional rebranding (`freefall` → `skydive`) only with explicit approval, plus signed macOS packaging checklist.

---

## Immediate Next Step (Awaiting Approval)

Phase 1 (Audit & Roadmap) is complete. **Recommended next step:** Approve **M2 — Stabilize Existing Branch & Extract Stable Interfaces** (fixing the 2 ruff errors, sanitizing `custom_instructions`, adding `is_stop()` in `feed_text()`, making `applySkydivePreset()` ask before enabling Drive consent, adding `core/contracts.py`, and setting up fast/slow pytest markers).
