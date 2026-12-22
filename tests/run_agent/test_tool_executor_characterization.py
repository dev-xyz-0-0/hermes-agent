"""Characterization tests for tool execution and parallelism (Phase 5.0)."""

import json
from types import SimpleNamespace
from unittest.mock import MagicMock

import run_agent
from run_agent import (
    AIAgent,
    _extract_parallel_scope_path,
    _is_destructive_command,
    _paths_overlap,
    _should_parallelize_tool_batch,
)


def _tc(name: str, args: dict | str, tc_id: str = "call_1"):
    raw_args = args if isinstance(args, str) else json.dumps(args)
    return SimpleNamespace(id=tc_id, function=SimpleNamespace(name=name, arguments=raw_args))


def _make_bare_agent():
    agent = AIAgent.__new__(AIAgent)
    agent._todo_store = None
    agent._session_db = None
    agent.session_id = "sess_p5"
    agent._memory_store = None
    agent._memory_manager = None
    agent.clarify_callback = None
    agent.valid_tool_names = ["read_file", "write_file", "terminal"]
    agent._executing_tools = False
    agent._interrupt_requested = False
    agent.quiet_mode = True
    agent.tool_delay = 0.0
    agent.log_prefix = ""
    agent.tool_start_callback = None
    agent.tool_complete_callback = None
    agent.tool_progress_callback = None
    agent.step_callback = None
    agent.iteration_budget = run_agent.IterationBudget(10)
    agent._print_fn = None
    agent.verbose_logging = False
    agent.log_prefix_chars = 100
    agent._checkpoint_mgr = SimpleNamespace(enabled=False)
    agent._subdirectory_hints = SimpleNamespace(check_tool_call=lambda *a, **kw: None)
    agent._budget_pressure_enabled = False
    agent.max_iterations = 10
    agent._vprint = lambda *a, **kw: None
    return agent


class TestSafetyAndSchedulingCharacterization:
    def test_is_destructive_command(self):
        assert _is_destructive_command("") is False
        assert _is_destructive_command("ls -la") is False
        assert _is_destructive_command("rm -rf /tmp/x") is True
        assert _is_destructive_command("git reset --hard") is True
        assert _is_destructive_command("echo hi > out.txt") is True
        assert _is_destructive_command("echo hi >> out.txt") is False

    def test_extract_parallel_scope_path_and_overlap(self, tmp_path):
        assert _extract_parallel_scope_path("terminal", {"path": "/tmp/a"}) is None
        assert _extract_parallel_scope_path("read_file", {"path": "   "}) is None
        p1 = _extract_parallel_scope_path("read_file", {"path": str(tmp_path / "a.txt")})
        p2 = _extract_parallel_scope_path("write_file", {"path": str(tmp_path / "b.txt")})
        p_dir = _extract_parallel_scope_path("read_file", {"path": str(tmp_path)})
        assert p1 is not None and p2 is not None and p_dir is not None
        assert _paths_overlap(p1, p2) is False
        assert _paths_overlap(p1, p1) is True
        assert _paths_overlap(p_dir, p1) is True

    def test_should_parallelize_tool_batch(self, tmp_path):
        assert _should_parallelize_tool_batch([]) is False
        assert _should_parallelize_tool_batch([_tc("read_file", {"path": str(tmp_path / "a")})]) is False
        assert (
            _should_parallelize_tool_batch(
                [
                    _tc("read_file", {"path": str(tmp_path / "a")}),
                    _tc("read_file", {"path": str(tmp_path / "b")}),
                ]
            )
            is True
        )
        assert (
            _should_parallelize_tool_batch(
                [
                    _tc("read_file", {"path": str(tmp_path / "a")}),
                    _tc("write_file", {"path": str(tmp_path / "a")}),
                ]
            )
            is False
        )
        assert (
            _should_parallelize_tool_batch(
                [
                    _tc("read_file", {"path": str(tmp_path / "a")}),
                    _tc("clarify", {"question": "q"}),
                ]
            )
            is False
        )
        assert (
            _should_parallelize_tool_batch(
                [
                    _tc("web_search", {"query": "x"}),
                    _tc("unknown_tool", {}),
                ]
            )
            is False
        )
        assert (
            _should_parallelize_tool_batch(
                [
                    _tc("web_search", "{bad json"),
                    _tc("web_search", {"query": "y"}),
                ]
            )
            is False
        )


