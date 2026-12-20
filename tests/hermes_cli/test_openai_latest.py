"""Offline checks for the native OpenAI catalogs, selectors and Responses transport."""

from decimal import Decimal
from types import SimpleNamespace as NS
from unittest.mock import Mock

import pytest

from agent import models_dev
from agent.codex_adapter import run_codex_stream
from agent.context_compressor import ContextCompressor, SUMMARY_PREFIX
from agent.model_metadata import get_model_context_length
from agent.usage_pricing import CanonicalUsage, estimate_usage_cost
from hermes_cli import auth, config, main, models, runtime_provider
from hermes_cli.model_normalize import normalize_model_for_provider
from hermes_cli.openai_models import OPENAI_MODELS
from run_agent import AIAgent


@pytest.fixture(params=["openai-api", "openai-codex"])
def provider(request, monkeypatch, tmp_path):
    monkeypatch.setattr(models_dev, "fetch_models_dev", lambda: {})
    monkeypatch.setenv("OPENAI_API_KEY", "offline-key")
    monkeypatch.delenv("OPENAI_BASE_URL", raising=False)
    monkeypatch.setenv("CODEX_HOME", str(tmp_path))
    monkeypatch.setattr(auth, "_load_auth_store", lambda: {"providers": {"openai-codex": {}}})
    return request.param


@pytest.mark.parametrize(
    "mid",
    [
        "gpt-6.3-astra",
        "gpt-6.2-sol",
        "gpt-6.1-terra",
        "gpt-6-luna",
        "gpt-6.2-astra",
        "gpt-6.1-sol",
        "gpt-6-astra",
    ],
)
def test_registry(provider, mid):
    alias = "OPENAI/" + mid.upper()
    assert normalize_model_for_provider(alias, provider) == mid
    assert mid in models_dev.list_agentic_models(provider)
    assert models.get_default_model_for_provider(provider) == "gpt-6.2-sol"
    assert models.validate_requested_model(mid, provider)["recognized"]
    window = 1_050_000 if provider == "openai-api" else (500_000 if mid.endswith("-sol") else 272_000)
    assert get_model_context_length(mid, provider=provider) == window
    assert get_model_context_length(mid, provider=provider, config_context_length=64000) == 64000
    info = models_dev.get_cached_model_info(provider, alias)
    assert info.supports_vision() and info.tool_call and info.reasoning and info.structured_output
    caps = models_dev.get_model_capabilities(provider, mid)
    if provider == "openai-api" and mid.startswith(("gpt-6.2-", "gpt-6.3-")):
        assert info.max_input == 922_000
    assert caps.context_window == info.context_window == window
    assert caps.max_output_tokens == info.max_output == 128_000


def test_alias_and_isolation():
    assert auth.resolve_provider("openai") == "openai-api"
    assert models.detect_provider_for_model("astra", "openai-codex") is None
    assert normalize_model_for_provider("sol", "openai") == "gpt-6.2-sol"
    assert normalize_model_for_provider("astra", "openai-codex") == "gpt-6.3-astra"
    assert normalize_model_for_provider("sol", "custom") == "sol"
    assert normalize_model_for_provider("openai/gpt-6.2-sol", "openrouter") == "openai/gpt-6.2-sol"
    assert models.parse_model_input("openai:gpt-6-luna", "openrouter") == ("openai-api", "gpt-6-luna")


@pytest.mark.parametrize("count", [272000, 272001])
def test_price(count):
    usage = CanonicalUsage(input_tokens=count - 1000, cache_read_tokens=1000, output_tokens=100)
    for provider in ("openai", "openai-api"):
        result = estimate_usage_cost("gpt-6.2-sol", usage, provider=provider)
        prompt = (count - 1000) * 2 + 100
        expected = prompt + 1000 if count == 272000 else prompt * 2 + 1500
        assert result.amount_usd == Decimal(expected) / 1000000
    assert estimate_usage_cost("gpt-6.2-sol", usage, provider="openai-codex").status == "included"


def test_hermes_model(provider, monkeypatch):
    monkeypatch.setattr("builtins.input", lambda *_: "")
    monkeypatch.setattr(config, "get_env_value", lambda *_: "")
    monkeypatch.setattr(config, "load_config", lambda: {})
    monkeypatch.setattr(config, "save_config", Mock())
    monkeypatch.setattr(auth, "deactivate_provider", Mock())
    monkeypatch.setattr(auth, "_update_config_for_provider", Mock())
    monkeypatch.setattr(auth, "get_codex_auth_status", lambda: {"logged_in": True, "api_key": "offline"})
    monkeypatch.setattr("hermes_cli.codex_models._fetch_models_from_api", lambda *a, **kw: [])
    picker = Mock(return_value="gpt-6.3-astra")
    save = Mock()
    monkeypatch.setattr(auth, "_prompt_model_selection", picker)
    monkeypatch.setattr(auth, "_save_model_choice", save)
    if provider == "openai-api":
        main._model_flow_api_key_provider({}, provider)
    else:
        main._model_flow_openai_codex({})
    assert set(OPENAI_MODELS) <= set(picker.call_args.args[0])
    save.assert_called_once_with("gpt-6.3-astra")


