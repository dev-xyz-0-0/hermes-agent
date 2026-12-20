"""Offline P0.7 coverage using the real summary worker and commit path."""

import copy
import logging
import threading
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from agent import auxiliary_client as aux
from agent import context_compressor as cc
from run_agent import _CompressionControl


@pytest.fixture
def compressor(monkeypatch):
    monkeypatch.setattr(cc, "get_model_context_length", lambda *a, **kw: 300_000)
    monkeypatch.setattr(cc, "resolve_task_route", lambda *a, **kw: ("primary", "model-a"))
    monkeypatch.setattr(cc, "resolve_provider_client", lambda provider, **kw: (SimpleNamespace(), kw["model"]))
    monkeypatch.setattr(cc, "call_llm", Mock())
    return cc.ContextCompressor(
        model="grok-4.5",
        provider="xai-oauth",
        quiet_mode=True,
        protect_first_n=2,
        protect_last_n=2,
    )


@pytest.fixture
def messages():
    return [{"role": "user" if i % 2 == 0 else "assistant", "content": f"turn {i} " + "x" * 4000} for i in range(120)]


def response(text="Recovered handoff", finish="stop"):
    return SimpleNamespace(choices=[SimpleNamespace(finish_reason=finish, message=SimpleNamespace(content=text))])


BACKUP = {"provider": "backup", "model": "model-b"}


def compress(compressor, messages, routes=(BACKUP,), **kw):
    return compressor.compress(
        messages,
        current_tokens=121_416,
        provider_input_cap=120_000,
        fallback_routes=routes,
        **kw,
    )


def test_incident_unknown_failure_recovers_once(compressor, messages):
    calls = []

    def call(**kw):
        calls.append(aux.take_pinned_summary_route())
        if len(calls) == 1:
            raise RuntimeError("unrecognized upstream failure")
        return response()

    cc.call_llm.side_effect = call
    original = copy.deepcopy(messages)
    result = compress(compressor, messages, attempt_control=_CompressionControl(SimpleNamespace(session_id="session-a")))
    assert compressor.recovery_target_tokens == 108_000
    assert compressor.pre_compression_tokens == 121_416
    assert len(calls) == 2
    assert calls[0] is None and calls[1]["provider"] == "backup"
    assert messages == original
    assert len(result) < len(messages)
    assert any(cc.SUMMARY_PREFIX in msg["content"] for msg in result)
    assert compressor._previous_summary == "Recovered handoff"
    assert compressor.logical_attempt_count == 2
    assert compressor.compression_count == 1
    assert compressor.primary_attempt_status == "failed"
    assert compressor.commit_fence_state == "committed"
    assert compressor.last_fallback_outcome == "succeeded"
    assert compressor.request_budget_valid is True
    assert compressor.last_summary_failure is None
    assert compressor._summary_failure_cooldown_until == 0


def test_unknown_without_route_finalizes(compressor, messages):
    cc.call_llm.side_effect = RuntimeError("unrecognized upstream failure")
    assert compress(compressor, messages, routes=[]) is messages
    assert compressor.last_summary_failure == "unknown"
    assert not compressor.fallback_attempted
    assert (compressor.primary_attempt_status, compressor.commit_fence_state) == ("failed", "failed")


@pytest.mark.parametrize(
    ("message", "expected"),
    [
        ("HTTP 502", "provider_unavailable"),
        ("503 overloaded", "provider_unavailable"),
        ("504 Gateway Timeout", "provider_unavailable"),
        ("bad gateway", "provider_unavailable"),
        ("temporarily unavailable after deadline", "provider_unavailable"),
        ("HTTP 401", "authentication_or_quota"),
        ("403 Forbidden", "authentication_or_quota"),
        ("invalid API key", "authentication_or_quota"),
        ("insufficient_quota", "authentication_or_quota"),
        ("HTTP 429", "overload"),
        ("too many requests", "overload"),
        ("connection reset", "network"),
        ("unknown provider response", "unknown"),
        ("15030 tokens", "unknown"),
    ],
)
def test_failure_classification(message, expected):
    assert cc.classify_summary_failure(RuntimeError(message)) == expected


def test_deferred_log_uses_safe_fields_and_reraises_original(compressor, messages, caplog):
    error = RuntimeError(
        "timeout https://user:secret@host/path?api_key=hidden Authorization: Bearer private-token "
        '{"messages":[{"content":"secret transcript"}],"apiKey":"sensitive"}'
    )
    error.response = SimpleNamespace(status_code=504)
    cc.call_llm.side_effect = error
    with caplog.at_level(logging.WARNING), pytest.raises(RuntimeError) as raised:
        compressor._generate_summary(messages[:2], defer_failure=True)
    assert raised.value is error
    for field in ("RuntimeError", "provider_unavailable", "504", "Gateway Timeout", "origin="):
        assert field in caplog.text
    for value in ("secret", "hidden", "private-token", "sensitive", "transcript", "Authorization", "https://"):
        assert value not in caplog.text
    assert compressor._summary_failure_cooldown_until == 0


