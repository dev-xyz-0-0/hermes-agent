"""Characterization tests for agent/recovery_runtime.py (Phase 11D-C)."""

from types import SimpleNamespace
from agent.recovery_runtime import capture_recovery_checkpoint, is_recovery_checkpoint_valid


def test_capture_and_validate_recovery_checkpoint():
    cp = capture_recovery_checkpoint(
        session_id="s1",
        turn=2,
        messages=[{"role": "user", "content": "hi"}],
        conversation_history=None,
        original_failure="model_timeout",
        recovery_failure=None,
        recovery_attempt=1,
        recovery_deadline=1000.0,
        todo_store=None,
    )
    fake_time_ok = SimpleNamespace(monotonic=lambda: 500.0)
    fake_time_expired = SimpleNamespace(monotonic=lambda: 1001.0)

    assert is_recovery_checkpoint_valid(
        cp, session_id="s1", user_turn_count=2, time_mod=fake_time_ok
    ) is True
    assert is_recovery_checkpoint_valid(
        cp, session_id="s1", user_turn_count=2, time_mod=fake_time_expired
    ) is False
    assert is_recovery_checkpoint_valid(
        cp, session_id="other", user_turn_count=2, time_mod=fake_time_ok
    ) is False
    assert is_recovery_checkpoint_valid(
        None, session_id="s1", user_turn_count=2, time_mod=fake_time_ok
    ) is False
