"""Tests for topic-aware gateway progress updates."""

import importlib
import sys
import time
import types
from types import SimpleNamespace

import pytest

from gateway.config import Platform, PlatformConfig
from gateway.platforms.base import BasePlatformAdapter, SendResult
from gateway.session import SessionSource


class ProgressCaptureAdapter(BasePlatformAdapter):
    def __init__(self, platform=Platform.TELEGRAM):
        super().__init__(PlatformConfig(enabled=True, token="***"), platform)
        self.sent = []
        self.edits = []
        self.typing = []

    async def connect(self) -> bool:
        return True

    async def disconnect(self) -> None:
        return None

    async def send(self, chat_id, content, reply_to=None, metadata=None) -> SendResult:
        self.sent.append(
            {
                "chat_id": chat_id,
                "content": content,
                "reply_to": reply_to,
                "metadata": metadata,
            }
        )
        return SendResult(success=True, message_id="progress-1")

    async def edit_message(self, chat_id, message_id, content) -> SendResult:
        self.edits.append(
            {
                "chat_id": chat_id,
                "message_id": message_id,
                "content": content,
            }
        )
        return SendResult(success=True, message_id=message_id)

    async def send_typing(self, chat_id, metadata=None) -> None:
        self.typing.append({"chat_id": chat_id, "metadata": metadata})

    async def get_chat_info(self, chat_id: str):
        return {"id": chat_id}


class FakeAgent:
    def __init__(self, **kwargs):
        self.tool_progress_callback = kwargs.get("tool_progress_callback")
        self.tools = []

    def run_conversation(self, message, conversation_history=None, task_id=None, persist_user_message=None):
        self.tool_progress_callback("tool.started", "terminal", "pwd", {})
        time.sleep(0.35)
        self.tool_progress_callback("tool.started", "browser_navigate", "https://example.com", {})
        time.sleep(0.35)
        return {
            "final_response": "done",
            "messages": [],
            "api_calls": 1,
        }


class LongPreviewAgent:
    """Agent that emits a tool call with a very long preview string."""

    LONG_CMD = "cd /home/teknium/.hermes/hermes-agent/.worktrees/hermes-d8860339 && source .venv/bin/activate && python -m pytest tests/gateway/test_run_progress_topics.py -n0 -q"

    def __init__(self, **kwargs):
        self.tool_progress_callback = kwargs.get("tool_progress_callback")
        self.tools = []

    def run_conversation(self, message, conversation_history=None, task_id=None, persist_user_message=None):
        self.tool_progress_callback("tool.started", "terminal", self.LONG_CMD, {})
        time.sleep(0.35)
        return {
            "final_response": "done",
            "messages": [],
            "api_calls": 1,
        }


def _make_runner(adapter, *, show_reasoning: bool = False):
    gateway_run = importlib.import_module("gateway.run")
    GatewayRunner = gateway_run.GatewayRunner

    runner = object.__new__(GatewayRunner)
    runner.adapters = {adapter.platform: adapter}
    runner._session_model_overrides = {}
    runner._voice_mode = {}
    runner._prefill_messages = []
    runner._ephemeral_system_prompt = ""
    runner._reasoning_config = None
    runner._show_reasoning = show_reasoning
    runner._provider_routing = {}
    runner._fallback_model = None
    runner._session_db = None
    runner._running_agents = {}
    runner.hooks = SimpleNamespace(loaded_hooks=False)
    return runner


