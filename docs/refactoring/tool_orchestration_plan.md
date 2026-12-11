# Phase 10: Remaining Tool Execution Orchestration Plan (`agent/tool_executor.py`)

## Assessment & Decision: PARTIAL
- **Extracted to `agent/tool_executor.py`:**
  - `build_cancelled_tool_message(tool_call)` — shared cancellation message builder used by both sequential and concurrent execution.
  - `parse_tool_call_arguments(raw_arguments)` — shared JSON argument parser/normalizer.
- **Retained on `AIAgent` (`run_agent.py`):**
  - `_execute_tool_calls_concurrent` and `_execute_tool_calls_sequential` remain on `AIAgent` because they directly mutate `self._turns_since_memory`, `self._iters_since_skill`, `self._checkpoint_mgr`, `self._interrupt_requested` (live reads), `self.tool_progress_callback`, `self._vprint`, and spinner/display state. Extracting them wholesale would require passing a generic context object or dozens of callbacks, which would be a thin wrapper without meaningful architectural separation.
- **Deferred from Phase 9:**
  - `_run_stream_attempt` and `_interruptible_api_call` remain deferred to P11/technical debt.
