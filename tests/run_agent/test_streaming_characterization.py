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


def test_streaming_runtime_direct_component_invocation():
    """Verify run_stream_attempt works with a lightweight StreamingRuntime test double."""
    from types import SimpleNamespace
    from agent.streaming import run_stream_attempt

    class _DummyStreamClient:
        class chat:
            class completions:
                @staticmethod
                def create(**kwargs):
                    chunk = SimpleNamespace(
                        choices=[
                            SimpleNamespace(
                                delta=SimpleNamespace(content="hello", reasoning_content=None, reasoning=None, tool_calls=None),
                                finish_reason="stop",
                            )
                        ],
                        model="test-model",
                        usage=None,
                    )
                    return iter([chunk])

    class _DummyStreamingRuntime:
        api_mode = "chat_completions"
        model = "test-model"
        _interrupt_requested = False
        stream_delta_callback = None
        _anthropic_client = None
        _anthropic_api_key = None
        _model_wait = {}
        _reasoning_deltas_fired = False

        def __init__(self):
            self.deltas = []

        def _touch_activity(self, label):
            pass

        def _api_timeout_seconds(self):
            return 10.0

        def _create_request_openai_client(self, *, reason, **kwargs):
            return _DummyStreamClient()

        def _close_request_openai_client(self, client, *, reason):
            pass

        def _replace_primary_openai_client(self, *, reason):
            pass

        def _fire_reasoning_delta(self, text):
            pass

        def _fire_tool_gen_started(self, tool_name):
            pass

        def _fire_stream_delta(self, text):
            self.deltas.append(text)

        def _has_stream_consumers(self):
            return True

        def _run_codex_stream(self, api_kwargs, **kwargs):
            return None

        def _try_refresh_anthropic_client_credentials(self):
            pass

        def _emit_status(self, message):
            pass

        def _safe_print(self, message):
            pass

        def _interruptible_api_call(self, api_kwargs):
            return None

        def _run_stream_attempt(self, api_kwargs, **kwargs):
            return None

        def _anthropic_messages_create(self, api_kwargs):
            return None

    rt = _DummyStreamingRuntime()
    resp = run_stream_attempt(rt, {"model": "test-model", "messages": []})
    assert resp.choices[0].message.content == "hello"
    assert rt.deltas == ["hello"]
