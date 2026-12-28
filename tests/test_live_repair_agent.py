"""Opt-in tests of the repair agent in a real container. The model is scripted."""
import logging
import os
import subprocess
from time import monotonic

import pytest

from test_live_web_sandbox import BROWSER_TEST, FLASK_APP
from test_project_tests import REQUIREMENTS
from test_repair_agent import RepairingAgent
from workbench import repair_agent
from workbench.generation import GenerationService
from workbench.sandbox import DockerTestSandbox

pytestmark = pytest.mark.skipif(os.environ.get("WORKBENCH_LIVE_WEB_SANDBOX") != "1",
                                reason="Set WORKBENCH_LIVE_WEB_SANDBOX=1 after building both sandbox images")

BROKEN_APP = FLASK_APP.replace('request.form["text"]', 'request.form["txt"]')


def left_over(name):
    return subprocess.run(["docker", "ps", "--all", "--quiet", "--filter", f"name={name}"],
                          capture_output=True, text=True, check=True).stdout


@pytest.fixture
def container():
    opened = repair_agent.open_container(
        DockerTestSandbox(logging.getLogger("live-repair")),
        {"main.py": "print('hello')\n", "tests/test_a.py": "def test_a(): assert 1 + 1 == 3\n"}, "python", lambda: None)
    try:
        yield opened
    finally:
        opened.close()
        assert left_over(opened.name) == ""


def test_the_container_has_the_same_lockdown_as_the_tests(container):
    code, status = container.run("id -u; grep -E 'CapEff|NoNewPrivs' /proc/self/status; ls /sys/class/net; touch /usr/x")
    assert code != 0
    assert "65534" in status and "0000000000000000" in status and "NoNewPrivs:\t1" in status
    assert "Read-only file system" in status
    assert [line for line in status.splitlines() if line in {"lo", "eth0"}] == ["lo"]


def test_commands_edit_the_project_and_run_its_tests(container):
    code, output = container.run("python /work/checks/run_tests.py python 45")
    assert code == 0 and "RESULT=failed" in output and "assert (1 + 1) == 3" in output

    # Longer than a Windows command line may be.
    long_text = "x = 1  # " + "é" * 40_000
    code, output = container.run(f"cat > extra.py <<'EOF'\n{long_text}\nEOF\nmkdir -p tests/__pycache__; printf '\\xff\\xfe' > tests/__pycache__/a.bin; printf '\\xff' > data.bin")
    assert code == 0, output

    files = container.files()
    assert files["main.py"] == "print('hello')\n"
    assert files["extra.py"] == long_text + "\n"
    assert set(files) == {"main.py", "extra.py", "tests/test_a.py"}


def test_slow_and_background_commands_do_not_hang(container, monkeypatch):
    monkeypatch.setattr(repair_agent, "COMMAND_SECONDS", 2)
    started = monotonic()
    code, output = container.run("echo begun; sleep 100")
    assert code == 124 and "begun" in output and "stopped after 2 seconds" in output

    container.run("sleep 100 &")
    assert monotonic() - started < 40
    assert container.run("echo still here") == (0, "still here\n")


def test_a_missing_image_means_the_agent_is_unavailable():
    sandbox = DockerTestSandbox(logging.getLogger("live-repair"), image="ai-workbench-no-such-image:1")
    with pytest.raises(repair_agent.RepairUnavailable):
        repair_agent.open_container(sandbox, {"main.py": ""}, "python", lambda: None)


def test_the_agent_repairs_a_web_app_that_is_then_verified(tmp_path, monkeypatch):
    monkeypatch.setenv("AI_WORKBENCH_REPAIR_AGENT", "on")
    names = []
    open_container = repair_agent.open_container

    def remember(*arguments):
        opened = open_container(*arguments)
        names.append(opened.name)
        return opened

    monkeypatch.setattr(repair_agent, "open_container", remember)
    agent = RepairingAgent(
        "python /work/checks/run_tests.py web 45",
        "sed -i 's/\"txt\"/\"text\"/' main.py && grep -n 'notes.append' main.py",
        "python /work/checks/run_tests.py web 45", "submit", source=BROKEN_APP,
    )
    agent.answers = [{"tests/test_browser.py": BROWSER_TEST}]
    service = GenerationService(tmp_path, agent, logging.getLogger("live-repair"))
    run_id = service.create_run([("requirements.md", REQUIREMENTS)], None, "Local Python")
    service.analyze(run_id)
    service.approve(run_id)
    service.generate(run_id)
    run = service.get_run(run_id)

    assert run["status"] == "complete", run.get("error")
    assert run["verification_status"] == "verified"
    assert agent.generations == 1
    record = run["runtime_repair_history"][0]
    assert (record["method"], record["outcome"], record["modified_files"]) == ("agent", "verified", ["main.py"])
    assert [step["exit_code"] for step in record["steps"]] == [0, 0, 0, None]
    assert len(names) == 1 and left_over(names[0]) == ""
