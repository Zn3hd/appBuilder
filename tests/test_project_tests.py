"""Choosing, checking and running the tests that the tester agent writes."""
from io import BytesIO
import logging
import zipfile

import pytest

from test_release_gates import Agent
from workbench import sandbox_runner
from workbench.generation import GenerationService
from workbench.project_tests import project_kind
from workbench.sandbox import DockerTestSandbox, SandboxTestResult


WEB_APP = "import os\nfrom flask import Flask\napp = Flask(__name__)\nif __name__ == '__main__':\n    app.run(host='0.0.0.0', port=int(os.environ.get('PORT', '8000')))\n"
BROWSER_TEST = "def test_home(page):\n    page.goto('/')\n"
REQUIREMENTS = b"Build a runnable local Python application for users to check their notes. Include useful errors, basic validation, a README, and automated verification of the expected output."


@pytest.mark.parametrize(("files", "kind"), [
    ({"main.py": WEB_APP}, "web"),
    ({"main.py": "from app import app\n", "app/__init__.py": "from fastapi import FastAPI\n"}, "web"),
    ({"main.py": "import django.core.management\n"}, "web"),
    ({"main.py": "from http.server import HTTPServer\ndef broken(:\n"}, "web"),
    ({"main.py": "print('ok')\n"}, "python"),
    ({"main.py": "# from flask import Flask\nimport flasky\n"}, "python"),
    ({"main.py": "print('ok')\n", "tests/test_web.py": "from flask import Flask\n"}, "python"),
    ({"app.py": WEB_APP}, "python"),
    ({"server.js": "require('express')\n", "package.json": "{}"}, "other"),
])
def test_project_kind_decides_which_tests_and_container_are_used(files, kind):
    assert project_kind(files) == kind


class PreparedAgent(Agent):
    """Returns one prepared answer per tester call and records what it was asked."""

    def __init__(self, *answers, source=WEB_APP):
        super().__init__()
        self.answers = list(answers)
        self.source = source
        self.tester_prompts = []
        self.repairs = []

    def generate_json(self, system_prompt, user_prompt):
        if "tester agent" in system_prompt:
            self.tester_prompts.append(user_prompt)
            files = self.answers[min(len(self.tester_prompts), len(self.answers)) - 1]
            return {"summary": "Check app", "checks": [{"requirement": "App runs", "verification": "Open it"}],
                    "files": [{"path": path, "content": content} for path, content in files.items()]}
        if "code generator agent" in system_prompt:
            self.generations += 1
            files = {"main.py": self.source}
            if self.generations > 1 and self.repairs:
                files = self.repairs.pop(0)
            return {"summary": "Generated", "files": [{"path": path, "content": content} for path, content in files.items()]}
        return super().generate_json(system_prompt, user_prompt)


def build(tmp_path, agent, *results, target="Local Python"):
    """Run a project, returning the finished run, the files of each test run, and the ZIP."""
    service = GenerationService(tmp_path, agent, logging.getLogger("test-tester"))
    tested, results = [], list(results) or [SandboxTestResult(status="passed", summary="passed")]

    def sandbox(files, cancelled=None):
        tested.append(dict(files))
        return results[min(len(tested), len(results)) - 1]

    service.sandbox.run_python_tests = sandbox
    run_id = service.create_run([("requirements.md", REQUIREMENTS)], None, target)
    service.analyze(run_id)
    service.approve(run_id)
    service.generate(run_id)
    run = service.get_run(run_id)
    archive = {}
    if run["status"] == "complete":
        with zipfile.ZipFile(service.get_artifact(run_id)) as project:
            archive = {name: project.read(name).decode() for name in project.namelist()}
    return run, tested, archive


PASSED = SandboxTestResult(status="passed", summary="passed")
FAILED = SandboxTestResult(status="failed", summary="failed", output="E   AssertionError: wrong title")
BROKEN = SandboxTestResult(status="failed", summary="failed", output="NameError: name 'pagge' is not defined",
                           broken_tests=["tests/test_browser.py"])


def test_web_apps_get_browser_tests_in_the_run_and_the_zip(tmp_path):
    agent = PreparedAgent({"tests/test_browser.py": BROWSER_TEST})

    run, tested, archive = build(tmp_path, agent)

    assert run["verification_status"] == "verified"
    assert "Playwright" in agent.tester_prompts[0]
    assert tested[0]["tests/test_browser.py"] == BROWSER_TEST
    assert archive["tests/test_browser.py"] == BROWSER_TEST
    assert "playwright install chromium" in archive["TEST_PLAN.md"]


