# SKYDIVE Project Status

**Last updated:** 2026-12-24  
**Branch:** `skydive-mode` (local; not pushed to remote without approval)  
**Target machine:** Apple Silicon MacBook Air M5, 16 GB unified memory (macOS 14+)

## Milestone Summary

| Milestone | Status | Notes |
|---|---|---|
| **M1** — Repository Audit & Baseline | **Done** (`985ba4d`) | `docs/REPOSITORY_AUDIT.md`, `docs/IMPLEMENTATION_ROADMAP.md` committed locally |
| **M2** — Stabilize Existing Branch & Core Contracts | **Done** (Swift pending Mac build) | Fixed ruff F401/B017 + masked `load_config` bug in `test_skydive_parity.py`, sanitized `custom_instructions` with `plain_note()`, handled typed `"stop"` in Live `feed_text()`, required explicit Drive consent in `applySkydivePreset()`, added `src/freefall/core/contracts.py` + `validate_plan_dag()`, added pytest markers. `ruff check src/ tests/` clean; 156/156 targeted Python tests passed. |
| **M3** — Persistent Project State & Memory Foundation | **Done** (`63008ae`) | Added SQLite WAL `ProjectStore` (`src/freefall/projects/`) and `MemoryStore` (`src/freefall/memory/`) with 0700/0600 permissions, secret/typed-value scrubbing, atomic `save_plan()` DAG validation & idempotent decision upserts, cross-project ID collision guard, 6 memory categories, and secret rejection. `ruff check`/`format --check` clean; 0 mypy issues in M3 modules; 18/18 tests passed (`test_projects_and_memory`, `test_contracts`, `test_sources_compile`). |
| **M4** — Objective Understanding & Planning Engine | **Done** (`e6dc979`) | Added `src/freefall/planner/` (`discovery`, `objective`, `validator`, `engine`): read-only workspace/stack discovery (skips `.env`/keys & heavy dirs), sanitized objective parsing (`plain_note` + `redact`), risk tier & missing-question detection, extended DAG/approval/tool validation, Kahn topological sort, bounded 300-task context summarizer, pluggable `PlannerBackend` with safe fallback, and deterministic templates for software, n8n, research, workspace, diagnose, and general goals. `ruff check`/`format` clean; `mypy --follow-imports=silent` 0 issues; 30/30 tests passed. |
| **M5** — Orchestrator, Checkpoints & Recovery | **Done** (`e1272a5`) | Added `src/freefall/orchestrator/` (`scopes`, `recovery`, `engine`) + `ProjectStore.latest_checkpoint(task_id=...)` & `latest_approval()`: disjoint write-scope parallel batching (read-only agents vs exclusive `*`), pre/post checkpoints, mandatory verification gate, bounded retries with backoff, no blind retry after external side effects, approval pause/resume/deny, pause/cancel signals, and **Test C** crash/reopen recovery via `ExternalStateProbe` (zero duplicate side effects). `ruff check`/`format` clean; `mypy --follow-imports=silent` 0 issues; 38/38 tests passed. |
| **M6** — Centralized Permission & Safety Manager | **Done** (`6f8d7a1`) | Added `src/freefall/permissions/` (`policy`, `untrusted`, `manager`): 4-mode enforcement (`Guide`, `Dry Run`, `Supervised`, `Autonomous Project`), 10 consequential categories always gated by explicit human approval, symlink-safe workspace containment, tool/host allowlists, atomic step/budget/runtime limits, `KillSwitch` emergency stop, `safety.egress`/`safety.acting` delegation, prompt-injection detection + fence-safe `wrap_untrusted()`, scrubbed unified audit log, M5 `as_approval_gate()` adapter, and **Test D** passing. `ruff check`/`format` clean; `mypy --follow-imports=silent` 0 issues; 45/45 tests passed. |
| **M7** — Advanced Computer-Use & Grounding | **Done** (`54e7708`, Swift pending Mac build) | Added `src/freefall/computer_use/` (`perception`, `verifier`): AX-first semantic element grounding, unexpected/protected dialog detection (halts on auth/CAPTCHA/Keychain), focus-loss detection, bounded post-action re-observe verification via `PermissionManager`; added opt-in `allow_raw_coords` (in `CWD_CONFIG_UNTRUSTED`) gated by backend capability in `LiveAgent._resolve_line()` and wired in `session.py`; added `persistAnnotations`, `defaultTextColor`, `defaultBackgroundColor` to `DrawingStore` (`DrawOverlay.swift`, uncompiled on Linux). `ruff check`/`format` clean; `mypy --follow-imports=silent` 0 issues; 157/157 targeted Python tests passed. |
| **M8** — Browser & Research Engine | **Done** | Added `src/freefall/browser/` (`StdlibBrowserBackend`, `BrowserBackend`) and `src/freefall/research/` (`ResearchEngine`, citations, disagreement detection, Markdown report): `http`/`https`-only scheme check, SSRF/private-IP guard, per-hop redirect `Location` validation (caught & fixed urllib `file://` redirect bypass), host allowlist + workspace-contained SHA-256 downloads via `PermissionManager`, filename sanitization, overwrite refusal, and fence-safe untrusted framing (`wrap_untrusted()`). `ruff check`/`format` clean; `mypy --follow-imports=silent` 0 issues; 56/56 tests passed (incl. real `ThreadingHTTPServer` E2E tests). |
| **M9** — Model Capability Registry, Router & M5 Resource Guard | Pending | Next milestone |
| **M10** — Tool Registry & Specialized Agents | Pending | |
| **M11** — Autonomous Software Development Engine | Pending | |
| **M12** — n8n Autonomous Automation Builder | Pending | |
| **M13** — File, Document & Data Production | Pending | |
| **M14** — Voice & Multimodal Improvements | Pending | |
| **M15** — Unified Desktop Control Center | Pending | |
| **M16** — Observability, Performance & Security Hardening | Pending | |
| **M17** — End-to-End Demo Tests A–D & Release Prep | Pending | |

## Unverified on This VM (Linux x86_64)
- **macOS Swift app (`app/`)**: `swiftc` is unavailable here. Run `cd app && ./scripts/test.sh` and `make app` on macOS Apple silicon to verify Swift edits from `00aa900` and M2.
- **Real cloud APIs / Live audio / n8n / browser**: Not yet tested with live credentials/services.
