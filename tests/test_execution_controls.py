from helpers import wait_for_run
"""Budget admission, durable dispatch and checkpoint resume regression coverage."""
from concurrent.futures import ThreadPoolExecutor
import json
import logging
import threading

from fastapi.testclient import TestClient
import pytest

from workbench.ai import AIResponseError, AIServiceUnavailableError
from workbench.ai_providers import ROLE_IDS
from workbench.budgets import BudgetExceededError, BudgetLedger, positive_setting
from workbench.checkpoints import checkpoint_key
from workbench.generation import GenerationService
from workbench.jobs import DataDirectoryLock, JobQueue
from workbench.main import create_app
from workbench.sandbox import SandboxTestResult
from test_release_gates import Agent


REQUIREMENTS = b"Build a local Python notes app with persistent storage, safe input validation, documented setup instructions and automated tests for the expected behavior."


def roles(provider="ollama", fallback=False):
    return {role: {"provider": provider, "model": "test-model", "fallback_to_ollama": fallback}
            for role in ROLE_IDS}


def service_run(tmp_path, agent=None):
    service = GenerationService(tmp_path, agent or Agent(), logging.getLogger("execution-controls"))
    run_id = service.create_run([("requirements.md", REQUIREMENTS)], None, "Local Python", role_settings=roles())
    return service, run_id


@pytest.mark.parametrize("value", ["", "0", "-1", "not-a-number", "1.5"])
def test_budget_settings_reject_invalid_values(monkeypatch, value):
    monkeypatch.setenv("WORKBENCH_RUN_TOKEN_CAP", value)
    with pytest.raises(ValueError, match="positive integer"):
        positive_setting("WORKBENCH_RUN_TOKEN_CAP")


def test_concurrent_budget_reservations_cannot_both_admit_excess(tmp_path):
    gate = threading.Barrier(2)

    def reserve(run_id):
        ledger = BudgetLedger(tmp_path)
        gate.wait(timeout=5)
        try:
            return ledger.reserve(run_id, "ollama", 80, 100, None)
        except BudgetExceededError:
            return None

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(reserve, ["one", "two"]))
    assert sum(result is not None for result in results) == 1
    assert BudgetLedger(tmp_path).totals()["ollama"]["reserved_tokens"] == 80


def test_settlement_releases_unused_reservation_and_survives_restart(tmp_path):
    ledger = BudgetLedger(tmp_path)
    reservation = ledger.reserve("one", "ollama", 80, 100, 100)
    ledger.settle(reservation, 10)
    ledger.settle(reservation, 99)  # settlement is idempotent
    restarted = BudgetLedger(tmp_path)
    restarted.reserve("two", "ollama", 80, 100, None)
    assert restarted.totals()["ollama"] == {"tokens": 10, "reserved_tokens": 80}


def test_run_budget_spans_providers_and_utc_day_rollover(tmp_path, monkeypatch):
    ledger = BudgetLedger(tmp_path)
    monkeypatch.setattr(ledger, "today", lambda: "2026-10-29")
    reservation = ledger.reserve("one", "gemini", 80, 100, 100)
    ledger.settle(reservation, 80)
    monkeypatch.setattr(ledger, "today", lambda: "2026-10-30")
    assert ledger.totals() == {}
    with pytest.raises(BudgetExceededError, match="Run token budget"):
        ledger.reserve("one", "ollama", 30, 100, 100)
    ledger.reserve("two", "gemini", 90, 100, 100)


def test_legacy_daily_usage_is_imported_only_once(tmp_path):
    (tmp_path / "daily-usage.json").write_text(json.dumps({
        "date": BudgetLedger.today(), "providers": {"groq": 50},
    }))
    ledger = BudgetLedger(tmp_path)
    assert ledger.totals()["groq"]["tokens"] == 50
    assert ledger.totals()["groq"]["tokens"] == 50
    with pytest.raises(BudgetExceededError):
        ledger.reserve("one", "groq", 51, 100, None)


def test_corrupt_legacy_usage_blocks_admission(tmp_path):
    (tmp_path / "daily-usage.json").write_text("not json")
    with pytest.raises(BudgetExceededError, match="unreadable"):
        BudgetLedger(tmp_path).reserve("one", "ollama", 1, None, None)


