# SKYDIVE Repository Audit (Phase 1 Baseline)

**Audit date:** 2026-12-24  
**Repository:** `https://github.com/nafeez786n-oss/skydive` (fork of `walidboulanouar/freefall` v0.3.0)  
**Branch / HEAD:** `skydive-mode` @ `00aa900` (base commit `9c4912d`)  
**Audit environment:** Linux x86_64 VM (Python 3.12.16, `pytest 9.2.0`, `ruff`, `mypy`, `rustc 1.100.0`; **no `swiftc` / no macOS**)  
**Target machine:** Apple Silicon MacBook Air M5, 16 GB unified memory (macOS 14+)

> **Note on `docs/`:** The `docs/` directory currently hosts the static GitHub Pages site (`freefall.run`, `.nojekyll`, `index.html`, SEO landing pages). Engineering documents added here live alongside the static site and do not modify it. Consider moving marketing pages or engineering specs into separate subdirectories (`docs/site/` or `docs/engineering/`) in Milestone 2 if GitHub Pages is enabled on this fork.

---

## 1. Repository Size & Layout

| Area | Files | Lines | Role |
|---|---:|---:|---|
| `src/freefall/` | 108 `.py` | 31,559 | Python brain: planner loop, safety gate, providers, deciders, Live voice/screen agent, MCP server, CLI, local SQLite task store |
| `tests/` | 245 `.py` | 47,748 | Offline unit/integration/parity/safety tests for the Python brain |
| `app/Sources/` | 102 `.swift` | 25,351 | Native macOS SwiftUI + AppKit client (`FreefallCore`, `FreefallClient`, `FreefallApp`, `freefall-client`, `FixtureApp`) |
| `app/Tests/` | 92 `.swift` | 12,819 | Offline Swift tests (protocol, mapping, AX, capture masking, companion, onboarding, settings) |
| `clients/` | 85 `.rs` | 33,830 | Rust workspace: Windows & Linux preview clients (`core`, `protocol`, `windows`, `linux`) + early Rust brain port (`brain/pycompat`, `brain/gate`, `brain/lines`) |
| `scripts/` | 17 | 6,101 | Build/packaging/benchmark/CI gate scripts |
| `protocol/` | 2 | — | `freefall-protocol.v1.json` (JSON Schema 2020-12 contract shared by Python, Swift, and Rust) |

### Largest Production Files (Complexity Hotspots)

| Lines | File | Notes |
|---:|---|---|
| 3,225 | `src/freefall/brain/loop.py` | Monolithic planner loop, focus tracking, global shortcuts, streaming guard, confirmation orchestration |
| 2,897 | `src/freefall/safety/gate.py` | Strong deny/always-ask/risk/fast-path safety gate, but large regex-heavy single module |
| 1,956 | `src/freefall/cli.py` | 8+ CLI commands (`run`, `doctor`, `models`, `replay`, `bench`, `serve`, `speech-model`, `mcp`, `notes`) |
| 1,854 | `src/freefall/server/session.py` | Single session class handling WS events, instant commands, routines, Live, planner dispatch, AX, memory, guard |
| 1,732 | `app/Sources/FreefallApp/AppState.swift` | Monolithic SwiftUI ObservableObject combining settings, auth, brain spawning, mic, Live, disclosure, updates |
| 1,429 | `app/Sources/FreefallClient/ClientSession.swift` | WebSocket client, capture lifecycle, input tap, executor queue, draw dispatch, confirmations, speech |
| 1,136 | `app/Sources/FreefallClient/Executor.swift` | AX + `CGEventPostToPid` + HID execution, click-stack occlusion check, session chord guard |
| 1,006 | `app/Sources/FreefallClient/SecureFieldMask.swift` | Focus/password field redaction including Chromium accessibility traversal |
| 962 | `src/freefall/providers/chatgpt.py` | Codex CLI bridge adapter |
| 880 | `src/freefall/live/agent.py` | Realtime voice/screen loop, barge-in, tool resolution, draw, delegation, budget guardrails |

---

## 2. Current Architecture & Execution Flow

The repository is a **single-brain, multi-client monorepo** communicating over loopback WebSocket (`ws://127.0.0.1:8765/v1/session`) using the versioned schema in `protocol/freefall-protocol.v1.json`:

