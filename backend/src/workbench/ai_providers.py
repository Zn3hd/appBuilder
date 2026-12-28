from __future__ import annotations

import importlib
import importlib.resources
import importlib.util
import json
import os
import re
import time
import tomllib
from pathlib import Path
from typing import Any

from dotenv import load_dotenv
from pydantic import ValidationError

from workbench.ai import AIResponseError, AIServiceUnavailableError, OllamaClient
from workbench.schemas import AIStatusResponse, WorkspacePlanSuggestion
from workbench.settings import model_timeout


def _load_local_environment() -> None:
    load_dotenv(dotenv_path=Path.cwd() / ".env", override=False)


_load_local_environment()

ROLE_IDS = ("supervisor", "context", "code_generator", "reviewer", "tester")
MAX_RATE_LIMIT_ATTEMPTS = 3
RATE_LIMIT_BASE_DELAY_SECONDS = 1
CLOUDFLARE_MAX_REPLY_TOKENS = 16_000
# These accept a thinking level. Left alone, Qwen picks its highest and slowest one.
CLOUDFLARE_THINKING_MODELS = ("@cf/qwen/qwen3.8", "@cf/openai/gpt-oss")

PROVIDERS = {
    "ollama": {
        "label": "Local Ollama",
        "credential_env": None,
        "integration": "langchain_ollama",
        "local": True,
    },
    "cloudflare": {
        "label": "Cloudflare Workers AI",
        "credential_env": "CLOUDFLARE_API_TOKEN",
        "account_env": "CLOUDFLARE_ACCOUNT_ID",
        "integration": "langchain_openai",
        "local": False,
    },
    "gemini": {
        "label": "Google Gemini Flash",
        "credential_env": "GOOGLE_API_KEY",
        "integration": "langchain_google_genai",
        "local": False,
    },
    "groq": {
        "label": "Groq",
        "credential_env": "GROQ_API_KEY",
        "integration": "langchain_groq",
        "local": False,
    },
    "openrouter": {
        "label": "OpenRouter",
        "credential_env": "OPENROUTER_API_KEY",
        "integration": "langchain_openrouter",
        "local": False,
    },
}


def _read_defaults() -> dict[str, Any]:
    defaults_path = importlib.resources.files("workbench").joinpath("ai_role_defaults.toml")
    with defaults_path.open("rb") as defaults_file:
        return tomllib.load(defaults_file)


def redact_api_keys(value: str) -> str:
    for name, secret in os.environ.items():
        if name.endswith(("_API_KEY", "_API_TOKEN")) and secret:
            value = value.replace(secret, "[REDACTED]")
    return value


def _contains_credential(value: str) -> bool:
    return redact_api_keys(value) != value


def validate_model_name(model: str) -> str:
    selected = model.strip()
    if not selected or len(selected) > 160:
        raise ValueError("Model name must contain 1 to 160 characters.")
    if _contains_credential(selected):
        raise ValueError("Model name must not contain credentials.")
    return selected


def role_defaults() -> dict[str, dict[str, Any]]:
    configured = _read_defaults().get("roles")
    if not isinstance(configured, dict) or set(configured) != set(ROLE_IDS):
        raise RuntimeError("AI role defaults must define exactly the supported model-calling roles.")
    roles: dict[str, dict[str, Any]] = {}
    for role in ROLE_IDS:
        settings = configured[role]
        provider = settings.get("provider")
        if provider not in PROVIDERS:
            raise RuntimeError(f"AI role defaults contain an unsupported provider for {role}.")
        prefix = f"WORKBENCH_{role.upper()}"
        selected_provider = os.environ.get(f"{prefix}_PROVIDER", provider).strip()
        if selected_provider not in PROVIDERS:
            raise ValueError(f"{prefix}_PROVIDER must name a supported provider.")
        model = os.environ.get(f"{prefix}_MODEL", settings.get("model", ""))
        fallback = os.environ.get(f"{prefix}_FALLBACK_TO_OLLAMA")
        roles[role] = {
            "provider": selected_provider,
            "model": validate_model_name(model),
            "fallback_to_ollama": (
                fallback.strip().casefold() in {"1", "true", "yes", "on"}
                if fallback is not None
                else bool(settings.get("fallback_to_ollama", False))
            ),
            "actual_provider": selected_provider,
            "actual_model": validate_model_name(model),
            "fallback_used": False,
        }
    return roles


