# Release-gate and review-loop improvements

This records the original release-gate patch. Later implementation details and
current limitations are in `PHASE2_IMPLEMENTATION.md`, `PHASE3_IMPLEMENTATION.md`
and `PHASE4_IMPLEMENTATION.md`.

This patch preserves the existing five-agent architecture, provider selection, approval workflow, API routes, and ZIP packaging.

## Implemented

- Code-review blockers (`critical` or `high`) trigger a bounded repair loop (up to three attempts), with a fresh independent review after every repair.
- The loop stops early when the reviewer's high/critical findings repeat unchanged.
- Unresolved critical/high findings prevent a run from being marked complete.
- Sandbox results `failed` and `timed_out` prevent release; `passed` yields `verification_status: verified`.
- Sandbox result `not_run` yields `verification_status: unverified` and a visible warning in the web UI. **This remains a downloadable artifact for compatibility with local-first projects without Python tests. It is not a verified release.**
- The public run state records the number of review repair attempts.
- Five focused regression tests cover blockers, sandbox failure, timeout, and verification labels.

## Not yet implemented

- Sandbox-test-driven code repair (failed tests currently block release, rather than automatically re-entering code generation).
- Durable worker queues, per-stage checkpoints, token budget preflight, and API authentication/origin protection.
- Comprehensive integration/security testing with live Ollama, cloud providers, and Docker.

## Run tests

From the project root:

```bash
PYTHONPATH=backend/src python -m pytest -q
```

## Release policy caveat

The `verified` label means the existing Python sandbox tests passed and the independent reviewer found no high/critical issues. It is **not** a guarantee of functional correctness, complete requirement coverage, or security. Non-Python targets may be `unverified` until appropriate runtime tests are added.