1. **Client (`Freefall.app` on macOS, Rust binaries on Windows/Linux):**
   - Captures screen frames via ScreenCaptureKit (`Capture.swift`), change-gated and downscaled (JPEG, `maxEdge = 1280`, `maxFPS = 4`), redacting focused/visible password fields (`SecureFieldMask.swift`) and desktop password-manager windows (`PasswordManagers.swift`).
   - Streams binary media frames (`>BdI` header: kind `1` = JPEG frame, `2` = PCM16 24 kHz mic audio in, `3` = PCM16 24 kHz voice out).
   - Authenticates to an app-spawned brain using HMAC-SHA256 challenge/response (`FREEFALL_OWNER_TOKEN`, `owner_nonce`, `owner_proof`); token is popped from env and never crosses the wire.
   - Executes commands in one of 4 modes: `dry-run`, `background` (AX + `CGEventPostToPid`, pointer untouched), `drive` (HID `CGEventPost` with takeover tap), or `guide` (overlay annotations only; client refuses acting commands).
   - Draws click-through annotations/cards via `DrawOverlay.swift` / `DrawLayer.swift` and renders the companion overlay (`BuddyModel` / `Overlay.swift`).
2. **Brain (`src/freefall/`):**
   - `server/__init__.py` (`Hub`) accepts `/v1/session` and exposes an owner-only local control channel (Unix socket `0700` on POSIX, authenticated loopback TCP on Windows).
   - `server/session.py` (`Session`) routes input:
     - **Instant grammar** (`instant.py`): zero-model local commands (`scroll`, `next tab`, `zoom`, `open`, `click`, `type`, `again`).
     - **Routine replay** (`server/routines.py`, `tasks/routines.py`): replays recorded AX-element-only steps through the full safety gate.
     - **Planner loop** (`brain/loop.py`): streams one command line at a time from a vision LLM (`providers/`), checks each line with `safety/gate.py` + `decide/` (typed decider), dispatches immediately while streaming continues, then waits for screen change/AX read-back.
     - **Live mode** (`live/agent.py`): persistent WS to `gemini-live`, `gemini-duplex` (`interactions.py`), or `openai-realtime`. Uses `Resolver` (AX tree → grounding model) and shares the same `Session.live_act` safety gate.
   - **MCP server** (`mcp/__init__.py`): exposes 9 tools (`observe`, `run_task`, `task_status`, `tasks`, `act`, `point`, `decide`, `stop`, `set_mode`) over stdio or token-authenticated loopback HTTP (`127.0.0.1`).
   - **Persistence today:**
     - `tasks/__init__.py`: SQLite (`tasks`, `notes`, `history` tables) — linear task list with `active | queued | done`, **no milestones, dependencies, DAG, acceptance criteria, checkpoints, or deliverables**.
     - `app/Sources/FreefallCore/Memory.swift`: `~/.freefall/memory.json` (max 12 tasks + 12 stated preferences, 200 chars each, no search/edit/export UI beyond view/clear).
     - `app_notes.py`: `~/.freefall/app-notes.json` (max 10 apps, 5 notes/app, 200 chars/note).
     - `telemetry.py`: local JSONL event/timing logs (`runs/*.jsonl`, owner-only `0600`), scrubbed via `typed_text.py`.

### Provider & Decider Support (Verified in Code)
- **Providers (`src/freefall/providers/`):** `openai` (Responses API), `openai-realtime`, `anthropic`, `gemini`, `gemini-live`, `gemini-computer-use`, `openrouter`, `deepseek`, `vercel`, `openai-compatible` / `ollama` / `lmstudio` / `vllm`, `chatgpt` / `codex` (Codex CLI bridge), `fake`. (No vendor SDKs; raw `httpx`/`websockets` with exact pinned versions in `pyproject.toml`.)
- **Deciders (`src/freefall/decide/`):** `local` (offline heuristic), `openai` (Decisions API), `gemini-decision` (`gemini-decision-2`), `structured:<provider>`, `jev` (TypeSafe / OpenRouter), `nemotron` (local text-only), `fake`.
- **Voice (`src/freefall/audio/`):** `openai:gpt-4o-mini-transcribe`, `deepseek:asr`, `gemini`, `whisper-local` (loopback only), and local ONNX models (`parakeet:v3`, `canary:180m-flash`, `whisper:small`, `whisper:turbo`). Optional `sounddevice` live mic.
- **Catalog (`src/freefall/catalog.py`):** Fetches public model lists from `openrouter` and `vercel` only (vision + tools flags, context length, 24h cache, committed `tested_models.json`).

