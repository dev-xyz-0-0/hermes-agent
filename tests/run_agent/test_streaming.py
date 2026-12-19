"""Tests for streaming token delivery infrastructure.

Tests the unified streaming API call, delta callbacks, tool-call
suppression, provider fallback, and CLI streaming display.
"""

from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from run_agent import ModelStreamTimeout

# ── Helpers ──────────────────────────────────────────────────────────────


def _make_stream_chunk(
    content=None,
    tool_calls=None,
    finish_reason=None,
    model=None,
    reasoning_content=None,
    usage=None,
):
    """Build a mock streaming chunk matching OpenAI's ChatCompletionChunk shape."""
    delta = SimpleNamespace(
        content=content,
        tool_calls=tool_calls,
        reasoning_content=reasoning_content,
        reasoning=None,
    )
    choice = SimpleNamespace(
        index=0,
        delta=delta,
        finish_reason=finish_reason,
    )
    chunk = SimpleNamespace(
        choices=[choice],
        model=model,
        usage=usage,
    )
    return chunk


def _make_tool_call_delta(index=0, tc_id=None, name=None, arguments=None, extra_content=None, model_extra=None):
    """Build a mock tool call delta."""
    func = SimpleNamespace(name=name, arguments=arguments)
    delta = SimpleNamespace(index=index, id=tc_id, function=func)
    if extra_content is not None:
        delta.extra_content = extra_content
    if model_extra is not None:
        delta.model_extra = model_extra
    return delta


def _make_empty_chunk(model=None, usage=None):
    """Build a chunk with no choices (usage-only final chunk)."""
    return SimpleNamespace(choices=[], model=model, usage=usage)


# ── Test: Streaming Accumulator ──────────────────────────────────────────


class TestStreamingAccumulator:
    """Verify that _interruptible_streaming_api_call accumulates content
    and tool calls into a response matching the non-streaming shape."""

    @patch("run_agent.AIAgent._create_request_openai_client")
    @patch("run_agent.AIAgent._close_request_openai_client")
    def test_text_only_response(self, mock_close, mock_create):
        """Text-only stream produces correct response shape."""
        from run_agent import AIAgent

        chunks = [
            _make_stream_chunk(content="Hello"),
            _make_stream_chunk(content=" world"),
            _make_stream_chunk(content="!", finish_reason="stop", model="test-model"),
            _make_empty_chunk(usage=SimpleNamespace(prompt_tokens=10, completion_tokens=3)),
        ]

        mock_client = MagicMock()
        mock_client.chat.completions.create.return_value = iter(chunks)
        mock_create.return_value = mock_client

        agent = AIAgent(
            model="test/model",
            quiet_mode=True,
            skip_context_files=True,
            skip_memory=True,
        )
        agent.api_mode = "chat_completions"
        agent._interrupt_requested = False

        response = agent._interruptible_streaming_api_call({})

        assert response.choices[0].message.content == "Hello world!"
        assert response.choices[0].message.tool_calls is None
        assert response.choices[0].finish_reason == "stop"
        assert response.usage is not None
        assert response.usage.completion_tokens == 3

    @patch("run_agent.AIAgent._create_request_openai_client")
    @patch("run_agent.AIAgent._close_request_openai_client")
    def test_tool_call_response(self, mock_close, mock_create):
        """Tool call stream accumulates ID, name, and arguments."""
        from run_agent import AIAgent

        chunks = [
            _make_stream_chunk(tool_calls=[_make_tool_call_delta(index=0, tc_id="call_123", name="terminal")]),
            _make_stream_chunk(tool_calls=[_make_tool_call_delta(index=0, arguments='{"command":')]),
            _make_stream_chunk(tool_calls=[_make_tool_call_delta(index=0, arguments=' "ls"}')]),
            _make_stream_chunk(finish_reason="tool_calls"),
        ]

        mock_client = MagicMock()
        mock_client.chat.completions.create.return_value = iter(chunks)
        mock_create.return_value = mock_client

        agent = AIAgent(
            model="test/model",
            quiet_mode=True,
            skip_context_files=True,
            skip_memory=True,
        )
        agent.api_mode = "chat_completions"
        agent._interrupt_requested = False

        response = agent._interruptible_streaming_api_call({})

        tc = response.choices[0].message.tool_calls
        assert tc is not None
        assert len(tc) == 1
        assert tc[0].id == "call_123"
        assert tc[0].function.name == "terminal"
        assert tc[0].function.arguments == '{"command": "ls"}'

    @patch("run_agent.AIAgent._create_request_openai_client")
    @patch("run_agent.AIAgent._close_request_openai_client")
    def test_tool_call_extra_content_preserved(self, mock_close, mock_create):
        """Streamed tool calls preserve provider-specific extra_content metadata."""
        from run_agent import AIAgent

        chunks = [
            _make_stream_chunk(
                tool_calls=[
                    _make_tool_call_delta(
                        index=0,
                        tc_id="call_gemini",
                        name="cronjob",
                        model_extra={"extra_content": {"google": {"thought_signature": "sig-123"}}},
                    )
                ]
            ),
            _make_stream_chunk(tool_calls=[_make_tool_call_delta(index=0, arguments='{"task": "deep index on ."}')]),
            _make_stream_chunk(finish_reason="tool_calls"),
        ]

        mock_client = MagicMock()
        mock_client.chat.completions.create.return_value = iter(chunks)
        mock_create.return_value = mock_client

        agent = AIAgent(
            model="test/model",
            quiet_mode=True,
            skip_context_files=True,
            skip_memory=True,
        )
        agent.api_mode = "chat_completions"
        agent._interrupt_requested = False

        response = agent._interruptible_streaming_api_call({})

        tc = response.choices[0].message.tool_calls
        assert tc is not None
        assert tc[0].extra_content == {"google": {"thought_signature": "sig-123"}}

    @patch("run_agent.AIAgent._create_request_openai_client")
    @patch("run_agent.AIAgent._close_request_openai_client")
    def test_mixed_content_and_tool_calls(self, mock_close, mock_create):
        """Stream with both text and tool calls accumulates both."""
        from run_agent import AIAgent

        chunks = [
            _make_stream_chunk(content="Let me check"),
            _make_stream_chunk(tool_calls=[_make_tool_call_delta(index=0, tc_id="call_456", name="web_search")]),
            _make_stream_chunk(tool_calls=[_make_tool_call_delta(index=0, arguments='{"query": "test"}')]),
            _make_stream_chunk(finish_reason="tool_calls"),
        ]

        mock_client = MagicMock()
        mock_client.chat.completions.create.return_value = iter(chunks)
        mock_create.return_value = mock_client

        agent = AIAgent(
            model="test/model",
            quiet_mode=True,
            skip_context_files=True,
            skip_memory=True,
        )
        agent.api_mode = "chat_completions"
        agent._interrupt_requested = False

        response = agent._interruptible_streaming_api_call({})

        assert response.choices[0].message.content == "Let me check"
        assert len(response.choices[0].message.tool_calls) == 1


# ── Test: Streaming Callbacks ────────────────────────────────────────────


class TestStreamingCallbacks:
    """Verify that delta callbacks fire correctly."""

    @patch("run_agent.AIAgent._create_request_openai_client")
    @patch("run_agent.AIAgent._close_request_openai_client")
    def test_deltas_fire_in_order(self, mock_close, mock_create):
        """Callbacks receive text deltas in order."""
        from run_agent import AIAgent

        chunks = [
            _make_stream_chunk(content="a"),
            _make_stream_chunk(content="b"),
            _make_stream_chunk(content="c"),
            _make_stream_chunk(finish_reason="stop"),
        ]

        deltas = []

        mock_client = MagicMock()
        mock_client.chat.completions.create.return_value = iter(chunks)
        mock_create.return_value = mock_client

        agent = AIAgent(
            model="test/model",
            quiet_mode=True,
            skip_context_files=True,
            skip_memory=True,
            stream_delta_callback=lambda t: deltas.append(t),
        )
        agent.api_mode = "chat_completions"
        agent._interrupt_requested = False

        agent._interruptible_streaming_api_call({})

        assert deltas == ["a", "b", "c"]

    @patch("run_agent.AIAgent._create_request_openai_client")
    @patch("run_agent.AIAgent._close_request_openai_client")
    def test_on_first_delta_fires_once(self, mock_close, mock_create):
        """on_first_delta callback fires exactly once."""
        from run_agent import AIAgent

        chunks = [
            _make_stream_chunk(content="a"),
            _make_stream_chunk(content="b"),
            _make_stream_chunk(finish_reason="stop"),
        ]

        first_delta_calls = []

        mock_client = MagicMock()
        mock_client.chat.completions.create.return_value = iter(chunks)
        mock_create.return_value = mock_client

        agent = AIAgent(
            model="test/model",
            quiet_mode=True,
            skip_context_files=True,
            skip_memory=True,
        )
        agent.api_mode = "chat_completions"
        agent._interrupt_requested = False

        agent._interruptible_streaming_api_call({}, on_first_delta=lambda: first_delta_calls.append(True))

        assert len(first_delta_calls) == 1

    @patch("run_agent.AIAgent._create_request_openai_client")
    @patch("run_agent.AIAgent._close_request_openai_client")
    def test_tool_only_does_not_fire_callback(self, mock_close, mock_create):
        """Tool-call-only stream does not fire the delta callback."""
        from run_agent import AIAgent

        chunks = [
            _make_stream_chunk(tool_calls=[_make_tool_call_delta(index=0, tc_id="call_789", name="terminal")]),
            _make_stream_chunk(tool_calls=[_make_tool_call_delta(index=0, arguments='{"command": "ls"}')]),
            _make_stream_chunk(finish_reason="tool_calls"),
        ]

        deltas = []

        mock_client = MagicMock()
        mock_client.chat.completions.create.return_value = iter(chunks)
        mock_create.return_value = mock_client

        agent = AIAgent(
            model="test/model",
            quiet_mode=True,
            skip_context_files=True,
            skip_memory=True,
            stream_delta_callback=lambda t: deltas.append(t),
        )
        agent.api_mode = "chat_completions"
        agent._interrupt_requested = False

        agent._interruptible_streaming_api_call({})

        assert deltas == []

    @patch("run_agent.AIAgent._create_request_openai_client")
    @patch("run_agent.AIAgent._close_request_openai_client")
    def test_text_suppressed_when_tool_calls_present(self, mock_close, mock_create):
        """Text deltas are suppressed when tool calls are also in the stream."""
        from run_agent import AIAgent

        chunks = [
            _make_stream_chunk(content="thinking..."),
            _make_stream_chunk(tool_calls=[_make_tool_call_delta(index=0, tc_id="call_abc", name="read_file")]),
            _make_stream_chunk(content=" more text"),
            _make_stream_chunk(finish_reason="tool_calls"),
        ]

        deltas = []

        mock_client = MagicMock()
        mock_client.chat.completions.create.return_value = iter(chunks)
        mock_create.return_value = mock_client

        agent = AIAgent(
            model="test/model",
            quiet_mode=True,
            skip_context_files=True,
            skip_memory=True,
            stream_delta_callback=lambda t: deltas.append(t),
        )
        agent.api_mode = "chat_completions"
        agent._interrupt_requested = False

        response = agent._interruptible_streaming_api_call({})

        # Text before tool call IS fired (we don't know yet it will have tools)
        assert "thinking..." in deltas
        # Text after tool call IS still routed to stream_delta_callback so that
        # reasoning tag extraction can fire (PR #3566).  Display-level suppression
        # of non-reasoning text happens in the CLI's _stream_delta, not here.
        assert " more text" in deltas
        # Content is still accumulated in the response
        assert response.choices[0].message.content == "thinking... more text"


