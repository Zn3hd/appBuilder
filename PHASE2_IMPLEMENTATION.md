# Phase 2 — runtime self-correction

For subsequent cancellation, verification-protection and audit-history fixes,
see [PHASE3_IMPLEMENTATION.md](PHASE3_IMPLEMENTATION.md).

Preserves the existing five agent roles, FastAPI endpoints, Ollama/provider selection, and Docker sandbox.

- `diagnostics.py`: deterministic classification of Python test and static syntax errors.
- `correction.py`: bounded retry policy (3 repairs) and repeated-failure detection.
- `repair_models.py`: structured correction attempt history.
- `generation.py`: after the existing independent code review, run static checks and sandbox; on repairable failure, ask existing code generator for a corrected full candidate, protect original test files, independently review, and rerun all supported tests. Fail closed on remaining failures and timeouts.
- UI: displays persisted runtime correction history when available.
- `tests/test_phase2.py`: classifier, loop policy, and mocked end-to-end correction.

## Limitations

Only Python syntax, JSON syntax and the existing Docker/pytest runner are verified. The correction model currently returns a complete candidate rather than an incremental patch; it is independently validated and tested before release, but this is not a transactional per-file patch API. The existing unverified status for sandbox `not_run` remains. Full Docker/Ollama integration, threat-model testing, budget enforcement, and resumable checkpoints are future work. Phase 3 extends test history to include attempts failing before candidate validation.

## Run tests

`PYTHONPATH=backend/src python -m pytest -q`
