# AI Workbench To-Do

## Done

- [x] Register and list local project workspaces.
- [x] Persist workspaces, plans, and ordered tasks in SQLite.
- [x] Create, update, and delete workspaces; create and update plans and tasks.
- [x] Validate API inputs and cover the main workspace and plan flows with tests.
- [x] Add optional Ollama-backed plan suggestions. Suggestions are drafts and do not change the saved plan.
- [x] Install Ollama and download `qwen2.5-coder:3b`.
- [x] Start the backend at `http://127.0.0.1:8765` and verify a live plan suggestion.

## Next

1. [ ] Add a frontend flow to register/select a workspace, enter a project description, review an AI plan draft, and explicitly save it.
2. [ ] Add task reordering to the API and frontend.
3. [ ] Improve AI suggestion controls: configurable task count, clearer model/runtime status, and useful error messages in the UI.
4. [ ] Add more tests for Ollama HTTP errors, timeouts, malformed responses, and longer-term API behavior.
5. [ ] Document how to restart the backend and confirm Ollama is available after a reboot.
