"""Opt-in tests of the real browser container, also run by GitHub Actions."""
import logging
import os
import subprocess
from time import monotonic
from unittest.mock import patch
from uuid import uuid4

import pytest

from workbench.generation import GenerationService
from workbench.sandbox import DockerTestSandbox
from test_project_tests import REQUIREMENTS, PreparedAgent


pytestmark = pytest.mark.skipif(os.environ.get("WORKBENCH_LIVE_WEB_SANDBOX") != "1",
                                reason="Set WORKBENCH_LIVE_WEB_SANDBOX=1 after building the web sandbox image")

PAGE = "<title>Notes</title><form method='post' action='/add'><label>Note <input name='text'></label><button>Add</button></form><ul>{items}</ul>"

FLASK_APP = f'''
import os
from flask import Flask, redirect, request
app = Flask(__name__)
notes = []
@app.get("/")
def home():
    return "{PAGE}".replace("{{items}}", "".join(f"<li>{{note}}</li>" for note in notes))
@app.post("/add")
def add():
    notes.append(request.form["text"])
    return redirect("/")
if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", "8000")))
'''

BROWSER_TEST = '''
from playwright.sync_api import expect
def test_a_note_can_be_added(page):
    page.goto("/")
    page.get_by_label("Note").fill("buy milk")
    page.get_by_role("button", name="Add").click()
    expect(page.get_by_role("listitem").filter(has_text="buy milk")).to_be_visible()
'''


def run(files, **options):
    name = uuid4()
    with patch("workbench.sandbox.uuid4", return_value=name):
        result = DockerTestSandbox(logging.getLogger("live-web")).run_python_tests(files, **options)
    left_over = subprocess.run(["docker", "ps", "--all", "--quiet", "--filter", f"name=ai-workbench-test-{name.hex}"],
                               capture_output=True, text=True, check=True).stdout
    assert left_over == ""
    return result


def test_a_browser_test_passes_and_finds_a_real_bug():
    passed = run({"main.py": FLASK_APP, "tests/test_browser.py": BROWSER_TEST})
    assert passed.status == "passed", passed.output

    broken = FLASK_APP.replace("notes.append(request.form[\"text\"])", "notes.append(request.form[\"txt\"])")
    failed = run({"main.py": broken, "tests/test_browser.py": BROWSER_TEST})
    assert failed.status == "failed", failed.output
    assert failed.broken_tests == []
    assert "Messages from the app" in failed.output


@pytest.mark.parametrize("source", [
    '''
import os, uvicorn
from fastapi import FastAPI
from fastapi.responses import HTMLResponse
app = FastAPI()
@app.get("/", response_class=HTMLResponse)
def home(): return "<h1>Ready</h1>"
if __name__ == "__main__": uvicorn.run(app, host="0.0.0.0", port=int(os.environ["PORT"]))
''',
    '''
import os, sys
from django.conf import settings
from django.http import HttpResponse
from django.urls import path
settings.configure(DEBUG=True, ROOT_URLCONF=__name__, ALLOWED_HOSTS=["*"], SECRET_KEY="test")
urlpatterns = [path("", lambda request: HttpResponse("<h1>Ready</h1>"))]
if __name__ == "__main__":
    from django.core.management import execute_from_command_line
    execute_from_command_line([sys.argv[0], "runserver", f"0.0.0.0:{os.environ['PORT']}"])
''',
    # An app that ignores PORT still gets tested, on the port that it opened.
    'from flask import Flask\napp = Flask(__name__)\napp.add_url_rule("/", view_func=lambda: "<h1>Ready</h1>")\napp.run(port=5000)\n',
], ids=["fastapi", "django", "own-port"])
def test_the_supported_frameworks_start(source):
    result = run({"main.py": source, "tests/test_browser.py":
                  "from playwright.sync_api import expect\ndef test_home(page):\n    page.goto('/')\n    expect(page.get_by_role('heading')).to_have_text('Ready')\n"})
    assert result.status == "passed", result.output