@pytest.mark.parametrize("failure", ["502", "429", "403", "connection reset", "deadline", "invalid API key"])
def test_recoverable_failures_clear_prior_cooldown(compressor, messages, failure):
    compressor.last_summary_failure = "network"
    compressor._summary_failure_cooldown_until = float("inf")
    cc.call_llm.side_effect = [RuntimeError(failure), response()]
    assert compress(compressor, messages, manual=True) is not messages
    assert cc.call_llm.call_count == 2
    assert compressor._summary_failure_cooldown_until == 0
    assert compressor.last_summary_failure is None
    assert compressor.last_compaction_outcome == "compacted"


@pytest.mark.parametrize(
    ("failure", "classification"),
    [
        (RuntimeError("HTTP 503"), "provider_unavailable"),
        (response("  "), "empty_output"),
        (response("partial", "length"), "truncated_output"),
        (RuntimeError("maximum context length exceeded"), "context_overflow"),
    ],
)
def test_bad_fallback_preserves_transcript_and_stops(compressor, messages, failure, classification, monkeypatch):
    original = copy.deepcopy(messages)
    compressor._previous_summary = "prior"
    cc.call_llm.side_effect = [RuntimeError("unknown"), failure]
    control = _CompressionControl(SimpleNamespace(session_id="session-a"))
    assert compress(compressor, messages, routes=[BACKUP, {"provider": "third", "model": "third"}], attempt_control=control) is messages
    assert messages == original
    assert compressor._previous_summary == "prior" and compressor.compression_count == 0
    assert cc.call_llm.call_count == compressor.logical_attempt_count == 2
    assert compressor.last_summary_failure == classification
    assert compressor.last_fallback_outcome == "failed"
    assert compressor.last_compaction_outcome == "fallback_failed"
    assert compressor.primary_attempt_status == compressor.commit_fence_state == "failed"
    assert compressor.transcript_outcome == "preserved"
    assert control._fence is None
    cooldown = compressor._summary_failure_cooldown_until
    assert cooldown > cc.time.monotonic()
    monkeypatch.setattr(compressor, "_select_fallback_route", Mock(side_effect=AssertionError("cooldown must not route")))
    assert compress(compressor, messages) is messages
    assert compressor.last_compaction_outcome == "summary_cooldown"
    assert compressor._summary_failure_cooldown_until == cooldown
    compressor._select_fallback_route.assert_not_called()
    assert cc.call_llm.call_count == 2


def test_provider_and_credential_independence(compressor, messages, monkeypatch, caplog):
    primary = SimpleNamespace(base_url="https://first.invalid/v1", api_key="failed-key")
    calls = []

    def call(**kw):
        calls.append(aux.take_pinned_summary_route())
        if len(calls) == 1:
            kw["progress"].summary_client = primary
            raise RuntimeError("invalid API key failed-key")
        return response()

    def resolve(provider, **kw):
        if provider == "offline":
            raise RuntimeError("failed-key")
        if provider == "missing":
            return None, None
        return SimpleNamespace(base_url=kw["explicit_base_url"], api_key=kw["explicit_api_key"]), kw["model"]

    monkeypatch.setattr(cc, "resolve_provider_client", resolve)
    cc.call_llm.side_effect = call
    routes = [
        {"provider": "primary", "model": "model-a"},
        {"provider": "primary", "model": "other"},
        {"provider": "alias", "model": "other", "base_url": primary.base_url},
        {"provider": "offline", "model": "a"},
        {"provider": "missing", "model": "b"},
        {"provider": "shared", "model": "c", "api_key": primary.api_key},
        BACKUP,
    ]
    assert compress(compressor, messages, routes) is not messages
    assert len(calls) == 2 and calls[1]["provider"] == "backup"
    assert compressor.fallback_provider == "backup"
    assert "failed-key" not in caplog.text


def test_overflow_only_uses_same_route_retry(compressor, messages):
    calls = []

    def call(**kw):
        calls.append(aux.take_pinned_summary_route())
        if len(calls) == 1:
            raise RuntimeError("maximum context length exceeded")
        return response()

    cc.call_llm.side_effect = call
    assert compress(compressor, messages) is not messages
    assert calls == [None, None]
    assert not compressor.fallback_attempted
    assert compressor.logical_attempt_count == 2
    assert compressor.commit_fence_state == "committed"