@pytest.mark.asyncio
async def test_telegram_session_and_global(provider, monkeypatch, tmp_path):
    from gateway import run
    from gateway.config import Platform

    class Picker:
        async def send_model_picker(self, **kwargs):
            self.data = kwargs
            return NS(success=True)

    runner = run.GatewayRunner.__new__(run.GatewayRunner)
    picker = Picker()
    runner.adapters = {Platform.TELEGRAM: picker}
    runner._session_key_for_source = lambda source: "session"
    monkeypatch.setattr(run, "_hermes_home", tmp_path)
    monkeypatch.setattr(run, "_load_gateway_config", lambda: {})
    save = Mock()
    monkeypatch.setattr(config, "save_config", save)
    runtime = runtime_provider.resolve_runtime_provider(requested=provider, explicit_api_key="offline-token")
    assert runtime["provider"] == provider and runtime["api_mode"] == "codex_responses"
    monkeypatch.setattr(runtime_provider, "resolve_runtime_provider", lambda requested: runtime)
    event = NS(source=NS(platform=Platform.TELEGRAM, thread_id=None, chat_id="1"), get_command_args=lambda: "")
    await runner._handle_model_command(event)
    menu = {p["slug"]: p["models"] for p in picker.data["providers"]}
    assert set(OPENAI_MODELS) <= set(menu[provider])
    select = picker.data["on_model_selected"]
    await select("1", "astra", provider)
    override = runner._session_model_overrides["session"]
    assert (override["model"], override["provider"], override["api_mode"]) == ("gpt-6.3-astra", provider, "codex_responses")
    save.assert_not_called()
    await select("1", "gpt-6.3-astra", provider, is_global=True)
    persisted = save.call_args.args[0]["model"]
    assert persisted["default"] == "gpt-6.3-astra" and persisted["provider"] == provider


def test_responses(provider):
    agent = AIAgent.__new__(AIAgent)
    agent.provider = provider
    agent.model = "gpt-6.3-astra"
    agent.api_mode = "codex_responses"
    agent.base_url = auth.PROVIDER_REGISTRY[provider].inference_base_url
    agent.session_id = "offline"
    agent.max_tokens = None
    agent.reasoning_config = {"effort": "xhigh"}
    agent.tools = [{"type": "function", "function": {"name": "read", "parameters": {"type": "object"}}}]
    image = "https://example.invalid/test.png"
    msgs = [{"role": "user", "content": [{"type": "text", "text": "Inspect"}, {"type": "image_url", "image_url": {"url": image}}]}]
    kwargs = agent._preflight_codex_api_kwargs(agent._build_api_kwargs(msgs))
    assert kwargs["input"][0]["content"] == [{"type": "input_text", "text": "Inspect"}, {"type": "input_image", "image_url": image}]
    assert kwargs["reasoning"] == {"effort": "xhigh", "summary": "auto"}
    assert kwargs["include"] == ["reasoning.encrypted_content"]
    assert kwargs["tools"][0]["name"] == "read"
    call = NS(type="function_call", name="read", arguments="{}", call_id="call_1", id="fc_1")
    events = [
        NS(type="response.reasoning_summary_text.delta", delta="summary"),
        NS(type="response.output_item.done", item=call),
        NS(type="response.completed", response=NS(status="completed", output=[call], output_text="", usage=None)),
    ]
    create = Mock(return_value=iter(events))
    reasoning = []
    response = run_codex_stream(kwargs, active_client=NS(responses=NS(create=create)), fire_reasoning_delta_fn=reasoning.append)
    assert reasoning == ["summary"]
    sent = create.call_args.kwargs
    assert sent["model"] == "gpt-6.3-astra" and sent["stream"] and not sent["store"]
    assert response.output[0].call_id == "call_1"
    replay = agent._build_api_kwargs(
        [
            {"role": "assistant", "tool_calls": [{"id": "call_1", "function": {"name": "read", "arguments": "{}"}}]},
            {"role": "tool", "tool_call_id": "call_1", "content": "result"},
        ]
    )
    items = agent._preflight_codex_api_kwargs(replay)["input"]
    assert [item["type"] for item in items] == ["function_call", "function_call_output"]
    assert items[0]["call_id"] == items[1]["call_id"] == "call_1"

    agent.reasoning_config = {"enabled": False}
    assert agent._build_api_kwargs(msgs)["reasoning"]["effort"] == "low"
    agent.model = "gpt-6-luna"
    agent.max_tokens = 150000
    kwargs = agent._build_api_kwargs(msgs)
    assert kwargs["reasoning"] == {"effort": "none"} and kwargs["include"] == []
    assert kwargs["max_output_tokens"] == 128000


def test_compression(provider, monkeypatch):
    compressor = ContextCompressor("gpt-6.3-astra", provider=provider, threshold_percent=0.5, quiet_mode=True)
    assert compressor.threshold_tokens == (525000 if provider == "openai-api" else 136000)
    messages = [
        {"role": "user", "content": "Inspect"},
        {"role": "assistant", "content": "x" * 600000},
        {"role": "user", "content": "Report"},
    ]
    monkeypatch.setattr(compressor, "_generate_summary", Mock(return_value=SUMMARY_PREFIX + "\nInspection complete"))
    out = compressor.compress(messages, provider_input_cap=120000)
    assert out is not messages and out[-1] == messages[-1]
    assert compressor.request_budget_valid and compressor.post_compression_tokens < 108000
