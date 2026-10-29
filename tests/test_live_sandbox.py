"""Opt-in real Docker coverage, also run by GitHub Actions without model credentials."""
import logging
import os
from time import monotonic

import pytest

from workbench.generation import GenerationService
from workbench.sandbox import DockerTestSandbox
from test_release_gates import Agent


pytestmark = pytest.mark.skipif(os.environ.get("WORKBENCH_LIVE_SANDBOX") != "1",
                                reason="Set WORKBENCH_LIVE_SANDBOX=1 after building the sandbox image")


def test_real_docker_pass_and_fail():
    sandbox = DockerTestSandbox(logging.getLogger("live-sandbox"))
    passed = sandbox.run_python_tests({"tests/test_math.py": "def test_math(): assert 2 + 3 == 5\n"})
    assert passed.status == "passed", passed.model_dump()
    failed = sandbox.run_python_tests({"tests/test_math.py": "def test_math(): assert 2 + 3 == 6\n"})
    assert failed.status == "failed", failed.model_dump()
    assert "AssertionError" in failed.output or "assert (2 + 3) == 6" in failed.output


def test_real_docker_cancellation():
    sandbox = DockerTestSandbox(logging.getLogger("live-cancel"))
    started = monotonic()
    result = sandbox.run_python_tests({
        "tests/test_slow.py": "import time\ndef test_slow(): time.sleep(60)\n",
    }, cancelled=lambda: monotonic() - started > 1)
    assert result.status == "not_run", result.model_dump()
    assert "cancelled" in result.summary
    assert monotonic() - started < 30


def test_real_docker_timeout(monkeypatch):
    # Exercise the production bootstrap timeout path with a short test deadline.
    import workbench.sandbox as module
    monkeypatch.setattr(module, "_PYTEST_BOOTSTRAP", module._PYTEST_BOOTSTRAP.replace("timeout=60,", "timeout=1,"))
    result = DockerTestSandbox(logging.getLogger("live-timeout")).run_python_tests({
        "tests/test_slow.py": "import time\ndef test_slow(): time.sleep(60)\n",
    })
    assert result.status == "timed_out", result.model_dump()


def test_real_docker_correction_end_to_end(tmp_path):
    class RepairAgent(Agent):
        def generate_json(self, system_prompt, user_prompt):
            if "code generator agent" in system_prompt:
                self.generations += 1
                operation = "-" if self.generations == 1 else "+"
                return {"summary": "Add numbers", "files": [
                    {"path": "main.py", "content": f"def add(a, b): return a {operation} b\n"},
                    {"path": "tests/test_add.py", "content": "from main import add\ndef test_add(): assert add(2, 3) == 5\n"},
                ]}
            return super().generate_json(system_prompt, user_prompt)

    agent = RepairAgent()
    service = GenerationService(tmp_path, agent, logging.getLogger("live-correction"))
    run_id = service.create_run([("requirements.md", b"Build a local Python arithmetic application that adds two numbers correctly, validates user inputs, includes documented setup and regression tests for addition.")], None, "Local Python")
    service.analyze(run_id)
    service.approve(run_id)
    service.generate(run_id)
    result = service.get_run(run_id)
    assert result["status"] == "complete", result.get("error")
    assert result["verification_status"] == "verified"
    assert agent.generations == 2
    assert result["runtime_repair_history"][0]["outcome"] == "verified"
