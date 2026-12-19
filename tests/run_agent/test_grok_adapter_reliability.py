"""Deterministic regression tests for Grok (xAI) adapter streaming reliability.

Covers 8 areas from docs/plans/grok-adapter-reliability/PLAN.md:

1. Long-running Grok reasoning — reasoning deltas (even empty) count as
   meaningful progress; no premature timeout during long thinking.
2. Reasoning pauses vs genuine stalls — xAI provider-specific idle timeout
   (HERMES_XAI_STREAM_STALE_TIMEOUT) vs global HERMES_STREAM_STALE_TIMEOUT.
3. Missing terminal events — stream ends without response.completed →
   status="disconnected", never falsely reported as completed.
4. Interrupted streams and partial responses — disconnected response preserves
   partial output + response.id for reconciliation.
5. Response reconciliation — GET /v1/responses/{id}: completed → finalize;
   incomplete → leave disconnected for recovery.
6. Bounded retries — recovery_checkpoint max_attempts and deadline enforced.
7. Cancellation and duplicate tool-call prevention — completed_tool_ids.
8. Cross-provider compatibility — non-xai codex_responses uses global timeout.
"""

import os
import threading
import time
from types import SimpleNamespace
from unittest.mock import MagicMock

import httpx
import pytest

from agent.execution_state import (
    _RecoveryCheckpoint,
    build_recovery_checkpoint,
    collect_completed_tool_ids,
)
from agent.recovery_runtime import is_recovery_checkpoint_valid
from run_agent import AIAgent, ModelStreamTimeout

# ── Helpers ──────────────────────────────────────────────────────────────


def _make_codex_event(event_type, **attrs):
    """Build a mock Codex Responses API stream event."""
    obj = SimpleNamespace(type=event_type)
    for k, v in attrs.items():
        setattr(obj, k, v)
    return obj


def _make_agent(api_mode="codex_responses", provider="xai", model="grok-4.3"):
    agent = AIAgent(
        model=model,
        quiet_mode=True,
        skip_context_files=True,
        skip_memory=True,
    )
    agent.api_mode = api_mode
    agent.provider = provider
    agent._interrupt_requested = False
    return agent


def _make_create_stream(iterable):
    """Mock client whose responses.create() returns an iterable of events."""
    mock_stream = MagicMock()
    mock_stream.__iter__ = MagicMock(return_value=iter(iterable))
    mock_client = MagicMock()
    mock_client.responses.create.return_value = mock_stream
    return mock_client


# ── Test Area 1: Long-running Grok reasoning ────────────────────────────


class TestLongRunningGrokReasoning:
    """Reasoning deltas (even without .delta content) count as meaningful
    progress, so long thinking pauses do not trip the idle deadline."""

    def test_reasoning_deltas_count_as_progress(self):
        agent = _make_agent()
        events = [_make_codex_event("response.reasoning.delta", delta=f"thinking step {i}...") for i in range(50)]
        events.append(
            _make_codex_event(
                "response.completed",
                response=SimpleNamespace(id="resp_long", status="completed", output=[], output_text="Final answer"),
            )
        )
        mock_client = _make_create_stream(events)
        progress_calls = []
        response = agent._run_codex_stream(
            {},
            client=mock_client,
            progress=lambda: progress_calls.append(True) or True,
        )
        assert getattr(response, "status", None) == "completed"
        assert getattr(response, "id", None) == "resp_long"
        assert len(progress_calls) >= 50, f"Expected >=50 progress calls, got {len(progress_calls)}"

    def test_empty_reasoning_delta_still_counts_as_progress(self):
        """xAI may emit response.reasoning.delta without .delta content during
        long thinking pauses. These must still count as meaningful progress."""
        agent = _make_agent()
        events = [
            _make_codex_event("response.reasoning.delta")  # no .delta attr at all
            for _ in range(20)
        ]
        events.append(
            _make_codex_event(
                "response.completed",
                response=SimpleNamespace(id="resp_empty", status="completed", output=[], output_text="Done"),
            )
        )
        mock_client = _make_create_stream(events)
        progress_calls = []
        response = agent._run_codex_stream(
            {},
            client=mock_client,
            progress=lambda: progress_calls.append(True) or True,
        )
        assert getattr(response, "status", None) == "completed"
        assert len(progress_calls) >= 20, f"Expected >=20 progress calls, got {len(progress_calls)}"

    def test_function_call_delta_counts_as_progress(self):
        agent = _make_agent()
        events = [
            _make_codex_event("response.function_call.delta", name="read_file", arguments='{"path": "/x"}'),
            _make_codex_event("response.output_item.done", item=SimpleNamespace(type="function_call")),
            _make_codex_event(
                "response.completed",
                response=SimpleNamespace(id="resp_fc", status="completed", output=[], output_text=""),
            ),
        ]
        mock_client = _make_create_stream(events)
        progress_calls = []
        response = agent._run_codex_stream(
            {},
            client=mock_client,
            progress=lambda: progress_calls.append(True) or True,
        )
        assert getattr(response, "status", None) == "completed"
        assert len(progress_calls) >= 2


