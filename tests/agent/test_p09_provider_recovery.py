"""Exercise real summary routing, OpenAI SDK serialization and compression fences offline."""

import json
from types import SimpleNamespace

import httpx
import pytest
from openai import OpenAI

from agent import auxiliary_client as aux, context_compressor as cc
from hermes_cli import auth, config, runtime_provider

DEEPSEEK = dict(provider="deepseek", model="deepseek-flash", base_url="https://api.deepseek.com/v1")
XAI = "api.x.ai"
DS = "api.deepseek.com"


@pytest.fixture
def incident(monkeypatch):
    monkeypatch.setattr(cc, "get_model_context_length", lambda *a, **kw: 300000)
    monkeypatch.setattr(config, "load_config", lambda: {})
    monkeypatch.setattr(runtime_provider, "load_config", lambda: {})
    monkeypatch.setattr(aux, "_read_main_provider", lambda: "xai-oauth")
    monkeypatch.setattr(aux, "_read_main_model", lambda: "grok-4.5")
    monkeypatch.setattr(aux, "_client_cache", {})
    monkeypatch.setattr(auth, "resolve_xai_oauth_runtime_credentials", lambda: {"api_key": "mock-grok"})
    monkeypatch.setenv("DEEPSEEK_API_KEY", "mock-deepseek")
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    calls = []
    bodies = []
    errors = {XAI: 403}

    def handle(request):
        host = request.url.host
        body = json.loads(request.content)
        key = request.headers["authorization"]
        calls.append((host, body["model"], key))
        bodies.append(body)
        status = None if host == XAI and key == "Bearer paired-key" else errors.get(host)
        if host == DS and key != "Bearer mock-deepseek":
            status = 401
        if status:
            return httpx.Response(status, json={"error": {"message": "sensitive-test-prompt"}})
        chunk = {"choices": [{"index": 0, "finish_reason": "stop", "delta": {"content": "Recovered summary"}}]}
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, text=f"data: {json.dumps(chunk)}\n\ndata: [DONE]\n\n")

    def client(**kwargs):
        return OpenAI(**kwargs, http_client=httpx.Client(transport=httpx.MockTransport(handle)))

    monkeypatch.setattr(aux, "OpenAI", client)
    messages = [{"role": "assistant" if i % 2 else "user", "content": "x" * 5900} for i in range(82)]

    def make():
        return cc.ContextCompressor("grok-4.5", provider="xai-oauth", quiet_mode=True, protect_last_n=2)

    def run(compressor, routes=(DEEPSEEK,), **kw):
        return compressor.compress(messages, current_tokens=120826, provider_input_cap=120000, fallback_routes=routes, **kw)

    return SimpleNamespace(make=make, run=run, calls=calls, bodies=bodies, errors=errors, messages=messages)


def test_incident(incident):
    c = incident.make()
    result = incident.run(c)
    assert incident.calls == [(XAI, "grok-4.5", "Bearer mock-grok"), (DS, "deepseek-flash", "Bearer mock-deepseek")]
    assert result is not incident.messages
    assert c.post_compression_tokens < c.recovery_target_tokens == 108000
    assert c.last_fallback_outcome == "succeeded"
    assert c.commit_fence_state == "committed"


@pytest.mark.parametrize(
    "status,detail",
    [
        (401, "authentication_failed"),
        (402, "payment_required"),
        (403, "access_denied"),
        (429, "rate_limited"),
        (503, "provider_unavailable"),
    ],
)
def test_separate_attempt_records(incident, status, detail, caplog):
    caplog.set_level("INFO")
    incident.errors[XAI] = status
    c = incident.make()
    assert incident.run(c) is not incident.messages
    assert len(incident.calls) == 2
    assert (c.primary_provider, c.primary_model, c.primary_auth_source) == ("xai-oauth", "grok-4.5", "oauth")
    assert c.primary_failure_http_status == status and c.primary_failure_detail == detail
    assert (c.fallback_provider, c.fallback_model) == ("deepseek", "deepseek-flash")
    assert c.fallback_auth_source == "provider_api_key" and c.fallback_failure_classification is None
    assert c.last_summary_failure is None
    assert c.primary_duration_ms >= 0 and c.fallback_duration_ms >= 0
    for secret in ("mock-grok", "mock-deepseek", "sensitive-test-prompt"):
        assert secret not in caplog.text


THIRD = {"provider": "openai", "model": "gpt-6-luna", "api_key": "mock-third"}