---

## 3. Baseline Verification Results

| Check | Command | Result |
|---|---|---|
| **Python test collection** | `.venv/bin/pytest --collect-only -q -o addopts=""` | **7,438 tests collected** across 245 files |
| **Core subsystem slice** | 15 test files (`test_brain`, `test_gate_fast_path`, `test_gate_always_ask`, `test_safety_tasks_capture`, `test_mcp_*`, `test_routines*`, `test_providers*`, `test_local_decider`, `test_instant`, `test_draw`, `test_skydive_parity`) | **2,290 passed, 0 failed** |
| **Live / server / schema slice** | `test_live`, `test_live_duplex`, `test_live_late_disconnect_1374`, `test_protocol_spec`, `test_server`, `test_sources_compile` | **147 passed, 0 failed** |
| **Full coverage run** | `coverage run -m pytest` | **Timed out at 10 min (36%): 2,774 passed, 4 skipped, 0 failed, 0 errors** (slowed by coverage instrumentation; needs uninstrumented CI-style run or `-n` / split) |
| **Ruff lint** | `ruff check src/ tests/` | **2 errors**, both in `tests/test_skydive_parity.py` (unused `Frame` import `F401`; blind `pytest.raises(Exception)` `B017`). Rest of repo is clean. |
| **Mypy (report-only in CI)** | `mypy --python-executable .venv/bin/python` | **138 errors in 34 files** (108 source files checked) |
| **Rust toolchain** | `rustc --version` / `cargo --version` | `1.100.0` (CI pins `1.98.1` — mismatch; not compiled/tested in this audit) |
| **Rust gate parity debt** | `clients/brain/gate/tests/pending_rust.json` | Empty (`rules: []`, `texts: []`) — Rust gate is currently in parity with Python |
| **Swift build & tests** | `app/scripts/test.sh` | **Not run** (`swiftc` unavailable on Linux VM). **Commit `00aa900` Swift edits are uncompiled/unverified.** |

### Toolchain & Compatibility Notes
- `pyproject.toml`: `requires-python = ">=3.11"`, exact pinned dependencies, `local-stt` extra restricted to `python_version >= '3.12' and < '3.14'`.
- `app/Package.swift`: `swift-tools-version: 6.0`, **all targets compiled with `.swiftLanguageMode(.v5)`**, deployment target `.macOS(.v14)` (Apple silicon only; Intel Macs unsupported due to `cryptography>=49`).
- `clients/Cargo.toml`: `edition = "2024"`, `resolver = "3"`, `rust-version = "1.85"`, exact `=x.y.z` pins.
- `src/freefall/update_keys.json`: `"keys": []` (signed auto-updates intentionally disabled until a release signing key is published).
- GitHub Actions CI (`.github/workflows/ci.yml`): strong supply-chain hygiene (pinned SHAs, `gitleaks`, `pip-audit`, `cargo-deny`, `actionlint`, `zizmor`, leak scan, dependency review, matrix for macOS/Ubuntu/Windows). Note: CI triggers on `main` and PRs, not `skydive-mode`.

---

## 4. Strengths to Preserve

These are high-value foundations — **do not rewrite or weaken them**:

