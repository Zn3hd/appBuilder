"""The automatic pull request review, against a stand-in for GitHub and OpenRouter."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import importlib.util
import json
from pathlib import Path
import threading

import pytest

ROOT = Path(__file__).resolve().parents[1] / ".github"


class Services:
    """Answers like both services and remembers what was sent."""

    def __init__(self):
        self.files = [{"filename": "main.py", "status": "modified", "patch": "@@ -1,2 +10,3 @@\n import os\n-old\n+new\n+more"}]
        self.comments = []
        self.replies = [(200, "**Looks fine** Nothing breaks.")]
        self.prompts = []
        self.writes = []

    def answer(self, method, path, data):
        path = path.split("?")[0]
        if path == "/model":
            self.prompts.append(data["messages"][1]["content"])
            code, text = self.replies.pop(0) if len(self.replies) > 1 else self.replies[0]
            return code, {"model": "z-ai/glm-5.3:free", "choices": [{"finish_reason": "stop", "message": {"content": text}}]}
        if method != "GET":
            self.writes.append((method, path, data["body"]))
            return 200, {}
        return 200, {
            "/repos/me/app/pulls/7": {"title": "Add notes", "body": None, "head": {"sha": "abcdef1234"}},
            "/repos/me/app/pulls/7/files": self.files,
            "/repos/me/app/issues/7/comments": self.comments,
        }[path]


@pytest.fixture
def services():
    return Services()


@pytest.fixture
def review(services, monkeypatch):
    class Handler(BaseHTTPRequestHandler):
        def respond(self):
            body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
            code, reply = services.answer(self.command, self.path, json.loads(body) if body else None)
            data = json.dumps(reply).encode()
            self.send_response(code)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        do_GET = do_POST = do_PATCH = respond

        def log_message(self, *_arguments):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{server.server_port}"
    for name, value in {
        "GITHUB_API_URL": url, "AI_REVIEW_URL": f"{url}/model", "GITHUB_REPOSITORY": "me/app",
        "PULL_REQUEST": "7", "GITHUB_TOKEN": "token", "OPENROUTER_API_KEY": "secret-key",
    }.items():
        monkeypatch.setenv(name, value)
    spec = importlib.util.spec_from_file_location("ai_review", ROOT / "scripts" / "ai_review.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.setattr(module, "RETRY_WAITS", (0, 0))
    yield module.main
    server.shutdown()
    server.server_close()


def test_the_review_is_posted_as_a_comment(services, review):
    services.replies = [(200, "**Worth checking** Ask @someone about `main.py:11`.")]
    review()
    assert "   10  import os\n      -old\n   11 +new\n   12 +more" in services.prompts[0]
    [(method, path, body)] = services.writes
    assert (method, path) == ("POST", "/repos/me/app/issues/7/comments")
    assert "**Worth checking**" in body and "commit abcdef1" in body and "does not count as an approval" in body
    assert "@someone" not in body


def test_a_new_push_updates_the_same_comment(services, review):
    services.comments = [
        {"user": {"login": "someone"}, "body": "<!-- ai-review -->\nfake", "url": "http://127.0.0.1:1/fake"},
        {"user": {"login": "github-actions[bot]"}, "body": "<!-- ai-review -->\nold", "url": f"{review.__globals__['GITHUB']}/mine"},
    ]
    review()
    assert [write[:2] for write in services.writes] == [("PATCH", "/mine")]


def test_files_that_cannot_be_reviewed_are_named(services, review):
    services.files += [
        {"filename": "logo.png", "status": "added"},
        {"filename": "huge.json", "status": "added", "patch": "@@ -0,0 +1 @@\n+" + "x" * 120_000},
        {"filename": "gone.py", "status": "renamed"},
    ]
    review()
    assert "xxxx" not in services.prompts[0] and "gone.py (renamed)" in services.prompts[0]
    assert "Not reviewed, because they are too large or are not text: `logo.png`, `huge.json`." in services.writes[0][2]


def test_a_busy_model_is_tried_again(services, review):
    services.replies = [(429, ""), (200, ""), (200, "**Looks fine** Nothing breaks.")]
    review()
    assert len(services.prompts) == 3 and "**Looks fine**" in services.writes[0][2]


@pytest.mark.parametrize(("code", "attempts", "reason"), [
    (429, 3, "the free limit is used up for now"),
    (401, 1, "OpenRouter did not accept the key"),
    (404, 1, "privacy settings"),
])
def test_a_failed_review_says_so_without_failing_the_job(services, review, capsys, code, attempts, reason):
    services.replies = [(code, "")]
    review()
    assert len(services.prompts) == attempts
    assert "did not run" in services.writes[0][2] and reason in services.writes[0][2]
    assert "secret-key" not in services.writes[0][2] + capsys.readouterr().out


def test_nothing_is_sent_without_a_key(services, review, monkeypatch, capsys):
    monkeypatch.setenv("OPENROUTER_API_KEY", "")
    review()
    assert services.prompts == services.writes == []
    assert "not set up" in capsys.readouterr().out


def test_the_job_never_uses_the_pull_requests_own_code():
    # It holds a key and runs with write access, so it must stay on the protected copy.
    workflow = (ROOT / "workflows" / "ai-review.yml").read_text(encoding="utf-8")
    assert "pull_request_target:" in workflow
    assert "ref:" not in workflow and "head.sha" not in workflow and "head.ref" not in workflow
    assert workflow.count("- run:") == 1 and "- run: python3 .github/scripts/ai_review.py" in workflow