@pytest.mark.asyncio
async def test_run_agent_progress_stays_in_originating_topic(monkeypatch, tmp_path):
    monkeypatch.setenv("HERMES_TOOL_PROGRESS_MODE", "all")

    fake_dotenv = types.ModuleType("dotenv")
    fake_dotenv.load_dotenv = lambda *args, **kwargs: None
    monkeypatch.setitem(sys.modules, "dotenv", fake_dotenv)

    fake_run_agent = types.ModuleType("run_agent")
    fake_run_agent.AIAgent = FakeAgent
    monkeypatch.setitem(sys.modules, "run_agent", fake_run_agent)

    adapter = ProgressCaptureAdapter()
    runner = _make_runner(adapter)
    gateway_run = importlib.import_module("gateway.run")
    monkeypatch.setattr(gateway_run, "_hermes_home", tmp_path)
    monkeypatch.setattr(gateway_run, "_resolve_runtime_agent_kwargs", lambda: {"api_key": "fake"})
    source = SessionSource(
        platform=Platform.TELEGRAM,
        chat_id="-1001",
        chat_type="group",
        thread_id="17585",
    )

    result = await runner._run_agent(
        message="hello",
        context_prompt="",
        history=[],
        source=source,
        session_id="sess-1",
        session_key="agent:main:telegram:group:-1001:17585",
    )

    assert result["final_response"] == "done"
    assert adapter.sent, "expected at least one progress send"
    first = adapter.sent[0]
    assert first["chat_id"] == "-1001"
    assert first["reply_to"] is None
    assert first["metadata"] == {"thread_id": "17585"}
    # Emoji comes from the tool registry when discovered, else the progress
    # default — assert on stable content, not a skin/registry-dependent glyph.
    assert 'terminal: "pwd"' in first["content"]
    assert adapter.edits
    assert all(call["metadata"] == {"thread_id": "17585"} for call in adapter.typing)


@pytest.mark.asyncio
async def test_run_agent_progress_does_not_use_event_message_id_for_telegram_dm(monkeypatch, tmp_path):
    """Telegram DM progress must not reuse event message id as thread metadata."""
    monkeypatch.setenv("HERMES_TOOL_PROGRESS_MODE", "all")

    fake_dotenv = types.ModuleType("dotenv")
    fake_dotenv.load_dotenv = lambda *args, **kwargs: None
    monkeypatch.setitem(sys.modules, "dotenv", fake_dotenv)

    fake_run_agent = types.ModuleType("run_agent")
    fake_run_agent.AIAgent = FakeAgent
    monkeypatch.setitem(sys.modules, "run_agent", fake_run_agent)

    adapter = ProgressCaptureAdapter(platform=Platform.TELEGRAM)
    runner = _make_runner(adapter)
    gateway_run = importlib.import_module("gateway.run")
    monkeypatch.setattr(gateway_run, "_hermes_home", tmp_path)
    monkeypatch.setattr(gateway_run, "_resolve_runtime_agent_kwargs", lambda: {"api_key": "***"})

    source = SessionSource(
        platform=Platform.TELEGRAM,
        chat_id="12345",
        chat_type="dm",
        thread_id=None,
    )

    result = await runner._run_agent(
        message="hello",
        context_prompt="",
        history=[],
        source=source,
        session_id="sess-2",
        session_key="agent:main:telegram:dm:12345",
        event_message_id="777",
    )

    assert result["final_response"] == "done"
    assert adapter.sent
    assert adapter.sent[0]["metadata"] is None
    assert all(call["metadata"] is None for call in adapter.typing)


@pytest.mark.asyncio
async def test_run_agent_progress_uses_event_message_id_for_slack_dm(monkeypatch, tmp_path):
    """Slack DM progress should keep event ts fallback threading."""
    monkeypatch.setenv("HERMES_TOOL_PROGRESS_MODE", "all")

    fake_dotenv = types.ModuleType("dotenv")
    fake_dotenv.load_dotenv = lambda *args, **kwargs: None
    monkeypatch.setitem(sys.modules, "dotenv", fake_dotenv)

    fake_run_agent = types.ModuleType("run_agent")
    fake_run_agent.AIAgent = FakeAgent
    monkeypatch.setitem(sys.modules, "run_agent", fake_run_agent)

    adapter = ProgressCaptureAdapter(platform=Platform.SLACK)
    runner = _make_runner(adapter)
    gateway_run = importlib.import_module("gateway.run")
    monkeypatch.setattr(gateway_run, "_hermes_home", tmp_path)
    monkeypatch.setattr(gateway_run, "_resolve_runtime_agent_kwargs", lambda: {"api_key": "***"})

    source = SessionSource(
        platform=Platform.SLACK,
        chat_id="D123",
        chat_type="dm",
        thread_id=None,
    )

    result = await runner._run_agent(
        message="hello",
        context_prompt="",
        history=[],
        source=source,
        session_id="sess-3",
        session_key="agent:main:slack:dm:D123",
        event_message_id="1234567890.000001",
    )

    assert result["final_response"] == "done"
    assert adapter.sent
    assert adapter.sent[0]["metadata"] == {"thread_id": "1234567890.000001"}
    assert all(call["metadata"] == {"thread_id": "1234567890.000001"} for call in adapter.typing)