class TestInvokeToolAndMemoryNotificationCharacterization:
    def test_invoke_tool_uses_patched_handle_function_call(self, monkeypatch):
        agent = _make_bare_agent()
        calls = []

        def fake_handle(name, args, task_id, **kwargs):
            calls.append((name, args, task_id, kwargs))
            return json.dumps({"ok": True})

        monkeypatch.setattr(run_agent, "handle_function_call", fake_handle)
        res = agent._invoke_tool("web_search", {"query": "hi"}, "task_1", tool_call_id="c1")
        assert json.loads(res) == {"ok": True}
        assert calls[0][0] == "web_search"
        assert calls[0][3]["tool_call_id"] == "c1"
        assert calls[0][3]["session_id"] == "sess_p5"

    def test_notify_memory_provider_of_write_success_and_error(self):
        agent = _make_bare_agent()
        mgr = MagicMock()
        agent._memory_manager = mgr

        agent._notify_memory_provider_of_write(
            {"action": "add", "target": "memory", "content": "fact"},
            json.dumps({"success": True}),
        )
        mgr.on_memory_write.assert_called_once_with("add", "memory", "fact", metadata={})

        mgr.reset_mock()
        agent._notify_memory_provider_of_write(
            {"action": "add", "target": "memory", "content": "fact"},
            json.dumps({"success": False}),
        )
        mgr.on_memory_write.assert_not_called()

        mgr.on_memory_write.side_effect = RuntimeError("provider down")
        # Must swallow exception
        agent._notify_memory_provider_of_write(
            {"action": "remove", "target": "user", "old_text": "old"},
            json.dumps({"success": True}),
        )


class TestBatchExecutionCharacterization:
    def test_execute_tool_calls_sequential_order_and_interrupt(self, monkeypatch):
        agent = _make_bare_agent()
        seen = []

        def fake_handle(name, args, task_id, **kwargs):
            seen.append(name)
            if name == "first":
                agent._interrupt_requested = True
            return json.dumps({"tool": name})

        monkeypatch.setattr(run_agent, "handle_function_call", fake_handle)
        msg = SimpleNamespace(
            tool_calls=[
                _tc("first", {}, "c1"),
                _tc("second", {}, "c2"),
            ]
        )
        messages = []
        agent._execute_tool_calls_sequential(msg, messages, "task_1")
        assert seen == ["first"]
        assert len(messages) == 2
        assert messages[0]["tool_call_id"] == "c1"
        assert messages[0]["role"] == "tool"
        assert messages[1]["tool_call_id"] == "c2"
        assert "skipped" in messages[1]["content"].lower()

    def test_execute_tool_calls_concurrent_preserves_order_on_out_of_order_completion(self, monkeypatch):
        import threading

        agent = _make_bare_agent()
        first_started = threading.Event()
        release_first = threading.Event()

        def fake_invoke(name, args, task_id, tool_call_id=None):
            if tool_call_id == "c1":
                first_started.set()
                release_first.wait(timeout=2.0)
                return json.dumps({"id": "c1"})
            first_started.wait(timeout=2.0)
            release_first.set()
            return json.dumps({"id": "c2"})

        monkeypatch.setattr(agent, "_invoke_tool", fake_invoke)
        msg = SimpleNamespace(
            tool_calls=[
                _tc("read_file", {"path": "/tmp/a"}, "c1"),
                _tc("read_file", {"path": "/tmp/b"}, "c2"),
            ]
        )
        messages = []
        agent._execute_tool_calls_concurrent(msg, messages, "task_1")
        assert [m["tool_call_id"] for m in messages] == ["c1", "c2"]
        assert [json.loads(m["content"])["id"] for m in messages] == ["c1", "c2"]

    def test_execute_tool_calls_routes_and_resets_executing_flag(self, monkeypatch):
        agent = _make_bare_agent()
        routes = []
        monkeypatch.setattr(agent, "_execute_tool_calls_sequential", lambda *a: routes.append(("seq", agent._executing_tools)))
        monkeypatch.setattr(agent, "_execute_tool_calls_concurrent", lambda *a: routes.append(("conc", agent._executing_tools)))

        agent._execute_tool_calls(SimpleNamespace(tool_calls=[_tc("web_search", {"q": "1"}, "c1")]), [], "t1")
        agent._execute_tool_calls(
            SimpleNamespace(tool_calls=[_tc("web_search", {"q": "1"}, "c1"), _tc("web_search", {"q": "2"}, "c2")]), [], "t1"
        )

        assert routes == [("seq", True), ("conc", True)]
        assert agent._executing_tools is False


