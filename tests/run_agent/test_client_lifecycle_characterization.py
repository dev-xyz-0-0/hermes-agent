"""Characterization tests for agent/client_lifecycle.py (Phase 7)."""

from unittest.mock import MagicMock

from run_agent import AIAgent


def _make_minimal_agent(**attrs) -> AIAgent:
    agent = AIAgent.__new__(AIAgent)
    defaults = {
        "provider": "openai-codex",
        "api_mode": "codex_responses",
        "api_key": "old-key",
        "base_url": "https://old.example/v1",
        "_client_kwargs": {"api_key": "old-key", "base_url": "https://old.example/v1"},
        "client": None,
    }
    defaults.update(attrs)
    for k, v in defaults.items():
        setattr(agent, k, v)
    return agent


class TestClientLifecycleCharacterization:
    def test_ensure_primary_openai_client_reuses_open_client(self):
        existing = MagicMock()
        agent = _make_minimal_agent(client=existing)
        agent._is_openai_client_closed = MagicMock(return_value=False)
        agent._replace_primary_openai_client = MagicMock()

        result = agent._ensure_primary_openai_client(reason="test")
        assert result is existing
        agent._replace_primary_openai_client.assert_not_called()

    def test_replace_primary_openai_client_swaps_and_closes_old(self):
        old_client = MagicMock()
        new_client = MagicMock()
        agent = _make_minimal_agent(client=old_client)
        agent._create_openai_client = MagicMock(return_value=new_client)
        agent._close_openai_client = MagicMock()

        ok = agent._replace_primary_openai_client(reason="refresh")
        assert ok is True
        assert agent.client is new_client
        agent._close_openai_client.assert_called_once_with(
            old_client, reason="replace:refresh", shared=True
        )

    def test_cleanup_dead_connections_no_client_returns_false(self):
        agent = _make_minimal_agent(client=None)
        assert agent._cleanup_dead_connections() is False

    def test_try_refresh_codex_client_credentials_wrong_provider_returns_false(self):
        agent = _make_minimal_agent(provider="openrouter", api_mode="chat_completions")
        assert agent._try_refresh_codex_client_credentials(force=True) is False