# ---------------------------------------------------------------------------
# Preview truncation tests (all/new mode respects tool_preview_length)
# ---------------------------------------------------------------------------


def _run_long_preview_helper(monkeypatch, tmp_path, preview_length=0):
    """Shared setup for long-preview truncation tests.

    Returns (adapter, result) after running the agent with LongPreviewAgent.
    ``preview_length`` controls display.tool_preview_length in the config file
    that _run_agent reads — so the gateway picks it up the same way production does.
    """
    import asyncio

    import yaml

    monkeypatch.setenv("HERMES_TOOL_PROGRESS_MODE", "all")

    fake_dotenv = types.ModuleType("dotenv")
    fake_dotenv.load_dotenv = lambda *args, **kwargs: None
    monkeypatch.setitem(sys.modules, "dotenv", fake_dotenv)

    fake_run_agent = types.ModuleType("run_agent")
    fake_run_agent.AIAgent = LongPreviewAgent
    monkeypatch.setitem(sys.modules, "run_agent", fake_run_agent)

    # Write config.yaml so _run_agent picks up tool_preview_length
    config = {"display": {"tool_preview_length": preview_length}}
    (tmp_path / "config.yaml").write_text(yaml.dump(config), encoding="utf-8")

    adapter = ProgressCaptureAdapter()
    runner = _make_runner(adapter)
    gateway_run = importlib.import_module("gateway.run")
    monkeypatch.setattr(gateway_run, "_hermes_home", tmp_path)
    monkeypatch.setattr(gateway_run, "_resolve_runtime_agent_kwargs", lambda: {"api_key": "***"})

    source = SessionSource(
        platform=Platform.TELEGRAM,
        chat_id="12345",
        chat_type="dm",
        thread_id=None,
    )

    result = asyncio.get_event_loop().run_until_complete(
        runner._run_agent(
            message="hello",
            context_prompt="",
            history=[],
            source=source,
            session_id="sess-trunc",
            session_key="agent:main:telegram:dm:12345",
        )
    )
    return adapter, result


def test_all_mode_default_truncation_40_chars(monkeypatch, tmp_path):
    """When tool_preview_length is 0 (default), all/new mode truncates to 40 chars."""
    adapter, result = _run_long_preview_helper(monkeypatch, tmp_path, preview_length=0)
    assert result["final_response"] == "done"
    assert adapter.sent
    content = adapter.sent[0]["content"]
    # The long command should be truncated — total preview <= 40 chars
    assert "..." in content
    # Extract the preview part between quotes
    import re

    match = re.search(r'"(.+)"', content)
    assert match, f"No quoted preview found in: {content}"
    preview_text = match.group(1)
    assert len(preview_text) <= 40, f"Preview too long ({len(preview_text)}): {preview_text}"


def test_all_mode_respects_custom_preview_length(monkeypatch, tmp_path):
    """When tool_preview_length is explicitly set (e.g. 120), all/new mode uses that."""
    adapter, result = _run_long_preview_helper(monkeypatch, tmp_path, preview_length=120)
    assert result["final_response"] == "done"
    assert adapter.sent
    content = adapter.sent[0]["content"]
    # With 120-char cap, the command (165 chars) should still be truncated but longer
    import re

    match = re.search(r'"(.+)"', content)
    assert match, f"No quoted preview found in: {content}"
    preview_text = match.group(1)
    # Should be longer than the 40-char default
    assert len(preview_text) > 40, f"Preview suspiciously short ({len(preview_text)}): {preview_text}"
    # But still capped at 120
    assert len(preview_text) <= 120, f"Preview too long ({len(preview_text)}): {preview_text}"


