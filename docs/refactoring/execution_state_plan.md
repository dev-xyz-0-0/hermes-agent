# Phase 6: Execution State and Recovery Helpers Plan (`agent/execution_state.py`)

## Scope & Ownership
- **Target module:** `agent/execution_state.py`
- **No reverse imports:** `agent/execution_state.py` has zero imports from `run_agent.py`.
- **State ownership preserved:** `AIAgent` retains ownership of `self.iteration_budget`, `self._recovery_checkpoint`, `self._recovery_attempts`, `_execute_tool_calls_sequential`, `_execute_tool_calls_concurrent`, and all `run_conversation()` loop state mutations.

## Extracted Symbols
1. **P6.1 — Budget and Checkpoint Structures:**
   - `IterationBudget` (re-exported in `run_agent.py`)
   - `_CompressionFence` (re-exported in `run_agent.py`)
   - `_RecoveryCheckpoint` (re-exported in `run_agent.py`)
2. **P6.2 — Completion Status and Result Builder:**
   - `compute_completion_status(final_response, api_call_count, max_iterations, terminal_error)`
   - `build_conversation_result(...)`
3. **P6.3 — Checkpoint and Recovery Helpers:**
   - `collect_completed_tool_ids(messages)`
   - `build_recovery_checkpoint(...)`
