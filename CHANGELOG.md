# Development Change Log

This file is the compact continuity record for ongoing development. Add an entry for each meaningful code, documentation, or behavior change. Keep entries concise: describe what changed, the current status, how it was validated, and any follow-up. Put newest entries first.

When resuming work, read this file and `TODO.md` first, then inspect only the relevant code and Git diff. Do not use this log as a substitute for source code or test results.

### 2026-12-28 — Review pull requests automatically

- Changed: the owner is now the code owner of every file, so GitHub asks them to review each pull request and only their approval counts. A new job reviews each pull request into `dev` with a free OpenRouter model and posts one comment: what is good, a checklist, and the things to revise. The comment never approves or blocks anything.
- Changed: the checklist comes from GitHub's own check results, not from the model. Findings about files outside the pull request are dropped, and findings whose quoted line is not in the changes are marked "check by hand".
- Safety: the job runs only the protected copy of its own script and never the pull request's code. Its key is stored in an environment that only `dev` and `main` can use.
- Validation: 18 tests cover the job against a stand-in for GitHub and OpenRouter, including invented findings, failed checks, busy models and refused keys. A sample comment was also rendered with GitHub's own formatter.
- Settings: `dev` is now the repo's default branch, and GitHub's CodeQL scanning is on.
- Follow-up: lint, type, dependency, secret and container checks do not exist here yet, so the checklist lists them as not checked. The job starts working once it is on `dev` and the key is added. No live review has been made yet.

### 2026-12-28 — Repair failing tests with mini-SWE-agent

- Changed: when tests fail, mini-SWE-agent now fixes the code step by step inside a test container instead of rewriting the whole project from shortened files. It uses the code generator's model, with limits of 15 steps, 10 minutes and 60 seconds per command. Token budgets, redaction and cancellation apply to every step. Finished repairs are saved, so resuming a run doesn't pay for them again. The repair history shows each step.
- Safety: the agent's own claim of success is never used. Changed test files are restored, the result goes through the same file checks and review as before, and the tests run again in a fresh container.
- Fallback: the full rewrite is still used without Docker, without the package, or with `AI_WORKBENCH_REPAIR_AGENT=off`.
- Packaging: `mini-swe-agent==3.1.0` is installed with `--no-deps` (`release/repair-agent.txt`). The new `agent` extra holds the three small libraries that its agent loop needs. A normal install would add about 50 more packages, including `litellm`, which the workbench doesn't use.
- Validation: 288 tests passed locally. Five opt-in container tests also passed against real Docker, including a broken web app that was repaired and then verified in the browser. They also check that the repair container has no network, a read-only disk and no privileges, and that none is left behind. A sandbox package was built, installed and started on Windows; `release/smoke.ps1` now also checks that the repair agent is usable in it.
- Follow-up: the repairs in these tests use scripted replies. No live model has driven the agent yet.

### 2026-12-28 — Test generated web apps in a real browser

- Changed: the tester agent now writes test files, not only a checklist: Playwright tests for Python web apps and plain pytest for other Python projects. Web apps run in a second container (`sandbox/web`) with Chromium, Flask, FastAPI and Django, under the same restrictions as the first: no network, read-only disk, no privileges. Chromium's own inner sandbox is off, as usual in containers; the container is the boundary.
- Changed: a test file that is broken itself goes back to the tester once instead of to the code generator, and is then left out. A library that the container lacks makes the project unverified and is named, instead of using up repair attempts. Repairs can no longer change the tester's files.
- Fixed: the test container ran pytest from the wrong root folder, so files with import errors were reported as `../../dev` instead of by name.
- Validation: 268 tests passed locally. 22 opt-in container tests also passed against real Docker: 4 in the first container and 18 in the browser container, covering a real bug found and repaired, Flask, FastAPI and Django, no internet access, and no container left behind. GitHub runs both sets on every pull request.
- Follow-up: no live model has written these tests yet.

### 2026-12-28 — Use free Cloudflare and OpenRouter models