def test_all_mode_no_truncation_when_preview_fits(monkeypatch, tmp_path):
    """Short previews (under the cap) are not truncated."""
    # Set a generous cap — the LongPreviewAgent's command is ~165 chars
    adapter, result = _run_long_preview_helper(monkeypatch, tmp_path, preview_length=200)
    assert result["final_response"] == "done"
    assert adapter.sent
    content = adapter.sent[0]["content"]
    # With a 200-char cap, the 165-char command should NOT be truncated
    assert "..." not in content, f"Preview was truncated when it shouldn't be: {content}"


# ---------------------------------------------------------------------------
# C v1 — tool.completed + optional tool_gen / live reasoning progress
# ---------------------------------------------------------------------------


class LifecycleAgent:
    """Fires start/complete pairs and optional tool_gen / reasoning callbacks."""

    def __init__(self, **kwargs):
        self.tool_progress_callback = kwargs.get("tool_progress_callback")
        self.tool_gen_callback = None
        self.reasoning_callback = None
        self.tools = []

    def run_conversation(self, message, conversation_history=None, task_id=None, persist_user_message=None):
        # Gateway assigns these after construction; read at call time.
        if self.tool_gen_callback:
            self.tool_gen_callback("terminal")
            time.sleep(0.05)
        if self.reasoning_callback:
            # First burst below emit interval is buffered; second after sleep emits.
            self.reasoning_callback("Considering the shell environment.\n")
            time.sleep(1.55)
            self.reasoning_callback("Will run pwd next.")
            time.sleep(0.05)
        if self.tool_progress_callback:
            self.tool_progress_callback("tool.started", "terminal", "pwd", {})
            time.sleep(0.2)
            self.tool_progress_callback(
                "tool.completed",
                "terminal",
                None,
                None,
                duration=1.2,
                is_error=False,
            )
            time.sleep(0.2)
            self.tool_progress_callback("tool.started", "web_search", "python docs", {})
            time.sleep(0.2)
            self.tool_progress_callback(
                "tool.completed",
                "web_search",
                None,
                None,
                duration=0.4,
                is_error=True,
            )
            time.sleep(0.35)
            # Internal events must never appear in chat progress.
            self.tool_progress_callback("_thinking", "first line of thought")
            self.tool_progress_callback(
                "reasoning.available",
                "_thinking",
                "hidden reasoning blob",
                None,
            )
            time.sleep(0.2)
        return {
            "final_response": "done",
            "messages": [],
            "api_calls": 1,
        }


def _setup_lifecycle(monkeypatch, tmp_path, *, show_reasoning=False, streaming=False):
    monkeypatch.setenv("HERMES_TOOL_PROGRESS_MODE", "all")

    fake_dotenv = types.ModuleType("dotenv")
    fake_dotenv.load_dotenv = lambda *args, **kwargs: None
    monkeypatch.setitem(sys.modules, "dotenv", fake_dotenv)

    fake_run_agent = types.ModuleType("run_agent")
    fake_run_agent.AIAgent = LifecycleAgent
    monkeypatch.setitem(sys.modules, "run_agent", fake_run_agent)

    adapter = ProgressCaptureAdapter()
    runner = _make_runner(adapter, show_reasoning=show_reasoning)
    if streaming:
        from gateway.config import StreamingConfig

        runner.config = SimpleNamespace(streaming=StreamingConfig(enabled=True, transport="edit"))
    else:
        runner.config = SimpleNamespace(streaming=None)

    gateway_run = importlib.import_module("gateway.run")
    monkeypatch.setattr(gateway_run, "_hermes_home", tmp_path)
    monkeypatch.setattr(gateway_run, "_resolve_runtime_agent_kwargs", lambda: {"api_key": "fake"})
    source = SessionSource(
        platform=Platform.TELEGRAM,
        chat_id="12345",
        chat_type="dm",
        thread_id=None,
    )
    return adapter, runner, source