# ── Test: Streaming Fallback ────────────────────────────────────────────


class TestStreamingFallback:
    """Verify fallback to non-streaming on ANY streaming error."""

    @patch("run_agent.AIAgent._interruptible_api_call")
    @patch("run_agent.AIAgent._create_request_openai_client")
    @patch("run_agent.AIAgent._close_request_openai_client")
    def test_stream_error_falls_back(self, mock_close, mock_create, mock_non_stream):
        """'not supported' error triggers fallback to non-streaming."""
        from run_agent import AIAgent

        mock_client = MagicMock()
        mock_client.chat.completions.create.side_effect = Exception("Streaming is not supported for this model")
        mock_create.return_value = mock_client

        fallback_response = SimpleNamespace(
            id="fallback",
            model="test",
            choices=[
                SimpleNamespace(
                    index=0,
                    message=SimpleNamespace(
                        role="assistant",
                        content="fallback response",
                        tool_calls=None,
                        reasoning_content=None,
                    ),
                    finish_reason="stop",
                )
            ],
            usage=None,
        )
        mock_non_stream.return_value = fallback_response

        agent = AIAgent(
            model="test/model",
            quiet_mode=True,
            skip_context_files=True,
            skip_memory=True,
        )
        agent.api_mode = "chat_completions"
        agent._interrupt_requested = False

        response = agent._interruptible_streaming_api_call({})

        assert response.choices[0].message.content == "fallback response"
        mock_non_stream.assert_called_once()

    @patch("run_agent.AIAgent._interruptible_api_call")
    @patch("run_agent.AIAgent._create_request_openai_client")
    @patch("run_agent.AIAgent._close_request_openai_client")
    def test_any_stream_error_falls_back(self, mock_close, mock_create, mock_non_stream):
        """ANY streaming error triggers fallback — not just specific messages."""
        from run_agent import AIAgent

        mock_client = MagicMock()
        mock_client.chat.completions.create.side_effect = Exception("Connection reset by peer")
        mock_create.return_value = mock_client

        fallback_response = SimpleNamespace(
            id="fallback",
            model="test",
            choices=[
                SimpleNamespace(
                    index=0,
                    message=SimpleNamespace(
                        role="assistant",
                        content="fallback after connection error",
                        tool_calls=None,
                        reasoning_content=None,
                    ),
                    finish_reason="stop",
                )
            ],
            usage=None,
        )
        mock_non_stream.return_value = fallback_response

        agent = AIAgent(
            model="test/model",
            quiet_mode=True,
            skip_context_files=True,
            skip_memory=True,
        )
        agent.api_mode = "chat_completions"
        agent._interrupt_requested = False

        response = agent._interruptible_streaming_api_call({})

        assert response.choices[0].message.content == "fallback after connection error"
        mock_non_stream.assert_called_once()

    @patch("run_agent.AIAgent._interruptible_api_call")
    @patch("run_agent.AIAgent._create_request_openai_client")
    @patch("run_agent.AIAgent._close_request_openai_client")
    def test_fallback_error_propagates(self, mock_close, mock_create, mock_non_stream):
        """When both streaming AND fallback fail, the fallback error propagates."""
        from run_agent import AIAgent

        mock_client = MagicMock()
        mock_client.chat.completions.create.side_effect = Exception("stream broke")
        mock_create.return_value = mock_client

        mock_non_stream.side_effect = Exception("Rate limit exceeded")

        agent = AIAgent(
            model="test/model",
            quiet_mode=True,
            skip_context_files=True,
            skip_memory=True,
        )
        agent.api_mode = "chat_completions"
        agent._interrupt_requested = False

        with pytest.raises(Exception, match="Rate limit exceeded"):
            agent._interruptible_streaming_api_call({})

    @patch("run_agent.AIAgent._interruptible_api_call")
    @patch("run_agent.AIAgent._create_request_openai_client")
    @patch("run_agent.AIAgent._close_request_openai_client")
    def test_exhausted_transient_stream_error_falls_back(self, mock_close, mock_create, mock_non_stream):
        """Transient stream errors retry first, then fall back after retries are exhausted."""
        import httpx

        from run_agent import AIAgent

        mock_client = MagicMock()
        mock_client.chat.completions.create.side_effect = httpx.ConnectError("socket closed")
        mock_create.return_value = mock_client

        fallback_response = SimpleNamespace(
            id="fallback",
            model="test",
            choices=[
                SimpleNamespace(
                    index=0,
                    message=SimpleNamespace(
                        role="assistant",
                        content="fallback after retries exhausted",
                        tool_calls=None,
                        reasoning_content=None,
                    ),
                    finish_reason="stop",
                )
            ],
            usage=None,
        )
        mock_non_stream.return_value = fallback_response

        agent = AIAgent(
            model="test/model",
            quiet_mode=True,
            skip_context_files=True,
            skip_memory=True,
        )
        agent.api_mode = "chat_completions"
        agent._interrupt_requested = False

        response = agent._interruptible_streaming_api_call({})

        assert response.choices[0].message.content == "fallback after retries exhausted"
        assert mock_client.chat.completions.create.call_count == 3
        mock_non_stream.assert_called_once()
        assert mock_close.call_count >= 1

    @patch("run_agent.AIAgent._interruptible_api_call")
    @patch("run_agent.AIAgent._create_request_openai_client")
    @patch("run_agent.AIAgent._close_request_openai_client")
    def test_sse_connection_lost_retried_as_transient(self, mock_close, mock_create, mock_non_stream):
        """SSE 'Network connection lost' (APIError w/ no status_code) retries like httpx errors.

        OpenRouter sends {"error":{"message":"Network connection lost."}} as an SSE
        event when the upstream stream drops.  The OpenAI SDK raises APIError from
        this.  It should be retried at the streaming level, same as httpx connection
        errors, before falling back to non-streaming.
        """
        import httpx

        # Create an APIError that mimics what the OpenAI SDK raises from SSE error events.
        # Key: no status_code attribute (unlike APIStatusError which has one).
        from openai import APIError as OAIAPIError

        from run_agent import AIAgent

        sse_error = OAIAPIError(
            message="Network connection lost.",
            request=httpx.Request("POST", "https://openrouter.ai/api/v1/chat/completions"),
            body={"message": "Network connection lost."},
        )

        mock_client = MagicMock()
        mock_client.chat.completions.create.side_effect = sse_error
        mock_create.return_value = mock_client

        fallback_response = SimpleNamespace(
            id="fallback",
            model="test",
            choices=[
                SimpleNamespace(
                    index=0,
                    message=SimpleNamespace(
                        role="assistant",
                        content="fallback after SSE retries",
                        tool_calls=None,
                        reasoning_content=None,
                    ),
                    finish_reason="stop",
                )
            ],
            usage=None,
        )
        mock_non_stream.return_value = fallback_response

        agent = AIAgent(
            model="test/model",
            quiet_mode=True,
            skip_context_files=True,
            skip_memory=True,
        )
        agent.api_mode = "chat_completions"
        agent._interrupt_requested = False

        response = agent._interruptible_streaming_api_call({})

        assert response.choices[0].message.content == "fallback after SSE retries"
        # Should retry 3 times (default HERMES_STREAM_RETRIES=2 → 3 attempts)
        # before falling back to non-streaming
        assert mock_client.chat.completions.create.call_count == 3
        mock_non_stream.assert_called_once()
        # Connection cleanup should happen for each failed retry
        assert mock_close.call_count >= 2

    @patch("run_agent.AIAgent._interruptible_api_call")
    @patch("run_agent.AIAgent._create_request_openai_client")
    @patch("run_agent.AIAgent._close_request_openai_client")
    def test_sse_non_connection_error_falls_back_immediately(self, mock_close, mock_create, mock_non_stream):
        """SSE errors that aren't connection-related still fall back immediately (no stream retry)."""
        import httpx
        from openai import APIError as OAIAPIError

        from run_agent import AIAgent

        sse_error = OAIAPIError(
            message="Invalid model configuration.",
            request=httpx.Request("POST", "https://openrouter.ai/api/v1/chat/completions"),
            body={"message": "Invalid model configuration."},
        )

        mock_client = MagicMock()
        mock_client.chat.completions.create.side_effect = sse_error
        mock_create.return_value = mock_client

        fallback_response = SimpleNamespace(
            id="fallback",
            model="test",
            choices=[
                SimpleNamespace(
                    index=0,
                    message=SimpleNamespace(
                        role="assistant",
                        content="fallback no retry",
                        tool_calls=None,
                        reasoning_content=None,
                    ),
                    finish_reason="stop",
                )
            ],
            usage=None,
        )
        mock_non_stream.return_value = fallback_response

        agent = AIAgent(
            model="test/model",
            quiet_mode=True,
            skip_context_files=True,
            skip_memory=True,
        )
        agent.api_mode = "chat_completions"
        agent._interrupt_requested = False

        response = agent._interruptible_streaming_api_call({})

        assert response.choices[0].message.content == "fallback no retry"
        # Should NOT retry — goes straight to non-streaming fallback
        assert mock_client.chat.completions.create.call_count == 1
        mock_non_stream.assert_called_once()


