# AI Workbench To-Do

## Done

- [x] Register and list local project workspaces.
- [x] Persist workspaces, plans, and ordered tasks in SQLite.
- [x] Create, update, and delete workspaces; create and update plans and tasks.
- [x] Validate API inputs and cover the main workspace and plan flows with tests.
- [x] Add optional Ollama-backed plan suggestions. Suggestions are drafts and do not change the saved plan.
- [x] Install Ollama and download `qwen2.5-coder:3b`.
- [x] Start the backend at `http://127.0.0.1:8765` and verify a live plan suggestion.

## Completed

- [x] Add a frontend flow to register/select a workspace, enter a project description, review an AI plan draft, and explicitly save it.
- [x] Add task reordering to the API and frontend.
- [x] Improve AI suggestion controls: configurable task count, clearer model/runtime status, and useful error messages in the UI.
- [x] Add more tests for Ollama HTTP errors, timeouts, malformed responses, and longer-term API behavior.
- [x] Document how to restart the backend and confirm Ollama is available after a reboot.
- [x] Add requirement-document and optional source-ZIP uploads with validation and bounded, text-only source context.
- [x] Add supervisor plans with requirements, assumptions, questions, tasks, acceptance criteria, and an explicit approval gate.
- [x] Add sequential context, code-generation, review, and tester agents with ZIP output and safe non-executing syntax checks.
- [x] Maintain a concise development change log for current status, implemented work, validation, and next steps.
- [x] Add generation cancellation, manual retention cleanup, restart recovery, and retry support.
- [x] Add fail-closed Docker sandbox support for generated Python tests with network, filesystem, resource, and timeout restrictions.

## Next

1. [ ] Build the sandbox image and perform a live Docker integration test when a container runtime is available.
2. [ ] Add OCR and broader document support, plus per-requirement traceability.
3. [ ] Add target-specific packaging templates and end-to-end checks for supported deployment targets.