@pytest.mark.asyncio
async def test_tool_completed_renders_success_and_failure_lines(monkeypatch, tmp_path):
    """C v1: tool.completed is rendered into the progressive progress message."""
    adapter, runner, source = _setup_lifecycle(monkeypatch, tmp_path)

    result = await runner._run_agent(
        message="hello",
        context_prompt="",
        history=[],
        source=source,
        session_id="sess-completed",
        session_key="agent:main:telegram:dm:12345",
    )

    assert result["final_response"] == "done"
    # Final progress content is either the last edit or the initial send.
    all_content = [c["content"] for c in adapter.sent] + [c["content"] for c in adapter.edits]
    joined = "\n".join(all_content)
    assert "✅ terminal" in joined
    assert "❌ web_search" in joined
    assert "_thinking" not in joined
    assert "hidden reasoning" not in joined
    # tool_gen should stay dark when streaming is off
    assert "preparing terminal" not in joined


@pytest.mark.asyncio
async def test_tool_gen_renders_when_streaming_enabled(monkeypatch, tmp_path):
    """C v1: tool_gen_callback fires into progress only when streaming is on."""
    adapter, runner, source = _setup_lifecycle(monkeypatch, tmp_path, streaming=True)

    result = await runner._run_agent(
        message="hello",
        context_prompt="",
        history=[],
        source=source,
        session_id="sess-toolgen",
        session_key="agent:main:telegram:dm:12345",
    )

    assert result["final_response"] == "done"
    all_content = [c["content"] for c in adapter.sent] + [c["content"] for c in adapter.edits]
    joined = "\n".join(all_content)
    assert "preparing terminal" in joined
    assert "✅ terminal" in joined


@pytest.mark.asyncio
async def test_live_reasoning_snippet_when_show_reasoning(monkeypatch, tmp_path):
    """C v1: live reasoning_callback emits throttled 💭 lines when enabled."""
    adapter, runner, source = _setup_lifecycle(monkeypatch, tmp_path, show_reasoning=True, streaming=False)

    result = await runner._run_agent(
        message="hello",
        context_prompt="",
        history=[],
        source=source,
        session_id="sess-reason",
        session_key="agent:main:telegram:dm:12345",
    )

    assert result["final_response"] == "done"
    all_content = [c["content"] for c in adapter.sent] + [c["content"] for c in adapter.edits]
    joined = "\n".join(all_content)
    assert "💭" in joined
    assert "Will run pwd next" in joined or "Considering the shell" in joined


class ShortReasoningAgent:
    """Emits a single short reasoning delta that never hits the 1.5s throttle."""

    def __init__(self, **kwargs):
        self.tool_progress_callback = kwargs.get("tool_progress_callback")
        self.tool_gen_callback = None
        self.reasoning_callback = None
        self.tools = []

    def run_conversation(self, message, conversation_history=None, task_id=None, persist_user_message=None):
        if self.reasoning_callback:
            # No sleep — C v1.1 force-flush at end of turn must still surface this.
            self.reasoning_callback("Final unthrottled thought.")
        if self.tool_progress_callback:
            self.tool_progress_callback("tool.started", "terminal", "echo ok", {})
            time.sleep(0.25)
            self.tool_progress_callback(
                "tool.completed",
                "terminal",
                None,
                None,
                duration=0.1,
                is_error=False,
            )
            time.sleep(0.25)
        return {"final_response": "done", "messages": [], "api_calls": 1}


class MatrixAgent:
    """Configurable event matrix for progress/streaming/reasoning gating."""

    last_wired = {}

    def __init__(self, **kwargs):
        self.tool_progress_callback = kwargs.get("tool_progress_callback")
        self.tool_gen_callback = None
        self.reasoning_callback = None
        self.tools = []

    def run_conversation(self, message, conversation_history=None, task_id=None, persist_user_message=None):
        # Capture after gateway assigns per-turn callbacks (post-construction).
        MatrixAgent.last_wired = {
            "tool_progress": self.tool_progress_callback is not None,
            "tool_gen": self.tool_gen_callback is not None,
            "reasoning": self.reasoning_callback is not None,
        }
        if self.tool_gen_callback:
            self.tool_gen_callback("read_file")
        if self.reasoning_callback:
            self.reasoning_callback("matrix reasoning line")
        if self.tool_progress_callback:
            self.tool_progress_callback("tool.started", "read_file", "a.py", {})
            time.sleep(0.2)
            self.tool_progress_callback(
                "tool.completed",
                "read_file",
                None,
                None,
                duration=0.2,
                is_error=False,
            )
            time.sleep(0.3)
        return {
            "final_response": "done",
            "messages": [],
            "api_calls": 1,
        }


