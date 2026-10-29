"""Correction release gates exercised through the real service, with fake agents and sandbox."""
import logging

import pytest

from workbench.ai import AIServiceUnavailableError
from workbench.correction import protected_verification_changes
from workbench.diagnostics import classify_failure
from workbench.generation import GenerationConflictError, GenerationService
from workbench.sandbox import SandboxTestResult
from test_release_gates import Agent


REQUIREMENTS = b"Build a runnable local Python notes application with useful errors, input validation, documentation and automated verification of expected output."


class CandidateAgent(Agent):
    def __init__(self, transform=None, on_repair=None, block_repair=False):
        super().__init__()
        self.transform = transform
        self.on_repair = on_repair
        self.block_repair = block_repair

    def generate_json(self, system_prompt, user_prompt):
        if "code generator agent" in system_prompt:
            self.generations += 1
            files = {"main.py": f"print({self.generations})\n",
                     "pkg/tests/test_smoke.py": "def test_smoke(): assert True\n",
                     "pkg/widget_test.py": "def test_widget(): assert True\n",
                     "pkg/test_unit.py": "def test_unit(): assert True\n",
                     "conftest.py": "# Original test hooks\n",
                     "pytest.ini": "[pytest]\n"}
            if self.generations > 1:
                if self.on_repair:
                    self.on_repair()
                if self.transform:
                    self.transform(files)
            return {"summary": "Candidate", "files": [
                {"path": path, "content": content} for path, content in files.items()
            ]}
        if "independent code review agent" in system_prompt and self.block_repair:
            self.blocked = self.generations > 1
        return super().generate_json(system_prompt, user_prompt)


def prepare(tmp_path, agent):
    service = GenerationService(tmp_path, agent, logging.getLogger("correction-reliability"))
    run_id = service.create_run([("requirements.md", REQUIREMENTS)], None, "Local Python")
    service.analyze(run_id)
    service.approve(run_id)
    return service, run_id


def failing_sandbox(message="AssertionError: expected 10"):
    return SandboxTestResult(status="failed", summary="Tests failed", output=(
        f"E   {message}\nFAILED pkg/tests/test_smoke.py::test_smoke\n"
        "1 failed in 0.12s\nAI_WORKBENCH_TEST_RESULT=failed\n"
    ))


def assert_blocked(service, run_id):
    result = service.get_run(run_id)
    assert result["status"] == "failed", result
    assert result["artifact"] is None
    with pytest.raises(GenerationConflictError):
        service.get_artifact(run_id)
    return result


def test_sandbox_cancellation_predicate_tracks_actual_run_state(tmp_path):
    service, run_id = prepare(tmp_path, CandidateAgent())

    def sandbox(files, cancelled):
        assert not cancelled(), "Active work must not be cancelled"
        service.cancel(run_id)
        assert cancelled(), "Cancellation must stop the container"
        return SandboxTestResult(status="not_run", summary="Cancelled")

    service.sandbox.run_python_tests = sandbox
    service.generate(run_id)
    result = service.get_run(run_id)
    assert result["status"] == "cancelled"
    assert result["artifact"] is None


@pytest.mark.parametrize("path", ["pkg/tests/test_smoke.py", "pkg/widget_test.py", "pkg/test_unit.py",
                                 "conftest.py", "pytest.ini"])
@pytest.mark.parametrize("remove", [False, True])
def test_runtime_repairs_cannot_weaken_existing_verification(tmp_path, path, remove):
    def change(files):
        if remove:
            files.pop(path)
        else:
            files[path] = "# Disabled\n"

    agent = CandidateAgent(transform=change)
    service, run_id = prepare(tmp_path, agent)
    service.sandbox.run_python_tests = lambda files, cancelled=None: failing_sandbox()
    service.generate(run_id)
    result = assert_blocked(service, run_id)
    record = result["runtime_repair_history"][0]
    assert record["outcome"] == "rejected"
    assert "protected" in record["error"]
    assert path in record["modified_files"]
    assert record["test_status"] == "not_run"
    assert agent.generations == 2


