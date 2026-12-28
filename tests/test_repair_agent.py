"""The repair agent: mini-SWE-agent driven by the workbench's own model calls and container."""
import logging
from types import SimpleNamespace

import pytest

from test_project_tests import BROWSER_TEST, FAILED, PASSED, REQUIREMENTS, WEB_APP, PreparedAgent
from workbench import repair_agent
from workbench.ai import AIResponseError, AIServiceUnavailableError
from workbench.correction import restore_protected
from workbench.generation import GenerationService

pytest.importorskip("minisweagent")


class FakeContainer:
    """Stands in for the Docker container; commands are Python functions over the files."""

    def __init__(self, files):
        self.project = dict(files)
        self.commands = []
        self.closed = False
        self.result = (0, "ok")

    def run(self, command):
        self.commands.append(command)
        if command.startswith("fix "):
            self.project["main.py"] += f"# {command[4:]}\n"
        return self.result

    def files(self):
        return dict(self.project)

    def close(self):
        self.closed = True


def commands(*values):
    replies = iter([{"thought": f"step {index}", "command": value} for index, value in enumerate(values, 1)])
    return lambda system, user: next(replies)


def repair(complete, container, **options):
    return repair_agent.repair(
        complete, container, failure="E   AssertionError: wrong title", paths=["main.py", "tests/test_browser.py"],
        kind="web", **options,
    )


def test_the_agent_runs_commands_until_it_submits():
    container = FakeContainer({"main.py": WEB_APP})
    prompts = []
    answer = commands("cat main.py", "fix title", "submit")

    result = repair(lambda system, user: prompts.append((system, user)) or answer(system, user), container)

    assert container.commands == ["cat main.py", "fix title"]
    assert result.files["main.py"] == WEB_APP + "# title\n"
    assert result.finished is True
    assert [step["command"] for step in result.steps] == ["cat main.py", "fix title", "submit"]
    assert "wrong title" in prompts[0][1]
    assert "tests/test_browser.py" in prompts[0][1]
    assert "cat main.py" in prompts[1][1] and "Exit code 0" in prompts[1][1]


def test_the_step_limit_stops_the_agent_and_keeps_its_work():
    container = FakeContainer({"main.py": WEB_APP})
    count = []

    result = repair(lambda *_: count.append(1) or {"thought": "", "command": "fix more"}, container)

    assert len(count) == repair_agent.MAX_STEPS == 15
    assert result.finished is False
    assert result.files["main.py"].count("# more") == 15


def test_the_time_limit_stops_the_agent(monkeypatch):
    clock = SimpleNamespace(now=0.0)
    monkeypatch.setattr("minisweagent.agents.default.time.time", lambda: clock.now)

    def slow(*_):
        clock.now += 200
        return {"thought": "", "command": "ls"}

    container = FakeContainer({"main.py": WEB_APP})
    result = repair(slow, container)

    assert result.finished is False
    assert len(container.commands) == 3


def test_unusable_replies_are_explained_and_limited():
    prompts = []

    def bad(system, user):
        prompts.append(user)
        if len(prompts) == 1:
            raise AIResponseError("The selected AI provider did not return valid JSON.")
        return {"thought": "no command here"}

    result = repair(bad, FakeContainer({"main.py": WEB_APP}))

    assert len(prompts) == 3
    assert "did not return valid JSON" in prompts[1]
    assert '"command"' in prompts[2]
    assert result.finished is False


def test_long_output_is_shortened_but_keeps_both_ends():
    container = FakeContainer({"main.py": WEB_APP})
    container.result = (1, "START" + "x" * 50_000 + "END")
    prompts = []
    answer = commands("cat big.txt", "submit")

    repair(lambda system, user: prompts.append(user) or answer(system, user), container)

    assert len(prompts[1]) - len(prompts[0]) < 6_000
    assert "START" in prompts[1] and "END" in prompts[1] and "left out" in prompts[1]