def _setup_agent(
    monkeypatch,
    tmp_path,
    agent_cls,
    *,
    progress_mode="all",
    show_reasoning=False,
    streaming=False,
    platform=Platform.TELEGRAM,
    chat_id="12345",
):
    if progress_mode is False or progress_mode == "off":
        monkeypatch.setenv("HERMES_TOOL_PROGRESS_MODE", "off")
    else:
        monkeypatch.setenv("HERMES_TOOL_PROGRESS_MODE", str(progress_mode))

    fake_dotenv = types.ModuleType("dotenv")
    fake_dotenv.load_dotenv = lambda *args, **kwargs: None
    monkeypatch.setitem(sys.modules, "dotenv", fake_dotenv)

    fake_run_agent = types.ModuleType("run_agent")
    fake_run_agent.AIAgent = agent_cls
    monkeypatch.setitem(sys.modules, "run_agent", fake_run_agent)

    # Write display.tool_progress into config so _run_agent path matches prod.
    import yaml

    cfg = {"display": {"tool_progress": progress_mode if progress_mode is not False else "off"}}
    if show_reasoning:
        cfg["display"]["show_reasoning"] = True
    (tmp_path / "config.yaml").write_text(yaml.dump(cfg), encoding="utf-8")

    adapter = ProgressCaptureAdapter(platform=platform)
    runner = _make_runner(adapter, show_reasoning=show_reasoning)
    if streaming:
        from gateway.config import StreamingConfig

        runner.config = SimpleNamespace(streaming=StreamingConfig(enabled=True, transport="edit"))
    else:
        runner.config = SimpleNamespace(streaming=None)

    gateway_run = importlib.import_module("gateway.run")
    monkeypatch.setattr(gateway_run, "_hermes_home", tmp_path)
    monkeypatch.setattr(gateway_run, "_resolve_runtime_agent_kwargs", lambda: {"api_key": "fake"})
    source = SessionSource(
        platform=platform,
        chat_id=chat_id,
        chat_type="dm",
        thread_id=None,
    )
    return adapter, runner, source


def _joined_progress(adapter) -> str:
    return "\n".join([c["content"] for c in adapter.sent] + [c["content"] for c in adapter.edits])


@pytest.mark.asyncio
async def test_reasoning_final_flush_without_throttle_wait(monkeypatch, tmp_path):
    """C v1.1: final unthrottled reasoning fragment is force-flushed after the turn."""
    adapter, runner, source = _setup_agent(
        monkeypatch,
        tmp_path,
        ShortReasoningAgent,
        progress_mode="all",
        show_reasoning=True,
        streaming=False,
    )
    result = await runner._run_agent(
        message="hello",
        context_prompt="",
        history=[],
        source=source,
        session_id="sess-flush",
        session_key="agent:main:telegram:dm:12345",
    )
    assert result["final_response"] == "done"
    joined = _joined_progress(adapter)
    assert "💭" in joined
    assert "Final unthrottled thought" in joined


