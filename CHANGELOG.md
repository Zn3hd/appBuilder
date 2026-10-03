# Development Change Log

This file is the compact continuity record for ongoing development. Add an entry for each meaningful code, documentation, or behavior change. Keep entries concise: describe what changed, the current status, how it was validated, and any follow-up. Put newest entries first.

When resuming work, read this file and `TODO.md` first, then inspect only the relevant code and Git diff. Do not use this log as a substitute for source code or test results.

## Current Project State

Updated: 2026-10-03

- The worktree contains implementation for local workspaces and plans, Ollama-backed planning, and an approval-gated requirements-to-project-ZIP generation flow with code review and verification reporting.
- The current generation flow validates uploaded documents and source ZIP context, checks Python/JSON syntax without execution, and runs generated Python tests only in the isolated container described below.
- Significant uncommitted changes were already present when this log was started. Their earlier history is not available in this session; check `git status` and `git diff` before changing or attributing them.
- The full project suite passed after the latest sandbox and lifecycle changes; details are recorded in the latest entries.
- The generation-run lifecycle now includes cooperative cancellation, manual retention cleanup, restart recovery, and retries; see the latest entry below.
- Generated Python tests can run inside a hardened, offline container; other generated project code is not launched. If Docker or the trusted image is unavailable, test status is explicitly `not_run`.
- Docker Desktop has been installed, but its engine cannot start because virtualization support is not detected. A Windows restart and/or firmware/Windows virtualization setup is still needed before the live sandbox check; see `TODO.md`.
- Next planned development after the runtime is available: live Docker sandbox validation, then OCR and requirement traceability; see `TODO.md`.

## Entries

### 2026-10-03 — Add isolated generated Python test execution

- Status: implemented with fail-closed runtime detection; live Docker execution is pending virtualization setup.
- Changed: added a local Docker sandbox image and pytest runner with no network, no host mounts, read-only root, unprivileged UID, dropped capabilities, bounded PIDs/CPU/memory/tmpfs/output, and timeouts. The runner only discovers Python tests, never pulls an image automatically, supports cancellation, and reports `passed`, `failed`, `timed_out`, or `not_run`. API, UI, and generated report expose bounded test output/status.
- Validation: full `pytest -q` passed (37 tests); Pylance reports no problems, the trusted bootstrap string compiles, the browser smoke test displayed a mocked sandbox result/output without page errors, and `git diff --check` passed. Docker Desktop is now installed, but its engine reports virtualization support unavailable, so a real container test run could not be performed.
- Follow-up: resolve WSL/virtualization startup and run a live container integration check. Then proceed with OCR and requirement traceability.

### 2026-10-03 — Add generation run lifecycle controls

- Status: implemented; full test suite passes.
- Changed: added cooperative cancellation with attempt-token invalidation, recovery of active runs as retryable after backend restart, retry from saved inputs/approved plans, per-run deletion, and manual cleanup by retention age. The UI restores the latest run from browser local storage and exposes cancel, retry, and delete controls.
- Validation: full `pytest -q` passed (33 tests); changed Python files have no Pylance problems or syntax errors, and `git diff --check` passed. Browser smoke testing loaded the UI and exercised restored-run retry/cancel/delete controls with mocked run responses. Node.js is not installed for a standalone JavaScript syntax check.
- Follow-up: next product item is isolated execution of generated tests.

### 2026-10-03 — Start project continuity log

- Status: completed.
- Changed: added this log, documented the resume/update workflow in `README.md`, and added continuity tracking to `TODO.md`.
- Validation: documentation-only change; tests not run.

### 2026-10-03 — Record existing uncommitted implementation

- Status: present in worktree; previous session history unavailable.
- Changed: current files cover persistent workspaces/plans/tasks, local Ollama integration, document and optional source-ZIP inputs, supervisor plan approval, sequential generation/review/test agents, safe output checks, and downloadable project ZIPs. Related tests and user documentation are also present.
- Validation: not confirmed here. Do not treat the existing changes as committed or verified without checking Git and running the relevant tests.
- Follow-up: resume with generation-run lifecycle controls, the first unchecked item in `TODO.md`.