def test_double_failure_then_next_eligible_route(incident):
    incident.errors[DS] = 401
    chain = [DEEPSEEK, THIRD]
    c = incident.make()
    original = [m.copy() for m in incident.messages]
    assert incident.run(c, chain, session_id="double") is incident.messages
    assert incident.messages == original and c.commit_fence_state == "failed"
    assert c.primary_failure_http_status == 403 and c.fallback_failure_http_status == 401
    assert c.primary_failure_classification == c.fallback_failure_classification == "authentication_or_quota"
    assert c.last_fallback_outcome == "failed" and len(incident.calls) == 2
    c = incident.make()
    assert incident.run(c, session_id="double") is incident.messages
    assert c.last_compaction_outcome == "summary_cooldown" and len(incident.calls) == 2
    assert incident.run(c, chain, session_id="double") is not incident.messages
    assert [entry[0] for entry in incident.calls] == [XAI, DS, "api.openai.com"]
    assert c.primary_attempt_status == "skipped" and c.last_fallback_outcome == "succeeded"


def test_credential_rotation_and_new_session(incident, monkeypatch):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "mock-stale")
    c = incident.make()
    assert incident.run(c, session_id="rotate") is incident.messages
    assert len(incident.calls) == 2
    monkeypatch.setenv("DEEPSEEK_API_KEY", "mock-deepseek")
    assert incident.run(c, session_id="rotate") is not incident.messages
    assert incident.calls[-1][-1] == "Bearer mock-deepseek" and len(incident.calls) == 3
    assert incident.run(c, session_id="different") is not incident.messages
    assert len(incident.calls) == 5
    monkeypatch.setattr(auth, "resolve_xai_oauth_runtime_credentials", lambda: {"api_key": "mock-new"})
    incident.errors.clear()
    assert incident.run(c, session_id="rotate") is not incident.messages
    assert incident.calls[-1][-1] == "Bearer mock-new" and len(incident.calls) == 6


def test_missing_key_cannot_borrow_and_bad_candidates_skipped(incident, monkeypatch, caplog):
    caplog.set_level("INFO")
    monkeypatch.delenv("DEEPSEEK_API_KEY")
    monkeypatch.setenv("OPENAI_API_KEY", "unrelated")
    monkeypatch.setattr(aux, "_select_pool_entry", lambda _: (False, None))
    custom = {"provider": "custom", "model": "other", "base_url": "https://wrong.invalid/v1"}
    routes = [DEEPSEEK, custom, dict(THIRD, api_mode="invalid"), dict(THIRD, model="grok-2-vision"), THIRD]
    assert incident.run(incident.make(), routes) is not incident.messages
    assert [entry[-1] for entry in incident.calls] == ["Bearer mock-grok", "Bearer mock-third"]
    assert "insufficient_capacity" in caplog.text and "unsupported_transport" in caplog.text


def test_cooldown_manual_success_clears_only_successful_route(incident):
    c = incident.make()
    assert incident.run(c) is not incident.messages
    assert incident.run(c) is not incident.messages
    assert [e[0] for e in incident.calls] == [XAI, DS, DS]
    incident.errors.clear()
    assert incident.run(c, manual=True) is not incident.messages
    assert incident.run(c) is not incident.messages
    assert [e[0] for e in incident.calls][-2:] == [XAI, XAI]


@pytest.mark.parametrize("source", ["explicit", "env", "config"])
def test_provider_and_endpoint_pair(incident, monkeypatch, source):
    args = {}
    if source == "explicit":
        args = DEEPSEEK
    elif source == "env":
        for key, value in DEEPSEEK.items():
            monkeypatch.setenv(f"AUXILIARY_COMPRESSION_{key.upper()}", value)
    else:
        monkeypatch.setattr(config, "load_config", lambda: {"auxiliary": {"compression": DEEPSEEK}})
    provider, model, url, key = aux._resolve_task_provider_model("compression", **args)
    assert (provider, model, url, key) == ("deepseek", "deepseek-flash", DEEPSEEK["base_url"], None)
    client, _ = aux.resolve_checked_client(provider, model, url, key)
    assert client.api_key == "mock-deepseek"
    client.close()


def test_endpoint_isolation(incident, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "unrelated")
    for provider in ("xai-oauth", "deepseek", "custom"):
        assert aux.resolve_checked_client(provider, "test", "https://wrong.invalid/v1") == (None, None)
    client, _ = aux.resolve_checked_client("custom", "local", "http://localhost:8080/v1")
    assert client.api_key == "no-key-required"
    client.close()
    custom = dict(DEEPSEEK, base_url="https://proxy.invalid/v1", api_key="proxy-only")
    assert incident.run(incident.make(), [custom]) is not incident.messages
    assert incident.calls[-1] == ("proxy.invalid", "deepseek-flash", "Bearer proxy-only")


