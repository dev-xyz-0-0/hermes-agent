"""Characterization tests for agent/conversation_runtime.py (Phase 11D-A)."""

from types import SimpleNamespace
from agent.conversation_runtime import finalize_conversation_turn, initialize_conversation_turn


def test_initialize_conversation_turn_resets_counters_and_copies_history():
    class _DummyTodo:
        def has_items(self):
            return False

    class _DummyInitRuntime:
        api_mode = "chat_completions"
        max_iterations = 12
        session_id = "s1"
        model = "m1"
        provider = "p1"
        platform = "cli"
        _stream_callback = None
        _persist_user_message_idx = 99
        _persist_user_message_override = None
        _invalid_tool_retries = 3
        _invalid_json_retries = 2
        _empty_content_retries = 1
        _incomplete_scratchpad_retries = 1
        _codex_incomplete_retries = 1
        _thinking_prefill_retries = 1
        _last_content_with_tools = "x"
        _mute_post_response = True
        _surrogate_sanitized = True
        iteration_budget = None
        _turn_base_usage_anchor = "old"
        _todo_store = _DummyTodo()
        _user_turn_count = 0

        def __init__(self):
            self.calls = []

        def _restore_primary_runtime(self):
            self.calls.append("restore_primary")

        def _cleanup_dead_connections(self):
            self.calls.append("cleanup_dead")
            return False

        def _emit_status(self, message):
            self.calls.append(("emit_status", message))

        def _hydrate_todo_store(self, history):
            self.calls.append(("hydrate_todo", len(history)))

    rt = _DummyInitRuntime()
    orig_history = [{"role": "user", "content": "hi"}]
    um, pum, tid, msgs = initialize_conversation_turn(
        rt,
        user_message="hello",
        conversation_history=orig_history,
        task_id="t1",
        stream_callback=None,
        persist_user_message=None,
        install_safe_stdio_fn=lambda: rt.calls.append("safe_stdio"),
        sanitize_surrogates_fn=lambda s: s,
        strip_budget_warnings_fn=lambda m: rt.calls.append("strip_warnings"),
    )
    assert um == "hello"
    assert tid == "t1"
    assert msgs == orig_history
    assert msgs is not orig_history
    assert rt._user_turn_count == 1
    assert rt._invalid_tool_retries == 0
    assert rt.iteration_budget is None
    assert rt.calls[0:3] == ["safe_stdio", "restore_primary", "cleanup_dead"]


def test_finalize_conversation_turn_builds_result_and_clears_state():
    class _DummyFinalizeRuntime:
        session_id = "s1"
        model = "m1"
        provider = "p1"
        base_url = None
        platform = "cli"
        session_input_tokens = 10
        session_output_tokens = 5
        session_cache_read_tokens = 0
        session_cache_write_tokens = 0
        session_reasoning_tokens = 0
        session_prompt_tokens = 10
        session_completion_tokens = 5
        session_total_tokens = 15
        context_compressor = SimpleNamespace(last_prompt_tokens=10)
        session_estimated_cost_usd = 0.0
        session_cost_status = "ok"
        session_cost_source = "est"
        _response_was_previewed = True
        _interrupt_message = None
        _stream_callback = lambda x: x  # noqa: E731
        _skill_nudge_interval = 0
        _iters_since_skill = 0
        valid_tool_names = []
        _memory_manager = None

        def __init__(self):
            self.cleared = False

        def clear_interrupt(self):
            self.cleared = True

        def _spawn_background_review(self, *, messages_snapshot, review_memory, review_skills):
            pass

    rt = _DummyFinalizeRuntime()
    res = finalize_conversation_turn(
        rt,
        messages=[{"role": "assistant", "content": "done", "reasoning": "because"}],
        original_user_message="hi",
        final_response="done",
        api_call_count=1,
        completed=True,
        interrupted=False,
        terminal_error=None,
        original_failure=None,
        recovery_failure=None,
        recovery_checkpoint=None,
        recovery_attempts=0,
        should_review_memory=False,
    )
    assert res["completed"] is True
    assert res["final_response"] == "done"
    assert res["last_reasoning"] == "because"
    assert rt._response_was_previewed is False
    assert rt._stream_callback is None
    assert rt.cleared is True


def test_coordinate_post_tool_execution_refunds_execute_code_and_saves_log():
    from agent.conversation_runtime import coordinate_post_tool_execution
    from agent.execution_state import IterationBudget

    class _DummyCompressor:
        last_prompt_tokens = 100
        last_completion_tokens = 20
        threshold_tokens = 1000

        def should_compress(self, tokens):
            return False

    class _DummyPostToolRuntime:
        stream_delta_callback = None
        _stream_needs_break = False
        iteration_budget = IterationBudget(5)
        context_compressor = _DummyCompressor()
        _context_pressure_warned = False
        compression_enabled = True
        _session_messages = []
        _interrupt_requested = False

        def __init__(self):
            self.saved = False

        def _execute_tool_calls(self, assistant_message, messages, effective_task_id, api_call_count=0):
            messages.append({"role": "tool", "tool_call_id": "tc1", "content": "ok"})

        def _emit_context_pressure(self, progress, compressor):
            pass

        def _compress_context(self, messages, system_message, *, approx_tokens=0, task_id=None):
            return messages, system_message

        def _save_session_log(self, messages):
            self.saved = True

    rt = _DummyPostToolRuntime()
    rt.iteration_budget.consume()
    assert rt.iteration_budget.remaining == 4

    assistant_msg = SimpleNamespace(
        tool_calls=[SimpleNamespace(id="tc1", function=SimpleNamespace(name="execute_code"))]
    )
    msgs, prompt, compressed, completed_batch = coordinate_post_tool_execution(
        rt,
        assistant_message=assistant_msg,
        messages=[],
        system_message="sys",
        active_system_prompt="sys",
        effective_task_id="t1",
        api_call_count=1,
        estimate_messages_tokens_rough_fn=lambda m: 50,
    )
    assert rt.iteration_budget.remaining == 5
    assert rt._stream_needs_break is True
    assert rt.saved is True
    assert compressed is False
    assert completed_batch is True
