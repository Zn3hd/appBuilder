"""A pytest plugin for the test container. Its source is sent there by sandbox.py.

It notes which test files are broken themselves, so the workbench can ask the
tester to correct them instead of "repairing" an app that works.
"""
import json
import os

import pytest

# Raised by the test's own line, these mean that the test does not fit the code.
TEST_MISTAKES = (NameError, AttributeError, TypeError, ImportError, SyntaxError)
# Playwright says these when a test describes an element unclearly or wrongly.
SELECTOR_MISTAKES = ("strict mode violation", "while parsing")

broken = set()


def is_test_mistake(error, test_path):
    if isinstance(error, pytest.Collector.CollectError) and error.__cause__ is not None:
        error = error.__cause__
    if type(error).__name__ == "FixtureLookupError":
        return True
    if type(error).__module__.startswith("playwright."):
        return any(words in str(error) for words in SELECTOR_MISTAKES)
    if not isinstance(error, TEST_MISTAKES):
        return False
    if isinstance(error, SyntaxError):
        return error.filename == test_path
    frame = error.__traceback__
    while frame.tb_next is not None:
        frame = frame.tb_next
    return frame.tb_frame.f_code.co_filename == test_path


def pytest_exception_interact(node, call, report):
    path = str(getattr(node, "path", ""))
    if path.endswith(".py") and is_test_mistake(call.excinfo.value, path):
        broken.add(os.path.relpath(path).replace(os.sep, "/"))


def pytest_sessionfinish():
    if broken:
        with open("/tmp/broken_tests.json", "w", encoding="utf-8") as report:
            json.dump(sorted(broken), report)


@pytest.fixture(autouse=True)
def _short_browser_waits(request):
    """Give up on a missing element after 10 seconds. The default of 30 uses up the time limit."""
    if "context" in request.fixturenames:
        context = request.getfixturevalue("context")
        if hasattr(context, "set_default_timeout"):
            context.set_default_timeout(10_000)