# ── Test: Reasoning Streaming ────────────────────────────────────────────


class TestReasoningStreaming:
    """Verify reasoning content is accumulated and callback fires."""

    @patch("run_agent.AIAgent._create_request_openai_client")
    @patch("run_agent.AIAgent._close_request_openai_client")
    def test_reasoning_callback_fires(self, mock_close, mock_create):
        """Reasoning deltas fire the reasoning_callback."""
        from run_agent import AIAgent

        chunks = [
            _make_stream_chunk(reasoning_content="Let me think"),
            _make_stream_chunk(reasoning_content=" about this"),
            _make_stream_chunk(content="The answer is 42"),
            _make_stream_chunk(finish_reason="stop"),
        ]

        reasoning_deltas = []
        text_deltas = []

        mock_client = MagicMock()
        mock_client.chat.completions.create.return_value = iter(chunks)
        mock_create.return_value = mock_client

        agent = AIAgent(
            model="test/model",
            quiet_mode=True,
            skip_context_files=True,
            skip_memory=True,
            stream_delta_callback=lambda t: text_deltas.append(t),
            reasoning_callback=lambda t: reasoning_deltas.append(t),
        )
        agent.api_mode = "chat_completions"
        agent._interrupt_requested = False

        response = agent._interruptible_streaming_api_call({})

        assert reasoning_deltas == ["Let me think", " about this"]
        assert text_deltas == ["The answer is 42"]
        assert response.choices[0].message.reasoning_content == "Let me think about this"
        assert response.choices[0].message.content == "The answer is 42"


# ── Test: _has_stream_consumers ──────────────────────────────────────────


class TestHasStreamConsumers:
    """Verify _has_stream_consumers() detects registered callbacks."""

    def test_no_consumers(self):
        from run_agent import AIAgent

        agent = AIAgent(
            model="test/model",
            quiet_mode=True,
            skip_context_files=True,
            skip_memory=True,
        )
        assert agent._has_stream_consumers() is False

    def test_delta_callback_set(self):
        from run_agent import AIAgent

        agent = AIAgent(
            model="test/model",
            quiet_mode=True,
            skip_context_files=True,
            skip_memory=True,
            stream_delta_callback=lambda t: None,
        )
        assert agent._has_stream_consumers() is True

    def test_stream_callback_set(self):
        from run_agent import AIAgent

        agent = AIAgent(
            model="test/model",
            quiet_mode=True,
            skip_context_files=True,
            skip_memory=True,
        )
        agent._stream_callback = lambda t: None
        assert agent._has_stream_consumers() is True


# ── Test: Codex stream fires callbacks ────────────────────────────────


class TestCodexStreamCallbacks:
    """Verify _run_codex_stream fires delta callbacks."""

    def test_codex_text_delta_fires_callback(self):
        from run_agent import AIAgent

        deltas = []

        agent = AIAgent(
            model="test/model",
            quiet_mode=True,
            skip_context_files=True,
            skip_memory=True,
            stream_delta_callback=lambda t: deltas.append(t),
        )
        agent.api_mode = "codex_responses"
        agent._interrupt_requested = False

        # Mock the stream from responses.create(stream=True)
        mock_event_text = SimpleNamespace(
            type="response.output_text.delta",
            delta="Hello from Codex!",
        )
        mock_event_done = SimpleNamespace(
            type="response.completed",
            response=SimpleNamespace(id="resp_123", status="completed", output=[], output_text="Hello from Codex!"),
        )

        mock_stream = MagicMock()
        mock_stream.__iter__ = MagicMock(return_value=iter([mock_event_text, mock_event_done]))

        mock_client = MagicMock()
        mock_client.responses.create.return_value = mock_stream

        response = agent._run_codex_stream({}, client=mock_client)
        assert "Hello from Codex!" in deltas
        assert getattr(response, "id", None) == "resp_123"

    def test_codex_create_stream_transport_error_propagates(self):
        """Transport errors from responses.create(stream=True) propagate to caller;
        run_codex_stream no longer catches them or falls back internally."""
        import httpx

        from run_agent import AIAgent

        mock_client = MagicMock()
        mock_client.responses.create.side_effect = httpx.RemoteProtocolError("peer closed connection without sending complete message body")

        agent = AIAgent(
            model="test/model",
            quiet_mode=True,
            skip_context_files=True,
            skip_memory=True,
        )
        agent.api_mode = "codex_responses"
        agent._interrupt_requested = False

        with pytest.raises(httpx.RemoteProtocolError):
            agent._run_codex_stream({}, client=mock_client)

    def test_codex_stream_ends_without_terminal_event_returns_disconnected(self):
        """Stream ending without response.completed/incomplete/failed → status='disconnected'
        with captured response.id and partial output (not falsely reported as completed)."""
        from run_agent import AIAgent

        mock_event_created = SimpleNamespace(
            type="response.created",
            response=SimpleNamespace(id="resp_abc_123", status="in_progress"),
        )
        mock_event_text = SimpleNamespace(
            type="response.output_text.delta",
            delta="Partial answer",
        )
        # No response.completed / response.incomplete / response.failed — stream just ends.

        mock_stream = MagicMock()
        mock_stream.__iter__ = MagicMock(return_value=iter([mock_event_created, mock_event_text]))

        mock_client = MagicMock()
        mock_client.responses.create.return_value = mock_stream

        agent = AIAgent(
            model="test/model",
            quiet_mode=True,
            skip_context_files=True,
            skip_memory=True,
        )
        agent.api_mode = "codex_responses"
        agent._interrupt_requested = False

        response = agent._run_codex_stream({}, client=mock_client)

        assert getattr(response, "status", None) == "disconnected"
        assert getattr(response, "id", None) == "resp_abc_123"
        assert "Partial answer" in getattr(response, "output_text", "")


@pytest.mark.parametrize(
    ("initial_chunk", "expected_reason", "partial", "timeout_env"),
    [
        (_make_empty_chunk(), "first response deadline", False, "HERMES_STREAM_FIRST_TIMEOUT"),
        (_make_stream_chunk(content="partial"), "stream idle deadline", True, "HERMES_STREAM_STALE_TIMEOUT"),
        (_make_stream_chunk(reasoning_content="thinking"), "attempt deadline", False, "HERMES_STREAM_TOTAL_TIMEOUT"),
    ],
)
def test_stream_deadline_fences_late_output(
    monkeypatch,
    initial_chunk,
    expected_reason,
    partial,
    timeout_env,
):
    import threading

    from run_agent import AIAgent, ModelStreamTimeout

    release = threading.Event()
    closed = threading.Event()
    callbacks = []
    agent = AIAgent(model="test/model", quiet_mode=True, skip_context_files=True, skip_memory=True)
    agent.api_mode = "chat_completions"
    agent.stream_delta_callback = callbacks.append
    monkeypatch.setenv(timeout_env, "0.1")

    def stream():
        yield initial_chunk
        release.wait(timeout=5)
        yield _make_stream_chunk(content="late")

    client = SimpleNamespace(
        chat=SimpleNamespace(
            completions=SimpleNamespace(create=lambda **kwargs: stream()),
        )
    )
    monkeypatch.setattr(agent, "_create_request_openai_client", lambda **kwargs: client)
    monkeypatch.setattr(agent, "_close_request_openai_client", lambda *args, **kwargs: closed.set())
    try:
        with pytest.raises(ModelStreamTimeout, match=expected_reason) as exception:
            agent._interruptible_streaming_api_call({})
        assert exception.value.partial is partial
    finally:
        closed.clear()
        release.set()
        assert closed.wait(2), "stream worker did not exit"
    assert callbacks == (["partial"] if partial else [])


@pytest.mark.parametrize("recovery_fails", [False, True])
def test_timeout_retry_reuses_completed_tool_result(monkeypatch, caplog, recovery_fails):
    import threading

    from run_agent import AIAgent

    release = threading.Event()
    requests = []
    tool_calls = []
    statuses = []
    caplog.set_level("INFO", logger="run_agent")
    tx_hash = "0x" + "ab" * 32
    agent = AIAgent(model="test/model", quiet_mode=True, skip_context_files=True, skip_memory=True)
    agent.api_mode = "chat_completions"
    monkeypatch.setenv("HERMES_STREAM_FIRST_TIMEOUT", "0.2")

    def stalled():
        release.wait(5)
        yield _make_stream_chunk(content="stale")

        requests = []

    def create(**kwargs):
        requests.append(list(kwargs["messages"]))
        if len(requests) == 1:
            return iter(
                [
                    _make_stream_chunk(tool_calls=[_make_tool_call_delta(index=0, tc_id="read1", name="read_file", arguments="{}")]),
                    _make_stream_chunk(finish_reason="tool_calls"),
                ]
            )
        if len(requests) == 2:
            return stalled()
        if recovery_fails:
            raise ConnectionError("recovery transport failed")
        return iter([_make_stream_chunk(content="Done.", finish_reason="stop")])

    def execute(assistant_message, messages, *args, **kwargs):
        tool_calls.append(assistant_message.tool_calls[0].id)
        messages.append(
            {
                "role": "tool",
                "tool_call_id": "read1",
                "content": f"transaction_hash: {tx_hash}",
            }
        )

    client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
    monkeypatch.setattr(agent, "_create_request_openai_client", lambda **kwargs: client)
    monkeypatch.setattr(agent, "_close_request_openai_client", lambda *args, **kwargs: None)
    monkeypatch.setattr(agent, "_execute_tool_calls", execute)
    monkeypatch.setattr(agent, "_emit_status", statuses.append)
    try:
        result = agent.run_conversation("Read the file.")
    finally:
        release.set()

    if recovery_fails:
        assert result["terminal_error"] == "timeout"
        assert "recovery attempt failed" in result["final_response"]
    else:
        assert result["final_response"] == "Done."
    assert any(tx_hash in status and "on-chain" in status for status in statuses)
    timing = [record.getMessage() for record in caplog.records if record.getMessage().startswith("model_stream ")]
    assert any("attempt=1" in line and "timeout_reason=first response deadline" in line for line in timing)
    assert any("attempt=2" in line and "retry_used=True" in line for line in timing)
    assert tool_calls == ["read1"]
    assert len(requests) == 3
    assert requests[1][-1] == requests[2][-1]
    assert requests[2][-1]["content"] == f"transaction_hash: {tx_hash}"