- Changed: added Cloudflare Workers AI as a provider. The defaults are now GPT-OSS 120B (supervisor, context), Qwen 3.8 27B (code generator) and GLM 5.3 (reviewer, tester), replacing the retired Gemini 2.5 Flash and Groq names that no longer match Groq's list. The context agent is skipped when no readable source was uploaded. Qwen uses low thinking for first drafts and medium for repairs.
- Changed: used-up daily allowances, blocked privacy settings, refused keys and cut-off replies now have their own messages, and none of them is retried. JSON is accepted when a model adds thinking text or code fences around it. Values ending in `_API_TOKEN` are redacted like keys.
- Validation: 237 tests passed and four opt-in Docker tests skipped locally, including requests sent through the installed Cloudflare and OpenRouter adapters to a local stand-in server. CI now installs the provider libraries so these also run there. A sandbox package was built, installed and started on Windows.
- Follow-up: no live model call has been made yet; it needs the owner's keys. Check JSON replies from all three models and the time Qwen takes to write a long reply.

### 2026-12-28 — Add staged CI/CD and branch rules

- Changed: added the stages `dev`, `sandbox`, `staging` and `main` (prod), with a stage-order check, a Windows package per stage and a prod release that waits for the owner's approval. Contributors can push only to `feature/*` and `fix/*`. Dependabot now targets `dev`. See `CONTRIBUTING.md`; the branch rules are recorded in `.github/rulesets`.
- Validation: 210 tests passed and four opt-in Docker tests skipped locally. A sandbox package was installed, started and health-checked on Windows. Application code is unchanged.
- Follow-up: the Dependabot setting takes effect once this reaches `main`.

### 2026-10-30 — Fix audited availability, request-origin and extraction issues

- Changed: replaced per-request queue dispatch with one signalled worker; moved readiness and upload work into two bounded upload workers; extract documents once and run PDF/DOCX parsers in disposable processes with deadlines. Mixed PDFs OCR missing-text pages in order, with page, pixel and OCR-time limits and explicit failure reporting.
- Changed: added explicit allowed hosts and same-origin write checks while retaining originless CLI support; propagated validated provider transport timeouts and disabled nested SDK retries, including Google attempt counting and OpenRouter millisecond conversion. Serialized state reads with writes to avoid Windows file-sharing races. Shutdown retains the directory lock until active work returns.
- Validation: 177 tests passed and four opt-in Docker tests skipped against the declared dependency versions, including installed-provider configuration and native Windows startup, cancellation, shutdown and resume tests. Dependency consistency, Python compilation and Git whitespace checks passed. No live cloud inference was performed. Docker integration remains pending because the local Docker engine is unavailable.
- Scope: existing frontend edits were left untouched. Transport timeouts follow SDK connection/read semantics; they are not an absolute wall-clock deadline on streaming generation. Host/origin checks do not add user authentication.

### 2026-10-30 — Add budget admission, durable jobs and checkpoint resume

- Status: implemented; 147 regression tests pass, with four opt-in Docker tests skipped locally. JavaScript syntax and Git whitespace checks pass.
- Changed: added a transactional SQLite token ledger with daily/run admission checks and persistent reservations; checkpointed schema-validated model responses; added explicit resume without caching test results; persisted and serialized generation jobs with restart recovery and a single-server data-directory lock. The UI exposes resume, reused steps and reserved usage. Added Python 3.11/3.12 and real Docker GitHub Actions jobs.
- Boundaries: token caps use estimates, not hard billing limits; only the generation-agent pipeline is metered. Live model and Windows smoke testing remain release checks. See `PHASE4_IMPLEMENTATION.md` for recovery behavior and remaining scope.

### 2026-10-30 — Harden correction cancellation and verification

- Status: implemented; all 117 tests pass, including 31 new correction reliability cases. Frontend JavaScript syntax and Git whitespace checks pass.
- Changed: corrected the inverted sandbox cancellation predicate; protected nested tests and verification controls in both repair loops; normalized packaging before detecting source changes; fingerprinted actual failure details; persisted repair records before model calls and finalized rejected, failed, cancelled and interrupted attempts. Retry clears stale verification state and history. The UI displays repair diagnostic/error details.
- Follow-up: live Docker/Ollama validation is pending in this environment. Budget preflight and resumable checkpoints remain separate work. See `PHASE3_IMPLEMENTATION.md` for scope and limitations.

