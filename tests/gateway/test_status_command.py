"""Tests for gateway /status behavior and token persistence."""

from datetime import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from gateway.config import GatewayConfig, Platform, PlatformConfig
from gateway.platforms.base import MessageEvent
from gateway.session import SessionEntry, SessionSource, build_session_key


def _make_source() -> SessionSource:
    return SessionSource(
        platform=Platform.TELEGRAM,
        user_id="u1",
        chat_id="c1",
        user_name="tester",
        chat_type="dm",
    )


def _make_event(text: str) -> MessageEvent:
    return MessageEvent(
        text=text,
        source=_make_source(),
        message_id="m1",
    )


def _make_runner(session_entry: SessionEntry):
    from gateway.run import GatewayRunner

    runner = object.__new__(GatewayRunner)
    runner.config = GatewayConfig(platforms={Platform.TELEGRAM: PlatformConfig(enabled=True, token="***")})
    adapter = MagicMock()
    adapter.send = AsyncMock()
    runner.adapters = {Platform.TELEGRAM: adapter}
    runner._voice_mode = {}
    runner.hooks = SimpleNamespace(emit=AsyncMock(), loaded_hooks=False)
    runner.session_store = MagicMock()
    runner.session_store.get_or_create_session.return_value = session_entry
    runner.session_store.load_transcript.return_value = []
    runner.session_store.has_any_sessions.return_value = True
    runner.session_store.append_to_transcript = MagicMock()
    runner.session_store.rewrite_transcript = MagicMock()
    runner.session_store.update_session = MagicMock()
    runner._running_agents = {}
    runner._running_agents_ts = {}
    runner._task_runtime = {}
    runner._pending_messages = {}
    runner._pending_approvals = {}
    runner._session_db = MagicMock()
    runner._session_db.get_session_title.return_value = None
    runner._reasoning_config = None
    runner._provider_routing = {}
    runner._fallback_model = None
    runner._show_reasoning = False
    runner._is_user_authorized = lambda _source: True
    runner._set_session_env = lambda _context: None
    runner._should_send_voice_reply = lambda *_args, **_kwargs: False
    runner._send_voice_reply = AsyncMock()
    runner._capture_gateway_honcho_if_configured = lambda *args, **kwargs: None
    runner._emit_gateway_run_progress = AsyncMock()
    return runner


@pytest.mark.asyncio
async def test_status_command_reports_running_agent_without_interrupt(monkeypatch):
    session_entry = SessionEntry(
        session_key=build_session_key(_make_source()),
        session_id="sess-1",
        created_at=datetime.now(),
        updated_at=datetime.now(),
        platform=Platform.TELEGRAM,
        chat_type="dm",
        total_tokens=321,
    )
    runner = _make_runner(session_entry)
    running_agent = MagicMock()
    running_agent.get_activity_summary.return_value = {
        "last_activity_desc": "waiting for provider response (streaming)",
        "current_tool": None,
        "api_call_count": 1,
        "max_iterations": 90,
    }
    runner._running_agents[build_session_key(_make_source())] = running_agent

    result = await runner._handle_message(_make_event("/status"))

    assert "🟢 **Working**" in result
    assert "**Task:** Current session task" in result
    assert "**Session:** `sess-1`" in result
    assert "**Tokens:** 321" in result
    assert "**Phase:** Thinking" in result
    assert "**Current action:** Waiting for the model response" in result
    running_agent.interrupt.assert_not_called()
    assert runner._pending_messages == {}


@pytest.mark.asyncio
async def test_status_command_includes_session_title_when_present():
    session_entry = SessionEntry(
        session_key=build_session_key(_make_source()),
        session_id="sess-1",
        created_at=datetime.now(),
        updated_at=datetime.now(),
        platform=Platform.TELEGRAM,
        chat_type="dm",
        total_tokens=321,
    )
    runner = _make_runner(session_entry)
    runner._session_db.get_session_title.return_value = "My titled session"

    result = await runner._handle_message(_make_event("/status"))

    assert "**Session:** `sess-1`" in result
    assert "**Task:** My titled session" in result


@pytest.mark.asyncio
async def test_status_full_includes_activity_counter_tool_and_recent_events():
    session_entry = SessionEntry(
        session_key=build_session_key(_make_source()),
        session_id="sess-1",
        created_at=datetime.now(),
        updated_at=datetime.now(),
        platform=Platform.TELEGRAM,
        chat_type="dm",
        total_tokens=321,
    )
    runner = _make_runner(session_entry)
    key = session_entry.session_key
    running_agent = MagicMock()
    running_agent.get_activity_summary.return_value = {
        "last_activity_desc": "executing tool: web_search",
        "seconds_since_activity": 1.0,
        "current_tool": "web_search",
        "api_call_count": 6,
        "max_iterations": 90,
    }
    runner._running_agents[key] = running_agent
    runner._record_task_runtime(
        key,
        state="working",
        phase="Using tools",
        action="Running web search",
        tool="web_search",
        event="Started web search",
        reset=True,
    )

    result = await runner._handle_message(_make_event("/status full"))

    assert "**API iteration:** 6/90 (activity counter)" in result
    assert "**Current tool:** `web_search`" in result
    assert "**Recent activity:**" in result
    assert "Started web search" in result
    assert "**Created:**" in result


@pytest.mark.asyncio
async def test_status_reports_pending_agent_as_starting():
    from gateway.run import _AGENT_PENDING_SENTINEL

    session_entry = SessionEntry(
        session_key=build_session_key(_make_source()),
        session_id="sess-1",
        created_at=datetime.now(),
        updated_at=datetime.now(),
        platform=Platform.TELEGRAM,
        chat_type="dm",
    )
    runner = _make_runner(session_entry)
    runner._running_agents[session_entry.session_key] = _AGENT_PENDING_SENTINEL

    result = await runner._handle_message(_make_event("/status"))

    assert "🟡 **Starting**" in result
    assert "**Current action:** Preparing the agent" in result