@pytest.mark.parametrize("invalidate", ["failure", "cancel", "supersede"])
def test_fence_rechecked_after_assembly(compressor, messages, monkeypatch, invalidate):
    control = _CompressionControl(SimpleNamespace(session_id="session-a"))
    cc.call_llm.return_value = response()
    original_sanitize = compressor._sanitize_tool_pairs
    generations = []

    def interleave(candidate):
        generation = compressor._attempt_generation
        generations.append(generation)
        if invalidate == "failure":
            compressor._finalize_failure(generation, "unknown", "summary_failed")
        elif invalidate == "cancel":
            control.cancel()
        else:
            compressor._begin_logical_attempt()
        return original_sanitize(candidate)

    monkeypatch.setattr(compressor, "_sanitize_tool_pairs", interleave)
    assert compress(compressor, messages, attempt_control=control) is messages
    assert generations and not compressor._attempt_is_current(generations[0])
    assert not compressor._owned_update(generations[0], _previous_summary="late")
    assert compressor.compression_count == 0 and compressor._previous_summary is None
    assert compressor.commit_fence_state == {"failure": "failed", "cancel": "revoked", "supersede": "pending"}[invalidate]
    assert control._fence is None


@pytest.mark.parametrize("fits", [True, False])
def test_fallback_checks_complete_rebuilt_request(compressor, messages, fits):
    overhead = dict(
        system_prompt_tokens=2000,
        tool_schema_tokens=3000,
        ephemeral_injection_tokens=4000,
        prefill_message_tokens=5000,
        serialization_overhead_tokens=6000,
    )
    # With the retained head and tail, the large handoff fits if only system
    # and tools are counted but exceeds the target with all five components.
    cc.call_llm.side_effect = [RuntimeError("unknown"), response("valid" if fits else "x" * 236_000)]
    result = compress(compressor, messages, **overhead)
    assert compressor.request_budget_valid is fits
    if fits:
        assert result is not messages
        assert compressor.post_compression_tokens == cc.estimate_messages_tokens_rough(result) + sum(overhead.values())
        assert compressor._request_budget.remaining_budget == 108_000 - compressor.post_compression_tokens
    else:
        assert 108_000 <= compressor.post_compression_tokens < 123_000
        assert result is messages
        assert compressor.compression_count == 0 and compressor._previous_summary is None
        assert compressor.last_compaction_outcome == "request_budget_exceeded"
        assert compressor.last_fallback_outcome == compressor.commit_fence_state == "failed"


def test_auxiliary_payment_error_cannot_spend_extra_fallback(compressor, messages, monkeypatch):
    clients = {name: Mock(base_url=f"https://{name}.invalid/v1", api_key=name) for name in ("primary", "backup")}
    for client in clients.values():
        client.chat.completions.create.side_effect = RuntimeError("insufficient credits")
    monkeypatch.setattr(cc, "call_llm", aux.call_llm)
    monkeypatch.setattr(
        aux, "_resolve_task_provider_model", lambda task, provider, model, url, key: (provider or "primary", model or "model-a", url, key)
    )
    monkeypatch.setattr(aux, "_get_cached_client", lambda provider, model, **kw: (clients[provider], model))
    # Selection now pins the executable client instead of re-resolving it through the cache.
    monkeypatch.setattr(cc, "resolve_provider_client", lambda provider, model, **kw: (clients[provider], model))
    monkeypatch.setattr(aux, "_build_call_kwargs", lambda *args, **kw: {})
    monkeypatch.setattr(aux, "_try_payment_fallback", Mock())
    assert compress(compressor, messages) is messages
    assert [c.chat.completions.create.call_count for c in clients.values()] == [1, 1]
    aux._try_payment_fallback.assert_not_called()
    assert compressor.logical_attempt_count == 2


def test_cancelled_fallback_worker_cannot_publish_late_success(compressor, messages):
    control = _CompressionControl(SimpleNamespace(session_id="session-a"))
    release = threading.Event()
    workers = []

    def call(**kwargs):
        if aux.take_pinned_summary_route() is None:
            raise RuntimeError("unexpected primary error")
        workers.append(threading.current_thread())
        control.cancel()
        assert release.wait(5)
        return response("late result")

    cc.call_llm.side_effect = call
    try:
        assert compress(compressor, messages, attempt_control=control) is messages
        assert len(workers) == 1 and workers[0].is_alive()
    finally:
        release.set()
        for worker in workers:
            worker.join(5)
    assert not workers[0].is_alive()
    assert compressor.commit_fence_state == "revoked"
    assert compressor.last_fallback_outcome == compressor.last_compaction_outcome == "cancelled"
    assert compressor.compression_count == 0 and compressor._previous_summary is None
    assert control._fence is None


def test_failed_provider_key_is_not_retried_as_alias(compressor, messages):
    def call(**kw):
        kw["progress"].summary_client = SimpleNamespace(api_key="rejected")
        raise RuntimeError("401")

    cc.call_llm.side_effect = call
    routes = [{"provider": "other", "model": "b", "api_key": "rejected"}]
    assert compress(compressor, messages, routes) is messages
    assert cc.call_llm.call_count == 1
    assert not compressor.fallback_attempted
    assert compressor.last_summary_failure == "authentication_or_quota"
    assert compressor.commit_fence_state == "failed"
