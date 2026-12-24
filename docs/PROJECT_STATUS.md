# SKYDIVE Project Status

**Last updated:** 2026-12-24  
**Branch:** `skydive-mode` (local commits only after `00aa900`; not pushed without explicit approval)  
**Target machine:** Apple Silicon MacBook Air M5, 16 GB unified memory (macOS 14+)

## Milestone Summary (M1–M17)

| Milestone | Status | Commit | Notes |
|---|---|---|---|
| **M1** — Repository Audit & Baseline | **Done** | `985ba4d` | `docs/REPOSITORY_AUDIT.md`, `docs/IMPLEMENTATION_ROADMAP.md` |
| **M2** — Stabilize Branch & Core Contracts | **Done** (Swift pending Mac build) | `640cd78` | Ruff fixes, `custom_instructions` `plain_note()`, Live typed `"stop"`, explicit Drive consent alert, `core/contracts.py`, pytest markers |
| **M3** — Persistent Project State & Memory | **Done** | `63008ae` | SQLite WAL `ProjectStore` & `MemoryStore` (`0700`/`0600`), atomic `save_plan()`, cross-project guards, 6 memory categories, secret rejection |
| **M4** — Objective & Planning Engine | **Done** | `e6dc979` | `src/freefall/planner/` (discovery, objective parsing, extended validation, Kahn topo sort, 300-task summary, templates + fallback backend) |
| **M5** — Orchestrator, Checkpoints & Recovery | **Done** | `e1272a5` | `src/freefall/orchestrator/` (disjoint write-scope parallel batching, pre/post checkpoints, mandatory verification, **Test C** recovery) |
| **M6** — Centralized Permission & Safety | **Done** | `6f8d7a1` | `src/freefall/permissions/` (4 modes, 10 consequential gates, traversal/host/budget/step limits, `KillSwitch`, untrusted framing, **Test D**) |
| **M7** — Advanced Computer-Use & Grounding | **Done** (Swift pending Mac build) | `54e7708` | `src/freefall/computer_use/`, opt-in capability-gated `allow_raw_coords` in Live, `DrawingStore` annotation defaults (`DrawOverlay.swift`) |
| **M8** — Browser & Research Engine | **Done** | `60dd2fa` | `src/freefall/browser/` & `src/freefall/research/` (SSRF/redirect guards, SHA-256 safe downloads, citations, disagreements, HTTP fixture E2E) |
| **M9** — Capability Registry, Router & M5 Guard | **Done** | `c01d3db` | `src/freefall/routing/`, `src/freefall/resources/`, `catalog.Model.to_capabilities()` (vision/locality checks, 16 GB M5 throttling) |
| **M10** — Tool Registry & Specialized Agents | **Done** | `950818b` | `src/freefall/tools/` (least-privilege MCP/tool registry) & `src/freefall/agents/` (11 role specs + `AgentCoordinator`) |
| **M11** — Autonomous Software Dev Engine | **Done** | `71cbbe3` | `src/freefall/dev/` (isolated Git branches, no `shell=True`, blocked `git push`, dep risk check, **Test A** task-manager app) |
| **M12** — n8n Automation Builder | **Done** (mocked API) | `5776aed` | `src/freefall/n8n/` (validation, inactive import, test/repair loop, docs, prod approval gate, **Test B**) |
| **M13** — File, Document & Data Production | **Done** | `535d35b` | `src/freefall/files/` (search, CSV/JSON/HTML, backup/restore, diff, dry-run organize, SHA-256 integrity) |
| **M14** — Voice & Multimodal Controls | **Done** | `e4c39d4` | `src/freefall/live/voice_control.py` (stop/mute/pause/resume/status/approval/correction routed through `PermissionManager`) |
| **M15** — Unified Desktop Control Center | **Done** (Swift pending Mac build) | `b69fe00` | Standalone SwiftUI `ControlCenterView.swift` (objective, mode picker, controls, approvals, tasks, deliverables, logs) |
| **M16** — Observability & Hardening | **Done** | `7902520` | `src/freefall/diagnostics.py` (redacted JSON/Markdown checks for Python, DB permissions, resources, optional n8n) |
| **M17** — Companion Docs & E2E Verification | **Done** | `14248d0` | `docs/ARCHITECTURE.md`, `docs/SECURITY_MODEL.md`, `docs/TESTING.md`, combined 93/93 SKYDIVE suite |
| **Post-M17** — Runtime/CLI Wiring & Core mypy Fixes | **Done** | `6db15a5` + (this commit) | Added `SkydiveRuntime` (`src/freefall/runtime.py`) + CLI commands `project`, `memory`, `skydive doctor`; kept `server/session.py` strictly aligned with `protocol/freefall-protocol.v1.json` (10/10 `test_protocol_spec`, 30/30 `test_server`); fixed mypy errors in `safety/acting.py`, `tasks/__init__.py`, `tasks/routines.py`, `live/agent.py` (0 errors in those 4 files; 888/888 tests passed in targeted regression sweep; 7 modified/added Swift files pass static bracket check) |

## Honest Verification Scope & Remaining External Blockers
- **macOS Swift build & device tests:** Physically impossible on this Linux x86_64 VM (`swiftc` unavailable). Static bracket/string/comment checks passed on all 7 modified/added Swift files. Run `cd app && ./scripts/test.sh && make app` on Apple silicon macOS.
- **Live external services:** Real n8n instances, live OpenAI/Gemini Live audio, live search APIs, and JS-rendering Playwright/CDP browser backends require user credentials and connectivity. Tests A–D run locally (A = real temp Git + `pytest`, B = mocked n8n API, C = real SQLite reopen + mocked probe, D = real `PermissionManager` + `ProjectOrchestrator`).
- **Remaining legacy mypy debt:** 137 baseline errors remain in 28 untouched upstream files (incl. macOS/Windows-only modules like `quartz.py`, `interrupt_win.py`, `displays_win.py`, `windows.py`); all 42 new SKYDIVE source files + 4 fixed core files pass `mypy --follow-imports=silent` with **0 issues**.
- **Unpushed commits:** Local commits `985ba4d` (M1) through HEAD remain local on `skydive-mode`; push requires explicit user approval (`git push fork skydive-mode`).