@pytest.mark.parametrize(
    "provider,model,host",
    [
        ("openai", "luna", "api.openai.com"),
        ("openrouter", "vendor/example", "openrouter.ai"),
        ("google", "gemini-3-flash-preview", "generativelanguage.googleapis.com"),
        ("xai", "grok-4.5", XAI),
        ("custom", "test", "localhost"),
    ],
)
def test_provider_requests(incident, provider, model, host):
    route = dict(provider=provider, model=model, api_key="paired-key")
    if provider == "custom":
        route["base_url"] = "http://localhost:9090/v1"
    c = incident.make()
    assert incident.run(c, [route]) is not incident.messages
    if provider == "openai":
        assert "max_completion_tokens" in incident.bodies[-1] and "max_tokens" not in incident.bodies[-1]
    assert len(incident.calls) == 2
    assert incident.calls[-1] == (host, "gpt-6-luna" if model == "luna" else model, "Bearer paired-key")


def test_named_custom(incident, monkeypatch):
    monkeypatch.setattr(
        runtime_provider,
        "load_config",
        lambda: {"custom_providers": [{"name": "private", "base_url": "https://private.invalid/v1", "api_key": "paired"}]},
    )
    assert incident.run(incident.make(), {"provider": "custom:private", "model": "text"}) is not incident.messages
    assert incident.calls[-1] == ("private.invalid", "text", "Bearer paired")


def test_codex_adapter(incident, monkeypatch):
    from unittest.mock import MagicMock

    sdk = MagicMock(api_key="mock-codex", base_url="https://chatgpt.com/backend-api/codex")
    stream = sdk.responses.stream.return_value.__enter__.return_value
    stream.get_final_response.return_value = SimpleNamespace(
        output=[{"type": "message", "content": [{"type": "output_text", "text": "Recovered"}]}], usage=None, status="completed"
    )
    monkeypatch.setattr(aux, "_try_codex", lambda: (aux.CodexAuxiliaryClient(sdk, "old"), "old"))
    c = incident.make()
    assert incident.run(c, [{"provider": "codex", "model": "sol"}]) is not incident.messages
    sdk.responses.stream.assert_called_once()
    assert sdk.responses.stream.call_args.kwargs["model"] == "gpt-6.2-sol"
    assert sdk.responses.stream.call_args.kwargs["store"] is False
    assert c.fallback_transport == "codex_responses"


def test_anthropic_adapter(incident, monkeypatch):
    from unittest.mock import MagicMock

    sdk = MagicMock()
    sdk.messages.create.return_value = SimpleNamespace(
        content=[SimpleNamespace(type="text", text="Recovered")], stop_reason="end_turn", usage=None
    )
    monkeypatch.setattr("agent.anthropic_adapter.build_anthropic_client", lambda token, base: sdk)
    c = incident.make()
    assert incident.run(c, [{"provider": "anthropic", "model": "claude-sonnet-4-6", "api_key": "mock-ant"}]) is not incident.messages
    sdk.messages.create.assert_called_once()
    assert c.fallback_transport == "anthropic_messages"


def test_nous_adapter(incident, monkeypatch):
    monkeypatch.setattr(aux, "auxiliary_is_nous", False)
    monkeypatch.setattr(aux, "_read_nous_auth", lambda: {"agent_key": "mock-nous"})
    monkeypatch.setattr("hermes_cli.models.check_nous_free_tier", lambda: False)
    assert incident.run(incident.make(), [{"provider": "nous", "model": "vendor/text"}]) is not incident.messages
    assert incident.calls[-1][-1] == "Bearer mock-nous"


@pytest.mark.parametrize(
    "provider", [name for name, entry in auth.PROVIDER_REGISTRY.items() if entry.auth_type == "api_key" and name != "anthropic"]
)
def test_registry_key_override(incident, provider):
    client, _ = aux.resolve_checked_client(provider, "example", api_key="paired")
    assert client.api_key == "paired"
    client.close()


def test_named_provider_cannot_turn_into_native_alias(incident, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "unrelated")
    monkeypatch.setattr(
        runtime_provider,
        "load_config",
        lambda: {"custom_providers": [{"name": "openai", "base_url": "https://private.invalid/v1", "api_key": "paired"}]},
    )
    assert incident.run(incident.make(), [{"provider": "custom:openai", "model": "text"}]) is not incident.messages
    assert incident.calls[-1] == ("private.invalid", "text", "Bearer paired")


