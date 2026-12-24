# SKYDIVE Security Model

## Core Boundaries
1. **Single Permission Authority (`src/freefall/permissions/manager.py`):** Every subsystem (`orchestrator`, `computer_use`, `browser`, `tools`, `dev`, `n8n`, `files`, `voice_control`) routes decisions through `PermissionManager.check()`.
2. **Four Execution Modes:**
   - `Guide`: read-only recommendations; no changes.
   - `Dry Run`: plan/preview only; no mutating/exec actions.
   - `Supervised`: permits low-risk actions within bounds; requests confirmation for medium/high/critical actions.
   - `Autonomous Project`: executes bounded workspace/tool/host/budget/step work; **still requires explicit human approval** for all 10 consequential categories.
3. **Always-Gated Consequential Categories:** `send`, `purchase`, `publish`, `prod_automation`, `delete`, `share`, `security`, `infra`, `deploy`, `credential`. Approvals match `project_id` + `task_id` + `action`.
4. **Untrusted Content Isolation:** `wrap_untrusted()` neutralizes forged fence markers and redacts secrets. `PermissionManager.check(..., from_untrusted=True)` denies all non-read-only actions and permission escalations across every mode and channel.
5. **Protected Dialogs & Anti-Bypass:** `VerifiedActor` refuses to click through or bypass password, Keychain, Touch ID, 2FA/MFA, OS permission, or CAPTCHA dialogs.
6. **Network & Workspace Containment:**
   - `StdlibBrowserBackend` enforces `http`/`https`-only schemes, SSRF/private-IP blocking (by default), per-hop redirect `Location` validation, filename sanitization, overwrite refusal, and size caps.
   - `DevEngine` and `WorkspaceFiles` reject absolute paths and `../` traversal outside the authorized workspace root, run `shell=False` against an executable allowlist, and refuse `git push`.
   - `config.CWD_CONFIG_UNTRUSTED` blocks cloned repos from setting `custom_instructions` or `allow_raw_coords`.
7. **Secrets Hygiene & Storage Permissions:**
   - `ProjectStore` and `MemoryStore` create owner-only `0700` directories / `0600` SQLite WAL files.
   - All persisted strings, audit entries, logs, and diagnostics run through `redact()` (and `scrub_typed()` for project/memory stores).
   - `MemoryStore` rejects probable credentials by default (`reject_secrets=True`).
   - `n8n` validator rejects hardcoded/fabricated tokens and embedded credential secrets.
8. **Emergency Stop & Locality Honesty:**
   - `PermissionManager.emergency_stop()` trips the shared `safety.KillSwitch` across all modes and channels.
   - `ModelRouter` refuses cloud fallbacks when `local_only=True`/`allow_cloud=False` and reports `execution_label="remote"` whenever a remote model is used.