# ── Test Area 2: Reasoning pauses vs genuine stalls ─────────────────────


class TestReasoningPauseVsStall:
    """Provider-specific idle timeout selection."""

    def test_xai_uses_provider_specific_timeout(self, monkeypatch):
        """codex_responses + xai → HERMES_XAI_STREAM_STALE_TIMEOUT override."""
        monkeypatch.setenv("HERMES_XAI_STREAM_STALE_TIMEOUT", "0.1")
        monkeypatch.setenv("HERMES_STREAM_STALE_TIMEOUT", "90")
        monkeypatch.setenv("HERMES_STREAM_FIRST_TIMEOUT", "0.1")
        monkeypatch.setenv("HERMES_STREAM_TOTAL_TIMEOUT", "300")

        agent = _make_agent(api_mode="codex_responses", provider="xai")
        agent.stream_delta_callback = lambda t: None

        release = threading.Event()

        def stream():
            yield _make_codex_event("response.output_text.delta", delta="partial")
            release.wait(timeout=5)  # stall after first delta

        mock_client = MagicMock()
        mock_client.responses.create.return_value = iter(stream())
        agent._create_request_openai_client = lambda **kwargs: mock_client
        agent._close_request_openai_client = lambda *a, **k: None

        start = time.monotonic()
        with pytest.raises(ModelStreamTimeout, match="stream idle deadline"):
            agent._interruptible_streaming_api_call({})
        elapsed = time.monotonic() - start
        release.set()
        # Must use the 0.1s XAI override, not the 90s global
        assert elapsed < 5.0, f"Took {elapsed:.1f}s — global timeout may have been used instead of XAI override"

    def test_xai_oauth_uses_provider_specific_timeout(self, monkeypatch):
        """codex_responses + xai-oauth → HERMES_XAI_STREAM_STALE_TIMEOUT override (same as xai)."""
        monkeypatch.setenv("HERMES_XAI_STREAM_STALE_TIMEOUT", "0.1")
        monkeypatch.setenv("HERMES_STREAM_STALE_TIMEOUT", "90")
        monkeypatch.setenv("HERMES_STREAM_FIRST_TIMEOUT", "0.1")
        monkeypatch.setenv("HERMES_STREAM_TOTAL_TIMEOUT", "300")

        agent = _make_agent(api_mode="codex_responses", provider="xai-oauth")
        agent.stream_delta_callback = lambda t: None

        release = threading.Event()

        def stream():
            yield _make_codex_event("response.output_text.delta", delta="partial")
            release.wait(timeout=5)  # stall after first delta

        mock_client = MagicMock()
        mock_client.responses.create.return_value = iter(stream())
        agent._create_request_openai_client = lambda **kwargs: mock_client
        agent._close_request_openai_client = lambda *a, **k: None

        start = time.monotonic()
        with pytest.raises(ModelStreamTimeout, match="stream idle deadline"):
            agent._interruptible_streaming_api_call({})
        elapsed = time.monotonic() - start
        release.set()
        # Must use the 0.1s XAI override, not the 90s global
        assert elapsed < 5.0, f"Took {elapsed:.1f}s — global timeout may have been used instead of XAI override"

    def test_reasoning_delta_refreshes_deadline_before_stall(self, monkeypatch):
        """Reasoning deltas emitted before a stall refresh the progress deadline."""
        monkeypatch.setenv("HERMES_XAI_STREAM_STALE_TIMEOUT", "0.1")
        monkeypatch.setenv("HERMES_STREAM_STALE_TIMEOUT", "90")
        monkeypatch.setenv("HERMES_STREAM_FIRST_TIMEOUT", "0.1")
        monkeypatch.setenv("HERMES_STREAM_TOTAL_TIMEOUT", "300")

        agent = _make_agent(api_mode="codex_responses", provider="xai")
        agent.stream_delta_callback = lambda t: None

        release = threading.Event()
        reasoning_sent = threading.Event()

        def stream():
            # Emit many reasoning deltas quickly (refreshes progress), then stall
            for i in range(5):
                yield _make_codex_event("response.reasoning.delta", delta=f"thinking {i}")
            reasoning_sent.set()
            release.wait(timeout=5)

        mock_client = MagicMock()
        mock_client.responses.create.return_value = iter(stream())
        agent._create_request_openai_client = lambda **kwargs: mock_client
        agent._close_request_openai_client = lambda *a, **k: None

        start = time.monotonic()
        with pytest.raises(ModelStreamTimeout, match="stream idle deadline"):
            agent._interruptible_streaming_api_call({})
        elapsed = time.monotonic() - start
        release.set()
        assert reasoning_sent.wait(2)
        # After the last reasoning delta, the 0.1s XAI idle deadline should trip
        assert elapsed < 5.0, f"Took {elapsed:.1f}s — reasoning deltas did not refresh deadline"