@pytest.mark.asyncio
async def test_tool_progress_off_suppresses_all_progress_surfaces(monkeypatch, tmp_path):
    """tool_progress=off disables started/completed/tool_gen/live reasoning."""
    adapter, runner, source = _setup_agent(
        monkeypatch,
        tmp_path,
        MatrixAgent,
        progress_mode="off",
        show_reasoning=True,
        streaming=True,
    )
    result = await runner._run_agent(
        message="hello",
        context_prompt="",
        history=[],
        source=source,
        session_id="sess-off",
        session_key="agent:main:telegram:dm:12345",
    )
    assert result["final_response"] == "done"
    assert adapter.sent == []
    assert adapter.edits == []
    # Reasoning/tool_gen must not be wired when there is no progress queue.
    assert MatrixAgent.last_wired.get("reasoning") is False
    assert MatrixAgent.last_wired.get("tool_gen") is False


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "progress_mode,streaming,show_reasoning,expect_started,expect_completed,expect_tool_gen,expect_reason_live",
    [
        ("all", False, False, True, True, False, False),
        ("all", True, False, True, True, True, False),
        ("all", False, True, True, True, False, True),
        ("all", True, True, True, True, True, True),
        ("new", False, False, True, True, False, False),
        ("verbose", False, False, True, True, False, False),
        ("off", True, True, False, False, False, False),
    ],
)
async def test_config_matrix_gating(
    monkeypatch,
    tmp_path,
    progress_mode,
    streaming,
    show_reasoning,
    expect_started,
    expect_completed,
    expect_tool_gen,
    expect_reason_live,
):
    """C v1.1B: progressive surface gating across known config combinations."""
    adapter, runner, source = _setup_agent(
        monkeypatch,
        tmp_path,
        MatrixAgent,
        progress_mode=progress_mode,
        show_reasoning=show_reasoning,
        streaming=streaming,
    )
    result = await runner._run_agent(
        message="hello",
        context_prompt="",
        history=[],
        source=source,
        session_id=f"sess-{progress_mode}-{streaming}-{show_reasoning}",
        session_key="agent:main:telegram:dm:12345",
    )
    assert result["final_response"] == "done"
    joined = _joined_progress(adapter)
    if expect_started:
        assert "read_file" in joined
    else:
        assert joined == ""
    if expect_completed:
        assert "✅ read_file" in joined
    if expect_tool_gen:
        assert "preparing read_file" in joined
    else:
        assert "preparing read_file" not in joined
    if expect_reason_live:
        # force-flush should land the matrix reasoning line even without sleep
        assert "💭" in joined
        assert "matrix reasoning" in joined
    else:
        assert "matrix reasoning" not in joined


@pytest.mark.asyncio
async def test_parallel_tool_completions_are_independent(monkeypatch, tmp_path):
    """Multiple completed events with distinct names/durations all render."""

    class ParallelCompleteAgent:
        def __init__(self, **kwargs):
            self.tool_progress_callback = kwargs.get("tool_progress_callback")
            self.tool_gen_callback = None
            self.reasoning_callback = None
            self.tools = []

        def run_conversation(self, message, conversation_history=None, task_id=None, persist_user_message=None):
            cb = self.tool_progress_callback
            if not cb:
                return {"final_response": "done", "messages": [], "api_calls": 1}
            # Simulate concurrent-complete batch (same order tool_executor post-loop uses).
            for name, dur, err in (
                ("web_search", 0.3, False),
                ("web_extract", 1.1, False),
                ("read_file", 0.05, True),
            ):
                cb("tool.started", name, name, {})
                cb("tool.completed", name, None, None, duration=dur, is_error=err)
            time.sleep(0.4)
            return {"final_response": "done", "messages": [], "api_calls": 1}

    adapter, runner, source = _setup_agent(monkeypatch, tmp_path, ParallelCompleteAgent, progress_mode="all")
    result = await runner._run_agent(
        message="hello",
        context_prompt="",
        history=[],
        source=source,
        session_id="sess-parallel",
        session_key="agent:main:telegram:dm:12345",
    )
    assert result["final_response"] == "done"
    joined = _joined_progress(adapter)
    assert "✅ web_search" in joined
    assert "✅ web_extract" in joined
    assert "❌ read_file" in joined


# ---------------------------------------------------------------------------
# C v1.2 — Telegram isolation of enhanced agentic progress
# ---------------------------------------------------------------------------


