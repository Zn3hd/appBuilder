import json
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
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

    assert {role: (item["provider"], item["model"]) for role, item in defaults.items()} == {
        "supervisor": ("cloudflare", "@cf/openai/gpt-oss-120b"),
        "context": ("cloudflare", "@cf/openai/gpt-oss-120b"),
        "code_generator": ("cloudflare", "@cf/qwen/qwen3.8-27b"),
        "reviewer": ("openrouter", "z-ai/glm-5.3:free"),
        "tester": ("openrouter", "z-ai/glm-5.3:free"),
    }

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


ACCOUNT_ID = "0123456789abcdef0123456789abcdef"


@pytest.fixture
def cloudflare(monkeypatch):
    monkeypatch.setenv("CLOUDFLARE_ACCOUNT_ID", ACCOUNT_ID)
    monkeypatch.setenv("CLOUDFLARE_API_TOKEN", "cloudflare-test-token")
    monkeypatch.setattr("workbench.ai_providers.importlib.util.find_spec", lambda _: object())


@pytest.mark.parametrize("missing", ["CLOUDFLARE_ACCOUNT_ID", "CLOUDFLARE_API_TOKEN"])
def test_cloudflare_needs_both_the_account_id_and_the_token(cloudflare, monkeypatch, missing):
    assert provider_status("cloudflare", "@cf/qwen/qwen3.8-27b").available is True
    monkeypatch.delenv(missing)

    status = provider_status("cloudflare", "@cf/qwen/qwen3.8-27b")
    option = next(item for item in provider_options() if item["id"] == "cloudflare")

    assert status.available is False
    assert missing in status.message
    assert option["status"] == "key missing"


@pytest.mark.parametrize("account", ["short", "../accounts/other", ACCOUNT_ID + "/x"])
def test_cloudflare_rejects_an_account_id_that_is_not_one(cloudflare, monkeypatch, account):
    monkeypatch.setenv("CLOUDFLARE_ACCOUNT_ID", account)

    status = provider_status("cloudflare", "@cf/qwen/qwen3.8-27b")

    assert status.available is False
    assert "32" in status.message


@pytest.mark.parametrize(("model", "temperature", "effort"), [
    ("@cf/qwen/qwen3.8-27b", 1, "low"),
    ("@cf/openai/gpt-oss-120b", 0, "low"),
    ("@cf/meta/llama-3.3-70b-instruct-fp8-fast", 0, None),
])
def test_cloudflare_client_settings(cloudflare, monkeypatch, model, temperature, effort):
    captured = {}
    sent = {}

    class RecordingModel(StubChatModel):
        def invoke(self, messages, **options):
            sent.update(options)
            return super().invoke(messages)

    module = ModuleType("langchain_openai")
    module.ChatOpenAI = lambda **kwargs: captured.update(kwargs) or RecordingModel("{}")
    monkeypatch.setitem(sys.modules, "langchain_openai", module)
    monkeypatch.setenv("AI_WORKBENCH_TIMEOUT_SECONDS", "7.5")

    create_provider_client("cloudflare", model).generate_json("system", "user")

    assert captured["model"] == model
    assert captured["base_url"] == f"https://api.cloudflare.com/client/v4/accounts/{ACCOUNT_ID}/ai/v1"
    assert captured["api_key"] == "cloudflare-test-token"
    assert captured["temperature"] == temperature
    assert captured["max_tokens"] == 16_000
    assert captured["max_retries"] == 0
    assert captured["timeout"] == 7.5
    assert captured["extra_body"] == {"response_format": {"type": "json_object"}}
    assert sent == ({"reasoning_effort": effort} if effort else {})


def test_tokens_are_redacted_like_keys(monkeypatch):
    monkeypatch.setenv("CLOUDFLARE_API_TOKEN", "secret-token-value")
    assert providers_module.redact_api_keys("use secret-token-value here") == "use [REDACTED] here"


@pytest.mark.parametrize("content", [
    '```json\n{"ok": true}\n```',
    '<think>Maybe {"ok": false}?</think>\n{"ok": true}',
    'Here is the result:\n{"ok": true}\nDone.',
])
def test_json_is_found_when_a_model_adds_text_around_it(content):
    client = LangChainAIClient("cloudflare", "test-model", StubChatModel(content))
    assert client.generate_json("system", "user") == {"ok": True}


def test_a_reply_cut_off_at_the_length_limit_says_so():
    class CutOff:
        def invoke(self, _messages):
            return type("Message", (), {
                "content": '{"files": [{"path": "main.py", "content": "import',
                "response_metadata": {"finish_reason": "length"},
            })()

    with pytest.raises(AIResponseError, match="length limit"):
        LangChainAIClient("cloudflare", "test-model", CutOff()).generate_json("system", "user")


