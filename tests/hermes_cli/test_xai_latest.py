"""Offline checks for the native xAI catalogs, selectors and Responses transport."""

from decimal import Decimal
from types import SimpleNamespace as NS
from unittest.mock import Mock

import pytest

from agent import models_dev
from agent.codex_adapter import run_codex_stream
from agent.context_compressor import ContextCompressor, SUMMARY_PREFIX
from agent.model_metadata import get_model_context_length
from agent.streaming import stream_timeouts
from agent.usage_pricing import CanonicalUsage, estimate_usage_cost
from hermes_cli import auth, config, main, models, runtime_provider
from hermes_cli.model_normalize import normalize_model_for_provider
from hermes_cli.xai_models import DEFAULT_XAI_MODELS, _filter_xai_models
from run_agent import AIAgent


@pytest.fixture(params=["xai", "xai-oauth"])
def provider(request, monkeypatch):
    monkeypatch.setattr(models_dev, "fetch_models_dev", lambda: {})
    monkeypatch.setenv("XAI_API_KEY", "offline-key")
    for key in ("HERMES_STREAM_STALE_TIMEOUT", "HERMES_XAI_STREAM_STALE_TIMEOUT"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr(auth, "_load_auth_store", lambda: {"providers": {"xai-oauth": {}}})
    return request.param


@pytest.mark.parametrize("version,window", [("4.7", 500000), ("4.6", 500000), ("4.5", 500000), ("4.3", 1000000)])
def test_catalog_and_metadata(provider, version, window):
    model = f"grok-{version}"
    alias = f"{provider.upper()}/{model}-latest"
    assert normalize_model_for_provider(alias, provider) == model
    assert models.provider_model_ids(provider) == DEFAULT_XAI_MODELS
    assert models_dev.list_agentic_models(provider) == DEFAULT_XAI_MODELS
    assert models.get_default_model_for_provider(provider) == "grok-4.7"
    assert models.validate_requested_model(model, provider)["recognized"]
    assert get_model_context_length(alias, provider=provider) == window
    assert get_model_context_length(model, provider=provider, config_context_length=32000) == 32000
    info = models_dev.get_cached_model_info(provider, alias)
    assert info.id == model and info.supports_vision() and info.tool_call and info.reasoning
    assert info.context_window == window and info.structured_output
    caps = models_dev.get_model_capabilities(provider, model)
    assert caps.supports_vision and caps.supports_tools and caps.supports_reasoning


def test_aliases_and_isolation():
    assert _filter_xai_models(["grok-imagine-image", "grok-voice-3.0", "grok-4.7-latest", "grok-4.7"]) == ["grok-4.7"]
    assert normalize_model_for_provider("x-ai/grok-build-latest", "xai") == "grok-4.5"
    assert normalize_model_for_provider("x-ai/grok-4.7-latest", "openrouter") == "x-ai/grok-4.7-latest"
    assert normalize_model_for_provider("grok-4.20", "xai-oauth") == "grok-4.20-0309-reasoning"
    assert not models_dev.get_model_capabilities("xai", "grok-4.20-non-reasoning").supports_reasoning


@pytest.mark.parametrize("count,multiplier", [(200000, 1), (200001, 2)])
def test_api_pricing_with_cached_input(count, multiplier):
    usage = CanonicalUsage(input_tokens=count - 1000, cache_read_tokens=1000, output_tokens=100)
    result = estimate_usage_cost("grok-4.7-latest", usage, provider="xai", base_url="https://api.x.ai/v1")
    assert result.amount_usd == Decimal((count - 1000) * 2 + 500 + 600) * multiplier / 1000000


def test_hermes_model(provider, monkeypatch):
    monkeypatch.setattr("builtins.input", lambda *_: "")
    monkeypatch.setattr(config, "get_env_value", lambda *_: "")
    monkeypatch.setattr(config, "load_config", lambda: {})
    monkeypatch.setattr(config, "save_config", Mock())
    monkeypatch.setattr(auth, "deactivate_provider", Mock())
    monkeypatch.setattr(auth, "_update_config_for_provider", Mock())
    monkeypatch.setattr(auth, "get_xai_oauth_auth_status", lambda: {"logged_in": True})
    monkeypatch.setattr(auth, "resolve_xai_oauth_runtime_credentials", lambda: {"api_key": "offline-token"})
    monkeypatch.setattr("hermes_cli.xai_models._fetch_models_from_api", lambda *a, **kw: [])
    picker = Mock(return_value="grok-4.7")
    save = Mock()
    monkeypatch.setattr(auth, "_prompt_model_selection", picker)
    monkeypatch.setattr(auth, "_save_model_choice", save)
    if provider == "xai":
        main._model_flow_api_key_provider({}, provider)
    else:
        main._model_flow_xai_oauth({})
    assert picker.call_args.args[0][0] == "grok-4.7"
    save.assert_called_once_with("grok-4.7")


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
    assert menu[provider][0] == "grok-4.7"
    select = picker.data["on_model_selected"]
    await select("1", "grok-4.7-latest", provider)
    override = runner._session_model_overrides["session"]
    assert (override["model"], override["provider"], override["api_mode"]) == ("grok-4.7", provider, "codex_responses")
    save.assert_not_called()
    await select("1", "grok-4.7", provider, is_global=True)
    persisted = save.call_args.args[0]["model"]
    assert persisted["default"] == "grok-4.7" and persisted["provider"] == provider


def test_grok_responses(provider):
    agent = AIAgent.__new__(AIAgent)
    agent.provider = provider
    agent.model = "grok-4.7-latest"
    agent.api_mode = "codex_responses"
    agent.base_url = "https://api.x.ai/v1"
    agent.session_id = "offline"
    agent.max_tokens = None
    agent.reasoning_config = {"effort": "xhigh"}
    agent.tools = [{"type": "function", "function": {"name": "read", "parameters": {"type": "object"}}}]
    image = "https://example.invalid/test.png"
    msgs = [{"role": "user", "content": [{"type": "text", "text": "Inspect"}, {"type": "image_url", "image_url": {"url": image}}]}]
    kwargs = agent._preflight_codex_api_kwargs(agent._build_api_kwargs(msgs))
    assert kwargs["input"][0]["content"] == [{"type": "input_text", "text": "Inspect"}, {"type": "input_image", "image_url": image}]
    assert kwargs["reasoning"] == {"effort": "xhigh"}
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
    assert sent["model"] == "grok-4.7" and sent["stream"] and not sent["store"]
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
    assert stream_timeouts(provider).stale == 300
    agent.reasoning_config = {}
    assert "reasoning" not in agent._build_api_kwargs(msgs)
    agent.reasoning_config = {"enabled": False}
    assert "reasoning" not in agent._build_api_kwargs(msgs)
    agent.model = "grok-4.3"
    assert agent._build_api_kwargs(msgs)["reasoning"] == {"effort": "none"}


def test_grok_compression(provider, monkeypatch):
    compressor = ContextCompressor("grok-4.7", provider=provider, threshold_percent=0.5, quiet_mode=True)
    assert compressor.threshold_tokens == 250000
    messages = [
        {"role": "user", "content": "Inspect"},
        {"role": "assistant", "content": "x" * 500000},
        {"role": "user", "content": "Report"},
    ]
    monkeypatch.setattr(compressor, "_generate_summary", Mock(return_value=SUMMARY_PREFIX + "\nInspection complete"))
    out = compressor.compress(messages, provider_input_cap=120000)
    assert out is not messages and out[-1] == messages[-1]
    assert compressor.request_budget_valid and compressor.post_compression_tokens < 108000


def test_provider_and_alias_parsing(provider):
    assert models.parse_model_input(f"{provider}:grok-4.7", "openrouter") == (provider, "grok-4.7")
    assert normalize_model_for_provider(f"{provider}:grok-4.7-latest", provider) == "grok-4.7"
    assert models.detect_provider_for_model("grok-4.20", provider) is None
    assert models.detect_provider_for_model("grok-4.7", provider) is None
    from hermes_cli.model_switch import resolve_alias

    assert resolve_alias("grok", provider) == (provider, "grok-4.7", "grok")


def test_non_xai_input_unchanged():
    from agent.codex_adapter import chat_messages_to_responses_input, preflight_codex_input_items

    content = [{"type": "text", "text": "test"}]
    msgs = [{"role": "user", "content": content}]
    assert chat_messages_to_responses_input(msgs)[0]["content"] == str(content)
    assert preflight_codex_input_items(msgs)[0]["content"] == str(content)
