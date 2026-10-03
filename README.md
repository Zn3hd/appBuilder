# AI Workbench

Local-first AI workbench for turning software requirements into a reviewed project ZIP. Upload detailed documents, optionally include an existing source ZIP as read-only context, approve the supervisor's plan, and let local AI agents generate, review, and prepare a verification report.

## Requirements

- Python 3.11 or newer

## Run on Windows

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -e ".[dev]"
python -m uvicorn workbench.main:app --app-dir backend/src --host 127.0.0.1 --port 8765 --reload
```

The workbench UI is available at `http://127.0.0.1:8765`; interactive API docs are at `/docs`.

Set `AI_WORKBENCH_DATA_DIR` to choose where the local SQLite database is stored. The default is the platform's user data directory under `AIWorkbench`.

The application writes a rotating `app.log` in this same data directory (on Windows, `%LOCALAPPDATA%\AIWorkbench\app.log` by default). It records startup/shutdown, request methods, URL paths, response status codes, durations, and unexpected request errors. Request bodies and query parameters are not logged. The current log is capped at 2 MB, with up to three rotated backups (`app.log.1`, etc.); these local logs are excluded from Git.

## Optional local AI

AI planning and code agents use Ollama on your own machine; the backend does not require a paid model subscription. Only uploaded requirement text and selected text excerpts from an optional source ZIP are sent to the configured Ollama service; archives are not sent as archives or extracted to disk for execution. Install Ollama, start it, then download the default model:

```powershell
ollama pull qwen2.5-coder:3b
```

The model can be changed with `AI_WORKBENCH_MODEL`; the Ollama URL can be changed with `AI_WORKBENCH_OLLAMA_URL` (default `http://127.0.0.1:11434`). Agent requests have a 300-second per-agent timeout by default; adjust it with `AI_WORKBENCH_TIMEOUT_SECONDS`. Without Ollama, health and previously generated artifacts remain available; new planning and generation runs report a service-unavailable error.

The main interface accepts PDF, DOCX, TXT, Markdown, or RST requirements documents (up to 10 files; 12 MB each), an optional source ZIP (up to 25 MB), and a deployment target. Include users, workflows, edge cases, acceptance criteria, data/privacy expectations, constraints, integrations, and the target environment. At least 100 readable characters are required; extracted requirements are capped at 60,000 characters. Scanned PDFs without selectable text require OCR before upload. The supervisor extracts requirements, assumptions, open questions, and ordered tasks with acceptance criteria. Plans with unresolved questions require explicit acknowledgement before approval.

After approval, context, code generation, independent review, and tester agents run sequentially using the configured local Ollama model. The result is a ZIP containing generated source, a verification plan, and an agent report. ZIP source is read as selected text context and is never extracted into a runnable directory. Generated paths are validated and executable/shell-script files and common credential files are rejected. Python and JSON syntax are checked without execution. If generated Python tests are present and the configured trusted local container image is available, pytest runs inside a network-disabled, read-only-root container with no host mounts, dropped Linux capabilities, a non-root user, PID/memory/CPU/tmpfs limits, and a 60-second test timeout (90 seconds overall). No image is pulled automatically. If the container runtime or image is unavailable, the report explicitly says tests were not run. Tests in other languages are not run by this Python sandbox. Generated code remains untrusted, and this workflow does not certify production deployment.

To build the default local test image, install Docker Desktop (or a compatible Docker CLI/runtime) and run from the repository root:

```powershell
docker build --file sandbox/Dockerfile --tag ai-workbench-python-sandbox:1 sandbox
```

The build fetches the Python base image and pytest; test execution itself has no network access. The image only includes pytest by default. If a generated Python project requires additional dependencies for its tests, build a trusted image containing those dependencies and set `AI_WORKBENCH_SANDBOX_IMAGE` to its local image name. Do not add secrets or host mounts to the sandbox image. The sandbox uses a container sharing the host kernel and is defense-in-depth, not a guarantee against container-runtime or kernel vulnerabilities.

Supported generation API:

- `POST /api/generation/runs` accepts multipart `requirements` files, optional `source_zip`, and optional `deployment_target`; it returns a run ID while the supervisor prepares a plan.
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