1. **Contract-first protocol (`protocol/freefall-protocol.v1.json`)** validated across Python, Swift, and Rust tests.
2. **Defense-in-depth safety stack (`safety/gate.py`, `safety/egress.py`, `safety/acting.py`)** including hard deny rules, always-ask quit/close/send/delete/pay/credential checks, OS-level single-agent lock, `CWD_CONFIG_UNTRUSTED` protection against malicious repo configs, and `typed_text.py` secret scrubbing.
3. **Owner-proof session authentication (`server/__init__.py`)** using per-session nonce HMAC-SHA256.
4. **macOS Privacy & AX execution (`Capture.swift`, `SecureFieldMask.swift`, `Executor.swift`)** with Private mode window-bound capture, password-manager blackouts, AX-first background input, and click-stack occlusion detection.
5. **Model-agnostic HTTP/WS adapters (`providers/`, `decide/`)** with zero vendor SDK bloat, loopback safety checks (`_is_loopback`), and key redaction (`redact.py`).
6. **Offline-first test culture** (7,438 Python tests + 92 Swift test files + Rust fake backends).
7. **Working MCP server (`mcp/__init__.py`)** with Bearer auth on loopback HTTP.

---

## 5. Working vs. Incomplete vs. Bugs & Risks Found

### Working (Verified in Code / Tests)
- Multi-provider streaming planner (`brain/loop.py`) with line-by-line execution and `stream_guard.py`.
- Typed decider framework (`openai`, `gemini-decision`, `structured`, `jev`, `nemotron`, `local`).
- Instant zero-model command grammar (`instant.py`) and safe URL/mailto validation (`open_links.py`).
- Safety gate, egress allowlist, acting lock, and owner-token handshake.
- Recorded AX-only routines (`tasks/routines.py`, `server/routines.py`).
- Overlay drawing grammar (`draw.py` + `DrawOverlay.swift` / `DrawLayer.swift`).
- Local JSONL telemetry & `freefall replay` timing tables (`telemetry.py`).
- Offline Live mode loop (`live/agent.py`), now with unified `feed_text()`, duplex delegate `say()` fallback, session-clock helper, `custom_instructions`, and `live_budget_usd` (tested in `tests/test_skydive_parity.py`).

### Incomplete / Preview / Caveats
- **OpenAI Realtime Live backend (`live/openai.py`)**: README explicitly states it has **not been run against the live API yet**; still sends rolling still JPEGs (`max_fps = 0.5`, `keep_images = 2`).
- **Gemini Live duplex (`live/interactions.py`)**: no mid-session text turns; slow actions; free tier rate limits.
- **Chromium password-field redaction (`SecureFieldMask.swift`)**: `SECURITY.md` notes the browser AX tree path has **not been verified on a real Mac** (best effort).
- **Windows/Linux Rust clients**: preview status; no overlay drawing support (`x-todo` in protocol schema); Wayland password-manager blackout unsupported.
- **Auto-update**: disabled (`update_keys.json` has `"keys": []`).
- **Mypy type safety**: 138 unresolved errors in `src/` (report-only).
- **Real model benchmarks (`BENCHMARKS.md`)**: only 3 planners partially measured (`gpt-6-luna`, `claude-haiku-5.5`, `gemini-3.1-flash-lite`); Anthropic, Gemini direct, ChatGPT, and Ollama unmeasured.
- **macOS Swift changes from `00aa900`**: uncompiled/unverified on macOS (`swiftc` missing on Linux).

### Concrete Bugs & Security Issues Identified
1. **Lint failures in `tests/test_skydive_parity.py`** (introduced in `00aa900`): unused import `Frame` (`F401`) and blind `pytest.raises(Exception)` (`B017`).
2. **Unsanitized `custom_instructions` injection path** (introduced in `00aa900`): `session.py:1053-1054` and `live/agent.py:320-323` insert `custom_instructions` verbatim without `plain_note()` / prompt-marker stripping (unlike `app_notes.py`).
3. **`applySkydivePreset()` silently enables `driveConsent = true`** (`app/Sources/FreefallApp/AppState.swift:224-236`): bypasses explicit user consent UX for HID takeover mode. Should prompt/confirm before enabling Drive consent.
4. **Typed `"stop"` in Live `feed_text()`** (`src/freefall/live/agent.py:367-379`): bypasses `is_stop()` handling (unlike spoken transcripts in duplex mode), sending `"stop"` to the model instead of halting immediately.
5. **No Settings UI for `custom_instructions` or `live_budget_usd`**: currently config-file only.
6. **Live raw-coordinate restriction**: `live/agent.py:128` (`RAW_TOLERANCE_PX = 16`) blocks direct coordinates without a prior `find` call, adding latency/round-trips.
7. **Live frame cadence & visual model gap**: `max_fps` is 0.5–1.0 fps (0.33 fps idle), JPEG-only — not continuous video-token inference.
8. **Global `Draw` defaults**: annotations fade unless the model emits `keep`; no user UI for default annotation colors/persistence.
9. **Mixed branding**: repo is named `skydive`, while code, CLI (`freefall`), bundle (`Freefall.app`), data dir (`~/.freefall`), env vars (`FREEFALL_*`), and protocol (`urn:freefall:protocol:v1`) are still branded `freefall`.