@pytest.mark.parametrize("setting", ["WORKBENCH_OLLAMA_DAILY_TOKEN_CAP", "WORKBENCH_RUN_TOKEN_CAP"])
def test_budget_block_happens_before_model_call(tmp_path, monkeypatch, setting):
    class NoCalls(Agent):
        def generate_json(self, *args):
            raise AssertionError("Budget gate must run first")

    monkeypatch.setenv(setting, "1")
    service, run_id = service_run(tmp_path, NoCalls())
    service.analyze(run_id)
    result = service.get_run(run_id)
    assert result["status"] == "failed"
    assert "budget" in result["error"]
    assert result["token_usage"]["total_tokens"] == 0


def test_parse_failure_accounts_for_provider_reported_usage(tmp_path):
    class InvalidJSON:
        def generate_json(self, *args):
            self.last_usage = {"input_tokens": 7, "output_tokens": 3}
            raise AIResponseError("Invalid JSON")

    service, run_id = service_run(tmp_path)
    state, run_dir = service._load(run_id)
    with pytest.raises(AIResponseError):
        service._generate_with_budget(InvalidJSON(), "system", "user", "supervisor", state, run_dir)
    assert service.get_run(run_id)["token_usage"]["total_tokens"] == 10
    assert service.budgets.totals()["ollama"] == {"tokens": 10, "reserved_tokens": 0}


def test_unknown_failed_call_is_conservatively_charged(tmp_path, monkeypatch):
    monkeypatch.setenv("WORKBENCH_RESPONSE_TOKEN_ALLOWANCE", "20")

    class Unavailable:
        def generate_json(self, *args):
            raise AIServiceUnavailableError("Connection failed after submission")

    service, run_id = service_run(tmp_path)
    state, run_dir = service._load(run_id)
    with pytest.raises(AIServiceUnavailableError):
        service._generate_with_budget(Unavailable(), "1234", "5678", "supervisor", state, run_dir)
    assert service.budgets.totals()["ollama"]["tokens"] == 22


def test_daily_cap_cannot_be_bypassed_by_local_fallback(tmp_path, monkeypatch):
    monkeypatch.setenv("WORKBENCH_GEMINI_DAILY_TOKEN_CAP", "1")
    calls = []

    class Tracked(Agent):
        def generate_json(self, *args):
            calls.append("called")
            return super().generate_json(*args)

    service = GenerationService(tmp_path, Tracked(), logging.getLogger("fallback-budget"),
                                ai_client_factory=lambda *args: Tracked())
    run_id = service.create_run([("requirements.md", REQUIREMENTS)], None, "Local Python",
                                role_settings=roles("gemini", fallback=True))
    service.analyze(run_id)
    assert "daily token budget" in service.get_run(run_id)["error"]
    assert calls == []


def test_local_fallback_has_its_own_admission_check(tmp_path, monkeypatch):
    monkeypatch.setenv("WORKBENCH_OLLAMA_DAILY_TOKEN_CAP", "1")
    local_calls = []

    class Cloud:
        def generate_json(self, *args):
            raise AIServiceUnavailableError("Cloud unavailable")

    class Local(Agent):
        def generate_json(self, *args):
            local_calls.append("called")
            return super().generate_json(*args)

    service = GenerationService(tmp_path, Agent(), logging.getLogger("local-budget"),
                                ai_client_factory=lambda provider, model: Cloud() if provider == "gemini" else Local())
    run_id = service.create_run([("requirements.md", REQUIREMENTS)], None, "Local Python",
                                role_settings=roles("gemini", fallback=True))
    service.analyze(run_id)
    result = service.get_run(run_id)
    assert "daily token budget" in result["error"]
    assert local_calls == []
    assert result["daily_usage"]["gemini"]["tokens"] > 0


