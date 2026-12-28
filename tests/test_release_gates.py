"""Regression coverage for independent review and sandbox release gates."""
import logging

from workbench.generation import GenerationService
from workbench.sandbox import SandboxTestResult


class Agent:
    def __init__(self, blocked=False):
        self.blocked = blocked
        self.reviews = 0
        self.generations = 0

    def generate_json(self, system_prompt, user_prompt):
        if "supervisor agent" in system_prompt:
            return {"summary": "Build app", "deployment_target": "Local Python", "requirements": ["App runs"],
                    "assumptions": [], "questions": [], "tasks": [{"title": f"Implement {i}", "description": "Make app run", "acceptance_criteria": ["App runs"]} for i in range(3)]}
        if "context agent" in system_prompt:
            return {"summary": "No sources", "relevant_paths": []}
        if "code generator agent" in system_prompt:
            self.generations += 1
            return {"summary": "Generated", "files": [{"path": "main.py", "content": "print('ok')\n"}]}
        if "independent code review agent" in system_prompt:
            self.reviews += 1
            return {"summary": "Reviewed", "findings": ([{"severity": "high", "path": "main.py", "line": 1,
                    "finding": "Unresolved issue", "recommendation": "Fix it"}] if self.blocked else [])}
        if "tester agent" in system_prompt:
            return {"summary": "Check app", "checks": [{"requirement": "App runs", "verification": "Execute and check output"}]}
        raise AssertionError(system_prompt)


def run(tmp_path, agent, sandbox_status):
    service = GenerationService(tmp_path, agent, logging.getLogger("test-gate"))
    service.sandbox.run_python_tests = lambda files, cancelled=None: SandboxTestResult(status=sandbox_status, summary=sandbox_status)
    run_id = service.create_run([("requirements.md", b"Build a runnable local Python application for users to check their notes. Include useful errors, basic validation, a README, and automated verification of the expected output.")], None, "Local Python")
    service.analyze(run_id)
    service.approve(run_id)
    service.generate(run_id)
    return service.get_run(run_id)


def test_repeated_high_severity_finding_blocks_release(tmp_path):
    agent = Agent(blocked=True)
    result = run(tmp_path, agent, "passed")
    assert result["status"] == "failed"
    assert "unresolved" in result["error"]
    assert agent.generations == 2  # stop after first unchanged repair result
    assert agent.reviews == 2


def test_sandbox_failure_blocks_release(tmp_path):
    result = run(tmp_path, Agent(), "failed")
    assert result["status"] == "failed"
    assert "sandbox tests failed" in result["error"]


def test_sandbox_timeout_blocks_release(tmp_path):
    result = run(tmp_path, Agent(), "timed_out")
    assert result["status"] == "failed"


def test_missing_sandbox_is_explicitly_unverified(tmp_path):
    result = run(tmp_path, Agent(), "not_run")
    assert result["status"] == "complete"
    assert result["verification_status"] == "unverified"
    assert "Unverified" in result["stage"]


def test_passed_sandbox_is_verified(tmp_path):
    result = run(tmp_path, Agent(), "passed")
    assert result["status"] == "complete"
    assert result["verification_status"] == "verified"


def test_repairs_ask_for_more_thinking_than_first_drafts(tmp_path):
    asked = []

    class Client:
        def __init__(self, agent):
            self.agent = agent
            self.thinking = "low"

        def generate_json(self, system_prompt, user_prompt):
            if "code generator agent" in system_prompt:
                asked.append(self.thinking)
            return self.agent.generate_json(system_prompt, user_prompt)

    agent = Agent(blocked=True)
    service = GenerationService(
        tmp_path, agent, logging.getLogger("test-gate"),
        ai_client_factory=lambda provider, model: Client(agent),
    )
    run_id = service.create_run([("requirements.md", b"Build a runnable local Python application for users to check their notes. Include useful errors, basic validation, a README, and automated verification of the expected output.")], None, "Local Python")
    service.analyze(run_id)
    service.approve(run_id)
    service.generate(run_id)

    assert asked == ["low", "medium"]