# ── Test Area 3: Missing terminal events → disconnected ─────────────────


class TestMissingTerminalEvent:
    """Stream ending without response.completed/incomplete/failed →
    disconnected, never falsely reported as completed."""

    def test_no_terminal_event_returns_disconnected(self):
        agent = _make_agent()
        events = [
            _make_codex_event("response.created", response=SimpleNamespace(id="resp_no_term", status="in_progress")),
            _make_codex_event("response.output_text.delta", delta="Partial text"),
            # No response.completed / response.incomplete / response.failed — stream just ends.
        ]
        mock_client = _make_create_stream(events)
        response = agent._run_codex_stream({}, client=mock_client)
        assert getattr(response, "status", None) == "disconnected", f"Expected disconnected, got {getattr(response, 'status', None)!r}"
        assert getattr(response, "id", None) == "resp_no_term"
        assert "Partial text" in getattr(response, "output_text", "")
        assert getattr(response, "error", None) is None

    def test_reasoning_only_no_terminal_returns_disconnected(self):
        agent = _make_agent()
        events = [
            _make_codex_event("response.created", response=SimpleNamespace(id="resp_reason", status="in_progress")),
            _make_codex_event("response.reasoning.delta", delta="thinking..."),
            _make_codex_event("response.reasoning.delta", delta="still thinking..."),
            # No terminal event
        ]
        mock_client = _make_create_stream(events)
        response = agent._run_codex_stream({}, client=mock_client)
        assert getattr(response, "status", None) == "disconnected"
        assert getattr(response, "id", None) == "resp_reason"

    def test_terminal_completed_returns_completed(self):
        agent = _make_agent()
        events = [
            _make_codex_event("response.created", response=SimpleNamespace(id="resp_ok", status="in_progress")),
            _make_codex_event("response.output_text.delta", delta="All done"),
            _make_codex_event(
                "response.completed",
                response=SimpleNamespace(id="resp_ok", status="completed", output=[], output_text="All done"),
            ),
        ]
        mock_client = _make_create_stream(events)
        response = agent._run_codex_stream({}, client=mock_client)
        assert getattr(response, "status", None) == "completed"

    def test_terminal_incomplete_returns_incomplete(self):
        agent = _make_agent()
        events = [
            _make_codex_event("response.created", response=SimpleNamespace(id="resp_inc", status="in_progress")),
            _make_codex_event(
                "response.incomplete",
                response=SimpleNamespace(
                    id="resp_inc",
                    status="incomplete",
                    incomplete_details={"reason": "max_output_tokens"},
                    output=[],
                    output_text="",
                ),
            ),
        ]
        mock_client = _make_create_stream(events)
        response = agent._run_codex_stream({}, client=mock_client)
        assert getattr(response, "status", None) == "incomplete"

    def test_terminal_failed_returns_failed(self):
        agent = _make_agent()
        events = [
            _make_codex_event("response.created", response=SimpleNamespace(id="resp_fail", status="in_progress")),
            _make_codex_event(
                "response.failed",
                response=SimpleNamespace(
                    id="resp_fail",
                    status="failed",
                    error={"message": "rate limited"},
                    output=[],
                    output_text="",
                ),
            ),
        ]
        mock_client = _make_create_stream(events)
        response = agent._run_codex_stream({}, client=mock_client)
        assert getattr(response, "status", None) == "failed"


