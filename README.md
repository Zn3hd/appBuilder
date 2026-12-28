# AI Workbench

Local-first AI workbench for turning software requirements into a reviewed project ZIP. Upload detailed documents, optionally include an existing source ZIP as read-only context, approve the supervisor's plan, and let local AI agents generate, review, and prepare a verification report.

Bounded self-correction and release gates are documented in
[Phase 2](PHASE2_IMPLEMENTATION.md). [Phase 3](PHASE3_IMPLEMENTATION.md) fixes
sandbox cancellation, protects tests during repairs and records repair outcomes.
[Phase 4](PHASE4_IMPLEMENTATION.md) adds budget admission, durable jobs and checkpoint resume.

## Versions and contributing

Ready-to-run Windows versions are under [Releases](https://github.com/Zn3hd/appBuilder/releases).
Changes move through `dev`, `sandbox`, `staging` and `main` (prod). Sandbox and
staging builds keep their own data and use their own port, so they can run next
to prod. See [CONTRIBUTING.md](CONTRIBUTING.md) before pushing a change.

## Requirements

- Python 3.11 or newer

## Run on Windows

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -e ".[dev,providers,agent]"
python -m pip install --no-deps -r release/repair-agent.txt
python -m uvicorn workbench.main:app --app-dir backend/src --host 127.0.0.1 --port 8765 --reload
```

The workbench UI is available at `http://127.0.0.1:8765`; interactive API docs are at `/docs`.

Set `AI_WORKBENCH_DATA_DIR` to choose where the local SQLite database is stored. The default is the platform's user data directory under `AIWorkbench`.

The application writes a rotating `app.log` in this same data directory (on Windows, `%LOCALAPPDATA%\AIWorkbench\app.log` by default). It records startup/shutdown, request methods, URL paths, response status codes, durations, and unexpected request errors. Request bodies and query parameters are not logged. The current log is capped at 2 MB, with up to three rotated backups (`app.log.1`, etc.); these local logs are excluded from Git.

## AI providers

Each model-calling role has its own provider and free-text model setting. The editable packaged configuration is [`backend/src/workbench/ai_role_defaults.toml`](backend/src/workbench/ai_role_defaults.toml); environment variables override individual role values.

Provider API credentials belong in the ignored root `.env` file. Copy [`.env.example`](.env.example) to `.env`, then fill in only the keys for providers you use. The application loads `.env` from the working directory when it starts; existing process environment variables take precedence. No credentials were supplied with this setup, so the checked-out `.env` contains blank values. Do not put API keys in the TOML role defaults or send them through the API.

| Role | Default provider | Default model |
| --- | --- | --- |
| Supervisor / planner | Cloudflare Workers AI | `@cf/openai/gpt-oss-120b` |
| Context | Cloudflare Workers AI | `@cf/openai/gpt-oss-120b` |
| Code generator | Cloudflare Workers AI | `@cf/qwen/qwen3.8-27b` |
| Code reviewer | OpenRouter | `z-ai/glm-5.3:free` |
| Tester | OpenRouter | `z-ai/glm-5.3:free` |

These defaults use free plans, checked in December 2026:

- **Cloudflare:** in the dashboard, open Workers AI and choose **Use REST API** to get an account ID and a token. Put them in `.env` as `CLOUDFLARE_ACCOUNT_ID` and `CLOUDFLARE_API_TOKEN`. The free plan allows 10,000 neurons a day.
- **OpenRouter:** create a key and put it in `.env` as `OPENROUTER_API_KEY`. Without credits, free models allow 20 requests a minute and 50 a day. If a free model is refused, check your [privacy settings](https://openrouter.ai/settings/privacy).

Both allowances reset at 00:00 UTC. When one runs out, the run stops at once and says so; **Resume saved progress** continues it later.

**Private projects:** we could not confirm whether the host of the free GLM 5.3 model keeps or trains on what it receives. For private work, set the reviewer and tester to `@cf/openai/gpt-oss-120b` on Cloudflare, which states that it does not train on Workers AI content.

If you use the other providers, `gemini-3.5-flash-lite` replaces the retired `gemini-2.5-flash`, and Groq's names are `qwen/qwen3.8-27b` and `openai/gpt-oss-120b`. The local `qwen2.5-coder:3b` still works, but reads only about 4,000 tokens by default, which is too little for most projects.

The context role is a model call that selects relevant source excerpts for the generator. It is skipped when no readable source ZIP was uploaded. Each role’s provider and model can be changed in the UI; the “Use the same provider for all roles” shortcut sets one provider for all five roles. Model names are not validated against a fixed catalog, so they remain editable as providers retire models. A model-not-found response identifies the role and asks you to update its model name.

Role-specific overrides use `WORKBENCH_<ROLE>_PROVIDER` and `WORKBENCH_<ROLE>_MODEL`, where role is `SUPERVISOR`, `CONTEXT`, `CODE_GENERATOR`, `REVIEWER`, or `TESTER`. Optional fallback switches use `WORKBENCH_<ROLE>_FALLBACK_TO_OLLAMA=true`; fallback is off by default. Set the local fallback model with `WORKBENCH_OLLAMA_FALLBACK_MODEL` (the TOML default is `qwen2.5-coder:3b`). API keys are loaded from `.env` or the process environment: `CLOUDFLARE_API_TOKEN` (with `CLOUDFLARE_ACCOUNT_ID`), `GOOGLE_API_KEY`, `GROQ_API_KEY`, and `OPENROUTER_API_KEY`. Provider readiness displays “local”, “key configured”, or “key missing”; cloud providers without a configured key are disabled.

Before a run containing any cloud role can start, acknowledge the visible disclosure: requirements and source context are sent to the selected cloud provider, and free tiers may use submitted content to improve their products. Read each provider’s terms. OpenRouter may route to another provider according to its model and routing configuration. The application never accepts key values in provider settings, returns them from APIs, or writes them to saved runs, logs, reports, or generated ZIPs. Configured provider-key values found in submitted text are redacted before extracted text is retained; original uploaded document and ZIP bytes are not persisted with the run.

HTTP 429/rate-limit responses are retried up to three total attempts with exponential delays of one and two seconds. A used-up daily allowance is not retried. If a rate limit remains, the run reports “rate limit reached, try again later or switch provider.” When a role’s optional fallback is enabled, provider unavailability or exhausted rate limits switch that role to local Ollama; the selected and actual provider/model are recorded in the run and report.

Run and daily provider usage is approximate. Configure daily token caps in `[daily_token_caps]` or `WORKBENCH_<PROVIDER>_DAILY_TOKEN_CAP` (for example `WORKBENCH_GROQ_DAILY_TOKEN_CAP=100000`). Generation-agent calls reserve an estimated prompt plus `WORKBENCH_RESPONSE_TOKEN_ALLOWANCE` (default 4096 output tokens) before inference and stop if that would exceed the cap. `WORKBENCH_RUN_TOKEN_CAP` optionally limits the entire run across providers, retries and resumes. No cap is assumed when unconfigured. Reservations and usage persist locally; daily totals use UTC. Actual responses can exceed estimates, so these controls do not replace provider-side spending limits. See [Phase 4](PHASE4_IMPLEMENTATION.md) for failure accounting and scope.

Generation jobs are queued durably before execution and handled by one dedicated dispatcher, so queued jobs do not occupy API request threads. Waiting jobs restart automatically; interrupted active jobs offer **Resume saved progress** to reuse validated model responses or **Retry run** to regenerate. Resume always repeats code validation and test execution. Run one API server process per data directory (`--workers 1`); concurrent ownership is rejected. Shutdown invalidates active attempts and retains ownership until the worker returns.

The API accepts `localhost`, `127.0.0.1`, and `::1` Host headers by default. Browser requests that change state must have the same origin (scheme, hostname, and port) as the service; cross-site requests and opaque origins are rejected. Originless command-line clients remain supported. To use a different hostname, set `AI_WORKBENCH_ALLOWED_HOSTS` to a comma-separated list of explicit hostnames, without schemes or ports. This is browser-origin protection, not authentication; keep the service bound to loopback.

Upload parsing and provider readiness checks run outside the event loop, with at most two upload workers. Each document is extracted once. PDF/DOCX parsing runs in a disposable process with a 120-second deadline, configurable through the positive `AI_WORKBENCH_EXTRACTION_TIMEOUT_SECONDS` setting. PDF extraction preserves page order and uses OCR for every page without readable text, including mixed readable/scanned documents. Missing OCR, unreadable pages, and extraction timeouts stop the upload with a clear error. OCR is limited to 30 seconds per page and 20 million rendered pixels; the existing 300-page and 60,000-character limits still apply.

For cloud calls, install the corresponding optional LangChain integration via `python -m pip install -e ".[providers]"`. The local workspace plan-suggestion endpoint remains Ollama-backed and is separate from the five generation roles.

To use local models, install Ollama, start it, then download one:

```powershell
ollama pull qwen2.5-coder:3b
```

The Ollama URL can be changed with `AI_WORKBENCH_OLLAMA_URL` (default `http://127.0.0.1:11434`). Generation clients and the legacy Ollama client use a 300-second transport timeout by default; adjust it with the finite positive `AI_WORKBENCH_TIMEOUT_SECONDS` setting. Provider SDK retries are disabled so the workbench owns the bounded rate-limit retry policy (up to three attempts); timeouts fail without retrying the same provider. Transport timeouts follow the SDK's connection/read semantics, rather than a hard wall-clock limit on an entire streaming generation. Provider setup is shown in the UI and at `GET /api/ai/providers`; `GET /api/ai/status` reports the legacy local Ollama status, and `POST /api/generation/runs` starts a run using its submitted per-role settings. These routes never return or accept API key values. The legacy workspace plan-suggestion endpoint continues to use local Ollama. Without the selected provider's configured key, integration package, or runtime, generation reports a clear error and does not fail over unless local fallback was explicitly enabled.

The main interface accepts PDF, DOCX, TXT, Markdown, or RST requirements documents (up to 10 files; 12 MB each), an optional source ZIP (up to 25 MB), and a deployment target. Include users, workflows, edge cases, acceptance criteria, data/privacy expectations, constraints, integrations, and the target environment. At least 100 readable characters are required; extracted requirements are capped at 60,000 characters. If a PDF page has no selectable text, the backend can OCR it when a local Tesseract install and OCR libraries are available. The supervisor extracts requirements, assumptions, open questions, and ordered tasks with acceptance criteria, and the generated report includes a requirement-to-task traceability map. Plans with unresolved questions require explicit acknowledgement before approval.

Built-in deployment packaging profiles are Local Python 3.12, macOS application bundle, Windows Python 3.12 with PyInstaller, Windows Python with an Inno Setup installer, Dockerized Python 3.12, Dockerized Node.js 22, Dockerized Go 1.26, and Dockerized Java 21 Spring Boot web services. The macOS profile adds `requirements-build.txt`, `BUILD_MACOS.md`, and `DEPLOYMENT.md` with instructions for manually producing a `dist/app.app` bundle on macOS; optional Apple code signing remains a manual release step. The Windows PyInstaller profile adds `requirements-build.txt`, `BUILD_WINDOWS.md`, and `DEPLOYMENT.md` with instructions for manually producing a single-file `dist\\app.exe` on Windows. The Inno Setup profile additionally includes a per-project `installer.iss` and instructions for building `installer-output\\app-setup.exe`; set stable product metadata and preserve its AppId between releases. It also documents optional Authenticode signing of both executables using a certificate held in the Windows certificate store or a hardware-backed device. Signing is not performed by the workbench and is reported as not run. Never put signing secrets in project files or command history. The workbench does not build, sign, or run generated executables/installers or app bundles. PyInstaller may need additional reviewed options for dynamic imports or external data files. The Java profile uses Maven and requires the Spring Web starter, Spring Boot Maven plugin, Java 21 compiler configuration, and a Spring Boot main application class. The local Python profile adds dependency and setup guidance; Docker profiles add a runtime-specific `Dockerfile`, `compose.yaml`, `.dockerignore`, and `DEPLOYMENT.md`. The plan must retain the selected target, and generated source must follow that profile's entry-point and port conventions. Other custom targets remain supported as generation guidance but do not receive built-in packaging templates or target-specific checks.

The supervisor analyzes the requirements using its selected model. After plan approval, context selection, code generation, independent review, and tester agents run sequentially with their respective provider/model settings. The result is a ZIP containing generated source, target packaging files when a built-in profile is selected, a verification plan, and an agent report with role provider/model choices, any local fallback used, approximate token usage, and target-specific package checks. These checks validate required entry points and template presence; they do not build or launch the generated application. ZIP source is read as selected text context and is never extracted into a runnable directory. Generated paths are validated and executable/shell-script files and common credential files are rejected. Python and JSON syntax are checked without execution. If generated Python tests are present and the configured trusted local container image is available, pytest runs inside a network-disabled, read-only-root container with no host mounts, dropped Linux capabilities, a non-root user, PID/memory/CPU/tmpfs limits, and a 60-second test timeout (90 seconds overall). Python web apps use a second container with the same restrictions, a headless Chromium and more room (1.5 GB of memory and 150 seconds of tests, 210 overall). It starts the app with `python main.py`, waits until it answers, and runs the tests against it. No image is pulled automatically. If the container runtime or image is unavailable, the report explicitly says tests were not run. Tests in other languages are not run by this Python sandbox. Generated code remains untrusted; inspect generated source and packaging instructions before building or deploying, and do not treat these checks as a production safety certification.

The tester agent writes the test files as well as the checklist: [Playwright](https://playwright.dev/python/) browser tests for Python web apps, and plain pytest files for other Python projects. They are added under `tests/`, and repairs cannot change them. If a test file is itself broken, the tester gets one chance to correct it. If that fails, the file is left out and the project is reported as unverified.

When tests fail, a repair agent ([mini-SWE-agent](https://mini-swe-agent.com/)) fixes the code. It works like a developer in a terminal: it reads files, edits them and runs the tests, one command at a time. Its commands run only inside a test container with the restrictions above, never on your computer. It uses the code generator's model and stops after 15 steps or 10 minutes. The workbench doesn't rely on what the agent says: it restores any test files the agent changed, reviews the code, and runs the tests again in a fresh container. The repair history lists each step.

Without Docker or the second install command above, the code generator rewrites the project instead. To always do that, set `AI_WORKBENCH_REPAIR_AGENT=off`. The second command uses `--no-deps` because the workbench needs only part of mini-SWE-agent; the full install adds about 50 packages that it doesn't use.

To build the local test images, install Docker Desktop (or a compatible Docker CLI/runtime) and run from the repository root:

```powershell
docker build --tag ai-workbench-python-sandbox:1 sandbox
docker build --tag ai-workbench-web-sandbox:1 sandbox/web
```

The builds need internet; test execution itself has no network access. The first image only includes pytest. The second also includes the web libraries in [`sandbox/web/requirements.txt`](sandbox/web/requirements.txt). When a project needs a library that its container lacks, the project is reported as unverified and the library is named. To add one, build your own trusted image and set `AI_WORKBENCH_SANDBOX_IMAGE` or `AI_WORKBENCH_WEB_SANDBOX_IMAGE` to its local name. Do not add secrets or host mounts to the sandbox image. The sandbox uses a container sharing the host kernel and is defense-in-depth, not a guarantee against container-runtime or kernel vulnerabilities.

Supported generation API:

- `POST /api/generation/runs` accepts multipart `requirements` files, optional `source_zip`, and optional `deployment_target`; it returns a run ID while the supervisor prepares a plan.
- `POST /api/generation/runs` also accepts optional `ai_provider` (`ollama`, `cloudflare`, `gemini`, `groq`, or `openrouter`) and `ai_model` fields; the selected provider/model is saved with the run and reused for retries.
- `GET /api/ai/providers` reports provider readiness, model defaults, and the environment variable needed for cloud credentials without returning any key values.
- `GET /api/generation/runs/{run_id}` returns its status, plan, agent review, and verification report, including bounded sandbox-test output and result status.
- `POST /api/generation/runs/{run_id}/approve` accepts the reviewed plan and `acknowledge_questions`; approval is required before generation starts.
- `POST /api/generation/runs/{run_id}/cancel` cancels an active run cooperatively. An Ollama request already in progress must return before the worker stops.
- `POST /api/generation/runs/{run_id}/retry` retries a failed or cancelled run, or recovers a run marked interrupted after a backend restart. Analysis is repeated before approval; approved generation restarts from its saved plan.
- `GET /api/generation/runs/{run_id}/artifact` downloads the completed ZIP.
- `DELETE /api/generation/runs/{run_id}` deletes a saved run when it is not active.
- `DELETE /api/generation/runs?retention_days=30` removes completed, failed, cancelled, or interrupted runs older than the selected retention period (1–3650 days). Cleanup is manual; awaiting-approval and active runs are retained.
- `GET /api/ai/status` reports Ollama availability and whether the configured model is installed.

Completed run reports include `test_report.sandbox_tests` with `status` (`passed`, `failed`, `timed_out`, or `not_run`), a summary, bounded output, duration, and available return code.

Run state and uploaded input are persisted locally. If the backend restarts during analysis or generation, startup marks the run as interrupted so it can be retried. The UI remembers the latest run ID in browser local storage, restores it when reopened, and provides cancel, retry, and delete controls where applicable. Cancellation is cooperative: a currently running local AI request is not forcibly terminated.

## Legacy workspace endpoints

- `GET /api/health` reports service status.
- `GET /api/workspaces` lists registered workspaces.
- `POST /api/workspaces` registers an existing directory using `{ "name": "My project", "path": "C:\\projects\\my-app" }`.
- `POST /api/workspaces/{workspace_id}/plan` creates the workspace plan using `{ "title": "First release", "goal": "Describe the project goal." }`.
- `POST /api/workspaces/{workspace_id}/plan/suggestions` generates an unsaved plan draft with the optional local AI service.
- `GET /api/workspaces/{workspace_id}/plan` returns the plan and its ordered tasks.
- `PATCH /api/workspaces/{workspace_id}/plan` updates the plan title or goal.
- `POST /api/workspaces/{workspace_id}/plan/tasks` adds a task using `{ "title": "Build the API", "description": "" }`.
- `PATCH /api/workspaces/{workspace_id}/plan/tasks/{task_id}` updates task details, its `todo`, `in_progress`, or `done` status, or its zero-based `sort_order` to reorder it.
- `DELETE /api/workspaces/{workspace_id}` unregisters a workspace without deleting its directory.

## Restart after a reboot (Windows)

1. Start Ollama if it is not already running. If installed, the Ollama desktop app may start it automatically; avoid starting a second server if one is already listening.
2. In PowerShell, confirm the runtime and configured model are available:

   ```powershell
   ollama list
   Invoke-RestMethod http://127.0.0.1:11434/api/tags
   ```

   If Ollama is not running, start the Ollama app or run `ollama serve` in a separate PowerShell window and leave that window open. If the configured model is missing, download it with `ollama pull qwen2.5-coder:3b` (or the value of `AI_WORKBENCH_MODEL`).
3. From the project directory, start the backend:

   ```powershell
   .\.venv\Scripts\Activate.ps1
   python -m uvicorn workbench.main:app --app-dir backend/src --host 127.0.0.1 --port 8765
   ```

   Leave this window open while using the workbench.
4. Open `http://127.0.0.1:8765`. Verify the backend with `Invoke-RestMethod http://127.0.0.1:8765/api/health` and Ollama/model status with `Invoke-RestMethod http://127.0.0.1:8765/api/ai/status`. If the runtime is down or the model has not been downloaded, the UI status indicator explains what to check. The rest of the workbench remains available when Ollama is offline.

## Tests

```powershell
python -m pytest
```

## Development log and resuming work

Use [`CHANGELOG.md`](./CHANGELOG.md) as the compact continuity record. Add a concise entry for each meaningful code, documentation, or behavior change, including its status, validation, and follow-up. Keep the current project state and in-progress work up to date; do not copy the full Git history into the log.

When resuming after an interruption, read `CHANGELOG.md` and `TODO.md` first, then inspect the relevant files and Git diff. Treat the changelog as a navigation aid, not proof that code is committed or tests passed.
