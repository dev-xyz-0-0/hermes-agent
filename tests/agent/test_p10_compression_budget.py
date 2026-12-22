"""Offline regressions for rebuilt request budgets and model changes."""

from copy import deepcopy
from unittest.mock import Mock

import pytest

from agent.context_compressor import ContextCompressor, SUMMARY_PREFIX
from agent.model_metadata import estimate_messages_tokens_rough
from run_agent import AIAgent


@pytest.fixture
def compressor(monkeypatch):
    monkeypatch.setattr("agent.context_compressor.get_model_context_length", lambda *a, **kw: 200_000)
    cc = ContextCompressor("grok-4.5", provider="xai-oauth", quiet_mode=True)
    monkeypatch.setattr(cc, "_generate_summary", Mock(return_value=SUMMARY_PREFIX + "\nReviewed the files."))
    return cc


@pytest.fixture
def history():
    messages = [{"role": "assistant" if i % 2 else "user", "content": str(i)} for i in range(9)]
    messages[3]["content"] += "x" * (4 * (603 - estimate_messages_tokens_rough(messages)))
    assert estimate_messages_tokens_rough(messages) == 603
    return messages


@pytest.mark.parametrize(
    "reported, overhead, expected",
    [
        (603, 52_700, 53_303),
        (53_303, 52_700, 53_303),
        (603, 0, 603),  # Prompt material becomes available only during rebuild.
    ],
)
def test_rebuilt_request_uses_request_budget(compressor, history, reported, overhead, expected):
    result = compressor.compress(
        history,
        current_tokens=reported,
        manual=True,
        system_prompt_tokens=overhead,
        provider_input_cap=100_000,
        candidate_tokens=lambda _: 10_298,
    )
    assert result != history
    assert compressor.pre_compression_tokens == expected
    assert compressor.post_compression_tokens == 10_298
    assert compressor.request_budget_valid is True
    assert compressor.commit_fence_state == "committed"


def test_recovery_target_still_enforced(compressor, history, caplog):
    original = deepcopy(history)
    compressor._previous_summary = "prior"
    result = compressor.compress(
        history,
        current_tokens=603,
        manual=True,
        system_prompt_tokens=52_700,
        provider_input_cap=100_000,
        candidate_tokens=lambda _: 95_000,
    )
    assert result == history == original
    assert compressor._previous_summary == "prior"
    assert compressor.recovery_target_tokens == 90_000
    assert compressor.request_budget_valid is False
    assert compressor.last_compaction_outcome == "request_budget_exceeded"
    assert compressor.commit_fence_state == "failed"
    for field in ("provider=xai-oauth", "model=grok-4.5", "request_tokens=95000", "budget_limit=90000", "acceptance_limit=90000"):
        assert field in caplog.text


def test_switch_rederives_compression_limits(compressor, monkeypatch):
    agent = AIAgent.__new__(AIAgent)
    agent.model, agent.provider = compressor.model, compressor.provider
    agent.context_compressor = compressor
    agent._create_openai_client = Mock()
    compressor.provider_preflight_cap = 120_000
    compressor.recovery_target_tokens = 108_000
    compressor.effective_threshold_tokens = 120_000
    compressor.request_budget_valid = False
    compressor._previous_summary = "prior"
    resolve = Mock(return_value=500_000)
    monkeypatch.setattr("agent.model_metadata.get_model_context_length", resolve)
    agent.switch_model("nvidia/test", "nvidia", "test", "https://example.invalid", "chat_completions")
    resolve.assert_called_once_with("nvidia/test", base_url="https://example.invalid", api_key="test", provider="nvidia")
    assert compressor.provider_preflight_cap is None
    assert compressor.recovery_target_tokens is None
    assert compressor.effective_threshold_tokens is None
    assert compressor.request_budget_valid is None
    assert compressor.threshold_tokens == 250_000
    assert compressor.tail_token_budget == 50_000
    assert compressor.max_summary_tokens == 12_000
    assert compressor._previous_summary == "prior"


@pytest.mark.parametrize(
    "provider, model, expected",
    [
        ("nvidia", "nvidia/test", None),
        ("xai-oauth", "grok-4.5", 120_000),
    ],
)
def test_global_window_is_scoped_to_configured_runtime(monkeypatch, provider, model, expected):
    config = {"model": {"default": "grok-4.5", "provider": "xai-oauth", "context_length": 120_000}}
    monkeypatch.setattr("hermes_cli.config.load_config", lambda: config)
    resolve = Mock(return_value=500_000)
    monkeypatch.setattr("agent.context_compressor.get_model_context_length", resolve)
    AIAgent(
        model=model,
        provider=provider,
        api_key="test",
        base_url="https://example.invalid",
        quiet_mode=True,
        skip_memory=True,
        skip_context_files=True,
    )
    assert resolve.call_args.kwargs["config_context_length"] == expected
