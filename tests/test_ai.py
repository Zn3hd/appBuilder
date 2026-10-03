from io import BytesIO
import json
from urllib.error import HTTPError, URLError

import pytest

import workbench.ai as ai_module
from workbench.ai import AIResponseError, AIServiceUnavailableError, OllamaClient


def test_ollama_client_sends_system_prompt_and_parses_suggestion(monkeypatch):
    generated_plan = {
        "title": "Local notes",
        "goal": "Build a local-first note-taking application.",
        "tasks": [
            {"title": "Define the data model", "description": "Describe note fields and persistence."},
            {"title": "Implement note storage", "description": "Add local note persistence."},
            {"title": "Build the user interface", "description": "Create note list and editor views."},
        ],
    }
    captured: dict[str, object] = {}

    def fake_urlopen(request, timeout):
        captured["url"] = request.full_url
        captured["timeout"] = timeout
        captured["payload"] = json.loads(request.data)
        response_body = json.dumps({"message": {"content": json.dumps(generated_plan)}}).encode("utf-8")
        return BytesIO(response_body)

    monkeypatch.setattr(ai_module, "urlopen", fake_urlopen)
    client = OllamaClient(base_url="http://localhost:11434/", model="test-model", timeout=8)

    suggestion = client.suggest_plan("Notes", "A local-first note-taking application.", task_count=3)

    assert captured["url"] == "http://localhost:11434/api/chat"
    assert captured["timeout"] == 8
    payload = captured["payload"]
    assert payload["model"] == "test-model"
    assert payload["format"] == "json"
    assert payload["stream"] is False
    assert payload["messages"][0]["role"] == "system"
    assert "untrusted input" in payload["messages"][0]["content"]
    assert "exactly 3" in payload["messages"][0]["content"]
    assert "Workspace name: Notes" in payload["messages"][1]["content"]
    assert suggestion.title == "Local notes"
    assert len(suggestion.tasks) == 3


def test_ollama_client_reports_connection_errors(monkeypatch):
    def fake_urlopen(request, *, timeout):
        assert request.full_url == "http://localhost:11434/api/chat"
        assert timeout == 300
        raise URLError("connection refused")

    monkeypatch.setattr(ai_module, "urlopen", fake_urlopen)
    client = OllamaClient(base_url="http://localhost:11434", model="test-model")

    with pytest.raises(AIServiceUnavailableError, match="Unable to reach Ollama"):
        client.suggest_plan("Notes", "A local-first note-taking application.")


def test_ollama_client_rejects_invalid_model_output(monkeypatch):
    body = json.dumps({"message": {"content": '{"title":"Incomplete"}'}}).encode("utf-8")

    def fake_urlopen(request, *, timeout):
        assert request.full_url.endswith("/api/chat")
        assert timeout == 300
        return BytesIO(body)

    monkeypatch.setattr(ai_module, "urlopen", fake_urlopen)
    client = OllamaClient()

    with pytest.raises(AIResponseError, match="valid plan suggestion"):
        client.suggest_plan("Notes", "A local-first note-taking application.")


def test_ollama_client_generates_structured_agent_response(monkeypatch):
    captured = {}

    def fake_urlopen(request, *, timeout):
        captured["payload"] = json.loads(request.data)
        captured["timeout"] = timeout
        return BytesIO(b'{"message":{"content":"{\\"summary\\":\\"done\\",\\"files\\":[]}"}}')

    monkeypatch.setattr(ai_module, "urlopen", fake_urlopen)
    result = OllamaClient(model="test-model").generate_json("system role", "untrusted task input")

    assert result == {"summary": "done", "files": []}
    assert captured["timeout"] == 300
    assert captured["payload"]["messages"] == [
        {"role": "system", "content": "system role"},
        {"role": "user", "content": "untrusted task input"},
    ]


