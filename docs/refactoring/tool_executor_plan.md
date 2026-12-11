# Tool Execution & Parallelism Extraction Plan (Phase 5.0)

**Date:** 2026-12-11  
**Target Module:** `agent/tool_executor.py`  
**Source Module:** `run_agent.py`

---

## 1. Symbol Inventory & Classification

| Symbol (in `run_agent.py`) | Signature | Class | `AIAgent` State / Runtime Deps | Side Effects |
|---|---|---|---|---|
| `_is_destructive_command` | `(cmd: str) -> bool` | **A** | None (`_DESTRUCTIVE_PATTERNS`, `_REDIRECT_OVERWRITE`) | Pure |
| `_extract_parallel_scope_path` | `(tool_name: str, function_args: dict) -> Path \| None` | **A** | None (`_PATH_SCOPED_TOOLS`) | Pure |
| `_paths_overlap` | `(left: Path, right: Path) -> bool` | **A** | None | Pure |
| `_should_parallelize_tool_batch` | `(tool_calls) -> bool` | **A** | `_extract_parallel_scope_path`, `_paths_overlap`, `_NEVER_PARALLEL_TOOLS`, `_PARALLEL_SAFE_TOOLS`, `_PATH_SCOPED_TOOLS` | Pure |
| `_notify_memory_provider_of_write` | `(self, function_args: dict, function_result: str) -> None` | **B** | `self._memory_manager` | Calls `memory_manager.on_memory_write` |
| `_invoke_tool` | `(self, function_name, function_args, effective_task_id, tool_call_id=None) -> str` | **B** | `self._todo_store`, `self._session_db`, `self.session_id`, `self._memory_store`, `self._memory_manager`, `self.clarify_callback`, `self.valid_tool_names`, `run_agent.handle_function_call` | Invokes tool handler & memory write notification |
| `_execute_tool_calls_sequential` | `(self, assistant_message, messages, effective_task_id, api_call_count=0) -> None` | **C** | `self._invoke_tool` / `run_agent.handle_function_call`, `self._interrupt_requested`, `self.iteration_budget`, `self.tool_delay`, callbacks | Appends tool results to `messages`, mutates budget |
| `_execute_tool_calls_concurrent` | `(self, assistant_message, messages, effective_task_id, api_call_count=0) -> None` | **D** | `ThreadPoolExecutor(max_workers=min(n, _MAX_TOOL_WORKERS))`, `self._invoke_tool`, `self._interrupt_requested`, `self.iteration_budget`, callbacks | Submits futures, collects in-order results, appends to `messages` |
| `_execute_tool_calls` | `(self, assistant_message, messages, effective_task_id, api_call_count=0) -> None` | **E** | `self._executing_tools`, `_should_parallelize_tool_batch`, `self._execute_tool_calls_sequential`, `self._execute_tool_calls_concurrent` | Sets `_executing_tools` flag, dispatches batch |

---

## 2. Concurrency & Ownership Boundaries

- **Thread pool ownership:** `_execute_tool_calls_concurrent` creates a per-batch `ThreadPoolExecutor(max_workers=min(num_tools, _MAX_TOOL_WORKERS))` with `with ThreadPoolExecutor(...) as executor:` — no persistent global thread pool is introduced.
- **Result ordering:** Futures are indexed by original tool-call position (`0..n-1`) and appended to `messages` in original order regardless of worker completion order.
- **Runtime monkeypatch targets:** `run_agent.handle_function_call` is resolved at invocation time via a callable injected by `AIAgent._invoke_tool` / `AIAgent._execute_tool_calls_sequential`.
- **Top-level exports:** `_is_destructive_command`, `_should_parallelize_tool_batch`, `_extract_parallel_scope_path`, `_paths_overlap` remain exported from `run_agent` with identical signatures.