### 2026-10-29 — Add bounded self-correction and release gates

- Status: Phase 2 uploaded; baseline suite passed (86 tests).
- Changed: bounded independent-review and runtime repair loops, syntax/sandbox release gates, correction diagnostics and attempt history. Critical/high review findings, test failures and timeouts block completion; sandbox `not_run` remains explicitly unverified.

### 2026-10-04 — Route AI providers per agent role

- Status: implemented; `pytest -q` passes (77 tests). Pylance syntax/signature checks pass for changed backend modules, and the live UI loads the five configured role defaults without browser errors.
- Changed: replaced the single provider/model selection with editable per-role defaults for supervisor, context, generator, reviewer, and tester. Added a real context-model call, provider readiness labels, server-enforced cloud-data acknowledgement, bounded 429 backoff, optional per-role Ollama fallback, run/daily token estimates and caps, and role/fallback/usage data in saved runs and generated reports. Configured provider-key values are redacted from submitted text and model output; raw uploaded documents and source ZIP bytes are not retained with runs.
- Documentation: updated provider setup and usage guidance; corrected the current-state summary and added follow-up items to `TODO.md`.
- Safety: the existing Docker sandbox and non-execution behavior are unchanged.

## Current Project State

Updated: 2026-10-30

- Correction now has bounded retries, independent review, preserved verification files and persisted outcomes; see Phase 2 and Phase 3 implementation notes.

- Generation now selects provider/model independently for the supervisor, context, code generator, reviewer, and tester. Defaults are in `backend/src/workbench/ai_role_defaults.toml` and can be overridden with role-specific environment variables; optional local Ollama fallback is off by default.
- The supervisor, context, generator, reviewer, and tester are model-calling roles in the approval-gated requirements-to-project-ZIP pipeline. The separate workspace plan-suggestion endpoint remains Ollama-backed.
- Cloud credentials come from backend environment variables only; role settings require acknowledgement before any cloud run. Provider/model and approximate token usage are recorded per run and included in the generated report.
- Rate-limit retries, optional role fallback, daily usage reporting, estimated budget admission, checkpoint resume and durable serial dispatch are implemented. Token estimates do not guarantee provider billing limits.
- The current generation flow validates uploaded documents and source ZIP context, checks Python/JSON syntax without execution, and runs generated Python tests only in the isolated container described below.
- Significant uncommitted changes were already present when this log was started. Their earlier history is not available in this session; check `git status` and `git diff` before changing or attributing them.
- Earlier local validation recorded a built sandbox image and a passing restricted-container test. Docker and Ollama are unavailable in the Phase 3 development environment; its regression tests use fake agents and sandbox results.
- OCR support, per-requirement traceability, and eight built-in packaging profiles are implemented; see the latest entries below.
- The generation-run lifecycle now includes cooperative cancellation, manual retention cleanup, restart recovery, and retries; see the latest entry below.
- Generated Python tests can run inside a hardened, offline container; other generated project code is not launched. If Docker or the trusted image is unavailable, test status is explicitly `not_run`.
- Docker Desktop and WSL2 are running with the Linux engine available. Built-in packaging checks validate output structure but do not build or launch generated applications.

## Entries

### 2026-10-04 — Add selectable LangChain AI providers

- Status: implemented; provider adapters, run persistence, UI configuration, and API-key safeguards are covered by tests.
- Changed: added LangChain chat adapters for Ollama, Google Gemini Flash, Groq, and OpenRouter while preserving the sequential agent workflow. This initial one-provider-per-run selection has since been replaced by per-role provider/model routing in the entry above. Cloud keys remain environment-only.
- Validation: provider adapter, readiness, environment-key, and generation API regression tests pass. Live requests to paid/cloud providers require user-supplied keys and were not made.
- Follow-up: set the desired provider key in the backend process environment to enable cloud options.

### 2026-10-04 — Add macOS application bundle packaging profile