def test_build_cancelled_tool_message_and_parse_args():
    from types import SimpleNamespace
    from agent.tool_executor import build_cancelled_tool_message, parse_tool_call_arguments

    tc = SimpleNamespace(id="tc-99", function=SimpleNamespace(name="terminal"))
    msg = build_cancelled_tool_message(tc)
    assert msg == {
        "role": "tool",
        "content": "[Tool execution cancelled — terminal was skipped due to user interrupt]",
        "tool_call_id": "tc-99",
    }
    assert parse_tool_call_arguments('{"a": 1}') == {"a": 1}
    assert parse_tool_call_arguments("not-json") == {}
    assert parse_tool_call_arguments("[1, 2]") == {}


def test_tool_execution_runtime_sequential_and_concurrent_doubles():
    """Verify ToolExecutionRuntime works with a lightweight test double without AIAgent."""
    import threading
    from types import SimpleNamespace
    from agent.tool_executor import execute_tool_calls_concurrent, execute_tool_calls_sequential

    class _DummyCheckpointMgr:
        enabled = False

    class _DummySubdirHints:
        def check_tool_call(self, name, args):
            return ""

    class _DummyRuntime:
        def __init__(self):
            self._interrupt_requested = False
            self.log_prefix = ""
            self._turns_since_memory = 5
            self._iters_since_skill = 3
            self._checkpoint_mgr = _DummyCheckpointMgr()
            self.quiet_mode = True
            self.verbose_logging = False
            self.log_prefix_chars = 80
            self.tool_progress_callback = None
            self.tool_start_callback = None
            self.tool_complete_callback = None
            self._current_tool = None
            self._subdirectory_hints = _DummySubdirHints()
            self.max_iterations = 10
            self._print_fn = print
            self._todo_store = None
            self._session_db = None
            self.session_id = "s1"
            self._memory_store = None
            self.clarify_callback = None
            self._delegate_spinner = None
            self._memory_manager = None
            self.valid_tool_names = []
            self.tool_delay = 0.0
            self.invoked = []

        def _invoke_tool(self, function_name, function_args, effective_task_id, tool_call_id):
            self.invoked.append((function_name, tool_call_id))
            if function_name == "slow":
                threading.Event().wait(0.02)
            return f"ok:{tool_call_id}"

        def _should_start_quiet_spinner(self):
            return False

        def _safe_print(self, message):
            pass

        def _touch_activity(self, label):
            pass

        def _get_budget_warning(self, api_call_count):
            return None

        def _vprint(self, message, force=False):
            pass

        def _notify_memory_provider_of_write(self, function_args, function_result):
            pass

    rt = _DummyRuntime()
    tcs = [
        SimpleNamespace(id="c1", function=SimpleNamespace(name="slow", arguments="{}")),
        SimpleNamespace(id="c2", function=SimpleNamespace(name="fast", arguments="{}")),
    ]
    msg = SimpleNamespace(tool_calls=tcs)
    messages = []
    execute_tool_calls_concurrent(
        rt,
        msg,
        messages,
        "task1",
        1,
        build_tool_preview_fn=lambda n, a: n,
        detect_tool_failure_fn=lambda n, r: (False, None),
        get_cute_tool_message_fn=lambda n, a, d, result=None: n,
        maybe_persist_tool_result_fn=lambda content, tool_name, tool_use_id, env: content,
        enforce_turn_budget_fn=lambda msgs, env: None,
        get_active_env_fn=lambda tid: None,
    )
    assert [m["tool_call_id"] for m in messages] == ["c1", "c2"]
    assert [m["content"] for m in messages] == ["ok:c1", "ok:c2"]

    # Sequential interrupt skips remaining calls
    rt._interrupt_requested = True
    seq_messages = []
    execute_tool_calls_sequential(
        rt,
        msg,
        seq_messages,
        "task1",
        1,
        build_tool_preview_fn=lambda n, a: n,
        detect_tool_failure_fn=lambda n, r: (False, None),
        get_cute_tool_message_fn=lambda n, a, d, result=None: n,
        get_tool_emoji_fn=lambda n: "🔧",
        handle_function_call_fn=lambda *a, **kw: "ok",
        maybe_persist_tool_result_fn=lambda content, tool_name, tool_use_id, env: content,
        enforce_turn_budget_fn=lambda msgs, env: None,
        get_active_env_fn=lambda tid: None,
    )
    assert len(seq_messages) == 2
    assert "cancelled" in seq_messages[0]["content"].lower()