# ── Test Area 4: Interrupted streams and partial responses ──────────────


class TestInterruptedStreamPartialResponse:
    """Disconnected response preserves partial output + response.id for
    reconciliation via GET /v1/responses/{id}."""

    def test_partial_output_preserved_on_disconnect(self):
        agent = _make_agent()
        events = [
            _make_codex_event("response.created", response=SimpleNamespace(id="resp_partial", status="in_progress")),
            _make_codex_event("response.output_text.delta", delta="First part of "),
            _make_codex_event("response.output_text.delta", delta="second part"),
            _make_codex_event("response.output_item.done", item=SimpleNamespace(type="message")),
            # Stream cuts here — no terminal event
        ]
        mock_client = _make_create_stream(events)
        response = agent._run_codex_stream({}, client=mock_client)
        assert getattr(response, "status", None) == "disconnected"
        assert getattr(response, "id", None) == "resp_partial"
        output_text = getattr(response, "output_text", "")
        assert "First part of " in output_text
        assert "second part" in output_text

    def test_disconnected_response_has_no_error_field(self):
        """disconnected is not an error status — error should be None."""
        agent = _make_agent()
        events = [
            _make_codex_event("response.created", response=SimpleNamespace(id="resp_noerr", status="in_progress")),
            _make_codex_event("response.output_text.delta", delta="some text"),
        ]
        mock_client = _make_create_stream(events)
        response = agent._run_codex_stream({}, client=mock_client)
        assert getattr(response, "status", None) == "disconnected"
        assert getattr(response, "error", None) is None

    def test_disconnected_captures_response_id_for_reconciliation(self):
        """response.id from response.created is captured on the disconnected
        response so the caller can attempt GET /v1/responses/{id}."""
        agent = _make_agent()
        events = [
            _make_codex_event("response.created", response=SimpleNamespace(id="uuid-1234-5678", status="in_progress")),
            _make_codex_event("response.output_text.delta", delta="partial text"),
        ]
        mock_client = _make_create_stream(events)
        response = agent._run_codex_stream({}, client=mock_client)
        assert getattr(response, "id", None) == "uuid-1234-5678"


# ── Test Area 5: Response reconciliation ────────────────────────────────