def test_custom_environment_pair_and_missing_secret(incident, monkeypatch):
    route = {"provider": "custom", "model": "text", "base_url": "https://private.invalid/v1", "api_key_env": "MY_TEST_KEY"}
    monkeypatch.setenv("MY_TEST_KEY", "private-only")
    monkeypatch.setenv("OPENAI_API_KEY", "unrelated")
    assert incident.run(incident.make(), [dict(route, api_key_env="MISSING_TEST_KEY"), route]) is not incident.messages
    assert len(incident.calls) == 2
    assert incident.calls[-1] == ("private.invalid", "text", "Bearer private-only")


def test_reject_non_text_model(incident, monkeypatch):
    from agent import models_dev

    original = models_dev.get_cached_model_info

    def info(provider, model):
        if model == "image-only":
            return models_dev.ModelInfo(model, model, "image", provider, output_modalities=("image",))
        return original(provider, model)

    monkeypatch.setattr(models_dev, "get_cached_model_info", info)
    assert incident.run(incident.make(), [dict(THIRD, model="image-only"), DEEPSEEK]) is not incident.messages
    assert [e[0] for e in incident.calls] == [XAI, DS]


def test_cooldown_expiry(incident, monkeypatch):
    clock = SimpleNamespace(monotonic=cc.time.monotonic)
    monkeypatch.setattr(cc, "time", clock)
    c = incident.make()
    assert incident.run(c, []) is incident.messages
    now = clock.monotonic()
    clock.monotonic = lambda: now + 599
    assert incident.run(c, []) is incident.messages
    assert len(incident.calls) == 1
    clock.monotonic = lambda: now + 601
    assert incident.run(c, []) is incident.messages
    assert len(incident.calls) == 2


def test_selection_pins_a_single_resolved_client(incident, monkeypatch):
    real = cc.resolve_provider_client

    def resolve(*args, **kwargs):
        result = real(*args, **kwargs)
        monkeypatch.setenv("DEEPSEEK_API_KEY", "after-selection")
        monkeypatch.setattr(aux, "_resolve_task_provider_model", lambda *a, **kw: pytest.fail("second resolution"))
        return result

    monkeypatch.setattr(cc, "resolve_provider_client", resolve)
    assert incident.run(incident.make()) is not incident.messages
    assert incident.calls[-1][-1] == "Bearer mock-deepseek"


def test_same_provider_explicit_replacement_credential(incident, monkeypatch):
    monkeypatch.setenv("AUXILIARY_COMPRESSION_PROVIDER", "deepseek")
    monkeypatch.setenv("AUXILIARY_COMPRESSION_MODEL", "deepseek-flash")
    monkeypatch.setenv("DEEPSEEK_API_KEY", "mock-stale")
    c = incident.make()
    assert incident.run(c, [DEEPSEEK, dict(DEEPSEEK, api_key="mock-deepseek")]) is not incident.messages
    assert [e[-1] for e in incident.calls] == ["Bearer mock-stale", "Bearer mock-deepseek"]
    assert c.primary_failure_http_status == 401 and c.fallback_auth_source == "explicit"


@pytest.mark.parametrize(
    "provider,model,mode",
    [
        ("deepseek", "deepseek-flash", "chat_completions"),
        ("openai", "sol", "codex_responses"),
        ("xai-oauth", "grok-4.5", "codex_responses"),
        ("xai", "grok-4.5", "codex_responses"),
        ("openai-codex", "sol", "codex_responses"),
        ("custom", "local-model", "chat_completions"),
    ],
)
def test_ordinary_fallback(incident, monkeypatch, provider, model, mode):
    from agent.fallback_runtime import try_activate_fallback
    from run_agent import AIAgent

    monkeypatch.setattr(aux, "_read_codex_access_token", lambda: "mock-codex")
    monkeypatch.setenv("XAI_API_KEY", "mock-xai")
    monkeypatch.setenv("OPENAI_API_KEY", "mock-openai")
    route = {"provider": provider, "model": model}
    if provider == "deepseek":
        route.update(DEEPSEEK)
    if provider == "custom":
        route.update(base_url="https://mock.invalid/v1", api_key_env="MY_TEST_KEY")
        monkeypatch.setenv("MY_TEST_KEY", "private-only")
    state = {}
    agent = AIAgent.__new__(AIAgent)
    indices = iter([0, 1])
    assert try_activate_fallback(
        fallback_chain=[route],
        get_fallback_index_fn=lambda: next(indices),
        set_fallback_index_fn=lambda i: None,
        get_model_fn=lambda: "prior",
        apply_runtime_state_fn=state.update,
        is_direct_openai_url_fn=agent._is_direct_openai_url,
        context_compressor=None,
        emit_status_fn=lambda text: None,
    )
    assert state["api_mode"] == mode
    assert state["model"] == ("gpt-6.2-sol" if model == "sol" else model)
    if provider == "custom":
        assert state["api_key"] == "private-only"
    state["client"].close()