def test_resume_reuses_models_but_reexecutes_verification(tmp_path):
    agent = Agent()
    service, run_id = service_run(tmp_path, agent)
    service.analyze(run_id)
    service.approve(run_id)
    service.sandbox.run_python_tests = lambda files, cancelled=None: SandboxTestResult(status="timed_out", summary="Timeout")
    service.generate(run_id)
    before = service.get_run(run_id)
    assert before["status"] == "failed"
    calls, usage = agent.generations, before["token_usage"]["total_tokens"]
    service.retry(run_id, resume=True)
    verified = []

    def sandbox(files, cancelled=None):
        verified.append(True)
        return SandboxTestResult(status="passed", summary="Passed")

    service.sandbox.run_python_tests = sandbox
    service.generate(run_id)
    result = service.get_run(run_id)
    assert result["status"] == "complete", result.get("error")
    assert result["checkpoint_hits"] == 3
    assert agent.generations == calls
    assert result["token_usage"]["total_tokens"] == usage
    assert verified == [True]


def test_normal_retry_calls_models_again(tmp_path):
    agent = Agent()
    service, run_id = service_run(tmp_path, agent)
    service.analyze(run_id)
    service.approve(run_id)
    service.sandbox.run_python_tests = lambda files, cancelled=None: SandboxTestResult(status="timed_out", summary="Timeout")
    service.generate(run_id)
    service.retry(run_id)
    service.generate(run_id)
    assert agent.generations == 2
    assert service.get_run(run_id)["checkpoint_hits"] == 0


def test_corrupt_checkpoint_fails_closed_and_fresh_retry_recovers(tmp_path):
    service, run_id = service_run(tmp_path)
    service.analyze(run_id)
    service.approve(run_id)
    state, run_dir = service._load(run_id)
    service._update(run_dir, state, status="failed", error="Synthetic failure")
    service.retry(run_id, resume=True)
    # Existing plan checkpoint is irrelevant to generation. Prime a context
    # checkpoint by running until timeout, then corrupt all saved responses.
    service.sandbox.run_python_tests = lambda files, cancelled=None: SandboxTestResult(status="timed_out", summary="Timeout")
    service.generate(run_id)
    for path in (run_dir / "checkpoints").glob("*.json"):
        path.write_text("{")
    service.retry(run_id, resume=True)
    service.generate(run_id)
    assert "checkpoint is invalid" in service.get_run(run_id)["error"]
    service.retry(run_id)
    service.sandbox.run_python_tests = lambda files, cancelled=None: SandboxTestResult(status="passed", summary="Passed")
    service.generate(run_id)
    assert service.get_run(run_id)["status"] == "complete"


def test_cancelled_model_cannot_save_a_checkpoint(tmp_path):
    class CancellingAgent(Agent):
        def generate_json(self, *args):
            service.cancel(run_id)
            return super().generate_json(*args)

    service, run_id = service_run(tmp_path, CancellingAgent())
    service.analyze(run_id)
    assert service.get_run(run_id)["status"] == "cancelled"
    assert not list((service.root / run_id).glob("checkpoints/*.json"))


def test_queue_is_idempotent_and_can_be_recreated_before_dispatch(tmp_path):
    service, run_id = service_run(tmp_path)
    queue = JobQueue(service)
    job = queue.enqueue(run_id, "analyze")
    assert job == queue.enqueue(run_id, "analyze")
    restarted_queue = JobQueue(service)
    assert restarted_queue.recover() == {run_id}
    restarted_queue.run_pending()
    assert restarted_queue.get(job)["status"] == "done"
    assert service.get_run(run_id)["status"] == "awaiting_approval"


def test_duplicate_dispatches_invoke_agent_once(tmp_path):
    calls = []

    class CountingAgent(Agent):
        def generate_json(self, *args):
            calls.append(True)
            return super().generate_json(*args)

    service, run_id = service_run(tmp_path, CountingAgent())
    queue = JobQueue(service)
    job = queue.enqueue(run_id, "analyze")
    with ThreadPoolExecutor(max_workers=2) as pool:
        list(pool.map(queue.dispatch, [job, job]))
    assert calls == [True]


def test_cancelled_queued_job_is_discarded_without_model_call(tmp_path):
    service, run_id = service_run(tmp_path)
    queue = JobQueue(service)
    job = queue.enqueue(run_id, "analyze")
    service.cancel(run_id)
    queue.run_pending()
    assert queue.get(job)["status"] == "discarded"
    assert service.get_run(run_id)["status"] == "cancelled"