class IsolationAgent:
    """Fires started + completed + optional tool_gen/reasoning for platform gates."""

    last_wired = {}

    def __init__(self, **kwargs):
        self.tool_progress_callback = kwargs.get("tool_progress_callback")
        self.tool_gen_callback = None
        self.reasoning_callback = None
        self.tools = []

    def run_conversation(self, message, conversation_history=None, task_id=None, persist_user_message=None):
        IsolationAgent.last_wired = {
            "tool_gen": self.tool_gen_callback is not None,
            "reasoning": self.reasoning_callback is not None,
        }
        if self.tool_gen_callback:
            self.tool_gen_callback("terminal")
        if self.reasoning_callback:
            self.reasoning_callback("isolation reasoning fragment")
        if self.tool_progress_callback:
            self.tool_progress_callback("tool.started", "terminal", "pwd", {})
            time.sleep(0.2)
            self.tool_progress_callback(
                "tool.completed",
                "terminal",
                None,
                None,
                duration=0.5,
                is_error=False,
            )
            time.sleep(0.35)
        return {"final_response": "done", "messages": [], "api_calls": 1}


@pytest.mark.asyncio
async def test_telegram_still_receives_enhanced_progress(monkeypatch, tmp_path):
    """C v1.2: Telegram keeps completed + tool_gen + live reasoning when gated on."""
    adapter, runner, source = _setup_agent(
        monkeypatch,
        tmp_path,
        IsolationAgent,
        progress_mode="all",
        show_reasoning=True,
        streaming=True,
        platform=Platform.TELEGRAM,
    )
    result = await runner._run_agent(
        message="hello",
        context_prompt="",
        history=[],
        source=source,
        session_id="sess-tg-iso",
        session_key="agent:main:telegram:dm:12345",
    )
    assert result["final_response"] == "done"
    joined = _joined_progress(adapter)
    assert 'terminal: "pwd"' in joined or "terminal" in joined
    assert "✅ terminal" in joined
    assert "preparing terminal" in joined
    assert "💭" in joined
    assert IsolationAgent.last_wired["tool_gen"] is True
    assert IsolationAgent.last_wired["reasoning"] is True


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "platform,chat_id",
    [
        (Platform.DISCORD, "D999"),
        (Platform.SLACK, "C999"),
        (Platform.WHATSAPP, "15551234567"),
        (Platform.SIGNAL, "+15551234567"),
    ],
)
async def test_non_telegram_keeps_pre_c_v1_started_only_progress(monkeypatch, tmp_path, platform, chat_id):
    """C v1.2: non-Telegram platforms retain started progress, not completed/tool_gen/💭."""
    adapter, runner, source = _setup_agent(
        monkeypatch,
        tmp_path,
        IsolationAgent,
        progress_mode="all",
        show_reasoning=True,
        streaming=True,
        platform=platform,
        chat_id=chat_id,
    )
    result = await runner._run_agent(
        message="hello",
        context_prompt="",
        history=[],
        source=source,
        session_id=f"sess-{platform.value}-iso",
        session_key=f"agent:main:{platform.value}:dm:{chat_id}",
    )
    assert result["final_response"] == "done"
    joined = _joined_progress(adapter)
    # Pre-C v1 started line still present when tool_progress=all
    assert "terminal" in joined
    assert 'terminal: "pwd"' in joined or "terminal..." in joined or "pwd" in joined
    # Enhanced C v1 surfaces must NOT leak
    assert "✅ terminal" not in joined
    assert "preparing terminal" not in joined
    assert "💭" not in joined
    assert IsolationAgent.last_wired["tool_gen"] is False
    assert IsolationAgent.last_wired["reasoning"] is False


@pytest.mark.asyncio
async def test_non_telegram_streaming_still_delivers_final_response(monkeypatch, tmp_path):
    """C v1.2 isolation must not break assistant final delivery on Discord."""
    adapter, runner, source = _setup_agent(
        monkeypatch,
        tmp_path,
        IsolationAgent,
        progress_mode="all",
        show_reasoning=False,
        streaming=False,
        platform=Platform.DISCORD,
        chat_id="D100",
    )
    result = await runner._run_agent(
        message="hello",
        context_prompt="",
        history=[],
        source=source,
        session_id="sess-discord-final",
        session_key="agent:main:discord:dm:D100",
    )
    assert result["final_response"] == "done"
    # Started progress still works; completed suppressed
    joined = _joined_progress(adapter)
    assert "terminal" in joined
    assert "✅" not in joined
