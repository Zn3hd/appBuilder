import json
import sys
from types import ModuleType

import pytest

from workbench.ai import AIResponseError, AIServiceUnavailableError
import workbench.ai_providers as providers_module
from workbench.ai_providers import (
    LangChainAIClient,
    MAX_RATE_LIMIT_ATTEMPTS,
    create_provider_client,
    daily_token_caps,
    provider_options,
    role_defaults,
    provider_status,
)
from workbench.schemas import AIStatusResponse


class StubChatModel:
    def __init__(self, content):
        self.content = content
        self.messages = None

    def invoke(self, messages):
        self.messages = messages
        return type("Message", (), {"content": self.content})()


def test_langchain_client_invokes_with_roles_and_parses_json():
    model = StubChatModel('{"summary":"ready","files":[]}')
    client = LangChainAIClient("groq", "test-model", model)

    result = client.generate_json("system instructions", "user input")

    assert result == {"summary": "ready", "files": []}
    assert model.messages == [
        ("system", "system instructions"),
        ("human", "user input"),
    ]


@pytest.mark.parametrize("content", ["not json", "[]"])
def test_langchain_client_rejects_non_object_or_invalid_json(content):
    client = LangChainAIClient("gemini", "test-model", StubChatModel(content))

    with pytest.raises(AIResponseError):
        client.generate_json("system", "user")


def test_provider_status_reports_missing_credentials_without_exposing_secrets(monkeypatch):
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    monkeypatch.setattr("workbench.ai_providers.importlib.util.find_spec", lambda _: object())

    status = provider_status("groq", "test-model")

    assert status.available is False
    assert status.model == "test-model"
    assert "GROQ_API_KEY" in status.message


def test_ollama_provider_is_not_ready_when_selected_model_is_missing(monkeypatch):
    monkeypatch.setattr("workbench.ai_providers.importlib.util.find_spec", lambda _: object())
    monkeypatch.setattr(
        providers_module.OllamaClient,
        "get_status",
        lambda self: AIStatusResponse(
            available=True,
            model_available=False,
            model=self.model,
            url="http://127.0.0.1:11434",
            message=f"Ollama is running, but model '{self.model}' is not installed.",
        ),
    )

    status = provider_status("ollama", "missing-model")

    assert status.available is False
    assert status.model_available is False
    assert "not installed" in status.message


def test_provider_catalog_exposes_readiness_and_never_returns_api_keys(monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY", "do-not-return-this")
    monkeypatch.setattr(
        "workbench.ai_providers.provider_status",
        lambda provider, model: type(
            "Status",
            (),
            {"available": True, "model_available": True, "message": "Configured."},
        )(),
    )

    options = provider_options()
    groq = next(provider for provider in options if provider["id"] == "groq")
    serialized = json.dumps(options)

    assert groq["available"] is True
    assert groq["status"] == "key configured"
    assert "do-not-return-this" not in serialized


def test_role_defaults_are_configured_and_can_be_overridden_by_environment(monkeypatch):
    monkeypatch.delenv("WORKBENCH_SUPERVISOR_PROVIDER", raising=False)
    monkeypatch.delenv("WORKBENCH_SUPERVISOR_MODEL", raising=False)
    defaults = role_defaults()

    assert defaults["supervisor"]["provider"] == "gemini"
    assert defaults["context"]["provider"] == "gemini"
    assert defaults["code_generator"]["provider"] == "groq"
    assert defaults["code_generator"]["model"] == "Qwen3.8-27B"
    assert defaults["reviewer"]["model"] == "gpt-oss-120b"
    assert defaults["tester"]["provider"] == "ollama"
    assert defaults["tester"]["model"] == "qwen2.5-coder:3b"

    monkeypatch.setenv("WORKBENCH_SUPERVISOR_PROVIDER", "ollama")
    monkeypatch.setenv("WORKBENCH_SUPERVISOR_MODEL", "editable-local-model")
    override = role_defaults()["supervisor"]
    assert override["provider"] == "ollama"
    assert override["model"] == "editable-local-model"


def test_daily_token_caps_are_optional_and_configurable_by_provider(monkeypatch):
    monkeypatch.delenv("WORKBENCH_GROQ_DAILY_TOKEN_CAP", raising=False)
    assert "groq" not in daily_token_caps()

    monkeypatch.setenv("WORKBENCH_GROQ_DAILY_TOKEN_CAP", "25000")
    assert daily_token_caps()["groq"] == 25000


def test_local_env_file_loads_from_working_directory_without_overriding_process_env(tmp_path, monkeypatch):
    (tmp_path / ".env").write_text(
        "GROQ_API_KEY=file-key\nOPENROUTER_API_KEY=file-router-key\n",
        encoding="utf-8",
    )
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("GROQ_API_KEY", "process-key")
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)

    providers_module._load_local_environment()

    assert providers_module.os.environ["GROQ_API_KEY"] == "process-key"
    assert providers_module.os.environ["OPENROUTER_API_KEY"] == "file-router-key"


