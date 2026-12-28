"""Rules that decide which pull requests, versions and packages are valid."""
import importlib.util
from pathlib import Path

import pytest

RELEASE = Path(__file__).resolve().parents[1] / "release"


def load(name):
    spec = importlib.util.spec_from_file_location(f"release_{name}", RELEASE / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize(("head", "base"), [
    ("feature/login", "dev"),
    ("feature/team/login", "dev"),
    ("fix/crash", "dev"),
    ("dependabot/pip/uvicorn-gte-0.54.0", "dev"),
    ("dev", "sandbox"),
    ("sandbox", "staging"),
    ("staging", "main"),
])
def test_next_stage_is_allowed(head, base):
    assert load("check_route").problem(head, base, same_repo=True) is None


@pytest.mark.parametrize(("head", "base", "expected"), [
    ("feature/login", "main", "dev"),
    ("feature/login", "sandbox", "dev"),
    ("fix/crash", "staging", "dev"),
    ("dev", "main", "sandbox"),
    ("dev", "staging", "sandbox"),
    ("sandbox", "main", "staging"),
    ("sandbox", "dev", "staging"),
])
def test_skipped_stage_names_the_right_target(head, base, expected):
    message = load("check_route").problem(head, base, same_repo=True)
    assert f"into '{expected}'" in message


@pytest.mark.parametrize("head", ["docs/readme", "feature", "feature/", "features/x", "main", "my-dev"])
def test_other_branch_names_are_refused(head):
    assert "feature/" in load("check_route").problem(head, "dev", same_repo=True)


def test_fork_cannot_pose_as_a_stage():
    check = load("check_route")
    assert "fork" in check.problem("dev", "sandbox", same_repo=False)
    assert check.problem("feature/login", "dev", same_repo=False) is None


@pytest.mark.parametrize(("tags", "stage", "expected"), [
    ([], "prod", "0.1.0"),
    (["v0.1.9", "v0.1.10"], "prod", "0.1.11"),
    (["v0.2.4", "vfoo", "v0.1.3-old", "0.1.8"], "prod", "0.1.0"),
    (["v0.1.0"], "staging", "0.1.1rc45"),
    ([], "staging", "0.1.0rc45"),
    ([], "sandbox", "0.1.0.dev45"),
])
def test_next_version(tags, stage, expected):
    assert load("version").next_version("0.1.0", tags, stage, 45) == expected


def test_minor_version_comes_from_the_project():
    assert load("version").next_version("0.2.0", ["v0.1.7"], "prod", 1) == "0.2.0"


def test_unknown_stage_has_no_version():
    with pytest.raises(ValueError, match="qa"):
        load("version").next_version("0.1.0", [], "qa", 1)


@pytest.mark.parametrize(("stage", "port", "folder"), [
    ("sandbox", 8767, "AIWorkbench-sandbox"),
    ("staging", 8766, "AIWorkbench-staging"),
    ("prod", 8765, "AIWorkbench"),
])
def test_each_stage_has_its_own_port_and_data(stage, port, folder):
    assert load("package").stage_config(stage, "0.1.0") == {
        "stage": stage, "version": "0.1.0", "port": port, "dataFolder": folder,
    }


def test_unknown_stage_has_no_package():
    with pytest.raises(ValueError, match="qa"):
        load("package").stage_config("qa", "0.1.0")
