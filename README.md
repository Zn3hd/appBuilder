# AI Workbench

Local-first backend for a desktop AI software workbench. It provides a persistent registry of local project workspaces and one project plan with ordered tasks per workspace. Registering or unregistering a workspace does not modify or delete project files.

## Requirements

- Python 3.11 or newer

## Run on Windows

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -e ".[dev]"
python -m uvicorn workbench.main:app --app-dir backend/src --host 127.0.0.1 --port 8765 --reload
```

The API is available at `http://127.0.0.1:8765`; interactive API docs are at `/docs`.

Set `AI_WORKBENCH_DATA_DIR` to choose where the local SQLite database is stored. The default is the platform's user data directory under `AIWorkbench`.

## Optional local AI

AI plan suggestions use Ollama on your own machine; the backend does not require a paid model subscription and does not send project files to the model. Install Ollama, start it, then download the default model:

```powershell
ollama pull qwen2.5-coder:3b
```

The model can be changed with `AI_WORKBENCH_MODEL`; the Ollama URL can be changed with `AI_WORKBENCH_OLLAMA_URL` (default `http://127.0.0.1:11434`). Without Ollama, the rest of the API continues to work; plan suggestion requests return `503`.

`POST /api/workspaces/{workspace_id}/plan/suggestions` accepts `{ "description": "Describe the software project and what you want to build." }`. It returns a suggested title, goal, and ordered task list as a draft; it does not create or modify the saved plan. The request only sends the workspace name and description, not the workspace path or its files.

## Endpoints

- `GET /api/health` reports service status.
- `GET /api/workspaces` lists registered workspaces.
- `POST /api/workspaces` registers an existing directory using `{ "name": "My project", "path": "C:\\projects\\my-app" }`.
- `POST /api/workspaces/{workspace_id}/plan` creates the workspace plan using `{ "title": "First release", "goal": "Describe the project goal." }`.
- `POST /api/workspaces/{workspace_id}/plan/suggestions` generates an unsaved plan draft with the optional local AI service.
- `GET /api/workspaces/{workspace_id}/plan` returns the plan and its ordered tasks.
- `PATCH /api/workspaces/{workspace_id}/plan` updates the plan title or goal.
- `POST /api/workspaces/{workspace_id}/plan/tasks` adds a task using `{ "title": "Build the API", "description": "" }`.
- `PATCH /api/workspaces/{workspace_id}/plan/tasks/{task_id}` updates task details or its `todo`, `in_progress`, or `done` status.
- `DELETE /api/workspaces/{workspace_id}` unregisters a workspace without deleting its directory.

## Tests

```powershell
python -m pytest
```