def test_other_python_projects_get_plain_tests(tmp_path):
    agent = PreparedAgent({"tests/test_acceptance.py": "def test_ok(): pass\n"}, source="print('ok')\n")

    run, tested, archive = build(tmp_path, agent)

    assert run["verification_status"] == "verified"
    assert "Playwright" not in agent.tester_prompts[0]
    assert "tests/test_acceptance.py" in tested[0]
    assert "playwright" not in archive["TEST_PLAN.md"]


def test_files_are_ignored_for_projects_the_container_cannot_run(tmp_path):
    class NodeAgent(PreparedAgent):
        def generate_json(self, system_prompt, user_prompt):
            if "code generator agent" in system_prompt:
                return {"summary": "Generated", "files": [{"path": "server.js", "content": "listen()\n"}]}
            return super().generate_json(system_prompt, user_prompt)

    agent = NodeAgent({"tests/test_browser.py": BROWSER_TEST})
    run, tested, _ = build(tmp_path, agent, SandboxTestResult(status="not_run", summary="none"), target="My own server")

    assert run["status"] == "complete"
    assert "tests/test_browser.py" not in tested[0]
    assert len(agent.tester_prompts) == 1


@pytest.mark.parametrize(("answer", "reason"), [
    ({"main.py": "print('replaced')\n"}, "main.py"),
    ({"tests/conftest.py": "import os\n"}, "tests/conftest.py"),
    ({"tests/../main.py": "x = 1\n"}, "main.py"),
    ({"tests/test_browser.py": "def test_home(page:\n"}, "line 1"),
    ({}, "no test file"),
])
def test_unusable_test_files_go_back_to_the_tester_once(tmp_path, answer, reason):
    agent = PreparedAgent(answer, {"tests/test_browser.py": BROWSER_TEST})

    run, tested, archive = build(tmp_path, agent)

    assert len(agent.tester_prompts) == 2
    assert reason in agent.tester_prompts[1]
    assert run["verification_status"] == "verified"
    assert archive["main.py"] == WEB_APP
    assert agent.generations == 1


def test_a_project_without_usable_browser_tests_is_not_called_verified(tmp_path):
    agent = PreparedAgent({"tests/test_browser.py": "def broken(:\n"})

    run, tested, archive = build(tmp_path, agent)

    assert len(agent.tester_prompts) == 2
    assert run["status"] == "complete"
    assert run["verification_status"] == "unverified"
    assert "test files" in run["stage"]
    assert "tests/test_browser.py" not in archive


def test_a_test_that_breaks_while_running_goes_to_the_tester_not_the_repairer(tmp_path):
    fixed = BROWSER_TEST + "    assert True\n"
    agent = PreparedAgent({"tests/test_browser.py": BROWSER_TEST}, {"tests/test_browser.py": fixed})

    run, tested, archive = build(tmp_path, agent, BROKEN, PASSED)

    assert run["verification_status"] == "verified"
    assert agent.generations == 1
    assert "pagge" in agent.tester_prompts[1]
    assert "def test_home" in agent.tester_prompts[1]
    assert archive["tests/test_browser.py"] == fixed
    assert run["runtime_repair_history"] == []


def test_a_test_that_stays_broken_is_dropped_and_reported(tmp_path):
    agent = PreparedAgent({"tests/test_browser.py": BROWSER_TEST})

    run, tested, archive = build(tmp_path, agent, BROKEN, BROKEN, PASSED)

    assert len(agent.tester_prompts) == 2
    assert agent.generations == 1
    assert "tests/test_browser.py" not in tested[2]
    assert "tests/test_browser.py" not in archive
    assert run["verification_status"] == "unverified"
    assert any("tests/test_browser.py" in check["result"] for check in run["test_report"]["static_checks"])


def test_only_the_testers_own_files_are_sent_back(tmp_path):
    broken_elsewhere = FAILED.model_copy(update={"broken_tests": ["tests/test_other.py"]})
    agent = PreparedAgent({"tests/test_browser.py": BROWSER_TEST})
    agent.repairs = [{"main.py": WEB_APP + "# fixed\n"}]

    run, _, _ = build(tmp_path, agent, broken_elsewhere, PASSED)

    assert run["verification_status"] == "verified"
    assert len(agent.tester_prompts) == 1
    assert agent.generations == 2


