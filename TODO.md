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
- [x] Add packaging profiles for local Python 3.12, Windows PyInstaller and Inno Setup, and Dockerized Python 3.12, Node.js 22, Go 1.26, and Java 21 Spring Boot services, with artifact checks.
- [x] Build the sandbox image and perform a live Docker integration test.
- [x] Add OCR and broader document support, plus per-requirement traceability.
- [x] Decide to add macOS-native application packaging as a supported PyInstaller app-bundle profile, alongside the existing Windows and Docker packaging templates.
- [x] Add LangChain provider adapters for Ollama/Qwen, Gemini Flash, Groq, OpenRouter, and Cloudflare Workers AI with environment-only cloud credentials.
- [x] Add editable per-role provider/model defaults, context-agent model routing, cloud consent, rate-limit retries, optional local fallback, and run/daily token estimates.

## Next

- [x] Add bounded independent-review repair and runtime correction loops (Phases 1–2).
- [x] Correct sandbox cancellation, protect verification files during repairs, and persist terminal correction outcomes (Phase 3).
- [x] Test generated web apps with Playwright, and repair failing tests with mini-SWE-agent inside the test container.
- [ ] Verify the correction loop, including the repair agent, with live models and Docker, including cancellation and one intentionally failing Python test.
- [x] Add provider budget preflight before generation-agent calls, with persistent reservations.
- [x] Add validated model checkpoints, explicit resume and a durable serial job queue.
- [x] Add Python 3.11/3.12 CI and opt-in real Docker regression coverage.
- [x] Fix queue thread exhaustion, blocking upload parsing, browser-origin protection, provider timeouts, and mixed-PDF extraction; add audit regression coverage.
- [ ] Verify GitHub Actions results and a Windows/Ollama smoke test before release.

- [ ] Configure cloud provider credentials locally and verify the selected model identifiers against each provider before making a live cloud run.
- [ ] Set account-specific daily token caps in `ai_role_defaults.toml` or the documented environment variables, then review usage estimates during local testing.