def test_running_job_becomes_interrupted_on_restart(tmp_path):
    service, run_id = service_run(tmp_path)
    queue = JobQueue(service)
    job = queue.enqueue(run_id, "analyze")
    with queue.connection() as db:
        db.execute("UPDATE jobs SET status='running' WHERE id=?", (job,))
    pending = queue.recover()
    assert not pending
    service.recover_interrupted_runs(skip_run_ids=pending)
    assert queue.get(job)["status"] == "interrupted"
    assert service.get_run(run_id)["status"] == "interrupted"


def test_stopped_queue_preserves_pending_work(tmp_path):
    service, run_id = service_run(tmp_path)
    queue = JobQueue(service)
    job = queue.enqueue(run_id, "analyze")
    queue.stop()
    queue.run_pending()
    assert queue.get(job)["status"] == "pending"
    queue.start()
    try:
        queue.run_pending()
        assert queue.get(job)["status"] == "done"
    finally:
        queue.stop()
        queue.join()


def test_second_server_cannot_own_same_data_directory(tmp_path):
    first, second = DataDirectoryLock(tmp_path), DataDirectoryLock(tmp_path)
    first.acquire()
    try:
        with pytest.raises(RuntimeError, match="single API worker"):
            second.acquire()
    finally:
        first.release()
    second.acquire()
    second.release()


def test_api_resume_dispatches_saved_work(tmp_path):
    agent = Agent()
    app = create_app(tmp_path, ai_client=agent)
    with TestClient(app) as client:
        service = app.state.generation_service
        run_id = service.create_run([("requirements.md", REQUIREMENTS)], None, "Local Python", role_settings=roles())
        service.analyze(run_id)
        service.approve(run_id)
        service.sandbox.run_python_tests = lambda files, cancelled=None: SandboxTestResult(status="timed_out", summary="Timeout")
        service.generate(run_id)
        service.sandbox.run_python_tests = lambda files, cancelled=None: SandboxTestResult(status="passed", summary="Passed")
        response = client.post(f"/api/generation/runs/{run_id}/resume")
        if response.status_code == 202:
            wait_for_run(client, response.json()["id"])
        assert response.status_code == 202
        result = client.get(f"/api/generation/runs/{run_id}").json()
        assert result["status"] == "complete"
        assert result["checkpoint_hits"] == 3
        assert app.state.job_queue.get(result["job_id"])["status"] == "done"


def test_checkpoint_identity_changes_with_route_schema_and_full_source():
    settings = {"provider": "ollama", "model": "one", "fallback_to_ollama": False}
    key = checkpoint_key("system", "user", "reviewer", {"type": "object"}, settings)
    assert key != checkpoint_key("system", "user", "reviewer", {"type": "array"}, settings)
    assert key != checkpoint_key("system", "user", "reviewer", {"type": "object"}, {**settings, "model": "two"})
    first = GenerationService._serialize_files({"main.py": "#" * 8000 + "first"})
    second = GenerationService._serialize_files({"main.py": "#" * 8000 + "second"})
    assert first != second  # trailing source outside excerpts still changes the digest


def test_pending_job_is_dispatched_on_api_startup(tmp_path):
    called = threading.Event()

    class SignallingAgent(Agent):
        def generate_json(self, *args):
            called.set()
            return super().generate_json(*args)

    agent = SignallingAgent()
    service, run_id = service_run(tmp_path, agent)
    queue = JobQueue(service)
    job = queue.enqueue(run_id, "analyze")
    app = create_app(tmp_path, ai_client=agent)
    with TestClient(app):
        assert called.wait(timeout=5)
        # Wait on serial dispatcher rather than racing the startup worker.
        app.state.job_queue.run_pending()
        assert app.state.job_queue.get(job)["status"] == "done"
        assert app.state.generation_service.get_run(run_id)["status"] == "awaiting_approval"


def test_stale_pending_job_does_not_hide_new_attempt_from_recovery(tmp_path):
    service, run_id = service_run(tmp_path)
    queue = JobQueue(service)
    job = queue.enqueue(run_id, "analyze")
    service.cancel(run_id)
    service.retry(run_id)
    pending = queue.recover()
    assert pending == set()
    service.recover_interrupted_runs(skip_run_ids=pending)
    assert queue.get(job)["status"] == "discarded"
    assert service.get_run(run_id)["status"] == "interrupted"