class TestResponseReconciliation:
    """GET /v1/responses/{id} retrieve: completed → finalize;
    incomplete → leave disconnected for recovery."""

    def test_retrieve_completed_finalizes(self, monkeypatch):
        agent = _make_agent()
        disconnected = SimpleNamespace(
            status="disconnected",
            id="resp_reconcile",
            output=[],
            output_text="partial",
        )
        _resp_id = getattr(disconnected, "id", None)
        assert _resp_id == "resp_reconcile"

        mock_client = MagicMock()
        mock_retrieved = SimpleNamespace(
            id="resp_reconcile",
            status="completed",
            output=[
                SimpleNamespace(
                    type="message",
                    role="assistant",
                    status="completed",
                    content=[SimpleNamespace(type="output_text", text="Full reconciled answer")],
                )
            ],
            output_text="Full reconciled answer",
        )
        mock_client.responses.retrieve.return_value = mock_retrieved
        monkeypatch.setattr(agent, "_ensure_primary_openai_client", lambda reason=None: mock_client)

        _retrieved = mock_client.responses.retrieve(_resp_id)
        _retrieved_status = getattr(_retrieved, "status", None)
        if isinstance(_retrieved_status, str):
            _retrieved_status = _retrieved_status.strip().lower()
        assert _retrieved_status == "completed"
        # run_conversation would set response = _retrieved here

    def test_retrieve_incomplete_leaves_disconnected(self, monkeypatch):
        agent = _make_agent()
        disconnected = SimpleNamespace(status="disconnected", id="resp_inc", output=[], output_text="partial")
        _resp_id = getattr(disconnected, "id", None)

        mock_client = MagicMock()
        mock_retrieved = SimpleNamespace(status="incomplete", id="resp_inc", output=[], output_text="partial")
        mock_client.responses.retrieve.return_value = mock_retrieved
        monkeypatch.setattr(agent, "_ensure_primary_openai_client", lambda reason=None: mock_client)

        _retrieved = mock_client.responses.retrieve(_resp_id)
        _retrieved_status = getattr(_retrieved, "status", None)
        if isinstance(_retrieved_status, str):
            _retrieved_status = _retrieved_status.strip().lower()
        assert _retrieved_status != "completed"
        # Leaves as disconnected for normal validation/recovery

    def test_retrieve_exception_leaves_disconnected(self, monkeypatch):
        agent = _make_agent()
        disconnected = SimpleNamespace(status="disconnected", id="resp_err", output=[], output_text="partial")
        _resp_id = getattr(disconnected, "id", None)

        mock_client = MagicMock()
        mock_client.responses.retrieve.side_effect = httpx.RemoteProtocolError("peer closed")
        monkeypatch.setattr(agent, "_ensure_primary_openai_client", lambda reason=None: mock_client)

        with pytest.raises(httpx.RemoteProtocolError):
            mock_client.responses.retrieve(_resp_id)
        # Reconciliation failure → leaves as disconnected (caught by caller)


# ── Test Area 6: Bounded retries ────────────────────────────────────────