@pytest.mark.parametrize("path", ["pkg/conftest.py", "pyproject.toml", "setup.cfg", "tox.ini", ".pytest.ini"])
def test_new_verification_controls_cannot_be_injected(path):
    assert protected_verification_changes({"main.py": ""}, {"main.py": "", path: ""}) == [path]
    assert not protected_verification_changes({}, {"tests/test_extra.py": "def test_extra(): pass"})


def test_independent_review_repairs_also_protect_tests(tmp_path):
    agent = CandidateAgent(transform=lambda files: files.pop("pkg/widget_test.py"))
    agent.blocked = True
    service, run_id = prepare(tmp_path, agent)
    service.generate(run_id)
    result = assert_blocked(service, run_id)
    assert "Review repair" in result["error"]
    assert "protected" in result["error"]


def test_failure_identity_uses_error_details_not_pytest_footer():
    one = failing_sandbox("AssertionError: expected 10").output
    two = failing_sandbox("AssertionError: expected 11").output
    first = classify_failure("failed", one)
    assert first.fingerprint != classify_failure("failed", two).fingerprint
    assert first.fingerprint == classify_failure("failed", one.replace("0.12s", "12.34s")).fingerprint


@pytest.mark.parametrize("language", ["Python", "JSON"])
def test_static_syntax_failures_have_specific_category(language):
    diagnostic = classify_failure("failed", f"Safe {language} syntax check failed for main.py at line 1: invalid syntax")
    assert diagnostic.category == "syntax_error"


def test_distinct_failures_exhaust_exactly_three_repairs(tmp_path):
    agent = CandidateAgent()
    service, run_id = prepare(tmp_path, agent)
    service.sandbox.run_python_tests = lambda files, cancelled=None: failing_sandbox(
        f"AssertionError: expected {agent.generations}"
    )
    service.generate(run_id)
    result = assert_blocked(service, run_id)
    assert agent.generations == 4
    history = result["runtime_repair_history"]
    assert len(history) == 3
    assert all(item["outcome"] == "verification_failed" for item in history)
    assert all(item["test_status"] == "failed" for item in history)


def test_identical_failure_stops_without_another_model_call(tmp_path):
    agent = CandidateAgent()
    service, run_id = prepare(tmp_path, agent)
    service.sandbox.run_python_tests = lambda files, cancelled=None: failing_sandbox()
    service.generate(run_id)
    result = assert_blocked(service, run_id)
    assert agent.generations == 2
    assert result["runtime_repair_history"][0]["outcome"] == "verification_failed"


def test_each_attempt_keeps_its_own_verification_result(tmp_path):
    agent = CandidateAgent()
    service, run_id = prepare(tmp_path, agent)

    def sandbox(files, cancelled=None):
        assert not cancelled()
        if agent.generations < 3:
            return failing_sandbox(f"AssertionError: expected {agent.generations}")
        return SandboxTestResult(status="passed", summary="Passed")

    service.sandbox.run_python_tests = sandbox
    service.generate(run_id)
    result = service.get_run(run_id)
    assert result["status"] == "complete", result.get("error")
    assert [item["outcome"] for item in result["runtime_repair_history"]] == ["verification_failed", "verified"]
    assert [item["test_status"] for item in result["runtime_repair_history"]] == ["failed", "passed"]
    assert service.get_artifact(run_id).is_file()


def test_model_failure_is_recorded_before_candidate_exists(tmp_path):
    def unavailable():
        raise AIServiceUnavailableError("Local model unavailable")

    service, run_id = prepare(tmp_path, CandidateAgent(on_repair=unavailable))
    service.sandbox.run_python_tests = lambda files, cancelled=None: failing_sandbox()
    service.generate(run_id)
    record = assert_blocked(service, run_id)["runtime_repair_history"][0]
    assert record["outcome"] == "rejected"
    assert "unavailable" in record["error"]
    assert not record["modified_files"]


