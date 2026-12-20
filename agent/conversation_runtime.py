"""Conversation initialization and finalization helpers (Phase 11D-A).

Never imports ``run_agent``. ``AIAgent`` retains exclusive ownership of
agent-wide state, budgets, clients, stores, and callbacks.
"""

import logging
import uuid
from typing import Any, Callable, Dict, List, Optional, Protocol

from agent.execution_state import IterationBudget, build_conversation_result
from agent.usage_anchor import restore_usage_anchor


class ConversationInitRuntime(Protocol):
    """Narrow structural interface for conversation turn initialization."""

    api_mode: str
    max_iterations: int
    session_id: Optional[str]
    model: str
    provider: Optional[str]
    platform: Optional[str]
    _stream_callback: Any
    _persist_user_message_idx: Optional[int]
    _persist_user_message_override: Optional[str]
    _invalid_tool_retries: int
    _invalid_json_retries: int
    _empty_content_retries: int
    _incomplete_scratchpad_retries: int
    _codex_incomplete_retries: int
    _thinking_prefill_retries: int
    _last_content_with_tools: Any
    _mute_post_response: bool
    _surrogate_sanitized: bool
    iteration_budget: IterationBudget
    _turn_base_usage_anchor: Any
    _todo_store: Any
    _user_turn_count: int

    def _restore_primary_runtime(self) -> None: ...
    def _cleanup_dead_connections(self) -> bool: ...
    def _emit_status(self, message: str) -> None: ...
    def _hydrate_todo_store(self, conversation_history: List[Dict[str, Any]]) -> None: ...


class ConversationFinalizeRuntime(Protocol):
    """Narrow structural interface for conversation turn finalization."""

    session_id: Optional[str]
    model: str
    provider: Optional[str]
    base_url: Optional[str]
    platform: Optional[str]
    session_input_tokens: int
    session_output_tokens: int
    session_cache_read_tokens: int
    session_cache_write_tokens: int
    session_reasoning_tokens: int
    session_prompt_tokens: int
    session_completion_tokens: int
    session_total_tokens: int
    context_compressor: Any
    session_estimated_cost_usd: Any
    session_cost_status: Any
    session_cost_source: Any
    _response_was_previewed: bool
    _interrupt_message: Optional[str]
    _stream_callback: Any
    _skill_nudge_interval: int
    _iters_since_skill: int
    valid_tool_names: Any
    _memory_manager: Any

    def clear_interrupt(self) -> None: ...
    def _spawn_background_review(
        self,
        *,
        messages_snapshot: List[Dict[str, Any]],
        review_memory: bool,
        review_skills: bool,
    ) -> None: ...


def initialize_conversation_turn(
    runtime: ConversationInitRuntime,
    *,
    user_message: str,
    conversation_history: Optional[List[Dict[str, Any]]],
    task_id: Optional[str],
    stream_callback: Optional[Callable[..., Any]],
    persist_user_message: Optional[str],
    install_safe_stdio_fn: Callable[[], None],
    sanitize_surrogates_fn: Callable[[str], str],
    strip_budget_warnings_fn: Callable[[List[Dict[str, Any]]], None],
    logger_obj: Any = None,
) -> tuple[str, Optional[str], str, List[Dict[str, Any]]]:
    """Initialize per-turn state and return (user_message, persist_user_message, effective_task_id, messages)."""
    _logger = logger_obj if logger_obj is not None else logging.getLogger("run_agent")

    install_safe_stdio_fn()
    runtime._restore_primary_runtime()

    if isinstance(user_message, str):
        user_message = sanitize_surrogates_fn(user_message)
    if isinstance(persist_user_message, str):
        persist_user_message = sanitize_surrogates_fn(persist_user_message)

    runtime._stream_callback = stream_callback
    runtime._persist_user_message_idx = None
    runtime._persist_user_message_override = persist_user_message
    effective_task_id = task_id or str(uuid.uuid4())

    runtime._invalid_tool_retries = 0
    runtime._invalid_json_retries = 0
    runtime._empty_content_retries = 0
    runtime._incomplete_scratchpad_retries = 0
    runtime._codex_incomplete_retries = 0
    runtime._thinking_prefill_retries = 0
    runtime._last_content_with_tools = None
    runtime._mute_post_response = False
    runtime._surrogate_sanitized = False

    if runtime.api_mode != "anthropic_messages":
        try:
            if runtime._cleanup_dead_connections():
                runtime._emit_status(
                    "🔌 Detected stale connections from a previous provider "
                    "issue — cleaned up automatically. Proceeding with fresh "
                    "connection."
                )
        except Exception:
            pass

    _msg_preview = (user_message[:80] + "...") if len(user_message) > 80 else user_message
    _msg_preview = _msg_preview.replace("\n", " ")
    _logger.info(
        "conversation turn: session=%s model=%s provider=%s platform=%s history=%d msg=%r",
        runtime.session_id or "none",
        runtime.model,
        runtime.provider or "unknown",
        runtime.platform or "unknown",
        len(conversation_history or []),
        _msg_preview,
    )

    messages = list(conversation_history) if conversation_history else []
    runtime._turn_base_usage_anchor = None
    restore_usage_anchor(runtime, messages)

    if messages:
        strip_budget_warnings_fn(messages)

    if conversation_history and not runtime._todo_store.has_items():
        runtime._hydrate_todo_store(conversation_history)

    runtime._user_turn_count += 1
    return user_message, persist_user_message, effective_task_id, messages