- Status: implemented; API-to-ZIP packaging checks pass.
- Changed: added a macOS Python 3.12 app-bundle profile that packages a PyInstaller build guidance file, a macOS-specific build document, and deployment instructions for manual `dist/app.app` creation and optional Apple code signing. The profile is exposed in the UI, recognized by the backend, and validated through the generation ZIP contract.
- Validation: full project tests pass after adding the new targeting and profile-check coverage; generated ZIPs include `BUILD_MACOS.md`, `requirements-build.txt`, and `DEPLOYMENT.md` for the macOS target without executing any generated app bundle.
- Follow-up: none; this completes the host-native packaging profile set for the current supported platforms.

### 2026-10-04 — Add Inno Setup installer packaging profile

- Status: implemented; API-to-ZIP installer artifact checks pass.
- Changed: added a Windows Python 3.12 installer profile which builds on the PyInstaller output profile, generates a per-run stable Inno Setup AppId, adds a user-level installer script with Start menu/optional desktop shortcuts and uninstall support, and documents Inno compilation and optional Authenticode signing via a certificate-store thumbprint. Signing credentials remain external; signing and executable builds are manual.
- Validation: generation API and downloaded ZIP tests verify required installer contents, per-run AppId format, install/uninstall-related directives, output paths, and safe manual signing guidance; invalid entry-point checks and UI selection are covered.
- Follow-up: decide whether to add macOS-native application packaging.

### 2026-10-04 — Add Windows PyInstaller packaging profile

- Status: implemented; end-to-end package artifact and instruction checks pass.
- Changed: added a Windows Python 3.12 profile that packages runtime requirements separately from pinned-major PyInstaller build tooling and provides PowerShell instructions for manually building a single-file executable. The generated project includes deployment/build docs; UI, report, and packaging checks expose the profile. The workbench does not run PyInstaller or execute generated code.
- Validation: covered profile creation through the generation API and ZIP download, required entry-point rejection, UI option availability, build command, and explicit non-execution notice.
- Follow-up: expanded Windows packaging with the Inno Setup installer profile above.

### 2026-10-04 — Add Java 21 Spring Boot packaging profile

- Status: implemented; end-to-end packaging and artifact-contract tests pass.
- Changed: added a Maven/Spring Boot Java 21 Docker profile with a multi-stage build and non-root runtime, Compose port mapping, secret-aware Docker ignore rules, deployment instructions, plan/UI target choice, and package checks for the web dependency, build plugin, Java 21 compiler configuration, and application entry point.
- Validation: full project test suite and Python diagnostics pass; tests exercise Java-profile generation through downloaded ZIP creation and reject missing Spring Boot/Java entry-point requirements. The generated application is not built or launched by the workbench.
- Follow-up: expanded host-native packaging with the Windows PyInstaller profile above.

### 2026-10-04 — Add target-specific packaging profiles

- Status: implemented; supported-profile API-to-ZIP tests pass.
- Changed: added local Python 3.12 and Dockerized Python 3.12, Node.js 22, and Go 1.26 profiles. The generator preserves the selected deployment target, requests profile-conforming entry points, injects deterministic deployment documentation and container files, validates required artifacts, and reports packaging checks. Custom target strings remain accepted without a built-in template. Java 21 was added in the subsequent entry.
- Validation: full project suite passed (45 tests), including successful end-to-end packaging for all four profiles, target-specific Dockerfile/compose contract checks, and rejection of incomplete supported layouts. Generated Dockerfiles and applications are not built or launched automatically.
- Follow-up: decide which additional runtimes or host-native packaging formats to support.

### 2026-10-04 — Validate Docker sandbox and add OCR and requirement traceability

- Status: completed; Docker sandbox live integration and project tests pass.
- Changed: built the trusted `ai-workbench-python-sandbox:1` image, confirmed the Linux Docker engine, and verified a representative generated pytest file passed through the application's hardened container runner. Added scanned-PDF OCR with optional local OCR dependencies, broader text document support, and requirement-to-task mappings in plans and generated reports.
- Validation: live isolated container run passed (1 test); full project suite passed (38 tests). OCR extraction and traceability are covered by tests. OCR of scanned documents additionally requires the Tesseract executable to be installed on the host.
- Follow-up: completed in the subsequent packaging-profile entry above.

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