def test_reviewer_rejection_is_recorded(tmp_path):
    service, run_id = prepare(tmp_path, CandidateAgent(block_repair=True))
    service.sandbox.run_python_tests = lambda files, cancelled=None: failing_sandbox()
    service.generate(run_id)
    record = assert_blocked(service, run_id)["runtime_repair_history"][0]
    assert record["outcome"] == "rejected"
    assert "independent review" in record["error"]


def test_template_omissions_do_not_count_as_source_changes(tmp_path):
    agent = CandidateAgent(transform=lambda files: files.update({"main.py": "print(1)\n"}))
    service, run_id = prepare(tmp_path, agent)
    service.sandbox.run_python_tests = lambda files, cancelled=None: failing_sandbox()
    service.generate(run_id)
    record = assert_blocked(service, run_id)["runtime_repair_history"][0]
    assert record["outcome"] == "rejected"
    assert "no source changes" in record["error"]
    assert record["modified_files"] == []
    assert agent.reviews == 1


def test_static_failure_is_repaired_before_sandbox_execution(tmp_path):
    class SyntaxAgent(CandidateAgent):
        def generate_json(self, system_prompt, user_prompt):
            response = super().generate_json(system_prompt, user_prompt)
            if "code generator agent" in system_prompt and self.generations == 1:
                response["files"][0]["content"] = "def broken(:\n"
            return response

    agent = SyntaxAgent()
    service, run_id = prepare(tmp_path, agent)
    tested = []

    def sandbox(files, cancelled=None):
        tested.append(files["main.py"])
        return SandboxTestResult(status="passed", summary="Passed")

    service.sandbox.run_python_tests = sandbox
    service.generate(run_id)
    result = service.get_run(run_id)
    assert result["status"] == "complete", result.get("error")
    assert tested == ["print(2)\n"]
    assert result["runtime_repair_history"][0]["category"] == "syntax_error"


def test_repair_timeout_records_result_and_blocks_further_repairs(tmp_path):
    agent = CandidateAgent()
    service, run_id = prepare(tmp_path, agent)
    service.sandbox.run_python_tests = lambda files, cancelled=None: (
        failing_sandbox() if agent.generations == 1
        else SandboxTestResult(status="timed_out", summary="Test deadline reached")
    )
    service.generate(run_id)
    record = assert_blocked(service, run_id)["runtime_repair_history"][0]
    assert record["outcome"] == record["test_status"] == "timed_out"
    assert agent.generations == 2


def test_unsafe_candidate_is_rejected_with_an_audit_record(tmp_path):
    agent = CandidateAgent(transform=lambda files: files.update({"../escape.py": "print('unsafe')"}))
    service, run_id = prepare(tmp_path, agent)
    service.sandbox.run_python_tests = lambda files, cancelled=None: failing_sandbox()
    service.generate(run_id)
    record = assert_blocked(service, run_id)["runtime_repair_history"][0]
    assert record["outcome"] == "rejected"
    assert record["error"]


@pytest.mark.parametrize("stop", ["cancel", "restart"])
def test_interrupted_repair_history_is_finalized_and_retry_starts_clean(tmp_path, stop):
    agent = CandidateAgent()
    service, run_id = prepare(tmp_path, agent)
    agent.on_repair = (lambda: service.cancel(run_id)) if stop == "cancel" else service.recover_interrupted_runs
    service.sandbox.run_python_tests = lambda files, cancelled=None: failing_sandbox()
    service.generate(run_id)
    result = service.get_run(run_id)
    expected = "cancelled" if stop == "cancel" else "interrupted"
    assert result["status"] == expected
    assert result["runtime_repair_history"][0]["outcome"] == expected
    assert result["artifact"] is None
    retry = service.retry(run_id)
    assert retry["runtime_repair_history"] == []
    assert retry["repair_attempts"] == 0
    assert retry["verification_status"] is None
