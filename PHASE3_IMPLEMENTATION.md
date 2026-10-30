# Phase 3 — correction reliability

Subsequent budget, checkpoint and queue work is documented in
[PHASE4_IMPLEMENTATION.md](PHASE4_IMPLEMENTATION.md).

Builds on Phase 2 while preserving the five agent roles, existing providers,
approval flow, FastAPI routes and Docker execution boundary.

## Behavior changes

- The sandbox cancellation predicate now returns true only when the worker is
  no longer active. Phase 2 passed the inverse predicate, which could stop a
  healthy container. Worker ownership is checked again after verification.
- Both review and runtime repairs preserve existing test files, including nested
  `tests/` directories, `test_` names and `*_test.py` names. Existing `conftest.py`,
  `pytest.ini`, `.pytest.ini`, `pyproject.toml`, `tox.ini` and `setup.cfg` files
  are protected in full. A repair cannot add new files with these configuration
  names. New tests are allowed and become protected for subsequent repairs.
- Packaging templates are applied before comparing candidates, so merely
  omitting files that the template recreates is correctly rejected as no change.
- Failure fingerprints hash error details and failing test identifiers rather
  than the final sandbox marker or pytest timing footer. Assertion values are
  retained, so different failures can use the remaining retry allowance.
  Static Python/JSON errors are classified as syntax failures.
- Runtime audit records are persisted before a model call. Rejected candidates,
  model failures, failed verification, timeouts, cancellation and restart
  interruption have terminal outcomes. Each candidate retains its own test
  result; earlier failures no longer remain pending after a later success.
- Retry starts from the saved inputs with an empty runtime repair history and
  no stale verification status. Existing run-level token usage remains intact.
- The run UI shows the recorded repair error or diagnostic summary as text.

## Validation

From the repository root:

```bash
PYTHONPATH=backend/src python -m pytest -q
```

`tests/test_correction_reliability.py` exercises the real service with fake
agents and sandbox results, including cancellation callbacks, mutation/deletion
of nested tests, configuration injection, unchanged candidates, unsafe paths,
static repair, repeated/distinct failures, reviewer/model rejection, three-repair
exhaustion, timeout, restart recovery and retry isolation.

## Limits and next work

These are regression checks, not live Ollama or Docker integration tests. The
existing `not_run` policy still permits an explicitly unverified artifact.
Test/configuration preservation prevents specific forms of verification
weakening; it is not proof against hostile generated code or incomplete tests.
Changing protected configuration requires a new generation run rather than a
repair that edits its verification baseline. Fingerprint matching is a bounded
heuristic and cannot establish semantic equivalence between failures.

Provider budget preflight, durable queues, resumable stage checkpoints,
incremental patch transactions, wider runtime support and authentication/origin
protection remain separate work. Run a real Docker/Ollama smoke test locally
before relying on unattended generation.