def finalize_conversation_turn(
    runtime: ConversationFinalizeRuntime,
    *,
    messages: List[Dict[str, Any]],
    original_user_message: str,
    final_response: Optional[str],
    api_call_count: int,
    completed: bool,
    interrupted: bool,
    terminal_error: Optional[str],
    original_failure: Any,
    recovery_failure: Any,
    recovery_checkpoint: Any,
    recovery_attempts: int,
    should_review_memory: bool,
    logger_obj: Any = None,
) -> Dict[str, Any]:
    """Run post-loop hooks, build result dict, clear turn state, and trigger background reviews."""
    _logger = logger_obj if logger_obj is not None else logging.getLogger("run_agent")

    if final_response and not interrupted:
        try:
            from hermes_cli.plugins import invoke_hook as _invoke_hook

            _invoke_hook(
                "post_llm_call",
                session_id=runtime.session_id,
                user_message=original_user_message,
                assistant_response=final_response,
                conversation_history=list(messages),
                model=runtime.model,
                platform=getattr(runtime, "platform", None) or "",
            )
        except Exception as exc:
            _logger.warning("post_llm_call hook failed: %s", exc)

    last_reasoning = None
    for msg in reversed(messages):
        if msg.get("role") == "assistant" and msg.get("reasoning"):
            last_reasoning = msg["reasoning"]
            break

    result = build_conversation_result(
        final_response=final_response,
        last_reasoning=last_reasoning,
        messages=messages,
        api_call_count=api_call_count,
        completed=completed,
        interrupted=interrupted,
        response_previewed=getattr(runtime, "_response_was_previewed", False),
        model=runtime.model,
        provider=runtime.provider,
        base_url=runtime.base_url,
        session_input_tokens=runtime.session_input_tokens,
        session_output_tokens=runtime.session_output_tokens,
        session_cache_read_tokens=runtime.session_cache_read_tokens,
        session_cache_write_tokens=runtime.session_cache_write_tokens,
        session_reasoning_tokens=runtime.session_reasoning_tokens,
        session_prompt_tokens=runtime.session_prompt_tokens,
        session_completion_tokens=runtime.session_completion_tokens,
        session_total_tokens=runtime.session_total_tokens,
        last_prompt_tokens=getattr(runtime.context_compressor, "last_prompt_tokens", 0) or 0,
        session_estimated_cost_usd=runtime.session_estimated_cost_usd,
        session_cost_status=runtime.session_cost_status,
        session_cost_source=runtime.session_cost_source,
        terminal_error=terminal_error,
        original_failure=original_failure,
        recovery_failure=recovery_failure,
        recovery_checkpoint=recovery_checkpoint,
        recovery_attempts=recovery_attempts,
    )
    runtime._response_was_previewed = False

    if interrupted and runtime._interrupt_message:
        result["interrupt_message"] = runtime._interrupt_message

    runtime.clear_interrupt()
    runtime._stream_callback = None

    _should_review_skills = False
    if (
        runtime._skill_nudge_interval > 0
        and runtime._iters_since_skill >= runtime._skill_nudge_interval
        and "skill_manage" in runtime.valid_tool_names
    ):
        _should_review_skills = True
        runtime._iters_since_skill = 0

    if runtime._memory_manager and final_response and original_user_message:
        try:
            runtime._memory_manager.sync_all(original_user_message, final_response)
            runtime._memory_manager.queue_prefetch_all(original_user_message)
        except Exception:
            pass

    if final_response and not interrupted and (should_review_memory or _should_review_skills):
        try:
            runtime._spawn_background_review(
                messages_snapshot=list(messages),
                review_memory=should_review_memory,
                review_skills=_should_review_skills,
            )
        except Exception:
            pass

    try:
        from hermes_cli.plugins import invoke_hook as _invoke_hook

        _invoke_hook(
            "on_session_end",
            session_id=runtime.session_id,
            completed=completed,
            interrupted=interrupted,
            model=runtime.model,
            platform=getattr(runtime, "platform", None) or "",
        )
    except Exception as exc:
        _logger.warning("on_session_end hook failed: %s", exc)

    return result