@pytest.mark.parametrize(("provider", "status_code", "upstream", "expected"), [
    ("cloudflare", 429, "you have used up your daily free allocation of 10,000 neurons", "00:00 UTC"),
    ("openrouter", 429, "Rate limit exceeded: free-models-per-day. Add 10 credits", "free allowance"),
    ("openrouter", 404, "No endpoints found matching your data policy (Free model training)", "privacy settings"),
    ("cloudflare", 401, "Authentication error", "CLOUDFLARE_API_TOKEN"),
])
def test_known_provider_refusals_are_explained_without_retrying(
    monkeypatch, provider, status_code, upstream, expected,
):
    class Refused(Exception):
        pass

    class RefusingModel:
        calls = 0

        def invoke(self, _messages, **_options):
            self.calls += 1
            error = Refused(f"{upstream} private-detail")
            error.status_code = status_code
            raise error

    monkeypatch.setattr(providers_module.time, "sleep", lambda _: pytest.fail("must not retry"))
    model = RefusingModel()

    with pytest.raises(AIServiceUnavailableError) as error:
        LangChainAIClient(provider, "test-model", model).generate_json("system", "user")

    assert expected in str(error.value)
    assert "private-detail" not in str(error.value)
    assert model.calls == 1


@pytest.fixture
def provider_server():
    """A local stand-in for a provider, so the installed SDKs can be tested for real."""
    class Handler(BaseHTTPRequestHandler):
        requests, reply = [], (200, {})

        def do_POST(self):
            body = self.rfile.read(int(self.headers["Content-Length"]))
            self.requests.append((self.path, json.loads(body)))
            status, reply = Handler.reply
            data = json.dumps(reply).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *_args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    Handler.url = f"http://127.0.0.1:{server.server_port}"
    yield Handler
    server.shutdown()
    server.server_close()


def connect_to(server, monkeypatch, provider, module_name, class_name, url_option):
    module = pytest.importorskip(module_name)
    real_class = getattr(module, class_name)
    monkeypatch.setattr(
        module, class_name, lambda **options: real_class(**{**options, url_option: server.url}),
    )
    return create_provider_client(provider, "@cf/qwen/qwen3.8-27b" if provider == "cloudflare" else "z-ai/glm-5.3:free")


def completion(content, finish_reason="stop"):
    return 200, {
        "id": "1", "object": "chat.completion", "created": 1, "model": "test-model",
        "choices": [{"index": 0, "finish_reason": finish_reason,
                     "message": {"role": "assistant", "content": content}}],
        "usage": {"prompt_tokens": 11, "completion_tokens": 22, "total_tokens": 33},
    }


def test_installed_cloudflare_adapter_sends_the_documented_request(cloudflare, monkeypatch, provider_server):
    client = connect_to(provider_server, monkeypatch, "cloudflare", "langchain_openai", "ChatOpenAI", "base_url")
    provider_server.reply = completion('{"ok": true}')

    assert client.generate_json("system", "user") == {"ok": True}
    assert client.last_usage == {"input_tokens": 11, "output_tokens": 22}
    path, sent = provider_server.requests[0]
    assert path == "/chat/completions"
    assert sent == {
        "model": "@cf/qwen/qwen3.8-27b", "stream": False,
        "messages": [{"role": "system", "content": "system"}, {"role": "user", "content": "user"}],
        "max_completion_tokens": 16_000, "reasoning_effort": "low",
        "temperature": 1, "top_p": 0.95, "response_format": {"type": "json_object"},
    }

    # A cut-off reply still counts against the budget.
    provider_server.reply = completion('{"files": [', "length")
    with pytest.raises(AIResponseError, match="length limit"):
        client.generate_json("system", "user")
    assert client.last_usage == {"input_tokens": 11, "output_tokens": 22}


@pytest.mark.parametrize(("provider", "status_code", "body", "expected"), [
    ("cloudflare", 429, {"errors": [{"message": "AiError: you have used up your daily free allocation of 10,000 neurons", "code": 3036}]}, "free allowance"),
    ("cloudflare", 401, {"errors": [{"message": "Authentication error", "code": 10000}]}, "CLOUDFLARE_API_TOKEN"),
    ("cloudflare", 404, {"errors": [{"message": "Could not route to /accounts/x/ai/v1", "code": 7003}]}, "CLOUDFLARE_ACCOUNT_ID"),
    ("openrouter", 429, {"error": {"code": 429, "message": "Rate limit exceeded: free-models-per-day. Add 10 credits"}}, "free allowance"),
    ("openrouter", 404, {"error": {"code": 404, "message": "No endpoints found matching your data policy (Free model training)"}}, "privacy settings"),
    ("openrouter", 401, {"error": {"code": 401, "message": "User not found."}}, "OPENROUTER_API_KEY"),
])
def test_installed_adapters_refusals_are_explained(
    cloudflare, monkeypatch, provider_server, provider, status_code, body, expected,
):
    monkeypatch.setenv("OPENROUTER_API_KEY", "openrouter-test-key")
    client = connect_to(provider_server, monkeypatch, provider, *{
        "cloudflare": ("langchain_openai", "ChatOpenAI", "base_url"),
        "openrouter": ("langchain_openrouter", "ChatOpenRouter", "base_url"),
    }[provider])
    provider_server.reply = (status_code, body)

    with pytest.raises(AIServiceUnavailableError, match=expected):
        client.generate_json("system", "user")

    assert len(provider_server.requests) == 1