def test_there_is_no_internet_and_the_disk_is_read_only():
    result = run({"main.py": FLASK_APP, "tests/test_lockdown.py": '''
import os
import pytest
from playwright.sync_api import Error
def test_internet(page):
    with pytest.raises(Error, match="ERR_"):
        page.goto("https://example.com")
def test_disk():
    with pytest.raises(OSError):
        open("/usr/local/changed", "w")
def test_privileges():
    status = open("/proc/self/status").read()
    assert os.getuid() == 65534 and "CapEff:\\t0000000000000000" in status and "NoNewPrivs:\\t1" in status
'''})
    assert result.status == "passed", result.output


def test_an_app_that_does_not_start_fails_with_its_own_error():
    result = run({"main.py": "from flask import Flask\nraise RuntimeError('no settings')\n",
                  "tests/test_browser.py": BROWSER_TEST})
    assert result.status == "failed"
    assert "did not start" in result.output
    assert "RuntimeError: no settings" in result.output


def test_a_missing_library_is_named():
    result = run({"main.py": "from flask import Flask\nimport flask_socketio\n",
                  "requirements.txt": "Flask\nFlask-SocketIO>=5\n", "tests/test_browser.py": BROWSER_TEST})
    assert result.status == "not_run", result.output
    assert "Flask-SocketIO" in result.summary


@pytest.mark.parametrize("source", [
    "def test_a(pagge): pass\n",
    "def test_a(page): undefined_name\n",
    "def test_a(page): page.get_by_nothing('x')\n",
    "from main import missing_name\ndef test_a(): pass\n",
    "import not_a_module\ndef test_a(): pass\n",
    "def test_a(page):\n    page.set_content('<button>A</button><button>A</button>')\n    page.get_by_role('button').click()\n",
], ids=["fixture", "name", "method", "import-name", "import-module", "unclear-selector"])
def test_mistakes_in_a_test_are_not_blamed_on_the_app(source):
    result = run({"main.py": FLASK_APP, "tests/test_browser.py": source})
    assert result.status == "failed", result.output
    assert result.broken_tests == ["tests/test_browser.py"], result.output


@pytest.mark.parametrize("source", [
    "def test_a():\n    import helper\n    assert helper.total([1]) == 1\n",
    "import broken_module\ndef test_a(): pass\n",
    "def test_a(page):\n    page.goto('/')\n    assert page.title() == 'Something else'\n",
], ids=["bug-in-called-code", "bug-at-import", "wrong-result"])
def test_app_failures_are_not_blamed_on_the_test(source):
    result = run({"main.py": FLASK_APP, "helper.py": "def total(items): return itms\n",
                  "broken_module.py": "value = undefined\n", "tests/test_browser.py": source})
    assert result.status == "failed", result.output
    assert result.broken_tests == [], result.output


def test_cancelling_stops_the_browser_container():
    started = monotonic()
    result = run({"main.py": FLASK_APP, "tests/test_slow.py": "import time\ndef test_slow(page): time.sleep(60)\n"},
                 cancelled=lambda: monotonic() - started > 4)
    assert result.status == "not_run"
    assert monotonic() - started < 40


def test_a_web_project_is_built_repaired_and_verified(tmp_path):
    broken = FLASK_APP.replace('request.form["text"]', 'request.form["txt"]')
    agent = PreparedAgent({"tests/test_browser.py": BROWSER_TEST}, source=broken)
    agent.repairs = [{"main.py": FLASK_APP}]
    service = GenerationService(tmp_path, agent, logging.getLogger("live-web-run"))
    run_id = service.create_run([("requirements.md", REQUIREMENTS)], None, "Local Python")
    service.analyze(run_id)
    service.approve(run_id)
    service.generate(run_id)
    result = service.get_run(run_id)
    assert result["status"] == "complete", result.get("error")
    assert result["verification_status"] == "verified"
    assert result["runtime_repair_history"][0]["outcome"] == "verified"