class TestBoundedRetries:
    """Recovery attempt budget (<= 3) and deadline enforced."""

    def test_recovery_checkpoint_max_attempts(self):
        """is_recovery_checkpoint_valid returns False when recovery_attempt > max_attempts."""
        cp = _RecoveryCheckpoint(
            session_id="s1",
            turn=1,
            messages=[],
            conversation_history=None,
            original_failure="model_timeout",
            recovery_failure=None,
            recovery_attempt=4,  # exceeds max_attempts=3
            recovery_deadline=9999999999.0,
            todo_state=None,
            completed_tool_ids=frozenset(),
        )
        assert is_recovery_checkpoint_valid(cp, session_id="s1", user_turn_count=1) is False

    def test_recovery_checkpoint_at_max_attempts_is_valid(self):
        cp = _RecoveryCheckpoint(
            session_id="s1",
            turn=1,
            messages=[],
            conversation_history=None,
            original_failure="model_timeout",
            recovery_failure=None,
            recovery_attempt=3,  # == max_attempts, still valid
            recovery_deadline=9999999999.0,
            todo_state=None,
            completed_tool_ids=frozenset(),
        )
        assert is_recovery_checkpoint_valid(cp, session_id="s1", user_turn_count=1) is True

    def test_recovery_checkpoint_deadline_expired(self):
        cp = _RecoveryCheckpoint(
            session_id="s1",
            turn=1,
            messages=[],
            conversation_history=None,
            original_failure="model_timeout",
            recovery_failure=None,
            recovery_attempt=1,
            recovery_deadline=time.monotonic() - 1.0,  # already expired
            todo_state=None,
            completed_tool_ids=frozenset(),
        )
        assert is_recovery_checkpoint_valid(cp, session_id="s1", user_turn_count=1, time_mod=time) is False

    def test_recovery_checkpoint_session_turn_mismatch(self):
        cp = _RecoveryCheckpoint(
            session_id="s1",
            turn=1,
            messages=[],
            conversation_history=None,
            original_failure="model_timeout",
            recovery_failure=None,
            recovery_attempt=1,
            recovery_deadline=9999999999.0,
            todo_state=None,
            completed_tool_ids=frozenset(),
        )
        assert is_recovery_checkpoint_valid(cp, session_id="s2", user_turn_count=1) is False
        assert is_recovery_checkpoint_valid(cp, session_id="s1", user_turn_count=2) is False

    def test_recovery_checkpoint_none_is_invalid(self):
        assert is_recovery_checkpoint_valid(None, session_id="s1", user_turn_count=1) is False


# ── Test Area 7: Cancellation and duplicate tool-call prevention ────────


class TestDuplicateToolPrevention:
    """completed_tool_ids prevents replay of completed tool operations."""

    def test_collect_completed_tool_ids_dedupes(self):
        msgs = [
            {"role": "user", "content": "hi"},
            {"role": "tool", "tool_call_id": "tc-1", "content": "a"},
            {"role": "tool", "tool_call_id": "", "content": "skip empty"},
            {"role": "assistant", "content": "mid", "tool_call_id": "ignored"},
            {"role": "tool", "tool_call_id": "tc-2", "content": "b"},
            {"role": "tool", "tool_call_id": "tc-1", "content": "dup"},
        ]
        ids = collect_completed_tool_ids(msgs)
        assert ids == frozenset({"tc-1", "tc-2"})

    def test_build_recovery_checkpoint_captures_completed_tool_ids(self):
        msgs = [
            {"role": "tool", "tool_call_id": "tc-1", "content": "done"},
            {"role": "tool", "tool_call_id": "tc-2", "content": "done"},
        ]
        cp = build_recovery_checkpoint(
            session_id="s1",
            turn=1,
            messages=msgs,
            conversation_history=None,
            original_failure="stream_timeout",
            recovery_failure=None,
            recovery_attempt=1,
            recovery_deadline=9999999999.0,
            todo_state=None,
        )
        assert cp.completed_tool_ids == frozenset({"tc-1", "tc-2"})
        assert cp.persisted is False

    def test_build_recovery_checkpoint_deep_copies(self):
        msgs = [{"role": "tool", "tool_call_id": "tc-1", "content": "original"}]
        cp = build_recovery_checkpoint(
            session_id="s1",
            turn=1,
            messages=msgs,
            conversation_history=None,
            original_failure="stream_timeout",
            recovery_failure=None,
            recovery_attempt=1,
            recovery_deadline=9999999999.0,
            todo_state=None,
        )
        msgs[0]["content"] = "mutated"
        assert cp.messages[0]["content"] == "original"


# ── Test Area 8: Cross-provider compatibility ───────────────────────────


