"""Execution state structures and pure recovery/completion helpers.

Extracted from run_agent.py (Phase 6) with zero reverse imports.
"""

from dataclasses import dataclass
import copy
import threading


class IterationBudget:
    """Thread-safe iteration counter for an agent.

    Each agent (parent or subagent) gets its own ``IterationBudget``.
    The parent's budget is capped at ``max_iterations`` (default 90).
    Each subagent gets an independent budget capped at
    ``delegation.max_iterations`` (default 50) — this means total
    iterations across parent + subagents can exceed the parent's cap.
    Users control the per-subagent limit via ``delegation.max_iterations``
    in config.yaml.

    ``execute_code`` (programmatic tool calling) iterations are refunded via
    :meth:`refund` so they don't eat into the budget.
    """

    def __init__(self, max_total: int):
        self.max_total = max_total
        self._used = 0
        self._lock = threading.Lock()

    def consume(self) -> bool:
        """Try to consume one iteration.  Returns True if allowed."""
        with self._lock:
            if self._used >= self.max_total:
                return False
            self._used += 1
            return True

    def refund(self) -> None:
        """Give back one iteration (e.g. for execute_code turns)."""
        with self._lock:
            if self._used > 0:
                self._used -= 1

    @property
    def used(self) -> int:
        return self._used

    @property
    def remaining(self) -> int:
        with self._lock:
            return max(0, self.max_total - self._used)


class _CompressionFence:
    def __init__(self, session_id: str, generation: int):
        self.session_id = session_id
        self.generation = generation
        self.active = True


@dataclass
class _RecoveryCheckpoint:
    """Immutable snapshot of conversation state before a recovery retry.

    Captured once before the first recovery attempt after a stream timeout.
    Used to validate that recovery is still operating on the same session
    and turn, to share a bounded recovery budget across retries and fallback,
    and to prevent replay of completed tool operations.
    """

    session_id: str
    turn: int
    messages: list
    conversation_history: list | None
    original_failure: str | None
    recovery_failure: str | None
    recovery_attempt: int
    recovery_deadline: float
    todo_state: str | None
    completed_tool_ids: frozenset
    persisted: bool = False


def compute_completion_status(
    final_response,
    api_call_count: int,
    max_iterations: int,
    terminal_error: str | None,
) -> bool:
    """Compute whether a conversation turn completed successfully."""
    return (
        final_response is not None
        and api_call_count < max_iterations
        and terminal_error is None
    )


def build_conversation_result(
    *,
    final_response,
    last_reasoning,
    messages: list,
    api_call_count: int,
    completed: bool,
    interrupted: bool,
    response_previewed: bool,
    model: str,
    provider: str,
    base_url: str,
    session_input_tokens: int,
    session_output_tokens: int,
    session_cache_read_tokens: int,
    session_cache_write_tokens: int,
    session_reasoning_tokens: int,
    session_prompt_tokens: int,
    session_completion_tokens: int,
    session_total_tokens: int,
    last_prompt_tokens: int,
    session_estimated_cost_usd: float,
    session_cost_status: str,
    session_cost_source: str,
    terminal_error: str | None = None,
    original_failure: str | None = None,
    recovery_failure: str | None = None,
    recovery_checkpoint: _RecoveryCheckpoint | None = None,
    recovery_attempts: int = 0,
) -> dict:
    """Assemble the return dictionary for AIAgent.run_conversation()."""
    result = {
        "final_response": final_response,
        "last_reasoning": last_reasoning,
        "messages": messages,
        "api_calls": api_call_count,
        "completed": completed,
        "partial": False,  # True only when stopped due to invalid tool calls
        "interrupted": interrupted,
        "response_previewed": response_previewed,
        "model": model,
        "provider": provider,
        "base_url": base_url,
        "input_tokens": session_input_tokens,
        "output_tokens": session_output_tokens,
        "cache_read_tokens": session_cache_read_tokens,
        "cache_write_tokens": session_cache_write_tokens,
        "reasoning_tokens": session_reasoning_tokens,
        "prompt_tokens": session_prompt_tokens,
        "completion_tokens": session_completion_tokens,
        "total_tokens": session_total_tokens,
        "last_prompt_tokens": last_prompt_tokens,
        "estimated_cost_usd": session_estimated_cost_usd,
        "cost_status": session_cost_status,
        "cost_source": session_cost_source,
    }
    if terminal_error:
        result["terminal_error"] = terminal_error
    if original_failure:
        result["original_failure"] = original_failure
    if recovery_failure:
        result["recovery_failure"] = recovery_failure
    if recovery_checkpoint is not None:
        result["recovery_checkpoint"] = True
        result["recovery_attempts"] = recovery_attempts
        result["checkpoint_persisted"] = recovery_checkpoint.persisted
    return result


def collect_completed_tool_ids(messages: list) -> frozenset:
    """Collect tool_call_ids for completed tool-result messages."""
    return frozenset(
        item.get("tool_call_id")
        for item in messages
        if item.get("role") == "tool" and item.get("tool_call_id")
    )


def build_recovery_checkpoint(
    *,
    session_id: str,
    turn: int,
    messages: list,
    conversation_history: list | None,
    original_failure: str | None,
    recovery_failure: str | None,
    recovery_attempt: int,
    recovery_deadline: float,
    todo_state: str | None,
) -> _RecoveryCheckpoint:
    """Create an immutable-style recovery checkpoint snapshot."""
    return _RecoveryCheckpoint(
        session_id=session_id,
        turn=turn,
        messages=copy.deepcopy(messages),
        conversation_history=(
            copy.deepcopy(conversation_history) if conversation_history else None
        ),
        original_failure=original_failure,
        recovery_failure=recovery_failure,
        recovery_attempt=recovery_attempt,
        recovery_deadline=recovery_deadline,
        todo_state=todo_state,
        completed_tool_ids=collect_completed_tool_ids(messages),
        persisted=False,
    )