@pytest.mark.asyncio
async def test_status_reports_user_approval_blocker():
    session_entry = SessionEntry(
        session_key=build_session_key(_make_source()),
        session_id="sess-1",
        created_at=datetime.now(),
        updated_at=datetime.now(),
        platform=Platform.TELEGRAM,
        chat_type="dm",
    )
    runner = _make_runner(session_entry)
    key = session_entry.session_key
    runner._running_agents[key] = MagicMock()
    runner._record_task_runtime(
        key,
        state="waiting",
        phase="Waiting",
        action="Waiting for command approval",
        blocker="Your approval is required",
        reset=True,
    )

    result = await runner._handle_message(_make_event("/status"))

    assert "🟠 **Waiting for you**" in result
    assert "**Blocker:** Your approval is required" in result


@pytest.mark.asyncio
async def test_handle_message_persists_agent_token_counts(monkeypatch):
    import gateway.run as gateway_run

    session_entry = SessionEntry(
        session_key=build_session_key(_make_source()),
        session_id="sess-1",
        created_at=datetime.now(),
        updated_at=datetime.now(),
        platform=Platform.TELEGRAM,
        chat_type="dm",
    )
    runner = _make_runner(session_entry)
    runner.session_store.load_transcript.return_value = [{"role": "user", "content": "earlier"}]
    runner._run_agent = AsyncMock(
        return_value={
            "final_response": "ok",
            "messages": [],
            "tools": [],
            "history_offset": 0,
            "last_prompt_tokens": 80,
            "input_tokens": 120,
            "output_tokens": 45,
            "model": "openai/test-model",
        }
    )

    monkeypatch.setattr(gateway_run, "_resolve_runtime_agent_kwargs", lambda: {"api_key": "***"})
    monkeypatch.setattr(
        "agent.model_metadata.get_model_context_length",
        lambda *_args, **_kwargs: 100000,
    )

    result = await runner._handle_message(_make_event("hello"))

    assert result == "ok"
    runner.session_store.update_session.assert_called_once_with(
        session_entry.session_key, input_tokens=120, output_tokens=45, last_prompt_tokens=80, model="openai/test-model"
    )


@pytest.mark.asyncio
async def test_status_command_bypasses_active_session_guard():
    """When an agent is running, /status must be dispatched immediately via
    base.handle_message — not queued or treated as an interrupt (#5046)."""
    import asyncio
    from gateway.platforms.base import BasePlatformAdapter, MessageEvent, MessageType
    from gateway.session import build_session_key
    from gateway.config import Platform, PlatformConfig

    source = _make_source()
    session_key = build_session_key(source)

    handler_called_with = []

    async def fake_handler(event):
        handler_called_with.append(event)
        return "📊 **Hermes Gateway Status**\n🟢 **Working**"

    # Concrete subclass to avoid abstract method errors
    class _ConcreteAdapter(BasePlatformAdapter):
        platform = Platform.TELEGRAM

        async def connect(self):
            pass

        async def disconnect(self):
            pass

        async def send(self, chat_id, content, **kwargs):
            pass

        async def get_chat_info(self, chat_id):
            return {}

    platform_config = PlatformConfig(enabled=True, token="***")
    adapter = _ConcreteAdapter(platform_config, Platform.TELEGRAM)
    adapter.set_message_handler(fake_handler)

    sent = []

    async def fake_send_with_retry(chat_id, content, reply_to=None, metadata=None):
        sent.append(content)

    adapter._send_with_retry = fake_send_with_retry

    # Simulate an active session
    interrupt_event = asyncio.Event()
    adapter._active_sessions[session_key] = interrupt_event

    event = MessageEvent(
        text="/status",
        source=source,
        message_id="m1",
        message_type=MessageType.COMMAND,
    )
    await adapter.handle_message(event)

    assert handler_called_with, "/status handler was never called (event was queued or dropped)"
    assert sent, "/status response was never sent"
    assert "Working" in sent[0]
    assert not interrupt_event.is_set(), "/status incorrectly triggered an agent interrupt"
    assert session_key not in adapter._pending_messages, "/status was incorrectly queued"


@pytest.mark.asyncio
async def test_full_status_uses_turn_title_and_model_attempt(monkeypatch):
    from gateway import run

    session_entry = SessionEntry(
        session_key=build_session_key(_make_source()),
        session_id="sess-1",
        created_at=datetime.now(),
        updated_at=datetime.now(),
        platform=Platform.TELEGRAM,
        chat_type="dm",
    )
    runner = _make_runner(session_entry)
    runner._session_db.get_session_title.return_value = "Old session title"
    runner._record_task_runtime(session_entry.session_key)["title"] = "Current request"
    runner._running_agents[session_entry.session_key] = SimpleNamespace(
        get_activity_summary=lambda: {
            "last_activity_desc": "waiting for provider response (streaming)",
            "model_wait": {"deadline": 120, "attempt": 2, "request_id": "request-42", "response_id": "resp-99"},
            "model_input_estimate": 176_000,
        },
    )
    monkeypatch.setattr(run.time, "monotonic", lambda: 100)
    status = await runner._handle_status_command(_make_event("/status full"))

    assert "**Task:** Current request" in status
    assert "**Model attempt:** 2" in status
    assert "**Model deadline:** 20s remaining" in status
    assert "**Provider request ID:** request-42" in status
    assert "**Provider response ID:** resp-99" in status
    assert "**Estimated current input:** 176,000 tokens" in status
