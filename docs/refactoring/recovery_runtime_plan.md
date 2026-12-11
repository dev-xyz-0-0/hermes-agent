# Phase 11D-C — Recovery Runtime Plan

## Extracted in `agent/recovery_runtime.py`
- `is_recovery_checkpoint_valid`: Validates `session_id`, `turn`, `recovery_attempt <= 3`, and `time.monotonic() < recovery_deadline` (with `time_mod` injection for `run_agent.time` monkeypatch compatibility).
- `capture_recovery_checkpoint`: Builds `_RecoveryCheckpoint` snapshot via `agent.execution_state.build_recovery_checkpoint`.

## Retained in `run_conversation()`
The main retry, fallback, and checkpoint recovery loop (`while api_call_count < self.max_iterations and self.iteration_budget.remaining > 0:`) remains in `run_conversation()` so all `break`/`continue`/`return` edges, `original_failure`/`recovery_failure`/`terminal_error` transitions, and `try/finally` boundaries remain directly auditable.