@pytest.mark.parametrize("platform", [None, "telegram"])
def test_grok_preflight_handles_summary_failure(monkeypatch, platform):
    from run_agent import AIAgent

    agent = AIAgent(model="test/model", quiet_mode=True, skip_context_files=True, skip_memory=True)
    agent.api_mode = "chat_completions"
    agent.model = "grok-test"
    agent.platform = platform
    agent.compression_enabled = True
    monkeypatch.setenv("HERMES_GROK_CONTEXT_CAP", "40000")
    monkeypatch.setattr(agent, "flush_memories", lambda *args, **kwargs: None)

    def fail_summary(messages, **kwargs):
        agent.context_compressor.last_compaction_outcome = "summary_failed"
        return messages

    def request(payload, **kwargs):
        assert platform != "telegram"
        assert payload["messages"][-1]["content"] == "Current request"
        assert not any("oversized-history" in str(msg) for msg in payload["messages"])
        return SimpleNamespace(
            choices=[
                SimpleNamespace(
                    message=SimpleNamespace(content="Done.", tool_calls=None),
                    finish_reason="stop",
                )
            ],
            usage=None,
        )

    monkeypatch.setattr(agent.context_compressor, "compress", fail_summary)
    monkeypatch.setattr(agent, "_interruptible_streaming_api_call", request)
    result = agent.run_conversation(
        "Current request",
        conversation_history=[
            {"role": "user", "content": "oversized-history " * 12000},
            {"role": "assistant", "content": "Previous answer"},
        ],
    )
    if platform == "telegram":
        assert result["terminal_error"] == "context_recovery"
        assert "short checkpoint" in result["final_response"]
    else:
        assert result["final_response"] == "Done."


def test_initial_model_timeout_skips_retry_and_leaves_agent_ready_for_next_turn(monkeypatch):
    from run_agent import AIAgent, ModelStreamTimeout

    agent = AIAgent(model="test/model", quiet_mode=True, skip_context_files=True, skip_memory=True)
    agent.api_mode = "chat_completions"
    attempts = []

    def request(payload, *, attempt, **kwargs):
        attempts.append(attempt)
        if len(attempts) == 1:
            raise ModelStreamTimeout("first response deadline", partial=False)
        return SimpleNamespace(
            choices=[
                SimpleNamespace(
                    message=SimpleNamespace(content="Ready.", tool_calls=None),
                    finish_reason="stop",
                )
            ],
            usage=None,
        )

    monkeypatch.setattr(agent, "_interruptible_streaming_api_call", request)
    failed = agent.run_conversation("First request")
    assert failed["terminal_error"] == "model_timeout"
    assert not failed["completed"]
    assert attempts == [1]

    next_turn = agent.run_conversation("Second request")
    assert next_turn["final_response"] == "Ready."
    assert attempts == [1, 1]


# ── Recovery Exception Classification Tests ──────────────────────────────


def _make_status_error(status_code: int, message: str) -> Exception:
    """Create an exception with an HTTP status code attribute."""
    err = Exception(message)
    err.status_code = status_code
    return err