---

## 6. Missing Blueprint Subsystems (Gap Assessment)

| Blueprint Subsystem | Current State | Gap Severity |
|---|---|---|
| **Core Objective Intelligence** | Single-turn/short-horizon task string only | **Missing** |
| **Planner (Milestones, DAG, Acceptance Criteria)** | `Brain` loop plans ≤ 6 commands per turn (`max_turns` default 6) | **Missing** |
| **Orchestrator (Dependencies, Parallelism, Retries)** | Single-turn lock (`turn_busy()`, `acting.lock`); one task at a time | **Missing** |
| **Persistent Project State & Recovery Engine** | Flat SQLite `tasks`/`notes`/`history`; no checkpoints, no crash recovery, no external-state re-verification | **Missing** |
| **Autonomous Software Development Engine** | None (no repo workspace manager, diff preview, lint/test/debug loop, isolated branch/worktree runner) | **Missing** |
| **Browser & Research Engine** | None (`open_links.py` only validates URLs for `open`) | **Missing** |
| **n8n Autonomous Automation Builder** | None (0 references in repo) | **Missing** |
| **Specialized Multi-Agent System** | None (only planner + decider + optional Live delegator) | **Missing** |
| **Searchable Memory System** | 12 tasks + 12 preferences in `memory.json`, no search/edit/export/project scoping | **Partial** |
| **Model Capability Registry & Intelligent Router** | `catalog.py` checks `vision`/`tools`/`context` for OpenRouter/Vercel only; no task-based router, fallbacks, or local M5 memory checks | **Partial** |
| **Resource Monitoring (M5 16 GB Air)** | None (no RAM/CPU/thermal/concurrency scheduler) | **Missing** |
| **File & Document Intelligence** | None (no document parser, report/spreadsheet/presentation builder, rule-based organizer, backup/restore) | **Missing** |
| **Unified Tool & Integration Registry** | Hardcoded provider/decider registries + MCP server (inbound only, no outbound MCP client/plugin registry) | **Partial** |
| **Desktop Control Center** | Menu-bar popover (360px) + Settings + History; no project dashboard, DAG timeline, agent monitor, approvals queue, checkpoint/recovery UI, or resource gauges | **Partial** |
| **Centralized Permission Manager (4 modes)** | Strong safety gate for GUI/shell actions; lacks project-scoped workspace/network/credential grants and `Autonomous Project` bounded mode | **Partial** |
| **Observability (Full Audit Trail)** | Timing JSONL (`runs/*.jsonl`); lacks objective/task/agent/tool/permission/verification linked audit records | **Partial** |

---

## 7. Key Architectural Risks

1. **Monolith drift**: `brain/loop.py` (3.2k lines), `safety/gate.py` (2.9k lines), `server/session.py` (1.8k lines), and `AppState.swift` (1.7k lines) make multi-subsystem evolution risky without extracting clean interfaces first.
2. **Untested macOS Swift edits**: Any Swift change made in a Linux environment cannot be compiled or tested until run on macOS (`cd app && ./scripts/test.sh`).
3. **16 GB unified memory ceiling (MacBook Air M5)**: Running a local vision model + local STT (`whisper:turbo` = up to 4 GB) + Chromium AX tree + dev servers simultaneously will swap/throttle unless a single resource manager enforces bounded concurrency and model eviction.
4. **Prompt injection across new attack surfaces**: Adding browser research, file reading, repo analysis, and n8n webhook inspection dramatically expands untrusted-input surfaces; every external input must stay data-only behind the centralized permission gate.
5. **Test runtime**: Full Python suite (7,438 tests) is thorough but slow under single-process coverage; needs clear fast/integration/slow markers so every milestone can verify quickly.
