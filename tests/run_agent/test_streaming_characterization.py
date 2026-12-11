"""Characterization tests for agent/streaming.py (Phase 9)."""

from unittest.mock import MagicMock

import run_agent
from agent.streaming import ModelStreamTimeout as ExtractedModelStreamTimeout


class TestStreamingCharacterization:
    def test_model_stream_timeout_identity_and_attributes(self):
        assert run_agent.ModelStreamTimeout is ExtractedModelStreamTimeout
        err = run_agent.ModelStreamTimeout("first_token_timeout", partial=True)
        assert isinstance(err, TimeoutError)
        assert str(err) == "first_token_timeout"
        assert err.partial is True

    def test_interruptible_streaming_api_call_dispatches_codex_and_restores_options(self):
        agent = run_agent.AIAgent.__new__(run_agent.AIAgent)
        agent.api_mode = "codex_responses"
        agent._codex_stream_options = {}
        agent._interruptible_api_call = MagicMock(return_value="codex-resp")
        agent._run_stream_attempt = MagicMock()

        res = agent._interruptible_streaming_api_call({"model": "gpt-5"}, attempt=2)
        assert res == "codex-resp"
        assert agent._codex_stream_options == {}
        agent._interruptible_api_call.assert_called_once_with({"model": "gpt-5"})
        agent._run_stream_attempt.assert_not_called()

    def test_interruptible_streaming_api_call_dispatches_non_codex(self):
        agent = run_agent.AIAgent.__new__(run_agent.AIAgent)
        agent.api_mode = "chat_completions"
        agent._interruptible_api_call = MagicMock()
        agent._run_stream_attempt = MagicMock(return_value="stream-resp")

        res = agent._interruptible_streaming_api_call({"model": "gpt-4o"}, attempt=3)
        assert res == "stream-resp"
        agent._run_stream_attempt.assert_called_once()
        agent._interruptible_api_call.assert_not_called()
