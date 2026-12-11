"""Characterization tests for agent/fallback_runtime.py (Phase 8)."""

from unittest.mock import MagicMock

from run_agent import AIAgent


def _make_minimal_agent(**attrs) -> AIAgent:
    agent = AIAgent.__new__(AIAgent)
    defaults = {
        "model": "primary-model",
        "provider": "openrouter",
        "base_url": "https://openrouter.ai/api/v1",
        "api_mode": "chat_completions",
        "api_key": "primary-key",
        "client": MagicMock(),
        "_client_kwargs": {"api_key": "primary-key", "base_url": "https://openrouter.ai/api/v1"},
        "_use_prompt_caching": False,
        "_fallback_chain": [],
        "_fallback_index": 0,
        "_fallback_activated": False,
        "_primary_runtime": {},
        "_emit_status": MagicMock(),
    }
    defaults.update(attrs)
    for k, v in defaults.items():
        setattr(agent, k, v)
    return agent


class TestFallbackRuntimeCharacterization:
    def test_has_pending_fallback_empty_and_exhausted(self):
        agent = _make_minimal_agent(_fallback_chain=[], _fallback_index=0)
        assert agent._has_pending_fallback() is False

        agent._fallback_chain = [{"provider": "openai", "model": "gpt-4o"}]
        assert agent._has_pending_fallback() is True

        agent._fallback_index = 1
        assert agent._has_pending_fallback() is False

    def test_try_activate_fallback_exhausted_returns_false(self):
        agent = _make_minimal_agent(_fallback_chain=[], _fallback_index=0)
        assert agent._try_activate_fallback() is False

    def test_restore_primary_runtime_noop_when_not_activated(self):
        agent = _make_minimal_agent(_fallback_activated=False)
        assert agent._restore_primary_runtime() is False