class PostToolRuntime(Protocol):
    """Narrow structural interface for post-tool execution, compaction, and logging."""

    stream_delta_callback: Any
    _stream_needs_break: bool
    iteration_budget: IterationBudget
    context_compressor: Any
    _context_pressure_warned: bool
    compression_enabled: bool
    _session_messages: List[Dict[str, Any]]
    _interrupt_requested: bool

    def _execute_tool_calls(
        self,
        assistant_message: Any,
        messages: List[Dict[str, Any]],
        effective_task_id: str,
        api_call_count: int = 0,
    ) -> None: ...
    def _emit_context_pressure(self, progress: float, compressor: Any) -> None: ...
    def _compress_context(
        self,
        messages: List[Dict[str, Any]],
        system_message: Optional[str],
        *,
        approx_tokens: int = 0,
        task_id: Optional[str] = None,
        user_context: str = "",
    ) -> tuple[List[Dict[str, Any]], Optional[str]]: ...
    def _save_session_log(self, messages: List[Dict[str, Any]]) -> None: ...


def coordinate_post_tool_execution(
    runtime: PostToolRuntime,
    *,
    assistant_message: Any,
    messages: List[Dict[str, Any]],
    system_message: Optional[str],
    active_system_prompt: Optional[str],
    effective_task_id: str,
    api_call_count: int,
    estimate_messages_tokens_rough_fn: Callable[[List[Dict[str, Any]]], int],
    user_context: str = "",
    tokens_before_tools: Optional[int] = None,
) -> tuple[List[Dict[str, Any]], Optional[str], bool, bool]:
    """Execute tool batch, refund execute_code-only turns, run compaction if needed, and save session log.

    Returns (messages, active_system_prompt, compressed, completed_tool_batch).
    """
    if runtime.stream_delta_callback:
        try:
            runtime.stream_delta_callback(None)
        except Exception:
            pass

    tool_result_start = len(messages)
    runtime._execute_tool_calls(assistant_message, messages, effective_task_id, api_call_count)
    recorded_result_ids = {
        item.get("tool_call_id")
        for item in messages[tool_result_start:]
        if item.get("role") == "tool"
    }
    tool_batch_recorded = all(
        call.id in recorded_result_ids for call in assistant_message.tool_calls
    )

    runtime._stream_needs_break = True

    _tc_names = {tc.function.name for tc in assistant_message.tool_calls}
    if _tc_names == {"execute_code"}:
        runtime.iteration_budget.refund()

    _compressor = runtime.context_compressor
    # Usage from the last response predates execution of this tool batch.
    if tokens_before_tools is None:
        tokens_before_tools = _compressor.last_prompt_tokens + _compressor.last_completion_tokens
    if tokens_before_tools:
        _real_tokens = tokens_before_tools + estimate_messages_tokens_rough_fn(messages[tool_result_start:])
    else:
        _real_tokens = estimate_messages_tokens_rough_fn(messages)

    if _compressor.threshold_tokens > 0:
        _compaction_progress = _real_tokens / _compressor.threshold_tokens
        if _compaction_progress >= 0.85 and not runtime._context_pressure_warned:
            runtime._context_pressure_warned = True
            runtime._emit_context_pressure(_compaction_progress, _compressor)

    compressed = False
    if runtime.compression_enabled and _compressor.should_compress(_real_tokens):
        previous_messages = messages
        messages, active_system_prompt = runtime._compress_context(
            messages,
            system_message,
            approx_tokens=_real_tokens,
            task_id=effective_task_id,
            **({"user_context": user_context} if user_context else {}),
        )
        compressed = messages is not previous_messages

    runtime._session_messages = messages
    runtime._save_session_log(messages)
    completed_tool_batch = tool_batch_recorded and not runtime._interrupt_requested
    return messages, active_system_prompt, compressed, completed_tool_batch
