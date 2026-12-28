"""The automatic pull request review, against a stand-in for GitHub and OpenRouter."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import importlib.util
import json
from pathlib import Path
import threading

import pytest

ROOT = Path(__file__).resolve().parents[1] / ".github"


def finding(**changes):
    return {
        "severity": "High", "category": "Security", "file": "main.py", "line": 11, "evidence": "run(user_input)",
        "problem": "User text is run as a command.", "why": "Anyone can run programs.", "fix": "Use a list.",
        "code": "run([\"echo\", text])\n\n# <done>", "confirmed": True, **changes,
    }


def answer(*findings, **changes):
    return json.dumps({
        "summary": "Adds notes.", "good": ["`main.py` is short."], "findings": list(findings),
        "missing_tests": [], "documentation": "not needed", **changes,
    })


def check(name, conclusion="success", status="completed"):
    return {"name": name, "status": status, "conclusion": conclusion}


class Services:
    """Answers like both services and remembers what was sent."""

    def __init__(self):
        self.files = [{"filename": "main.py", "status": "modified", "patch": "@@ -1,2 +10,3 @@\n import os\n-old\n+run(user_input)\n+more"}]
        self.comments = []
        self.checks = [[check(name) for name in ("package", "regression (3.11)", "docker-integration", "browser-tests", "tests")]]
        self.mergeable = True
        self.replies = [(200, answer())]
        self.requests = []
        self.writes = []

    @property
    def prompts(self):
        return [sent["messages"][1]["content"] for sent in self.requests]

    @property
    def comment(self):
        [(_method, _path, body)] = self.writes
        return body

    def answer(self, method, path, data):
        path = path.split("?")[0]
        if path == "/model":
            self.requests.append(data)
            code, text = self.replies.pop(0) if len(self.replies) > 1 else self.replies[0]
            return code, {"model": "z-ai/glm-5.3:free", "choices": [{"finish_reason": "stop", "message": {"content": text}}]}
        if method != "GET":
            self.writes.append((method, path, data["body"]))
            return 200, {}
        if path.endswith("/check-runs"):
            assert path == "/repos/me/app/commits/abcdef1234/check-runs"
            return 200, {"check_runs": self.checks.pop(0) if len(self.checks) > 1 else self.checks[0]}
        return 200, {
            "/repos/me/app/pulls/7": {"title": "Add notes", "body": None, "head": {"sha": "abcdef1234"},
                                      "base": {"ref": "dev"}, "mergeable": self.mergeable},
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
    monkeypatch.setattr(module, "CHECK_INTERVAL", 0)
    yield module.main
    server.shutdown()
    server.server_close()


def section(comment, title, end):
    return comment.split(title)[1].split(end)[0]


def test_the_comment_has_the_agreed_sections(services, review):
    services.replies = [(200, "Here it is:\n" + answer(finding(), missing_tests=[
        {"name": "test_run", "scenario": "Odd text", "input": "; ls", "expected": "Refused"}]))]
    review()
    assert "   10  import os\n      -old\n   11 +run(user_input)" in services.prompts[0]
    assert "Do not invent files" in services.requests[0]["messages"][0]["content"]
    [(method, path, body)] = services.writes
    assert (method, path) == ("POST", "/repos/me/app/issues/7/comments")
    titles = ["Recommendation: Request changes", "What is good", "Final checklist", "Already resolved", "To be resolved",
              "Things to revise", "Tests to add", "commit abcdef1", "does not count as an approval"]
    assert [title for title in titles if title in body] == titles == sorted(titles, key=body.index)
    assert "<code>main.py:11</code>" in body and "check by hand" not in body
    # A blank line would end the HTML block and break the page.
    assert "\n\n" not in body and "text])&#10;&#10;# &lt;done&gt;</pre>" in body


def test_the_checklist_comes_from_github_and_not_from_the_model(services, review):
    services.checks = [[check("package"), check("regression (3.11)"), check("regression (3.12)", "failure"),
                        check("browser-tests", None, "in_progress"), check("tests", "failure")]]
    services.replies = [(200, answer(good=["CodeQL passes"], documentation="needed"))]
    review()
    resolved = section(services.comment, "Already resolved", "To be resolved")
    unresolved = section(services.comment, "To be resolved", "Not checked")
    unknown = section(services.comment, "Not checked", "</p>")
    assert "Build passes" in resolved and "Merge conflicts resolved" in resolved and "No unresolved Critical" in resolved
    assert "Unit tests pass: regression (3.12) did not pass" in unresolved
    assert "Integration tests pass: still running" in unresolved and "Documentation updated: " in unresolved
    assert "CodeQL, Dependency scan, Secret scan" in unknown and "CodeQL" not in resolved
    assert "Recommendation: Request changes" in services.comment


def test_it_waits_for_the_other_checks(services, review):
    services.checks.insert(0, [check("tests", None, "queued"), check("package", None, "queued")])
    services.checks.insert(0, [])
    services.checks[-1].append(check("CodeQL"))
    services.checks.insert(-1, [check("tests"), check("Analyze (python)", None, "in_progress")])
    review()
    resolved = section(services.comment, "Already resolved", "To be resolved")
    assert "Build passes" in resolved and "CodeQL passes" in resolved


@pytest.mark.parametrize(("changes", "shown", "by_hand", "expected"), [
    ({"severity": "critical"}, True, False, "Do not merge"),
    ({"severity": "Critical", "evidence": "a line that is not there"}, True, True, "Request changes"),
    ({"severity": "Critical", "confirmed": False}, True, True, "Request changes"),
    ({"severity": "Low"}, True, False, "Approve with non-blocking comments"),
    ({"severity": "Critical", "file": "invented.py"}, False, False, "Approve"),
])
def test_invented_findings_do_not_count_as_proven(services, review, changes, shown, by_hand, expected):
    services.replies = [(200, answer(finding(**changes)))]
    review()
    assert f"<b>Recommendation: {expected}</b>" in services.comment
    assert ("User text is run" in services.comment) is shown
    assert ("check by hand" in services.comment) is by_hand


def test_a_merge_conflict_is_reported(services, review):
    services.mergeable = False
    review()
    assert "Merge conflicts resolved: there are conflicts" in services.comment and "Request changes" in services.comment


def test_model_text_cannot_add_html_or_notify_people(services, review):
    services.replies = [(200, answer(finding(problem="<img src=x> @someone", code="@someone </pre><script>"), summary="<h1>Hi</h1>\n\n@someone"))]
    review()
    assert "@someone" not in services.comment and "\n\n" not in services.comment
    assert not any(tag in services.comment for tag in ("<img", "<h1", "<script"))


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
    assert "too large or are not text: <code>logo.png</code>, <code>huge.json</code>." in services.comment


def test_a_busy_or_confused_model_is_tried_again(services, review):
    services.replies = [(429, ""), (200, "I think it looks good!"), (200, answer())]
    review()
    assert len(services.prompts) == 3 and "Recommendation: Approve</b>" in services.comment


@pytest.mark.parametrize(("code", "attempts", "reason"), [
    (429, 3, "the free limit is used up for now"),
    (401, 1, "OpenRouter did not accept the key"),
    (404, 1, "privacy settings"),
])
def test_without_a_model_the_checklist_is_still_posted(services, review, capsys, code, attempts, reason):
    services.replies = [(code, "")]
    review()
    assert len(services.prompts) == attempts
    assert "could not review" in services.comment and reason in services.comment
    assert "Build passes" in section(services.comment, "Already resolved", "To be resolved")
    assert "Recommendation" not in services.comment and "High findings" not in services.comment
    assert "secret-key" not in services.comment + capsys.readouterr().out


def test_nothing_is_sent_without_a_key(services, review, monkeypatch, capsys):
    monkeypatch.setenv("OPENROUTER_API_KEY", "")
    review()
    assert services.requests == services.writes == []
    assert "not set up" in capsys.readouterr().out


def test_the_job_never_uses_the_pull_requests_own_code():
    # It holds a key and runs with write access, so it must stay on the protected copy.
    workflow = (ROOT / "workflows" / "ai-review.yml").read_text(encoding="utf-8")
    assert "pull_request_target:" in workflow
    assert "ref:" not in workflow and "head.sha" not in workflow and "head.ref" not in workflow
    assert workflow.count("- run:") == 1 and "- run: python3 .github/scripts/ai_review.py" in workflow
