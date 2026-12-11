"""Checkpoint recovery validation and capture helpers (Phase 11D-C).

Never imports ``run_agent``. ``AIAgent`` retains ownership of all
recovery state, budgets, checkpoints, and fallback orchestration.
"""

import time
from typing import Any, Dict, List, Optional

from agent.execution_state import _RecoveryCheckpoint, build_recovery_checkpoint


def is_recovery_checkpoint_valid(
    recovery_checkpoint: Optional[_RecoveryCheckpoint],
    *,
    session_id: Optional[str],
    user_turn_count: int,
    max_attempts: int = 3,
    time_mod: Any = None,
) -> bool:
    """Return True if *recovery_checkpoint* is valid for the current session/turn and deadline."""
    if recovery_checkpoint is None:
        return False
    _time = time_mod if time_mod is not None else time
    return (
        recovery_checkpoint.session_id == (session_id or "")
        and recovery_checkpoint.turn == user_turn_count
        and recovery_checkpoint.recovery_attempt <= max_attempts
        and _time.monotonic() < recovery_checkpoint.recovery_deadline
    )


def capture_recovery_checkpoint(
    *,
    session_id: Optional[str],
    turn: int,
    messages: List[Dict[str, Any]],
    conversation_history: Optional[List[Dict[str, Any]]],
    original_failure: str,
    recovery_failure: Optional[str],
    recovery_attempt: int,
    recovery_deadline: float,
    todo_store: Any = None,
) -> _RecoveryCheckpoint:
    """Build a recovery checkpoint snapshot from the current conversation state."""
    todo_state = (
        todo_store.format_for_injection()
        if todo_store is not None and hasattr(todo_store, "format_for_injection")
        else None
    )
    return build_recovery_checkpoint(
        session_id=session_id or "",
        turn=turn,
        messages=messages,
        conversation_history=conversation_history,
        original_failure=original_failure,
        recovery_failure=recovery_failure,
        recovery_attempt=recovery_attempt,
        recovery_deadline=recovery_deadline,
        todo_state=todo_state,
    )