def test_each_step_is_reported_while_it_runs():
    seen = []
    repair(commands("ls", "submit"), FakeContainer({"main.py": WEB_APP}), on_step=lambda steps: seen.append(len(steps)))
    assert seen == [1, 2]


def test_a_used_up_allowance_stops_the_repair():
    def refuse(*_):
        raise AIServiceUnavailableError("The free allowance is used up for today.")

    with pytest.raises(AIServiceUnavailableError, match="free allowance"):
        repair(refuse, FakeContainer({"main.py": WEB_APP}))


@pytest.mark.parametrize(("after", "expected", "restored"), [
    ({"main.py": "2", "tests/test_a.py": "weak"}, {"main.py": "2", "tests/test_a.py": "1"}, ["tests/test_a.py"]),
    ({"main.py": "2"}, {"main.py": "2", "tests/test_a.py": "1"}, ["tests/test_a.py"]),
    ({"main.py": "2", "tests/test_a.py": "1", "conftest.py": "x"}, {"main.py": "2", "tests/test_a.py": "1"}, ["conftest.py"]),
    ({"main.py": "2", "tests/test_a.py": "1", "tests/test_b.py": "new"},
     {"main.py": "2", "tests/test_a.py": "1", "tests/test_b.py": "new"}, []),
])
def test_changes_to_existing_tests_are_undone(after, expected, restored):
    assert restore_protected({"main.py": "1", "tests/test_a.py": "1"}, after) == (expected, restored)


class RepairingAgent(PreparedAgent):
    """The code generator role also answers the repair agent's step-by-step questions."""

    def __init__(self, *steps, **options):
        super().__init__({"tests/test_browser.py": BROWSER_TEST}, **options)
        self.steps = list(steps)
        self.repair_calls = 0

    def generate_json(self, system_prompt, user_prompt):
        if "repair agent" in system_prompt:
            self.repair_calls += 1
            step = self.steps.pop(0)
            if isinstance(step, Exception):
                raise step
            return {"thought": "because", "command": step}
        return super().generate_json(system_prompt, user_prompt)


@pytest.fixture
def service_run(tmp_path, monkeypatch):
    monkeypatch.setenv("AI_WORKBENCH_REPAIR_AGENT", "on")

    def start(agent, results, container=FakeContainer, target="Local Python"):
        service = GenerationService(tmp_path, agent, logging.getLogger("test-repair"))
        service.tested, service.containers = [], []

        def sandbox(files, cancelled=None):
            service.tested.append(dict(files))
            return results[min(len(service.tested), len(results)) - 1]

        def open_container(files, kind, check_active):
            if container is None:
                raise repair_agent.RepairUnavailable("Docker is not running.")
            service.containers.append(container(files))
            return service.containers[-1]

        service.sandbox.run_python_tests = sandbox
        monkeypatch.setattr(repair_agent, "open_container", lambda sandbox, *args: open_container(*args))
        run_id = service.create_run([("requirements.md", REQUIREMENTS)], None, target)
        agent.service, agent.run_id = service, run_id
        service.analyze(run_id)
        service.approve(run_id)
        service.generate(run_id)
        return service, service.get_run(run_id)

    return start


def test_a_failed_test_is_repaired_by_the_agent_and_tested_again(service_run):
    agent = RepairingAgent("cat main.py", "fix title", "submit")

    service, run = service_run(agent, [FAILED, PASSED])

    assert run["verification_status"] == "verified"
    assert agent.generations == 1  # no full rewrite
    assert agent.reviews == 2  # the repair is reviewed like any other change
    assert service.tested[1]["main.py"].endswith("# title\n")
    assert service.containers[0].closed
    record = run["runtime_repair_history"][0]
    assert record["method"] == "agent"
    assert record["outcome"] == "verified"
    assert record["modified_files"] == ["main.py"]
    assert [step["command"] for step in record["steps"]] == ["cat main.py", "fix title", "submit"]


def test_the_agents_own_claim_of_success_is_not_trusted(service_run):
    agent = RepairingAgent("fix nothing useful", "submit")

    _, run = service_run(agent, [FAILED, FAILED])

    assert run["status"] == "failed"
    assert run["runtime_repair_history"][0]["outcome"] == "verification_failed"


