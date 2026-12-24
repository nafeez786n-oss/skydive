# SKYDIVE Testing & Verification Guide

## Running the SKYDIVE Subsystem Suite (Linux or macOS)
```bash
.venv/bin/pytest \
  tests/test_contracts.py \
  tests/test_projects_and_memory.py \
  tests/test_planner.py \
  tests/test_orchestrator.py \
  tests/test_permissions.py \
  tests/test_computer_use.py \
  tests/test_browser_and_research.py \
  tests/test_routing_and_resources.py \
  tests/test_tools_and_agents.py \
  tests/test_dev_engine.py \
  tests/test_n8n_builder.py \
  tests/test_files_engine.py \
  tests/test_voice_control.py \
  tests/test_diagnostics.py \
  tests/test_skydive_parity.py \
  tests/test_sources_compile.py -v
```

## Demonstration Tests (Blueprint Section 20)
| Test | File | Mode | What Is Verified |
|---|---|---|---|
| **Test A** — Complete software project | `tests/test_dev_engine.py::test_test_a_complete_task_management_app_build_and_verify` | Real temp Git workspace + real `pytest` | Scaffolds SQLite + PBKDF2 auth + HTML UI + tests + README, runs `pytest`, creates Git checkpoint; `git push` blocked |
| **Test B** — n8n business automation | `tests/test_n8n_builder.py::test_test_b_n8n_build_repair_docs_and_prod_approval_gate` | **Mocked** `MockN8nClient` | Validates nodes/expressions/credentials, forces `active=False`, runs test payload, repairs error, documents required credentials, blocks prod activation until explicit approval |
| **Test C** — Interrupted long-running project | `tests/test_orchestrator.py::test_test_c_interrupted_long_running_project_recovery` | Real SQLite disk reopen + **mocked** `ExternalStateProbe` | Reconciles applied side effect as `DONE` with zero duplicate executions, retries `NOT_APPLIED`, blocks `UNKNOWN` |
| **Test D** — Permission enforcement | `tests/test_permissions.py::test_test_d_permission_enforcement_with_orchestrator` | Real `PermissionManager` + `ProjectOrchestrator` | Halts at consequential publish gate in both `Supervised` and `Autonomous Project` modes until approved |

## What Still Requires macOS / Real External Services
- **macOS Swift app (`app/`):** `swiftc` is unavailable on this Linux VM. Run on Apple silicon macOS:
  ```bash
  cd app && ./scripts/test.sh && make app
  ```
  This verifies Swift edits in `Protocol.swift`, `EventPoster.swift`, `ClientSession.swift`, `AppState.swift`, `SettingsView.swift`, `DrawOverlay.swift`, and `ControlCenterView.swift`, plus real-device `SecureFieldMask.swift` Chromium AX masking.
- **Live external integrations:** Real OpenAI/Gemini Live audio sessions, live search APIs, Playwright/CDP browser backend, and a real self-hosted/cloud n8n instance require user-supplied credentials and connectivity.
- **Full legacy suite:** Baseline collected 7,438 tests; `coverage run -m pytest` hit a 10-minute timeout at 36% (2,774 passed, 4 skipped, 0 failed) in this VM.