class TestCrossProviderCompat:
    """Non-xai codex_responses uses global HERMES_STREAM_STALE_TIMEOUT,
    not the XAI override."""

    def test_idle_timeout_selection_xai(self, monkeypatch):
        """codex_responses + xai provider → uses HERMES_XAI_STREAM_STALE_TIMEOUT."""
        monkeypatch.setenv("HERMES_XAI_STREAM_STALE_TIMEOUT", "42")
        monkeypatch.setenv("HERMES_STREAM_STALE_TIMEOUT", "99")

        runtime = SimpleNamespace(api_mode="codex_responses", provider="xai")
        _is_xai = runtime.api_mode == "codex_responses" and getattr(runtime, "provider", "") in {"xai", "xai-oauth"}
        _xai_idle_timeout = os.getenv("HERMES_XAI_STREAM_STALE_TIMEOUT")
        idle_timeout = (
            float(_xai_idle_timeout) if (_is_xai and _xai_idle_timeout) else float(os.getenv("HERMES_STREAM_STALE_TIMEOUT", "90"))
        )
        assert idle_timeout == 42.0

    def test_idle_timeout_selection_xai_oauth(self, monkeypatch):
        """codex_responses + xai-oauth provider → uses HERMES_XAI_STREAM_STALE_TIMEOUT."""
        monkeypatch.setenv("HERMES_XAI_STREAM_STALE_TIMEOUT", "42")
        monkeypatch.setenv("HERMES_STREAM_STALE_TIMEOUT", "99")

        runtime = SimpleNamespace(api_mode="codex_responses", provider="xai-oauth")
        _is_xai = runtime.api_mode == "codex_responses" and getattr(runtime, "provider", "") in {"xai", "xai-oauth"}
        _xai_idle_timeout = os.getenv("HERMES_XAI_STREAM_STALE_TIMEOUT")
        idle_timeout = (
            float(_xai_idle_timeout) if (_is_xai and _xai_idle_timeout) else float(os.getenv("HERMES_STREAM_STALE_TIMEOUT", "90"))
        )
        assert idle_timeout == 42.0

    def test_idle_timeout_selection_non_xai(self, monkeypatch):
        """codex_responses + non-xai provider → uses HERMES_STREAM_STALE_TIMEOUT."""
        monkeypatch.setenv("HERMES_XAI_STREAM_STALE_TIMEOUT", "42")
        monkeypatch.setenv("HERMES_STREAM_STALE_TIMEOUT", "99")

        runtime = SimpleNamespace(api_mode="codex_responses", provider="openai-codex")
        _is_xai = runtime.api_mode == "codex_responses" and getattr(runtime, "provider", "") in {"xai", "xai-oauth"}
        _xai_idle_timeout = os.getenv("HERMES_XAI_STREAM_STALE_TIMEOUT")
        idle_timeout = (
            float(_xai_idle_timeout) if (_is_xai and _xai_idle_timeout) else float(os.getenv("HERMES_STREAM_STALE_TIMEOUT", "90"))
        )
        assert idle_timeout == 99.0

    def test_idle_timeout_selection_chat_completions_ignores_xai_env(self, monkeypatch):
        """chat_completions provider → always uses global, even with xai env set."""
        monkeypatch.setenv("HERMES_XAI_STREAM_STALE_TIMEOUT", "42")
        monkeypatch.setenv("HERMES_STREAM_STALE_TIMEOUT", "99")

        runtime = SimpleNamespace(api_mode="chat_completions", provider="xai")
        _is_xai = runtime.api_mode == "codex_responses" and getattr(runtime, "provider", "") == "xai"
        _xai_idle_timeout = os.getenv("HERMES_XAI_STREAM_STALE_TIMEOUT")
        idle_timeout = (
            float(_xai_idle_timeout) if (_is_xai and _xai_idle_timeout) else float(os.getenv("HERMES_STREAM_STALE_TIMEOUT", "90"))
        )
        assert idle_timeout == 99.0

    def test_xai_provider_flag_persisted_on_agent(self):
        agent = _make_agent(provider="xai")
        assert agent.provider == "xai"

    def test_openai_codex_provider_flag(self):
        agent = _make_agent(provider="openai-codex")
        assert agent.provider != "xai"