class TestRecoveryExceptionClassification:
    """Test that recovery exceptions after stream timeout are classified
    using the existing error_classifier infrastructure instead of being
    blindly labeled model_timeout."""

    def _setup_agent(self, monkeypatch, recovery_exc):
        """Set up an agent where:
        Call 1: returns tool calls (sets completed_tool_batch=True)
        Call 2: stalls → ModelStreamTimeout
        Call 3: raises recovery_exc (or returns success if None)
        """
        import threading

        from run_agent import AIAgent

        release = threading.Event()
        requests = []
        tool_calls = []
        statuses = []

        agent = AIAgent(model="test/model", quiet_mode=True, skip_context_files=True, skip_memory=True)
        agent.api_mode = "chat_completions"
        agent._interrupt_requested = False
        monkeypatch.setenv("HERMES_STREAM_FIRST_TIMEOUT", "0.2")

        def stalled():
            release.wait(5)
            yield _make_stream_chunk(content="stale")

        requests = []

        def create(**kwargs):
            requests.append(list(kwargs["messages"]))
            if len(requests) == 1:
                return iter(
                    [
                        _make_stream_chunk(tool_calls=[_make_tool_call_delta(index=0, tc_id="t1", name="read_file", arguments="{}")]),
                        _make_stream_chunk(finish_reason="tool_calls"),
                    ]
                )
            if len(requests) == 2:
                return stalled()
            if recovery_exc is not None:
                raise recovery_exc
            return iter([_make_stream_chunk(content="Done.", finish_reason="stop")])

        def execute(assistant_message, messages, *args, **kwargs):
            tool_calls.append(assistant_message.tool_calls[0].id)
            messages.append({"role": "tool", "tool_call_id": "t1", "content": "result"})

        client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
        monkeypatch.setattr(agent, "_create_request_openai_client", lambda **kwargs: client)
        monkeypatch.setattr(agent, "_close_request_openai_client", lambda *args, **kwargs: None)
        monkeypatch.setattr(agent, "_execute_tool_calls", execute)
        monkeypatch.setattr(agent, "_emit_status", statuses.append)

        return agent, release, requests, tool_calls, statuses

    @pytest.mark.parametrize(
        "recovery_exc,expected_terminal_error",
        [
            # 1. Successful retry (no exception during recovery)
            (None, None),
            # 2. Stream timeout followed by another timeout
            (ModelStreamTimeout("stream timed out", partial=False), "timeout"),
            # 3. Stream timeout followed by HTTP 401 (auth)
            (_make_status_error(401, "invalid api key"), "auth"),
            # 4. Stream timeout followed by HTTP 429 (rate limit)
            (_make_status_error(429, "rate limit exceeded"), "rate_limit"),
            # 5. Stream timeout followed by HTTP 500 (server error)
            (_make_status_error(500, "internal server error"), "server_error"),
            # 6. Stream timeout followed by connection failure
            (ConnectionError("connection failed"), "timeout"),
            # 7. Stream timeout followed by context overflow (400 + context message)
            (_make_status_error(400, "context length exceeded"), "context_overflow"),
            # 8. Stream timeout followed by unknown exception
            (ValueError("something unexpected"), "unknown"),
        ],
    )
    def test_recovery_exception_classified(self, monkeypatch, recovery_exc, expected_terminal_error):
        agent, release, requests, tool_calls, statuses = self._setup_agent(monkeypatch, recovery_exc)
        try:
            result = agent.run_conversation("Read the file.")
        finally:
            release.set()

        if expected_terminal_error is None:
            assert result.get("final_response") == "Done.", f"Expected success, got: {result}"
        else:
            assert result.get("terminal_error") == expected_terminal_error, (
                f"Expected terminal_error={expected_terminal_error}, got={result.get('terminal_error')}"
            )
            assert result.get("completed") is False

        # Verify conversation history is preserved
        assert "messages" in result
        # Verify tool calls were executed
        assert tool_calls == ["t1"]
        # Verify three API calls were made (initial, timeout, recovery)
        assert len(requests) == 3

    def test_recovery_malformed_response(self, monkeypatch):
        """8. Stream timeout followed by malformed/empty response."""
        import threading

        from run_agent import AIAgent

        release = threading.Event()
        requests = []

        agent = AIAgent(model="test/model", quiet_mode=True, skip_context_files=True, skip_memory=True)
        agent.api_mode = "chat_completions"
        agent._interrupt_requested = False
        monkeypatch.setenv("HERMES_STREAM_FIRST_TIMEOUT", "0.2")

        def stalled():
            release.wait(5)
            yield _make_stream_chunk(content="stale")

        requests = []

        def create(**kwargs):
            requests.append(list(kwargs["messages"]))
            if len(requests) == 1:
                return iter(
                    [
                        _make_stream_chunk(tool_calls=[_make_tool_call_delta(index=0, tc_id="t1", name="read_file", arguments="{}")]),
                        _make_stream_chunk(finish_reason="tool_calls"),
                    ]
                )
            if len(requests) == 2:
                return stalled()
            # Return a response with empty choices (malformed)
            return SimpleNamespace(choices=[], model="test/model")

        def execute(assistant_message, messages, *args, **kwargs):
            messages.append({"role": "tool", "tool_call_id": "t1", "content": "result"})

        client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
        monkeypatch.setattr(agent, "_create_request_openai_client", lambda **kwargs: client)
        monkeypatch.setattr(agent, "_close_request_openai_client", lambda *args, **kwargs: None)
        monkeypatch.setattr(agent, "_execute_tool_calls", execute)

        try:
            result = agent.run_conversation("Read the file.")
        finally:
            release.set()

        assert result.get("terminal_error") == "unknown"

    def test_cancellation_during_recovery(self, monkeypatch):
        """10. Cancellation during recovery is not treated as provider failure."""
        import threading

        from run_agent import AIAgent

        release = threading.Event()
        requests = []

        agent = AIAgent(model="test/model", quiet_mode=True, skip_context_files=True, skip_memory=True)
        agent.api_mode = "chat_completions"
        agent._interrupt_requested = False
        monkeypatch.setenv("HERMES_STREAM_FIRST_TIMEOUT", "0.2")

        def stalled():
            release.wait(5)
            yield _make_stream_chunk(content="stale")

        requests = []

        def create(**kwargs):
            requests.append(list(kwargs["messages"]))
            if len(requests) == 1:
                return iter(
                    [
                        _make_stream_chunk(tool_calls=[_make_tool_call_delta(index=0, tc_id="t1", name="read_file", arguments="{}")]),
                        _make_stream_chunk(finish_reason="tool_calls"),
                    ]
                )
            if len(requests) == 2:
                return stalled()
            # Simulate cancellation during recovery
            raise InterruptedError("interrupted")

        def execute(assistant_message, messages, *args, **kwargs):
            messages.append({"role": "tool", "tool_call_id": "t1", "content": "result"})

        client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
        monkeypatch.setattr(agent, "_create_request_openai_client", lambda **kwargs: client)
        monkeypatch.setattr(agent, "_close_request_openai_client", lambda *args, **kwargs: None)
        monkeypatch.setattr(agent, "_execute_tool_calls", execute)

        # Set interrupt before running
        agent.interrupt()

        try:
            result = agent.run_conversation("Read the file.")
        finally:
            release.set()

        # Interrupt during recovery should be preserved
        assert result.get("interrupted") is True

    def test_retry_budget_exhaustion(self, monkeypatch):
        """11. Retry budget is exhausted without infinite loops."""
        import threading

        from run_agent import AIAgent

        release = threading.Event()
        requests = []
        call_count = [0]

        agent = AIAgent(model="test/model", quiet_mode=True, skip_context_files=True, skip_memory=True)
        agent.api_mode = "chat_completions"
        agent._interrupt_requested = False
        monkeypatch.setenv("HERMES_STREAM_FIRST_TIMEOUT", "0.2")

        def stalled():
            release.wait(5)
            yield _make_stream_chunk(content="stale")

        requests = []

        def create(**kwargs):
            requests.append(list(kwargs["messages"]))
            call_count[0] += 1
            if len(requests) == 1:
                return iter(
                    [
                        _make_stream_chunk(tool_calls=[_make_tool_call_delta(index=0, tc_id="t1", name="read_file", arguments="{}")]),
                        _make_stream_chunk(finish_reason="tool_calls"),
                    ]
                )
            if len(requests) == 2:
                return stalled()
            # Every recovery call raises a retryable error (rate limit)
            return _make_status_error(429, "rate limit exceeded")

        def execute(assistant_message, messages, *args, **kwargs):
            messages.append({"role": "tool", "tool_call_id": "t1", "content": "result"})

        client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
        monkeypatch.setattr(agent, "_create_request_openai_client", lambda **kwargs: client)
        monkeypatch.setattr(agent, "_close_request_openai_client", lambda *args, **kwargs: None)
        monkeypatch.setattr(agent, "_execute_tool_calls", execute)
        monkeypatch.setattr(agent, "_has_pending_fallback", lambda: False)

        try:
            result = agent.run_conversation("Read the file.")
        finally:
            release.set()

        # Should terminate after exhausting retries, not loop forever
        assert call_count[0] <= 5  # bounded
        assert result.get("completed") is False
        # Should have a terminal error or be marked as failed
        assert result.get("terminal_error") is not None or result.get("failed") is True

    def test_eligible_configured_fallback(self, monkeypatch):
        """12. Eligible configured fallback is used when available."""
        import threading

        from run_agent import AIAgent

        release = threading.Event()
        requests = []
        fallback_called = [False]

        agent = AIAgent(model="test/model", quiet_mode=True, skip_context_files=True, skip_memory=True)
        agent.api_mode = "chat_completions"
        agent._interrupt_requested = False
        agent._fallback_chain = [{"provider": "openrouter", "model": "fallback/model", "api_key": "fb-key"}]
        agent._fallback_index = 0
        monkeypatch.setenv("HERMES_STREAM_FIRST_TIMEOUT", "0.2")

        def stalled():
            release.wait(5)
            yield _make_stream_chunk(content="stale")

        requests = []

        def create(**kwargs):
            requests.append(list(kwargs["messages"]))
            if len(requests) == 1:
                return iter(
                    [
                        _make_stream_chunk(tool_calls=[_make_tool_call_delta(index=0, tc_id="t1", name="read_file", arguments="{}")]),
                        _make_stream_chunk(finish_reason="tool_calls"),
                    ]
                )
            if len(requests) == 2:
                return stalled()
            # Recovery fails with auth error → should trigger fallback
            raise _make_status_error(401, "invalid api key")

        def execute(assistant_message, messages, *args, **kwargs):
            messages.append({"role": "tool", "tool_call_id": "t1", "content": "result"})

        def fake_resolve_provider_client(*args, **kwargs):
            fallback_called[0] = True
            return SimpleNamespace(base_url=SimpleNamespace(__str__=lambda s: "https://openrouter.ai/api/v1"), api_key="fb-key"), None

        client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
        monkeypatch.setattr(agent, "_create_request_openai_client", lambda **kwargs: client)
        monkeypatch.setattr(agent, "_close_request_openai_client", lambda *args, **kwargs: None)
        monkeypatch.setattr(agent, "_execute_tool_calls", execute)
        monkeypatch.setattr("agent.auxiliary_client.resolve_provider_client", fake_resolve_provider_client)

        try:
            result = agent.run_conversation("Read the file.")
        finally:
            release.set()

        # Fallback should have been attempted
        assert fallback_called[0] is True

    def test_no_configured_fallback(self, monkeypatch):
        """13. No configured fallback → terminate with classified error."""
        import threading

        from run_agent import AIAgent

        release = threading.Event()
        requests = []

        agent = AIAgent(model="test/model", quiet_mode=True, skip_context_files=True, skip_memory=True)
        agent.api_mode = "chat_completions"
        agent._interrupt_requested = False
        agent._fallback_chain = []
        agent._fallback_index = 0
        monkeypatch.setenv("HERMES_STREAM_FIRST_TIMEOUT", "0.2")

        def stalled():
            release.wait(5)
            yield _make_stream_chunk(content="stale")

        requests = []

        def create(**kwargs):
            requests.append(list(kwargs["messages"]))
            if len(requests) == 1:
                return iter(
                    [
                        _make_stream_chunk(tool_calls=[_make_tool_call_delta(index=0, tc_id="t1", name="read_file", arguments="{}")]),
                        _make_stream_chunk(finish_reason="tool_calls"),
                    ]
                )
            if len(requests) == 2:
                return stalled()
            raise _make_status_error(403, "forbidden")

        def execute(assistant_message, messages, *args, **kwargs):
            messages.append({"role": "tool", "tool_call_id": "t1", "content": "result"})

        client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
        monkeypatch.setattr(agent, "_create_request_openai_client", lambda **kwargs: client)
        monkeypatch.setattr(agent, "_close_request_openai_client", lambda *args, **kwargs: None)
        monkeypatch.setattr(agent, "_execute_tool_calls", execute)

        try:
            result = agent.run_conversation("Read the file.")
        finally:
            release.set()

        # Should terminate with classified auth error, not model_timeout
        assert result.get("terminal_error") == "auth"
        assert result.get("completed") is False

    def test_sensitive_error_information_redaction(self, monkeypatch):
        """14. Sensitive exception information is redacted in user-facing messages."""
        import threading

        from run_agent import AIAgent

        release = threading.Event()
        requests = []

        agent = AIAgent(model="test/model", quiet_mode=True, skip_context_files=True, skip_memory=True)
        agent.api_mode = "chat_completions"
        agent._interrupt_requested = False
        monkeypatch.setenv("HERMES_STREAM_FIRST_TIMEOUT", "0.2")

        # Error with API key in the message
        class _KeyLeakError(Exception):
            def __init__(self):
                super().__init__("sk-ant-api03-abcdef1234567890: unauthorized")
                self.status_code = 401

        def stalled():
            release.wait(5)
            yield _make_stream_chunk(content="stale")

        requests = []

        def create(**kwargs):
            requests.append(list(kwargs["messages"]))
            if len(requests) == 1:
                return iter(
                    [
                        _make_stream_chunk(tool_calls=[_make_tool_call_delta(index=0, tc_id="t1", name="read_file", arguments="{}")]),
                        _make_stream_chunk(finish_reason="tool_calls"),
                    ]
                )
            if len(requests) == 2:
                return stalled()
            raise _KeyLeakError()

        def execute(assistant_message, messages, *args, **kwargs):
            messages.append({"role": "tool", "tool_call_id": "t1", "content": "result"})

        client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
        monkeypatch.setattr(agent, "_create_request_openai_client", lambda **kwargs: client)
        monkeypatch.setattr(agent, "_close_request_openai_client", lambda *args, **kwargs: None)
        monkeypatch.setattr(agent, "_execute_tool_calls", execute)

        try:
            result = agent.run_conversation("Read the file.")
        finally:
            release.set()

        # Full API key should not appear in user-facing final_response
        final_response = result.get("final_response", "")
        assert "sk-ant-api03-abcdef1234567890" not in final_response
        # Should be classified as auth error
        assert result.get("terminal_error") == "auth"

    def test_original_and_recovery_failure_independently_accessible(self, monkeypatch):
        """Verify original_failure and recovery_failure are separately retained."""
        import threading

        from run_agent import AIAgent

        release = threading.Event()

        agent = AIAgent(model="test/model", quiet_mode=True, skip_context_files=True, skip_memory=True)
        agent.api_mode = "chat_completions"
        agent._interrupt_requested = False
        monkeypatch.setenv("HERMES_STREAM_FIRST_TIMEOUT", "0.2")

        def stalled():
            release.wait(5)
            yield _make_stream_chunk(content="stale")

        requests = []

        def create(**kwargs):
            requests.append(list(kwargs["messages"]))
            if len(requests) == 1:
                return iter(
                    [
                        _make_stream_chunk(tool_calls=[_make_tool_call_delta(index=0, tc_id="t1", name="read_file", arguments="{}")]),
                        _make_stream_chunk(finish_reason="tool_calls"),
                    ]
                )
            if len(requests) == 2:
                return stalled()
            # Recovery fails with rate limit
            raise _make_status_error(429, "rate limit exceeded")

        def execute(assistant_message, messages, *args, **kwargs):
            messages.append({"role": "tool", "tool_call_id": "t1", "content": "result"})

        client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
        monkeypatch.setattr(agent, "_create_request_openai_client", lambda **kwargs: client)
        monkeypatch.setattr(agent, "_close_request_openai_client", lambda *args, **kwargs: None)
        monkeypatch.setattr(agent, "_execute_tool_calls", execute)
        monkeypatch.setattr(agent, "_has_pending_fallback", lambda: False)

        try:
            result = agent.run_conversation("Read the file.")
        finally:
            release.set()

        # Original failure was model_timeout
        assert result.get("original_failure") == "model_timeout"
        # Recovery failure was rate_limit
        assert result.get("recovery_failure") == "rate_limit"
        # terminal_error reflects the recovery failure
        assert result.get("terminal_error") == "rate_limit"

    def test_bearer_token_redaction(self, monkeypatch):
        """Bearer tokens are redacted in user-facing messages."""
        import threading

        from run_agent import AIAgent

        release = threading.Event()

        agent = AIAgent(model="test/model", quiet_mode=True, skip_context_files=True, skip_memory=True)
        agent.api_mode = "chat_completions"
        agent._interrupt_requested = False
        monkeypatch.setenv("HERMES_STREAM_FIRST_TIMEOUT", "0.2")

        class _BearerLeakError(Exception):
            def __init__(self):
                super().__init__("Bearer hf_abc123def456ghi789jkl012mno345pqr678: unauthorized")
                self.status_code = 401

        def stalled():
            release.wait(5)
            yield _make_stream_chunk(content="stale")

        requests = []

        def create(**kwargs):
            requests.append(list(kwargs["messages"]))
            if len(requests) == 1:
                return iter(
                    [
                        _make_stream_chunk(tool_calls=[_make_tool_call_delta(index=0, tc_id="t1", name="read_file", arguments="{}")]),
                        _make_stream_chunk(finish_reason="tool_calls"),
                    ]
                )
            if len(requests) == 2:
                return stalled()
            raise _BearerLeakError()

        def execute(assistant_message, messages, *args, **kwargs):
            messages.append({"role": "tool", "tool_call_id": "t1", "content": "result"})

        client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
        monkeypatch.setattr(agent, "_create_request_openai_client", lambda **kwargs: client)
        monkeypatch.setattr(agent, "_close_request_openai_client", lambda *args, **kwargs: None)
        monkeypatch.setattr(agent, "_execute_tool_calls", execute)

        try:
            result = agent.run_conversation("Read the file.")
        finally:
            release.set()

        final_response = result.get("final_response", "")
        assert "hf_abc123def456ghi789jkl012mno345pqr678" not in final_response
        assert result.get("terminal_error") == "auth"

    def test_url_credential_redaction(self, monkeypatch):
        """Credentials embedded in URLs are redacted."""
        import threading

        from run_agent import AIAgent

        release = threading.Event()

        agent = AIAgent(model="test/model", quiet_mode=True, skip_context_files=True, skip_memory=True)
        agent.api_mode = "chat_completions"
        agent._interrupt_requested = False
        monkeypatch.setenv("HERMES_STREAM_FIRST_TIMEOUT", "0.2")

        class _UrlLeakError(Exception):
            def __init__(self):
                super().__init__("Failed to connect to https://user:secretpass@internal.provider.com/v1")
                self.status_code = None

        def stalled():
            release.wait(5)
            yield _make_stream_chunk(content="stale")

        requests = []

        def create(**kwargs):
            requests.append(list(kwargs["messages"]))
            if len(requests) == 1:
                return iter(
                    [
                        _make_stream_chunk(tool_calls=[_make_tool_call_delta(index=0, tc_id="t1", name="read_file", arguments="{}")]),
                        _make_stream_chunk(finish_reason="tool_calls"),
                    ]
                )
            if len(requests) == 2:
                return stalled()
            raise _UrlLeakError()

        def execute(assistant_message, messages, *args, **kwargs):
            messages.append({"role": "tool", "tool_call_id": "t1", "content": "result"})

        client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
        monkeypatch.setattr(agent, "_create_request_openai_client", lambda **kwargs: client)
        monkeypatch.setattr(agent, "_close_request_openai_client", lambda *args, **kwargs: None)
        monkeypatch.setattr(agent, "_execute_tool_calls", execute)

        try:
            result = agent.run_conversation("Read the file.")
        finally:
            release.set()

        final_response = result.get("final_response", "")
        assert "secretpass" not in final_response
        assert "user:secretpass" not in final_response

    def test_persistence_failure_does_not_mask_recovery_failure(self, monkeypatch):
        """Persistence exceptions must not mask recovery failure classification."""
        import threading

        from run_agent import AIAgent

        release = threading.Event()

        agent = AIAgent(model="test/model", quiet_mode=True, skip_context_files=True, skip_memory=True)
        agent.api_mode = "chat_completions"
        agent._interrupt_requested = False
        monkeypatch.setenv("HERMES_STREAM_FIRST_TIMEOUT", "0.2")

        persist_errors = []

        def stalled():
            release.wait(5)
            yield _make_stream_chunk(content="stale")

        requests = []

        def create(**kwargs):
            requests.append(list(kwargs["messages"]))
            if len(requests) == 1:
                return iter(
                    [
                        _make_stream_chunk(tool_calls=[_make_tool_call_delta(index=0, tc_id="t1", name="read_file", arguments="{}")]),
                        _make_stream_chunk(finish_reason="tool_calls"),
                    ]
                )
            if len(requests) == 2:
                return stalled()
            raise _make_status_error(500, "internal server error")

        def execute(assistant_message, messages, *args, **kwargs):
            messages.append({"role": "tool", "tool_call_id": "t1", "content": "result"})

        def failing_persist(messages, conversation_history=None):
            persist_errors.append(True)
            raise RuntimeError("Database locked")

        client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
        monkeypatch.setattr(agent, "_create_request_openai_client", lambda **kwargs: client)
        monkeypatch.setattr(agent, "_close_request_openai_client", lambda *args, **kwargs: None)
        monkeypatch.setattr(agent, "_execute_tool_calls", execute)
        monkeypatch.setattr(agent, "_persist_session", failing_persist)
        monkeypatch.setattr(agent, "_has_pending_fallback", lambda: False)

        try:
            result = agent.run_conversation("Read the file.")
        finally:
            release.set()

        # Persistence was attempted and failed
        assert len(persist_errors) >= 1
        # Recovery failure classification is NOT masked by persistence failure
        assert result.get("terminal_error") == "server_error"
        assert result.get("recovery_failure") == "server_error"
        assert result.get("completed") is False

    def test_missing_choices_explicitly_detected(self, monkeypatch):
        """Response with missing choices attribute is explicitly detected as malformed."""
        import threading

        from run_agent import AIAgent

        release = threading.Event()

        agent = AIAgent(model="test/model", quiet_mode=True, skip_context_files=True, skip_memory=True)
        agent.api_mode = "chat_completions"
        agent._interrupt_requested = False
        monkeypatch.setenv("HERMES_STREAM_FIRST_TIMEOUT", "0.2")

        def stalled():
            release.wait(5)
            yield _make_stream_chunk(content="stale")

        requests = []

        def create(**kwargs):
            requests.append(list(kwargs["messages"]))
            if len(requests) == 1:
                return iter(
                    [
                        _make_stream_chunk(tool_calls=[_make_tool_call_delta(index=0, tc_id="t1", name="read_file", arguments="{}")]),
                        _make_stream_chunk(finish_reason="tool_calls"),
                    ]
                )
            if len(requests) == 2:
                return stalled()
            # Response with no 'choices' attribute at all
            return SimpleNamespace(model="test/model")

        def execute(assistant_message, messages, *args, **kwargs):
            messages.append({"role": "tool", "tool_call_id": "t1", "content": "result"})

        client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
        monkeypatch.setattr(agent, "_create_request_openai_client", lambda **kwargs: client)
        monkeypatch.setattr(agent, "_close_request_openai_client", lambda *args, **kwargs: None)
        monkeypatch.setattr(agent, "_execute_tool_calls", execute)

        try:
            result = agent.run_conversation("Read the file.")
        finally:
            release.set()

        # Malformed response should be classified, not crash
        assert result.get("terminal_error") is not None
        assert result.get("completed") is False

    def test_empty_choices_explicitly_detected(self, monkeypatch):
        """Response with empty choices list is explicitly detected as malformed."""
        import threading

        from run_agent import AIAgent

        release = threading.Event()

        agent = AIAgent(model="test/model", quiet_mode=True, skip_context_files=True, skip_memory=True)
        agent.api_mode = "chat_completions"
        agent._interrupt_requested = False
        monkeypatch.setenv("HERMES_STREAM_FIRST_TIMEOUT", "0.2")

        def stalled():
            release.wait(5)
            yield _make_stream_chunk(content="stale")

        requests = []

        def create(**kwargs):
            requests.append(list(kwargs["messages"]))
            if len(requests) == 1:
                return iter(
                    [
                        _make_stream_chunk(tool_calls=[_make_tool_call_delta(index=0, tc_id="t1", name="read_file", arguments="{}")]),
                        _make_stream_chunk(finish_reason="tool_calls"),
                    ]
                )
            if len(requests) == 2:
                return stalled()
            return SimpleNamespace(choices=[], model="test/model")

        def execute(assistant_message, messages, *args, **kwargs):
            messages.append({"role": "tool", "tool_call_id": "t1", "content": "result"})

        client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
        monkeypatch.setattr(agent, "_create_request_openai_client", lambda **kwargs: client)
        monkeypatch.setattr(agent, "_close_request_openai_client", lambda *args, **kwargs: None)
        monkeypatch.setattr(agent, "_execute_tool_calls", execute)

        try:
            result = agent.run_conversation("Read the file.")
        finally:
            release.set()

        assert result.get("terminal_error") is not None
        assert result.get("completed") is False