@pytest.mark.parametrize("returned", [{}, {"tests/test_browser.py": "def test_home(page): pass\n"}])
def test_a_repair_cannot_change_or_drop_the_testers_files(tmp_path, returned):
    agent = PreparedAgent({"tests/test_browser.py": BROWSER_TEST})
    agent.repairs = [{"main.py": WEB_APP + "# fixed\n", **returned}]

    run, tested, archive = build(tmp_path, agent, FAILED, PASSED)

    assert run["verification_status"] == "verified"
    assert tested[1]["tests/test_browser.py"] == BROWSER_TEST
    assert archive["tests/test_browser.py"] == BROWSER_TEST
    assert run["runtime_repair_history"][0]["modified_files"] == ["main.py"]


def run_sandbox(monkeypatch, files, output):
    commands = []

    class Finished:
        returncode = 0

        def __init__(self, command, **_kwargs):
            commands.append(command)
            self.stdin, self.stdout = BytesIO(), BytesIO(output)

        def poll(self):
            return 0

    monkeypatch.setattr("workbench.sandbox.shutil.which", lambda _: "docker")
    monkeypatch.setattr("workbench.sandbox.subprocess.Popen", Finished)
    return DockerTestSandbox(logging.getLogger("test-web")).run_python_tests(files), commands[0]


def test_web_apps_use_the_browser_container_with_the_same_lockdown(monkeypatch):
    web, web_command = run_sandbox(
        monkeypatch, {"main.py": WEB_APP, "tests/test_browser.py": BROWSER_TEST}, b"AI_WORKBENCH_TEST_RESULT=passed\n")
    plain, plain_command = run_sandbox(
        monkeypatch, {"main.py": "print('ok')\n", "tests/test_a.py": "def test_a(): pass\n"}, b"AI_WORKBENCH_TEST_RESULT=passed\n")

    assert web.status == plain.status == "passed"
    assert "ai-workbench-web-sandbox:1" in web_command
    assert "ai-workbench-python-sandbox:1" in plain_command
    for command in (web_command, plain_command):
        assert {"--network=none", "--read-only", "--cap-drop=ALL", "--security-opt=no-new-privileges",
                "--user=65534:65534", "--pull=never"} <= set(command)
        assert not {"-v", "--volume", "--privileged", "--ipc=host"} & set(command)


def test_a_missing_library_is_named_and_not_treated_as_a_failure(monkeypatch):
    result, _ = run_sandbox(
        monkeypatch, {"main.py": WEB_APP, "tests/test_browser.py": BROWSER_TEST},
        b"AI_WORKBENCH_TEST_STARTED\nAI_WORKBENCH_TEST_RESULT=missing:Flask-SocketIO,redis\n")

    assert result.status == "not_run"
    assert "Flask-SocketIO, redis" in result.summary


def test_broken_tests_are_read_from_the_container_report(monkeypatch):
    result, _ = run_sandbox(
        monkeypatch, {"main.py": WEB_APP, "tests/test_browser.py": BROWSER_TEST},
        b'AI_WORKBENCH_TEST_BROKEN=["tests/test_browser.py"]\nAI_WORKBENCH_TEST_RESULT=failed\n')

    assert result.status == "failed"
    assert result.broken_tests == ["tests/test_browser.py"]


@pytest.mark.parametrize(("requirements", "output", "missing"), [
    ("pytest\nNot-Installed-Lib>=1.0  # live updates\n", "ModuleNotFoundError: No module named 'not_installed_lib'", ["Not-Installed-Lib"]),
    ("# comment\n-r other.txt\npytest==8.4.2\n", "ModuleNotFoundError: No module named 'requests'", []),
    ("Not-Installed-Lib\n", "ModuleNotFoundError: No module named 'helpers'", []),
    ("Not-Installed-Lib\n", "AssertionError: wrong title", []),
])
def test_missing_libraries_are_told_apart_from_bugs(tmp_path, requirements, output, missing):
    (tmp_path / "requirements.txt").write_text(requirements)
    (tmp_path / "helpers").mkdir()

    assert sandbox_runner.missing_libraries(tmp_path, output) == missing


def test_app_log_leaves_out_request_lines_that_change_every_time():
    log = 'INFO: 127.0.0.1:50312 - "GET / HTTP/1.1" 500 Internal Server Error\nTraceback (most recent call last):\nKeyError: \'text\'\n'

    assert sandbox_runner.readable_log(log) == "Traceback (most recent call last):\nKeyError: 'text'"