def test_langchain_client_retries_rate_limits_with_bounded_exponential_backoff(monkeypatch):
    class RateLimitError(Exception):
        status_code = 429

    class AlwaysLimited:
        def __init__(self):
            self.calls = 0

        def invoke(self, _messages):
            self.calls += 1
            raise RateLimitError("private upstream response with credentials")

    model = AlwaysLimited()
    delays = []
    monkeypatch.setattr(providers_module.time, "sleep", delays.append)
    client = LangChainAIClient("groq", "selected-model", model)

    with pytest.raises(AIServiceUnavailableError, match="rate limit reached, try again later or switch provider"):
        client.generate_json("system", "user")

    assert model.calls == MAX_RATE_LIMIT_ATTEMPTS
    assert delays == [1, 2]


def test_langchain_client_gives_model_name_guidance_without_provider_error_details():
    class MissingModelError(Exception):
        status_code = 404

    class MissingModel:
        def invoke(self, _messages):
            raise MissingModelError("upstream body contains private data")

    client = LangChainAIClient("groq", "retired-model", MissingModel())

    with pytest.raises(AIServiceUnavailableError) as error:
        client.generate_json("system", "user")

    assert "Update the model name for this role." in str(error.value)
    assert "private data" not in str(error.value)


@pytest.mark.parametrize(
    ("provider", "module_name", "class_name", "credential_env"),
    [
        ("ollama", "langchain_ollama", "ChatOllama", None),
        ("gemini", "langchain_google_genai", "ChatGoogleGenerativeAI", "GOOGLE_API_KEY"),
        ("groq", "langchain_groq", "ChatGroq", "GROQ_API_KEY"),
        ("openrouter", "langchain_openrouter", "ChatOpenRouter", "OPENROUTER_API_KEY"),
    ],
)
def test_provider_factory_uses_selected_langchain_integration(
    monkeypatch,
    provider,
    module_name,
    class_name,
    credential_env,
):
    captured = {}
    monkeypatch.setenv("AI_WORKBENCH_TIMEOUT_SECONDS", "7.5")
    module = ModuleType(module_name)

    def make_chat_model(**kwargs):
        captured.update(kwargs)
        return StubChatModel('{"ok":true}')

    setattr(module, class_name, make_chat_model)
    monkeypatch.setitem(sys.modules, module_name, module)
    monkeypatch.setattr(
        providers_module,
        "provider_status",
        lambda selected, model: type("Status", (), {"available": True, "message": "ready"})(),
    )
    if credential_env:
        monkeypatch.setenv(credential_env, "test-only-key")

    client = create_provider_client(provider, "selected-model")

    assert client.provider == provider
    assert client.model_name == "selected-model"
    assert captured["model"] == "selected-model"
    assert captured["temperature"] == 0
    if provider == "ollama":
        assert captured["client_kwargs"]["timeout"] == 7.5
    else:
        assert captured["timeout"] == (7500 if provider == "openrouter" else 7.5)
        assert captured["max_retries"] == (1 if provider == "gemini" else 0)
    if credential_env:
        assert "api_key" not in captured
        assert "google_api_key" not in captured