# ── P0.2: Bounded Checkpoint-Based Main-Model Recovery ──────────────────────


class TestCheckpointRecovery:
    """Tests for bounded checkpoint-based recovery after main-model failures.

    Verifies that recovery checkpoints capture conversation state, validate
    session/turn ownership, share a bounded budget across retries and fallback,
    and prevent replay of completed tool operations.
    """

    # ── Helper ──────────────────────────────────────────────────────────────

    def _make_recovery_agent(self, monkeypatch, call_sequence):
        """Build an agent with a mocked streaming client.

        ``call_sequence`` is a list where each entry describes one ``create()``
        invocation.  Entries can be:
          - a stream chunk (wrapped in a single-chunk iterator)
          - a list/tuple of chunks (wrapped in an iterator)
          - the string "stalled" -> a stalling stream (ModelStreamTimeout)
          - an Exception instance -> raised by create()

        Returns (agent, release, requests, tool_calls, statuses).
        """
        import threading

        from run_agent import AIAgent

        release = threading.Event()
        requests = []
        tool_calls = []
        statuses = []

        agent = AIAgent(
            model="test/model",
            quiet_mode=True,
            skip_context_files=True,
            skip_memory=True,
        )
        agent.api_mode = "chat_completions"
        agent._interrupt_requested = False
        monkeypatch.setenv("HERMES_STREAM_FIRST_TIMEOUT", "0.2")

        def stalled():
            release.wait(5)
            yield _make_stream_chunk(content="stale")

        call_index = [0]

        def create(**kwargs):
            requests.append(list(kwargs["messages"]))
            idx = call_index[0]
            call_index[0] += 1
            if idx < len(call_sequence):
                behavior = call_sequence[idx]
                if behavior == "stalled":
                    return stalled()
                if isinstance(behavior, Exception):
                    raise behavior
                if isinstance(behavior, (list, tuple)):
                    return iter(list(behavior))
                return iter([behavior])
            # Default: success
            return iter([_make_stream_chunk(content="Done.", finish_reason="stop")])

        def execute(assistant_message, messages, *args, **kwargs):
            if assistant_message and assistant_message.tool_calls:
                for tc in assistant_message.tool_calls:
                    tool_calls.append(tc.id)
                    messages.append({"role": "tool", "tool_call_id": tc.id, "content": "result"})

        client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
        monkeypatch.setattr(agent, "_create_request_openai_client", lambda **kwargs: client)
        monkeypatch.setattr(agent, "_close_request_openai_client", lambda *args, **kwargs: None)
        monkeypatch.setattr(agent, "_execute_tool_calls", execute)
        monkeypatch.setattr(agent, "_emit_status", statuses.append)

        return agent, release, requests, tool_calls, statuses

    # ── Recovery: success ──────────────────────────────────────────────────

    def test_timeout_followed_by_successful_recovery(self, monkeypatch):
        """Stream timeout -> recovery retry succeeds -> completed=True."""
        agent, release, requests, tool_calls, statuses = self._make_recovery_agent(
            monkeypatch,
            [
                [  # call 0: tool calls + finish in one stream
                    _make_stream_chunk(tool_calls=[_make_tool_call_delta(index=0, tc_id="t1", name="read_file", arguments="{}")]),
                    _make_stream_chunk(finish_reason="tool_calls"),
                ],
                "stalled",  # call 1: ModelStreamTimeout
                _make_stream_chunk(content="Recovered.", finish_reason="stop"),  # call 2: success
            ],
        )

        try:
            result = agent.run_conversation("Read the file.")
        finally:
            release.set()

        assert tool_calls == ["t1"]
        assert result.get("completed") is True
        assert result.get("final_response") == "Recovered."
        assert result.get("original_failure") == "model_timeout"
        assert result.get("recovery_failure") is None
        assert result.get("recovery_checkpoint") is True
        assert result.get("recovery_attempts") == 1
        assert len(requests) == 3

    def test_successful_recovery_preserves_completed_true(self, monkeypatch):
        """Successful recovery after timeout yields completed=True."""
        agent, release, requests, tool_calls, statuses = self._make_recovery_agent(
            monkeypatch,
            [
                [
                    _make_stream_chunk(tool_calls=[_make_tool_call_delta(index=0, tc_id="t1", name="read_file", arguments="{}")]),
                    _make_stream_chunk(finish_reason="tool_calls"),
                ],
                "stalled",
                _make_stream_chunk(content="All done.", finish_reason="stop"),
            ],
        )

        try:
            result = agent.run_conversation("Read the file.")
        finally:
            release.set()

        assert result.get("completed") is True
        assert result.get("final_response") == "All done."
        assert result.get("original_failure") == "model_timeout"

    # ── Recovery: fallback ─────────────────────────────────────────────────

    def test_retryable_failure_followed_by_successful_fallback(self, monkeypatch):
        """Stream timeout -> recovery fails with 429 -> fallback activated -> success."""
        fallback_called = [False]

        agent, release, requests, tool_calls, statuses = self._make_recovery_agent(
            monkeypatch,
            [
                [
                    _make_stream_chunk(tool_calls=[_make_tool_call_delta(index=0, tc_id="t1", name="read_file", arguments="{}")]),
                    _make_stream_chunk(finish_reason="tool_calls"),
                ],
                "stalled",
                _make_status_error(429, "rate limit exceeded"),
                _make_stream_chunk(content="Fallback result.", finish_reason="stop"),
            ],
        )
        agent._fallback_chain = [{"provider": "openrouter", "model": "fallback/model", "api_key": "fb-key"}]
        agent._fallback_index = 0

        def fake_resolve_provider_client(*args, **kwargs):
            fallback_called[0] = True
            return SimpleNamespace(
                base_url=SimpleNamespace(__str__=lambda s: "https://openrouter.ai/api/v1"),
                api_key="fb-key",
            ), None

        def execute(assistant_message, messages, *args, **kwargs):
            if assistant_message and assistant_message.tool_calls:
                for tc in assistant_message.tool_calls:
                    messages.append({"role": "tool", "tool_call_id": tc.id, "content": "result"})

        monkeypatch.setattr(agent, "_execute_tool_calls", execute)
        monkeypatch.setattr("agent.auxiliary_client.resolve_provider_client", fake_resolve_provider_client)

        try:
            result = agent.run_conversation("Read the file.")
        finally:
            release.set()

        assert fallback_called[0] is True
        assert result.get("completed") is True
        assert result.get("final_response") == "Fallback result."
        assert result.get("original_failure") == "model_timeout"
        assert result.get("recovery_failure") == "rate_limit"

    def test_fallback_does_not_reset_recovery_budget(self, monkeypatch):
        """Fallback consumes a recovery attempt; budget is shared, not reset."""
        agent, release, requests, tool_calls, statuses = self._make_recovery_agent(
            monkeypatch,
            [
                [
                    _make_stream_chunk(tool_calls=[_make_tool_call_delta(index=0, tc_id="t1", name="read_file", arguments="{}")]),
                    _make_stream_chunk(finish_reason="tool_calls"),
                ],
                "stalled",
                _make_status_error(429, "rate limit exceeded"),
                _make_status_error(429, "rate limit exceeded"),
                _make_status_error(429, "rate limit exceeded"),
            ],
        )
        agent._fallback_chain = [{"provider": "openrouter", "model": "fb/model", "api_key": "fb-key"}]
        agent._fallback_index = 0

        fallback_attempts = [0]
        original_try_fallback = agent._try_activate_fallback

        def counting_fallback():
            fallback_attempts[0] += 1
            return original_try_fallback()

        monkeypatch.setattr(agent, "_try_activate_fallback", counting_fallback)

        def fake_resolve(*args, **kwargs):
            return SimpleNamespace(
                base_url=SimpleNamespace(__str__=lambda s: "https://openrouter.ai/api/v1"),
                api_key="fb-key",
            ), None

        monkeypatch.setattr("agent.auxiliary_client.resolve_provider_client", fake_resolve)
        monkeypatch.setattr(agent, "_emit_status", statuses.append)

        def execute(assistant_message, messages, *args, **kwargs):
            if assistant_message and assistant_message.tool_calls:
                for tc in assistant_message.tool_calls:
                    messages.append({"role": "tool", "tool_call_id": tc.id, "content": "result"})

        monkeypatch.setattr(agent, "_execute_tool_calls", execute)

        try:
            result = agent.run_conversation("Read the file.")
        finally:
            release.set()

        assert result.get("completed") is False
        assert result.get("recovery_attempts") <= 3
        assert fallback_attempts[0] >= 1

    # ── Recovery: non-retryable / termination ──────────────────────────────

    def test_non_retryable_failure_terminates_safely(self, monkeypatch):
        """Stream timeout -> recovery fails with 403 -> no fallback -> terminal_error set."""
        agent, release, requests, tool_calls, statuses = self._make_recovery_agent(
            monkeypatch,
            [
                [
                    _make_stream_chunk(tool_calls=[_make_tool_call_delta(index=0, tc_id="t1", name="read_file", arguments="{}")]),
                    _make_stream_chunk(finish_reason="tool_calls"),
                ],
                "stalled",
                _make_status_error(403, "forbidden"),
            ],
        )
        agent._fallback_chain = []

        try:
            result = agent.run_conversation("Read the file.")
        finally:
            release.set()

        assert result.get("completed") is False
        assert result.get("terminal_error") == "auth"
        assert result.get("original_failure") == "model_timeout"
        assert result.get("recovery_failure") == "auth"

    # ── Original / recovery independence ───────────────────────────────────

    def test_original_and_recovery_classifications_independent(self, monkeypatch):
        """original_failure and recovery_failure are separately retained."""
        agent, release, requests, tool_calls, statuses = self._make_recovery_agent(
            monkeypatch,
            [
                [
                    _make_stream_chunk(tool_calls=[_make_tool_call_delta(index=0, tc_id="t1", name="read_file", arguments="{}")]),
                    _make_stream_chunk(finish_reason="tool_calls"),
                ],
                "stalled",
                _make_status_error(429, "rate limit exceeded"),
            ],
        )
        agent._fallback_chain = []

        try:
            result = agent.run_conversation("Read the file.")
        finally:
            release.set()

        assert result.get("original_failure") == "model_timeout"
        assert result.get("recovery_failure") == "rate_limit"
        assert result.get("terminal_error") == "rate_limit"
        assert result.get("completed") is False

    # ── Checkpoint integrity ───────────────────────────────────────────────

    def test_completed_tool_results_preserved_in_checkpoint(self, monkeypatch):
        """Checkpoint stores completed tool call IDs; they are not replayed."""
        agent, release, requests, tool_calls, statuses = self._make_recovery_agent(
            monkeypatch,
            [
                [
                    _make_stream_chunk(tool_calls=[_make_tool_call_delta(index=0, tc_id="t1", name="read_file", arguments="{}")]),
                    _make_stream_chunk(finish_reason="tool_calls"),
                ],
                "stalled",
                _make_status_error(500, "internal server error"),
            ],
        )
        agent._fallback_chain = []

        try:
            result = agent.run_conversation("Read the file.")
        finally:
            release.set()

        assert result.get("completed") is False
        assert result.get("recovery_checkpoint") is True
        cp = agent._recovery_checkpoint
        assert cp is not None
        assert "t1" in cp.completed_tool_ids
        assert tool_calls == ["t1"]

    def test_partial_tool_batches_not_marked_completed(self, monkeypatch):
        """Only fully executed tool results are in completed_tool_ids."""
        agent, release, requests, tool_calls, statuses = self._make_recovery_agent(
            monkeypatch,
            [
                [
                    _make_stream_chunk(
                        tool_calls=[
                            _make_tool_call_delta(index=0, tc_id="t1", name="read_file", arguments="{}"),
                            _make_tool_call_delta(index=1, tc_id="t2", name="write_file", arguments="{}"),
                        ]
                    ),
                    _make_stream_chunk(finish_reason="tool_calls"),
                ],
                "stalled",
                _make_status_error(500, "internal server error"),
            ],
        )
        agent._fallback_chain = []

        def execute_all(assistant_message, messages, *args, **kwargs):
            if assistant_message and assistant_message.tool_calls:
                for tc in assistant_message.tool_calls:
                    tool_calls.append(tc.id)
                    messages.append({"role": "tool", "tool_call_id": tc.id, "content": "result"})

        monkeypatch.setattr(agent, "_execute_tool_calls", execute_all)

        try:
            result = agent.run_conversation("Read and write the file.")
        finally:
            release.set()

        # Recovery should fail with server error since no fallback configured
        assert result.get("completed") is False
        assert result.get("terminal_error") == "server_error"

        cp = agent._recovery_checkpoint
        assert cp is not None
        # Both t1 and t2 are in completed_tool_ids (complete batch)
        assert "t1" in cp.completed_tool_ids
        assert "t2" in cp.completed_tool_ids
        assert tool_calls == ["t1", "t2"]

    def test_invalid_checkpoint_session_id_rejected(self, monkeypatch):
        """Checkpoint with wrong session_id is rejected; no fallback attempted."""
        agent, release, requests, tool_calls, statuses = self._make_recovery_agent(
            monkeypatch,
            [
                [
                    _make_stream_chunk(tool_calls=[_make_tool_call_delta(index=0, tc_id="t1", name="read_file", arguments="{}")]),
                    _make_stream_chunk(finish_reason="tool_calls"),
                ],
                "stalled",
                _make_status_error(429, "rate limit exceeded"),
            ],
        )
        agent._fallback_chain = [{"provider": "openrouter", "model": "fb/model", "api_key": "fb-key"}]
        agent._fallback_index = 0

        original_session_id = agent.session_id

        def create_with_session_switch(**kwargs):
            requests.append(list(kwargs["messages"]))
            idx = len(requests) - 1
            if idx == 0:
                return iter(
                    [
                        _make_stream_chunk(tool_calls=[_make_tool_call_delta(index=0, tc_id="t1", name="read_file", arguments="{}")]),
                        _make_stream_chunk(finish_reason="tool_calls"),
                    ]
                )
            if idx == 1:
                return self._stalled_stream(release)
            if idx == 2:
                agent.session_id = "different-session"
                raise _make_status_error(429, "rate limit exceeded")
            return iter([_make_stream_chunk(content="Done.", finish_reason="stop")])

        client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create_with_session_switch)))
        monkeypatch.setattr(agent, "_create_request_openai_client", lambda **kwargs: client)

        def execute(assistant_message, messages, *args, **kwargs):
            if assistant_message and assistant_message.tool_calls:
                for tc in assistant_message.tool_calls:
                    messages.append({"role": "tool", "tool_call_id": tc.id, "content": "result"})

        monkeypatch.setattr(agent, "_execute_tool_calls", execute)
        monkeypatch.setattr(agent, "_emit_status", statuses.append)

        def fake_resolve(*args, **kwargs):
            return SimpleNamespace(
                base_url=SimpleNamespace(__str__=lambda s: "https://openrouter.ai/api/v1"),
                api_key="fb-key",
            ), None

        monkeypatch.setattr("agent.auxiliary_client.resolve_provider_client", fake_resolve)

        try:
            result = agent.run_conversation("Read the file.")
        finally:
            release.set()
            agent.session_id = original_session_id

        assert result.get("completed") is False
        assert result.get("terminal_error") is not None

    def test_completed_tools_not_replayed_on_recovery(self, monkeypatch):
        """Completed tool calls are not re-executed after recovery retry."""
        execution_count = [0]

        agent, release, requests, tool_calls, statuses = self._make_recovery_agent(
            monkeypatch,
            [
                [
                    _make_stream_chunk(tool_calls=[_make_tool_call_delta(index=0, tc_id="t1", name="read_file", arguments="{}")]),
                    _make_stream_chunk(finish_reason="tool_calls"),
                ],
                "stalled",
                _make_stream_chunk(content="Done.", finish_reason="stop"),
            ],
        )

        def count_executions(assistant_message, messages, *args, **kwargs):
            execution_count[0] += 1
            if assistant_message and assistant_message.tool_calls:
                for tc in assistant_message.tool_calls:
                    messages.append({"role": "tool", "tool_call_id": tc.id, "content": "result"})

        monkeypatch.setattr(agent, "_execute_tool_calls", count_executions)

        try:
            result = agent.run_conversation("Read the file.")
        finally:
            release.set()

        assert result.get("completed") is True
        assert execution_count[0] == 1

    def test_cancellation_prevents_recovery(self, monkeypatch):
        """Interrupt during recovery prevents further recovery attempts."""
        agent, release, requests, tool_calls, statuses = self._make_recovery_agent(
            monkeypatch,
            [
                [
                    _make_stream_chunk(tool_calls=[_make_tool_call_delta(index=0, tc_id="t1", name="read_file", arguments="{}")]),
                    _make_stream_chunk(finish_reason="tool_calls"),
                ],
                "stalled",
                InterruptedError("cancelled during recovery"),
            ],
        )
        agent._fallback_chain = []

        agent.interrupt()

        try:
            result = agent.run_conversation("Read the file.")
        finally:
            release.set()

        assert result.get("interrupted") is True

    def test_no_duplicate_terminal_response(self, monkeypatch):
        """Only one terminal response is emitted on recovery failure."""
        agent, release, requests, tool_calls, statuses = self._make_recovery_agent(
            monkeypatch,
            [
                [
                    _make_stream_chunk(tool_calls=[_make_tool_call_delta(index=0, tc_id="t1", name="read_file", arguments="{}")]),
                    _make_stream_chunk(finish_reason="tool_calls"),
                ],
                "stalled",
                _make_status_error(500, "internal server error"),
            ],
        )
        agent._fallback_chain = []

        try:
            result = agent.run_conversation("Read the file.")
        finally:
            release.set()

        assert result.get("completed") is False
        assert result.get("terminal_error") == "server_error"
        assert result.get("recovery_failure") == "server_error"

    # ── Recovery limits ────────────────────────────────────────────────────

    def test_attempt_budget_exhaustion(self, monkeypatch):
        """Recovery attempts are bounded at 3; no infinite retry loop."""
        call_count = [0]

        agent, release, requests, tool_calls, statuses = self._make_recovery_agent(
            monkeypatch,
            [
                [
                    _make_stream_chunk(tool_calls=[_make_tool_call_delta(index=0, tc_id="t1", name="read_file", arguments="{}")]),
                    _make_stream_chunk(finish_reason="tool_calls"),
                ],
                "stalled",
                _make_status_error(429, "rate limit exceeded"),
                _make_status_error(429, "rate limit exceeded"),
                _make_status_error(429, "rate limit exceeded"),
            ],
        )
        agent._fallback_chain = []

        def count_and_execute(assistant_message, messages, *args, **kwargs):
            call_count[0] += 1
            if assistant_message and assistant_message.tool_calls:
                for tc in assistant_message.tool_calls:
                    messages.append({"role": "tool", "tool_call_id": tc.id, "content": "result"})

        monkeypatch.setattr(agent, "_execute_tool_calls", count_and_execute)

        try:
            result = agent.run_conversation("Read the file.")
        finally:
            release.set()

        assert result.get("completed") is False
        assert result.get("recovery_attempts") <= 3
        assert len(requests) <= 6

    # ── Persistence ────────────────────────────────────────────────────────

    def test_persistence_failure_not_durable_success(self, monkeypatch):
        """Persistence failure does not mask recovery failure; checkpoint_persisted=False."""
        persist_errors = []

        agent, release, requests, tool_calls, statuses = self._make_recovery_agent(
            monkeypatch,
            [
                [
                    _make_stream_chunk(tool_calls=[_make_tool_call_delta(index=0, tc_id="t1", name="read_file", arguments="{}")]),
                    _make_stream_chunk(finish_reason="tool_calls"),
                ],
                "stalled",
                _make_status_error(500, "internal server error"),
            ],
        )
        agent._fallback_chain = []

        def failing_persist(messages, conversation_history=None):
            persist_errors.append(True)
            raise RuntimeError("Database locked")

        monkeypatch.setattr(agent, "_persist_session", failing_persist)

        try:
            result = agent.run_conversation("Read the file.")
        finally:
            release.set()

        assert len(persist_errors) >= 1
        assert result.get("terminal_error") == "server_error"
        assert result.get("recovery_failure") == "server_error"
        cp = agent._recovery_checkpoint
        if cp is not None:
            assert cp.persisted is False

    # ── Helper ─────────────────────────────────────────────────────────────

    def _stalled_stream(self, release):

        def stalled():
            release.wait(5)
            yield _make_stream_chunk(content="stale")

        return stalled()


# ── End of P0.2 tests ──────────────────────────────────────────────────────
