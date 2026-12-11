# Phase 10 & 11C — Tool Orchestration Extraction Plan

## Completed in Phase 10
- `build_cancelled_tool_message` and `parse_tool_call_arguments` extracted to `agent/tool_executor.py`.

## Completed in Phase 11C
- `ToolExecutionRuntime` Protocol defined in `agent/tool_executor.py` (25 attributes, 7 methods; non-runtime-checkable, per-call lifetime).
- `execute_tool_calls_concurrent` (relocated from `AIAgent._execute_tool_calls_concurrent`, 217 lines) and `execute_tool_calls_sequential` (relocated from `AIAgent._execute_tool_calls_sequential`, 332 lines) extracted to `agent/tool_executor.py`.
- `AIAgent._execute_tool_calls_concurrent` and `AIAgent._execute_tool_calls_sequential` retained as thin compatibility delegates injecting `time_mod`, `logger_obj`, `random_mod`, `kawaii_spinner_cls`, `build_tool_preview_fn`, `detect_tool_failure_fn`, `get_cute_tool_message_fn`, `get_tool_emoji_fn`, `handle_function_call_fn`, `maybe_persist_tool_result_fn`, `enforce_turn_budget_fn`, `get_active_env_fn`, and `max_tool_workers` at invocation time.
