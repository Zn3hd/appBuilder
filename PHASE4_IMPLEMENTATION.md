# Phase 4 — execution controls and resumable development runs

Preserves the five existing agent roles, provider adapters, approval gate,
generated ZIP format and isolated Python test runner.

## Token budget admission

`budgets.py` stores estimated usage and outstanding call reservations in SQLite.
`BEGIN IMMEDIATE` serializes reservations, so concurrent requests cannot admit
the same remaining allowance. Each generation-agent call reserves its estimated
prompt size (characters divided by four) plus a response allowance, then settles
against reported usage or response-size estimates. Parse failures still count.
If a submitted request fails without usage metadata, its full reservation is
charged conservatively. Unsettled reservations survive process interruption.

- `WORKBENCH_<PROVIDER>_DAILY_TOKEN_CAP` and existing `[daily_token_caps]` values
  now gate calls before inference. Providers without configured caps remain uncapped.
- `WORKBENCH_RUN_TOKEN_CAP` optionally limits one generation run across all
  providers, dates, retries and resumes.
- `WORKBENCH_RESPONSE_TOKEN_ALLOWANCE` sets the per-call output estimate;
  default: 4096 tokens. These integer settings must be positive.
- Daily limits use UTC dates. Existing `daily-usage.json` totals migrate once.
- Budget rejection never triggers provider fallback. Availability fallback
  receives a separate reservation against the local provider and run budget.

These are admission controls over token estimates, not provider billing limits:
an actual response can exceed its reservation, tokenizers differ, and SDK
transport retries are not independently measured. Subsequent calls are blocked
once the recorded total leaves insufficient allowance. Provider-side monetary
limits remain necessary for hard spending caps. The legacy, local-only workspace
plan-suggestion endpoint is outside the generation-agent budget ledger.

## Checkpoint resume

Successful schema-validated model responses are written atomically beneath
each run's `checkpoints/` directory. Keys include a version, prompts, response
schema, role and configured model/fallback routing. Source excerpts include full
content digests, so edits beyond an excerpt invalidate its checkpoint identity.
Checkpoint files contain responses and routing, not full prompts or credentials.

`POST /api/generation/runs/{id}/resume` restarts a failed, cancelled or interrupted
run using matching checkpoints. It preserves approved plans and does not approve
an analysis-only run automatically. Corrupt matching checkpoints fail closed;
use **Retry run** to regenerate from the start. Changed prompts or routing miss
the cache. **Resume saved progress** is available in the run UI, with the number
of reused steps displayed. In-flight cancelled workers cannot save responses.

Resume reconstructs the pipeline and skips matching model calls; it is not a
snapshot of a running model or container. Path validation, protected-test checks,
review gates, syntax checks and sandbox execution run again. Test results are
never cached. Ordinary retry does not reuse model checkpoints, resets effective
routing to the configured provider, and preserves run-level usage totals.

## Durable job dispatch

`jobs.py` records accepted analysis/generation jobs in SQLite before background
dispatch. Job identity includes the run, worker attempt and stage. Dispatch is
serial and duplicate jobs are idempotent. Waiting jobs survive restarts and are
automatically dispatched when the API starts; already-running interrupted jobs
require explicit resume or retry. Cancellation and stale attempts prevent dispatch.
Shutdown stops the dispatcher, preserves pending jobs and invalidates active
worker attempts. Provider calls already in flight stop cooperatively on return.

A Windows/POSIX data-directory lock enforces one API server process per data
directory. Use one Uvicorn worker. This is a local serial queue, not a distributed
worker system. Persistence covers process restarts; no guarantee is made about
filesystem loss, deleting local state or power failure during file writes.

## Automated verification

```bash
PYTHONPATH=backend/src python -m pytest -q
```

Opt-in real Docker tests require a trusted local sandbox image:

```bash
docker build -t ai-workbench-python-sandbox:1 sandbox
WORKBENCH_LIVE_SANDBOX=1 PYTHONPATH=backend/src python -m pytest -q tests/test_live_sandbox.py

docker build -t ai-workbench-web-sandbox:1 sandbox/web
WORKBENCH_LIVE_WEB_SANDBOX=1 PYTHONPATH=backend/src python -m pytest -q tests/test_live_web_sandbox.py tests/test_live_repair_agent.py
```

On PowerShell, set `$env:WORKBENCH_LIVE_SANDBOX = "1"` and run the pytest command.
The GitHub Actions workflow runs the normal suite on Python 3.11/3.12 and a
separate Docker integration job. That job covers pass/fail, cancellation, timeout
and a full correction cycle using deterministic model doubles and real containers.
It needs no cloud-provider credentials and runs no generated application on the host.

## Remaining release checks and boundaries

- Verify real local Ollama models and live cloud identifiers/credentials separately.
- Run a Windows startup/resume smoke test on the user's machine.
- Generation still supports Python runtime tests and Python/JSON static checks;
  other target runtimes remain unverified. Sandbox `not_run` remains explicitly unverified.
- Repair candidates are full project responses, not incremental patch transactions.
- Host and same-origin write checks are implemented; originless CLI clients are
  supported. Authentication and multi-user/network hosting remain separate work.
  Keep this local-first service bound to loopback.