def test_tests_that_the_agent_changed_are_put_back(service_run):
    class Meddling(FakeContainer):
        def files(self):
            return {**self.project, "tests/test_browser.py": "def test_home(): pass\n", "conftest.py": "x = 1\n",
                    "notes.db": "data", "run.sh": "echo hi\n"}

    agent = RepairingAgent("fix title", "submit")
    service, run = service_run(agent, [FAILED, PASSED], Meddling)

    assert run["verification_status"] == "verified"
    assert service.tested[1]["tests/test_browser.py"] == BROWSER_TEST
    assert not {"conftest.py", "notes.db", "run.sh"} & set(service.tested[1])


@pytest.mark.parametrize("reason", ["no container", "not installed", "switched off"])
def test_the_full_rewrite_is_used_when_the_agent_is_not_available(service_run, monkeypatch, reason):
    agent = RepairingAgent("submit")
    agent.repairs = [{"main.py": WEB_APP + "# rewritten\n"}]
    if reason == "not installed":
        monkeypatch.setattr(repair_agent, "installed", lambda: False)
    if reason == "switched off":
        monkeypatch.setenv("AI_WORKBENCH_REPAIR_AGENT", "off")

    _, run = service_run(agent, [FAILED, PASSED], None if reason == "no container" else FakeContainer)

    assert run["verification_status"] == "verified"
    assert agent.repair_calls == 0
    assert agent.generations == 2
    assert run["runtime_repair_history"][0]["method"] == "rewrite"


def test_cancelling_stops_the_agent_and_removes_the_container(service_run):
    class Cancelling(RepairingAgent):
        def generate_json(self, system_prompt, user_prompt):
            if "repair agent" in system_prompt:
                self.service.cancel(self.run_id)
            return super().generate_json(system_prompt, user_prompt)

    agent = Cancelling("ls", "ls", "ls")
    service, run = service_run(agent, [FAILED, PASSED])

    assert run["status"] == "cancelled"
    assert agent.repair_calls == 1
    assert service.containers[0].commands == []
    assert service.containers[0].closed


def test_a_finished_repair_is_not_paid_for_twice(service_run):
    # The repair finishes, then the reviewer's allowance runs out. Resuming must not repair again.
    agent = RepairingAgent("fix title", "submit")
    review = agent.generate_json
    failing = {"on": True}

    def generate_json(system_prompt, user_prompt):
        if "code review agent" in system_prompt and agent.repair_calls and failing["on"]:
            raise AIServiceUnavailableError("The free allowance is used up for today.")
        return review(system_prompt, user_prompt)

    agent.generate_json = generate_json
    service, run = service_run(agent, [FAILED])
    assert run["status"] == "failed"
    assert "free allowance" in run["error"]
    assert agent.repair_calls == 2

    failing["on"] = False
    results = iter([FAILED, PASSED])
    service.sandbox.run_python_tests = lambda files, cancelled=None: next(results)
    service.retry(run["id"], resume=True)
    service.generate(run["id"])

    run = service.get_run(run["id"])
    assert run["verification_status"] == "verified"
    assert agent.repair_calls == 2
    assert run["runtime_repair_history"][0]["method"] == "agent"


def test_packaging_files_survive_a_repair(service_run):
    class Everything(FakeContainer):
        def files(self):
            return {**self.project, "Dockerfile": "FROM scratch\n", "requirements.txt": "flask\n"}

    agent = RepairingAgent("fix title", "submit")
    service, run = service_run(agent, [FAILED, PASSED], Everything, target="Dockerized Python web service")

    assert run["verification_status"] == "verified", run["error"]
    assert "Dockerfile" in service.containers[0].project
    assert service.tested[1]["Dockerfile"].startswith("FROM python:3.12-slim")
    assert service.tested[1]["requirements.txt"] == "flask\n"
    assert run["runtime_repair_history"][0]["modified_files"] == ["main.py", "requirements.txt"]