def test_ollama_client_rejects_invalid_agent_json(monkeypatch):
    def fake_urlopen(request, *, timeout):
        return BytesIO(b'{"message":{"content":"[]"}}')

    monkeypatch.setattr(ai_module, "urlopen", fake_urlopen)

    with pytest.raises(AIResponseError, match="valid JSON agent response"):
        OllamaClient().generate_json("system", "task")


def test_ollama_client_reports_http_errors(monkeypatch):
    def fake_urlopen(request, *, timeout):
        raise HTTPError(request.full_url, 404, "model missing", None, None)

    monkeypatch.setattr(ai_module, "urlopen", fake_urlopen)
    client = OllamaClient(base_url="http://localhost:11434", model="test-model")

    with pytest.raises(AIServiceUnavailableError, match="HTTP 404"):
        client.suggest_plan("Notes", "A local-first note-taking application.")


def test_ollama_client_reports_timeouts(monkeypatch):
    def fake_urlopen(request, *, timeout):
        raise TimeoutError("request timed out")

    monkeypatch.setattr(ai_module, "urlopen", fake_urlopen)
    client = OllamaClient(base_url="http://localhost:11434")

    with pytest.raises(AIServiceUnavailableError, match="Unable to reach Ollama"):
        client.suggest_plan("Notes", "A local-first note-taking application.")


def test_ollama_client_rejects_malformed_http_response(monkeypatch):
    def fake_urlopen(request, *, timeout):
        return BytesIO(b"not-json")

    monkeypatch.setattr(ai_module, "urlopen", fake_urlopen)
    client = OllamaClient()

    with pytest.raises(AIResponseError, match="invalid response"):
        client.suggest_plan("Notes", "A local-first note-taking application.")


def test_ollama_client_requires_the_requested_number_of_tasks(monkeypatch):
    generated_plan = {
        "title": "Local notes",
        "goal": "Build a local-first note-taking application.",
        "tasks": [
            {"title": "One", "description": "First"},
            {"title": "Two", "description": "Second"},
            {"title": "Three", "description": "Third"},
        ],
    }

    def fake_urlopen(request, *, timeout):
        return BytesIO(json.dumps({"message": {"content": json.dumps(generated_plan)}}).encode("utf-8"))

    monkeypatch.setattr(ai_module, "urlopen", fake_urlopen)

    with pytest.raises(AIResponseError, match="3 tasks, but 5 were requested"):
        OllamaClient().suggest_plan("Notes", "A local-first note-taking application.", task_count=5)


def test_ollama_client_reports_runtime_and_model_status(monkeypatch):
    captured = {}

    def fake_urlopen(request, *, timeout):
        captured["url"] = request.full_url
        captured["timeout"] = timeout
        return BytesIO(json.dumps({"models": [{"name": "test-model"}]}).encode("utf-8"))

    monkeypatch.setattr(ai_module, "urlopen", fake_urlopen)
    status = OllamaClient(base_url="http://localhost:11434", model="test-model", timeout=120).get_status()

    assert captured == {"url": "http://localhost:11434/api/tags", "timeout": 3}
    assert status.available is True
    assert status.model_available is True
    assert status.model == "test-model"


def test_ollama_client_reports_missing_model_and_unavailable_runtime(monkeypatch):
    monkeypatch.setattr(
        ai_module,
        "urlopen",
        lambda request, *, timeout: BytesIO(b'{"models": []}'),
    )
    missing_model = OllamaClient(model="test-model").get_status()
    assert missing_model.available is True
    assert missing_model.model_available is False
    assert "ollama pull test-model" in missing_model.message

    def unavailable(request, *, timeout):
        raise URLError("connection refused")

    monkeypatch.setattr(ai_module, "urlopen", unavailable)
    offline = OllamaClient().get_status()
    assert offline.available is False
    assert offline.model_available is False
    assert "Unable to reach Ollama" in offline.message


def test_ollama_client_rejects_malformed_model_status(monkeypatch):
    monkeypatch.setattr(ai_module, "urlopen", lambda request, *, timeout: BytesIO(b"{}"))

    with pytest.raises(AIResponseError, match="invalid model-list response"):
        OllamaClient().get_status()