def daily_token_caps() -> dict[str, int]:
    configured = _read_defaults().get("daily_token_caps", {})
    caps: dict[str, int] = {}
    for provider, cap in configured.items():
        if provider not in PROVIDERS or not isinstance(cap, int) or isinstance(cap, bool) or cap <= 0:
            raise RuntimeError("Daily token caps must be positive integers for supported providers.")
        caps[provider] = cap
    for provider in PROVIDERS:
        variable = f"WORKBENCH_{provider.upper()}_DAILY_TOKEN_CAP"
        if variable in os.environ:
            try:
                cap = int(os.environ[variable])
            except ValueError as error:
                raise ValueError(f"{variable} must be a positive integer.") from error
            if cap <= 0:
                raise ValueError(f"{variable} must be a positive integer.")
            caps[provider] = cap
    return caps


def fallback_ollama_model() -> str:
    configured = _read_defaults().get("fallback", {}).get("ollama_model", "")
    model = os.environ.get("WORKBENCH_OLLAMA_FALLBACK_MODEL", configured)
    return validate_model_name(model)


def _missing_settings(provider: str) -> list[str]:
    config = PROVIDERS[provider]
    names = (config.get("account_env"), config["credential_env"])
    return [str(name) for name in names if name and not os.environ.get(str(name))]


def provider_options() -> list[dict[str, object]]:
    defaults = role_defaults()
    options = []
    for provider, config in PROVIDERS.items():
        model = next(
            (role["model"] for role in defaults.values() if role["provider"] == provider),
            fallback_ollama_model() if provider == "ollama" else "readiness-check",
        )
        status = provider_status(provider, model)
        state_label = "local" if config["local"] else (
            "key missing" if _missing_settings(provider) else "key configured"
        )
        options.append({
            "id": provider,
            "label": config["label"],
            "status": state_label,
            "available": status.available,
            "local": config["local"],
            "message": status.message,
        })
    return options


def provider_status(provider: str, model: str | None = None) -> AIStatusResponse:
    config = PROVIDERS.get(provider)
    if config is None:
        raise ValueError(f"Unsupported AI provider: {provider}.")
    if model is None:
        raise ValueError("A model name is required.")
    selected_model = validate_model_name(model)
    missing = _missing_settings(provider)
    problem = None
    if missing:
        noun = "variable is" if len(missing) == 1 else "variables are"
        problem = f"The {' and '.join(missing)} environment {noun} not configured."
    elif provider == "cloudflare" and not re.fullmatch(r"[0-9a-fA-F]{32}", os.environ["CLOUDFLARE_ACCOUNT_ID"]):
        # The ID becomes part of the request address, so nothing else may get in.
        problem = "CLOUDFLARE_ACCOUNT_ID must be the 32-character account ID from the Cloudflare dashboard."
    if problem is not None:
        return AIStatusResponse(
            available=False,
            model_available=False,
            model=selected_model,
            url=str(config["label"]),
            message=problem,
        )
    if importlib.util.find_spec(str(config["integration"])) is None:
        return AIStatusResponse(
            available=False,
            model_available=False,
            model=selected_model,
            url=str(config["label"]),
            message="Install the optional AI provider dependencies with: python -m pip install -e \".[providers]\".",
        )
    if provider == "ollama":
        status = OllamaClient(
            model=selected_model,
            timeout=model_timeout(),
        ).get_status()
        return AIStatusResponse(
            available=status.available and status.model_available,
            model_available=status.model_available,
            model=status.model,
            url=status.url,
            message=status.message,
        )
    return AIStatusResponse(
        available=True,
        model_available=True,
        model=selected_model,
        url=str(config["label"]),
        message=f"{config['label']} is configured. The model will be checked when a request is sent.",
    )


def _error_status(error: Exception) -> int | None:
    for candidate in (
        getattr(error, "status_code", None),
        getattr(getattr(error, "response", None), "status_code", None),
        getattr(getattr(error, "response", None), "status", None),
    ):
        if isinstance(candidate, int):
            return candidate
    return None


def _is_rate_limit(error: Exception) -> bool:
    status = _error_status(error)
    message = str(error).casefold()
    return status == 429 or any(
        marker in message
        for marker in ("rate limit", "rate_limit", "too many requests", "resource_exhausted")
    )


def _is_model_not_found(error: Exception) -> bool:
    status = _error_status(error)
    message = str(error).casefold()
    return status == 404 or any(
        marker in message
        for marker in ("model_not_found", "model not found", "unknown model", "no such model")
    )


def _known_refusal(provider: str, error: Exception) -> str | None:
    """Explain a refusal that waiting a few seconds cannot fix."""
    config = PROVIDERS[provider]
    # Some SDKs keep the provider's explanation in the body and out of str(error).
    message = f"{error} {getattr(error, 'body', '')}".casefold()
    if "daily free allocation" in message or "free-models-per-day" in message:
        return (
            f"The free allowance for {config['label']} is used up for today. It resets at 00:00 UTC. "
            "Use Resume saved progress after that, or switch provider."
        )
    if provider == "openrouter" and "data policy" in message:
        return (
            "Your OpenRouter privacy settings do not allow this model. "
            "Check them at https://openrouter.ai/settings/privacy."
        )
    if provider == "cloudflare" and "could not route" in message:
        return "Cloudflare does not recognize the account. Check CLOUDFLARE_ACCOUNT_ID."
    if config["credential_env"] and _error_status(error) in {401, 403}:
        return f"{config['label']} refused the key. Check {config['credential_env']} and its permissions."
    return None


