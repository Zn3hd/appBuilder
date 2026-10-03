from io import BytesIO
import json
from urllib.error import URLError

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

    suggestion = client.suggest_plan("Notes", "A local-first note-taking application.")

    assert captured["url"] == "http://localhost:11434/api/chat"
    assert captured["timeout"] == 8
    payload = captured["payload"]
    assert payload["model"] == "test-model"
    assert payload["format"] == "json"
    assert payload["stream"] is False
    assert payload["messages"][0]["role"] == "system"
    assert "untrusted input" in payload["messages"][0]["content"]
    assert "Workspace name: Notes" in payload["messages"][1]["content"]
    assert suggestion.title == "Local notes"
    assert len(suggestion.tasks) == 3


def test_ollama_client_reports_connection_errors(monkeypatch):
    def fake_urlopen(request, *, timeout):
        assert request.full_url == "http://localhost:11434/api/chat"
        assert timeout == 120
        raise URLError("connection refused")

    monkeypatch.setattr(ai_module, "urlopen", fake_urlopen)
    client = OllamaClient(base_url="http://localhost:11434", model="test-model")

    with pytest.raises(AIServiceUnavailableError, match="Unable to reach Ollama"):
        client.suggest_plan("Notes", "A local-first note-taking application.")


def test_ollama_client_rejects_invalid_model_output(monkeypatch):
    body = json.dumps({"message": {"content": '{"title":"Incomplete"}'}}).encode("utf-8")

    def fake_urlopen(request, *, timeout):
        assert request.full_url.endswith("/api/chat")
        assert timeout == 120
        return BytesIO(body)

    monkeypatch.setattr(ai_module, "urlopen", fake_urlopen)
    client = OllamaClient()

    with pytest.raises(AIResponseError, match="valid plan suggestion"):
        client.suggest_plan("Notes", "A local-first note-taking application.")
