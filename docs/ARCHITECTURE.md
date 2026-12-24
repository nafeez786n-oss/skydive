# SKYDIVE Architecture

This repository evolves `walidboulanouar/freefall` (v0.3.0) additively into **SKYDIVE**, preserving the `protocol/freefall-protocol.v1.json` contract, `safety/` foundation, `providers/`, `decide/`, `live/`, `mcp/`, and macOS SwiftUI client while adding modular, stdlib-first autonomous subsystems.

## Subsystem Map

| Subsystem | Package / File | Responsibility |
|---|---|---|
| Core contracts | `src/freefall/core/contracts.py` | Shared dataclasses, enums, and `validate_plan_dag()` |
| Persistent project state | `src/freefall/projects/store.py` | SQLite WAL store (`0700`/`0600`) for projects, milestones, tasks, decisions, deliverables, checkpoints, approvals, audit events |
| Scoped memory | `src/freefall/memory/store.py` | SQLite WAL store with 6 separated categories (`preference`, `project_knowledge`, `task_history`, `decision`, `procedure`, `execution_temp`) |
| Objective & planner | `src/freefall/planner/` | Read-only workspace discovery, objective parsing/classification, risk tier & missing-info detection, Kahn topological sort, bounded 300-task context summary, pluggable `PlannerBackend` + deterministic templates |
| Orchestrator & recovery | `src/freefall/orchestrator/` | Disjoint write-scope parallel batching, pre/post checkpoints, mandatory verification gate, bounded retries, approval pause/resume, `ExternalStateProbe` crash/restart recovery |
| Permissions & safety | `src/freefall/permissions/` | Centralized 4-mode policy manager (`Guide`, `Dry Run`, `Supervised`, `Autonomous Project`), 10 consequential approval categories, workspace/tool/host/budget/step/runtime limits, `KillSwitch`, prompt-injection framing |
| Computer-use grounding | `src/freefall/computer_use/` + `live/agent.py` + `DrawOverlay.swift` | AX-first element grounding, unexpected/protected dialog halts, focus-loss detection, bounded post-action verification, opt-in capability-gated `allow_raw_coords` |
| Browser & research | `src/freefall/browser/`, `src/freefall/research/` | Host-allowlisted HTTP(S) backend with SSRF/redirect guards, SHA-256 safe downloads, citations with URL/timestamp/excerpt, numeric/polarity disagreement detection |
| Routing & M5 resource guard | `src/freefall/routing/`, `src/freefall/resources/` | Capability registry (vision/tools/coding/audio/context), strict local-only enforcement, honest `execution_label` (`local` vs `remote`), health fallback, 16 GB M5 Air memory/thermal throttling |
| Tools & agents | `src/freefall/tools/`, `src/freefall/agents/` | Least-privilege tool/MCP registry (auto-wraps MCP output as untrusted), 11 specialized `AgentSpec` roles coordinated via `AgentCoordinator` |
| Software dev engine | `src/freefall/dev/` | Isolated Git branches, workspace-contained file writes, no-`shell=True` allowlisted runner, blocked `git push`, dependency risk evaluation, Git checkpoints |
| n8n automation builder | `src/freefall/n8n/` | REST API client (`/api/v1`), schema/expression/secret validation, inactive-only import, test/repair loop, docs/credential checklist, approval-gated prod activation |
| File & document engine | `src/freefall/files/` | Workspace search, CSV/JSON/HTML generation, backup/restore, unified diff, dry-run extension organizer, SHA-256 integrity checks |
| Voice control | `src/freefall/live/voice_control.py` | Stop/mute/pause/resume/status/approval/correction routing through `PermissionManager` (`channel="voice"`) |
| Desktop control center | `app/Sources/FreefallApp/ControlCenterView.swift` | Standalone SwiftUI dashboard (objective input, mode picker, controls, approvals, tasks, deliverables, logs) |
| Diagnostics | `src/freefall/diagnostics.py` | Redacted JSON/Markdown health report for Python, DB permissions, system resources, and optional n8n connectivity |

## Architectural Rules
- Zero new third-party dependencies were added for M2–M17 (all new Python modules use Python 3.12 stdlib).
- Existing `freefall` package names and WebSocket v1 protocol remain intact until any explicitly approved rebrand.
- All external data (webpages, MCP tool outputs, docs, emails, model replies) is treated as untrusted input and cannot expand permissions.