def _parse_json(content: str) -> Any:
    """Read the reply, allowing for thinking text, code fences or a sentence around it."""
    try:
        return json.loads(content)
    except json.JSONDecodeError:
        text = content.lstrip()
        if not text.startswith("{"):
            text = text.partition("</think>")[2] or text
        start = text.find("{")
        if start < 0:
            raise
        return json.JSONDecoder().raw_decode(text, start)[0]


def _reached_length_limit(response: Any) -> bool:
    metadata = getattr(response, "response_metadata", None)
    if not isinstance(metadata, dict):
        return False
    reason = metadata.get("finish_reason") or metadata.get("done_reason")
    return str(reason).casefold() in {"length", "max_tokens"}


def _response_tokens(response: Any, system_prompt: str, user_prompt: str, content: str) -> dict[str, int]:
    metadata = getattr(response, "usage_metadata", None)
    if not isinstance(metadata, dict):
        response_metadata = getattr(response, "response_metadata", {})
        metadata = (
            response_metadata.get("token_usage", {})
            if isinstance(response_metadata, dict)
            else {}
        )
    input_tokens = metadata.get("input_tokens", metadata.get("prompt_tokens", 0)) if isinstance(metadata, dict) else 0
    output_tokens = metadata.get("output_tokens", metadata.get("completion_tokens", 0)) if isinstance(metadata, dict) else 0
    if not isinstance(input_tokens, int) or input_tokens < 0:
        input_tokens = 0
    if not isinstance(output_tokens, int) or output_tokens < 0:
        output_tokens = 0
    return {
        "input_tokens": input_tokens or max(1, (len(system_prompt) + len(user_prompt) + 3) // 4),
        "output_tokens": output_tokens or max(1, (len(content) + 3) // 4),
    }


class LangChainAIClient:
    def __init__(self, provider: str, model_name: str, chat_model: Any) -> None:
        self.provider = provider
        self.model_name = model_name
        self.chat_model = chat_model
        # "low", "medium" and so on, or None when the model has no such setting.
        self.thinking: str | None = None
        self.last_usage = {"input_tokens": 0, "output_tokens": 0}

    def get_status(self) -> AIStatusResponse:
        return provider_status(self.provider, self.model_name)

    def suggest_plan(
        self,
        workspace_name: str,
        description: str,
        task_count: int = 5,
    ) -> WorkspacePlanSuggestion:
        from workbench.ai import SYSTEM_PROMPT

        system_prompt = f"{SYSTEM_PROMPT}\nThe required task count is exactly {task_count}."
        response = self._invoke(
            system_prompt,
            f"Workspace name: {workspace_name}\nProject description:\n{description}",
        )
        try:
            suggestion = WorkspacePlanSuggestion.model_validate(response)
        except ValidationError as error:
            raise AIResponseError("The selected AI provider returned an invalid plan suggestion.") from error
        if len(suggestion.tasks) != task_count:
            raise AIResponseError(
                f"The selected AI provider returned {len(suggestion.tasks)} tasks, but {task_count} were requested."
            )
        return suggestion

    def generate_json(self, system_prompt: str, user_prompt: str) -> dict[str, object]:
        response = self._invoke(system_prompt, user_prompt)
        if not isinstance(response, dict):
            raise AIResponseError("The selected AI provider did not return a JSON object.")
        return response

    def _invoke(self, system_prompt: str, user_prompt: str) -> dict[str, object]:
        # The OpenRouter SDK otherwise enables its own long retry loop,
        # even when ChatOpenRouter.max_retries is zero.
        options: dict[str, Any] = {"retries": None} if self.provider == "openrouter" else {}
        if self.thinking is not None:
            options["reasoning_effort"] = self.thinking
        response = None
        for attempt in range(MAX_RATE_LIMIT_ATTEMPTS):
            try:
                response = self.chat_model.invoke([
                    ("system", system_prompt),
                    ("human", user_prompt),
                ], **options)
                break
            except Exception as error:
                if isinstance(error, TimeoutError) or any("timeout" in cls.__name__.lower() for cls in type(error).__mro__):
                    raise AIServiceUnavailableError(
                        f"The {PROVIDERS[self.provider]['label']} request timed out. Try again or switch provider."
                    ) from None
                refusal = _known_refusal(self.provider, error)
                if refusal is not None:
                    raise AIServiceUnavailableError(refusal) from None
                if _is_rate_limit(error):
                    if attempt + 1 < MAX_RATE_LIMIT_ATTEMPTS:
                        time.sleep(RATE_LIMIT_BASE_DELAY_SECONDS * (2 ** attempt))
                        continue
                    raise AIServiceUnavailableError(
                        "rate limit reached, try again later or switch provider"
                    ) from None
                if _is_model_not_found(error):
                    raise AIServiceUnavailableError(
                        f"Model '{self.model_name}' was not found by {PROVIDERS[self.provider]['label']}. "
                        "Update the model name for this role."
                    ) from None
                raise AIServiceUnavailableError(
                    f"The {PROVIDERS[self.provider]['label']} request failed. Check provider availability and settings."
                ) from None
        content = getattr(response, "content", None)
        if isinstance(content, list):
            content = "".join(
                block.get("text", "")
                for block in content
                if isinstance(block, dict) and isinstance(block.get("text"), str)
            )
        if not isinstance(content, str):
            raise AIResponseError("The selected AI provider returned an unsupported response format.")
        content = redact_api_keys(content)
        self.last_usage = _response_tokens(response, system_prompt, user_prompt, content)
        try:
            result = _parse_json(content)
        except json.JSONDecodeError as error:
            if _reached_length_limit(response):
                raise AIResponseError(
                    f"The {PROVIDERS[self.provider]['label']} reply hit its length limit before it was complete. "
                    "Try a smaller project, or choose another model for this role."
                ) from error
            raise AIResponseError("The selected AI provider did not return valid JSON.") from error
        if not isinstance(result, dict):
            raise AIResponseError("The selected AI provider did not return a JSON object.")
        return result


def create_provider_client(provider: str, model: str | None = None) -> LangChainAIClient:
    config = PROVIDERS.get(provider)
    if config is None:
        raise ValueError(f"Unsupported AI provider: {provider}.")
    selected_model = validate_model_name(model or "")
    timeout = model_timeout()
    status = provider_status(provider, selected_model)
    if not status.available:
        raise AIServiceUnavailableError(status.message)

    thinking = None
    if provider == "ollama":
        chat_model_class = getattr(importlib.import_module("langchain_ollama"), "ChatOllama")
        chat_model = chat_model_class(
            model=selected_model,
            base_url=os.environ.get("AI_WORKBENCH_OLLAMA_URL", "http://127.0.0.1:11434"),
            temperature=0,
            format="json",
            client_kwargs={"timeout": timeout},
        )
    elif provider == "gemini":
        chat_model_class = getattr(importlib.import_module("langchain_google_genai"), "ChatGoogleGenerativeAI")
        # Google GenAI counts total attempts; zero restores its SDK default.
        chat_model = chat_model_class(model=selected_model, temperature=0, timeout=timeout, max_retries=1)
    elif provider == "groq":
        chat_model_class = getattr(importlib.import_module("langchain_groq"), "ChatGroq")
        chat_model = chat_model_class(model=selected_model, temperature=0, timeout=timeout, max_retries=0)
    elif provider == "cloudflare":
        chat_model_class = getattr(importlib.import_module("langchain_openai"), "ChatOpenAI")
        thinking = "low" if selected_model.startswith(CLOUDFLARE_THINKING_MODELS) else None
        # Qwen's published settings for thinking mode; it repeats itself at zero.
        sampling = (
            {"temperature": 1, "top_p": 0.95}
            if selected_model.startswith("@cf/qwen/")
            else {"temperature": 0}
        )
        chat_model = chat_model_class(
            model=selected_model,
            base_url=(
                "https://api.cloudflare.com/client/v4/accounts/"
                f"{os.environ['CLOUDFLARE_ACCOUNT_ID']}/ai/v1"
            ),
            api_key=os.environ["CLOUDFLARE_API_TOKEN"],
            timeout=timeout,
            max_retries=0,
            max_tokens=CLOUDFLARE_MAX_REPLY_TOKENS,
            use_responses_api=False,
            # As a named option, the SDK raises on a cut-off reply and loses its token count.
            extra_body={"response_format": {"type": "json_object"}},
            **sampling,
        )
    else:
        chat_model_class = getattr(importlib.import_module("langchain_openrouter"), "ChatOpenRouter")
        # The OpenRouter integration uses milliseconds; other adapters use seconds.
        chat_model = chat_model_class(model=selected_model, temperature=0, timeout=max(1, int(timeout * 1000)), max_retries=0)
    client = LangChainAIClient(provider, selected_model, chat_model)
    client.thinking = thinking
    return client
