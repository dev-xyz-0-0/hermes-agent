"""Tool execution, safety, and parallelism helpers for Hermes Agent.

Never imports ``run_agent``. ``AIAgent`` retains ownership of agent-wide
state, tool registry references, memory providers, and thread-pool budgets.
"""

import json
import logging
import os
import re
from pathlib import Path
from typing import Any, Callable, Optional, Protocol

from agent.context_artifacts import ArtifactStore
from agent.tool_output_budget import (
    ToolOutputBudget,
    apply_output_budget,
)

logger = logging.getLogger(__name__)

# Optional tool-output budget + artifact store, wired up by AIAgent at init
# when compression.tool_output.enabled is true. Disabled by default to
# preserve existing behavior.  Kept module-level so both the sequential and
# concurrent executors share a single configured instance.
_tool_output_budget: Optional[ToolOutputBudget] = None
_artifact_store: Optional[ArtifactStore] = None
_artifact_namespace: str = "default"

_NEVER_PARALLEL_TOOLS = frozenset({"clarify"})

_PARALLEL_SAFE_TOOLS = frozenset(
    {
        "ha_get_state",
        "ha_list_entities",
        "ha_list_services",
        "read_file",
        "search_files",
        "session_search",
        "skill_view",
        "skills_list",
        "vision_analyze",
        "web_extract",
        "web_search",
    }
)

_PATH_SCOPED_TOOLS = frozenset({"read_file", "write_file", "patch"})

_MAX_TOOL_WORKERS = 8

_DESTRUCTIVE_PATTERNS = re.compile(
    r"""(?:^|\s|&&|\|\||;|`)(?:
        rm\s|rmdir\s|
        mv\s|
        sed\s+-i|
        truncate\s|
        dd\s|
        shred\s|
        git\s+(?:reset|clean|checkout)\s
    )""",
    re.VERBOSE,
)
_REDIRECT_OVERWRITE = re.compile(r"[^>]>[^>]|^>[^>]")


# ------------------------------------------------------------------
# Tool-output budget + artifact externalization (P2)
# ------------------------------------------------------------------


def configure_tool_output_budget(
    budget: ToolOutputBudget,
    artifact_store: Optional[ArtifactStore] = None,
    namespace: str = "default",
) -> None:
    """Wire up the tool-output budget and optional artifact store.

    Called by ``AIAgent`` at startup when ``compression.tool_output.enabled``
    is true.  Safe to call multiple times; the last call wins.
    """
    global _tool_output_budget, _artifact_store, _artifact_namespace
    _tool_output_budget = budget
    _artifact_store = artifact_store
    _artifact_namespace = namespace


def _apply_output_budget(
    tool_name: str,
    function_result: str,
    session_id: Optional[str],
) -> str:
    """Apply the configured tool-output budget to a single tool result.

    Returns the (possibly externalized or truncated) result string safe for
    inline context.  Never raises: any budget/artifact-store error falls back
    to returning the original result unchanged, preserving existing behavior.
    """
    budget = _tool_output_budget
    if budget is None or not budget.enabled:
        return function_result
    try:
        result = apply_output_budget(
            tool_name=tool_name,
            content=function_result,
            budget=budget,
            artifact_store=_artifact_store,
            session_id=session_id,
            namespace=_artifact_namespace,
        )
        return result.content
    except Exception as exc:  # pragma: no cover - defensive, must not break tools
        logger.warning(
            "Tool-output budget failed for %s, returning unmodified result: %s",
            tool_name,
            exc,
        )
        return function_result


def is_destructive_command(cmd: str) -> bool:
    """Heuristic: does this terminal command look like it modifies/deletes files?"""
    if not cmd:
        return False
    if _DESTRUCTIVE_PATTERNS.search(cmd):
        return True
    if _REDIRECT_OVERWRITE.search(cmd):
        return True
    return False


def extract_parallel_scope_path(tool_name: str, function_args: dict) -> Path | None:
    """Return the normalized file target for path-scoped tools."""
    if tool_name not in _PATH_SCOPED_TOOLS:
        return None

    raw_path = function_args.get("path")
    if not isinstance(raw_path, str) or not raw_path.strip():
        return None

    expanded = Path(raw_path).expanduser()
    if expanded.is_absolute():
        return Path(os.path.abspath(str(expanded)))

    # Avoid resolve(); the file may not exist yet.
    return Path(os.path.abspath(str(Path.cwd() / expanded)))


def paths_overlap(left: Path, right: Path) -> bool:
    """Return True when two paths may refer to the same subtree."""
    left_parts = left.parts
    right_parts = right.parts
    if not left_parts or not right_parts:
        return bool(left_parts) == bool(right_parts) and bool(left_parts)
    common_len = min(len(left_parts), len(right_parts))
    return left_parts[:common_len] == right_parts[:common_len]


def should_parallelize_tool_batch(
    tool_calls,
    *,
    extract_scope_path_fn: Optional[Callable[[str, dict], Path | None]] = None,
    paths_overlap_fn: Optional[Callable[[Path, Path], bool]] = None,
) -> bool:
    """Return True when a tool-call batch is safe to run concurrently."""
    if len(tool_calls) <= 1:
        return False

    tool_names = [tc.function.name for tc in tool_calls]
    if any(name in _NEVER_PARALLEL_TOOLS for name in tool_names):
        return False

    _extract_scope = extract_scope_path_fn or extract_parallel_scope_path
    _overlap = paths_overlap_fn or paths_overlap

    reserved_paths: list[Path] = []
    for tool_call in tool_calls:
        tool_name = tool_call.function.name
        try:
            function_args = json.loads(tool_call.function.arguments)
        except Exception:
            logging.debug(
                "Could not parse args for %s — defaulting to sequential; raw=%s",
                tool_name,
                tool_call.function.arguments[:200],
            )
            return False
        if not isinstance(function_args, dict):
            logging.debug(
                "Non-dict args for %s (%s) — defaulting to sequential",
                tool_name,
                type(function_args).__name__,
            )
            return False

        if tool_name in _PATH_SCOPED_TOOLS:
            scoped_path = _extract_scope(tool_name, function_args)
            if scoped_path is None:
                return False
            if any(_overlap(scoped_path, existing) for existing in reserved_paths):
                return False
            reserved_paths.append(scoped_path)
            continue

        if tool_name not in _PARALLEL_SAFE_TOOLS:
            return False

    return True


def notify_memory_provider_of_write(
    memory_manager: Any,
    function_args: dict,
    function_result: str,
) -> None:
    """Mirror a successful built-in memory mutation to external providers."""
    if not memory_manager:
        return
    try:
        result = json.loads(function_result)
    except (json.JSONDecodeError, TypeError):
        return
    if not isinstance(result, dict) or result.get("success") is not True:
        return

    action = function_args.get("action")
    if action not in ("add", "replace", "remove"):
        return
    target = function_args.get("target", "memory")
    content = function_args.get("content", "") if action != "remove" else ""
    metadata = {}
    if action in ("replace", "remove"):
        metadata["old_text"] = function_args.get("old_text", "")

    try:
        memory_manager.on_memory_write(action, target, content or "", metadata=metadata)
    except Exception as exc:
        logger.debug("Memory provider write notification failed: %s", exc)


def invoke_tool(
    function_name: str,
    function_args: dict,
    effective_task_id: str,
    *,
    tool_call_id: Optional[str] = None,
    todo_store: Any = None,
    session_db: Any = None,
    session_id: Optional[str] = None,
    memory_store: Any = None,
    memory_manager: Any = None,
    clarify_callback: Any = None,
    parent_agent: Any = None,
    valid_tool_names: Any = None,
    handle_function_call_fn: Optional[Callable[..., str]] = None,
    notify_memory_write_fn: Optional[Callable[[dict, str], None]] = None,
) -> str:
    """Invoke a single tool and return the result string. No display logic."""
    if function_name == "todo":
        from tools.todo_tool import todo_tool as _todo_tool

        return _todo_tool(
            todos=function_args.get("todos"),
            merge=function_args.get("merge", False),
            store=todo_store,
        )
    elif function_name == "session_search":
        if not session_db:
            return json.dumps({"success": False, "error": "Session database not available."})
        from tools.session_search_tool import session_search as _session_search

        return _session_search(
            query=function_args.get("query", ""),
            role_filter=function_args.get("role_filter"),
            limit=function_args.get("limit", 3),
            db=session_db,
            current_session_id=session_id,
        )
    elif function_name == "memory":
        target = function_args.get("target", "memory")
        from tools.memory_tool import memory_tool as _memory_tool

        result = _memory_tool(
            action=function_args.get("action"),
            target=target,
            content=function_args.get("content"),
            old_text=function_args.get("old_text"),
            store=memory_store,
        )
        if notify_memory_write_fn is not None:
            notify_memory_write_fn(function_args, result)
        else:
            notify_memory_provider_of_write(memory_manager, function_args, result)
        return result
    elif memory_manager and memory_manager.has_tool(function_name):
        return memory_manager.handle_tool_call(function_name, function_args)
    elif function_name == "clarify":
        from tools.clarify_tool import clarify_tool as _clarify_tool

        return _clarify_tool(
            question=function_args.get("question", ""),
            choices=function_args.get("choices"),
            callback=clarify_callback,
        )
    elif function_name == "delegate_task":
        from tools.delegate_tool import delegate_task as _delegate_task

        return _delegate_task(
            goal=function_args.get("goal"),
            context=function_args.get("context"),
            toolsets=function_args.get("toolsets"),
            tasks=function_args.get("tasks"),
            max_iterations=function_args.get("max_iterations"),
            parent_agent=parent_agent,
        )
    else:
        return handle_function_call_fn(
            function_name,
            function_args,
            effective_task_id,
            tool_call_id=tool_call_id,
            session_id=session_id or "",
            enabled_tools=list(valid_tool_names) if valid_tool_names else None,
        )


def execute_tool_calls(
    assistant_message: Any,
    messages: list,
    effective_task_id: str,
    api_call_count: int = 0,
    *,
    set_executing_fn: Callable[[bool], None],
    should_parallelize_fn: Optional[Callable[[Any], bool]] = None,
    execute_sequential_fn: Callable[[Any, list, str, int], None],
    execute_concurrent_fn: Callable[[Any, list, str, int], None],
) -> None:
    """Execute tool calls from the assistant message, routing sequential vs concurrent."""
    tool_calls = assistant_message.tool_calls
    _should_parallelize = should_parallelize_fn or should_parallelize_tool_batch

    set_executing_fn(True)
    try:
        if not _should_parallelize(tool_calls):
            return execute_sequential_fn(assistant_message, messages, effective_task_id, api_call_count)
        return execute_concurrent_fn(assistant_message, messages, effective_task_id, api_call_count)
    finally:
        set_executing_fn(False)


def build_cancelled_tool_message(tool_call: Any) -> dict:
    """Build the standard tool-result message for an interrupted tool call."""
    return {
        "role": "tool",
        "content": (f"[Tool execution cancelled — {tool_call.function.name} was skipped due to user interrupt]"),
        "tool_call_id": tool_call.id,
    }


def parse_tool_call_arguments(raw_arguments: Any) -> dict:
    """Parse tool-call JSON arguments, returning {} on malformed or non-dict input."""
    try:
        parsed = json.loads(raw_arguments)
    except (json.JSONDecodeError, TypeError):
        return {}
    return parsed if isinstance(parsed, dict) else {}


class ToolExecutionRuntime(Protocol):
    """Narrow structural interface for AIAgent tool execution orchestration.

    Lifetime: per-call only; never stored persistently.
    Ownership: AIAgent retains exclusive ownership of all counters, checkpoints,
    callbacks, interrupt flags, and stores.
    """

    _interrupt_requested: bool
    log_prefix: str
    _turns_since_memory: int
    _iters_since_skill: int
    _checkpoint_mgr: Any
    quiet_mode: bool
    verbose_logging: bool
    log_prefix_chars: int
    tool_progress_callback: Any
    tool_start_callback: Any
    tool_complete_callback: Any
    _current_tool: Any
    _subdirectory_hints: Any
    max_iterations: int
    _print_fn: Any
    _todo_store: Any
    _session_db: Any
    session_id: Any
    _memory_store: Any
    clarify_callback: Any
    _delegate_spinner: Any
    _memory_manager: Any
    valid_tool_names: Any
    tool_delay: float

    def _invoke_tool(
        self,
        function_name: str,
        function_args: dict,
        effective_task_id: str,
        tool_call_id: str,
    ) -> str: ...
    def _should_start_quiet_spinner(self) -> bool: ...
    def _safe_print(self, message: str) -> None: ...
    def _touch_activity(self, label: str) -> None: ...
    def _get_budget_warning(self, api_call_count: int) -> str | None: ...
    def _vprint(self, message: str, force: bool = False) -> None: ...
    def _notify_memory_provider_of_write(self, function_args: dict, function_result: str) -> None: ...


def execute_tool_calls_concurrent(
    runtime: ToolExecutionRuntime,
    assistant_message: Any,
    messages: list,
    effective_task_id: str,
    api_call_count: int = 0,
    *,
    time_mod: Any = None,
    logger_obj: Any = None,
    random_mod: Any = None,
    kawaii_spinner_cls: Any = None,
    build_tool_preview_fn: Callable[..., Any],
    detect_tool_failure_fn: Callable[..., Any],
    get_cute_tool_message_fn: Callable[..., Any],
    maybe_persist_tool_result_fn: Callable[..., Any],
    enforce_turn_budget_fn: Callable[..., Any],
    get_active_env_fn: Callable[..., Any],
    max_tool_workers: int = 8,
) -> None:
    """Execute multiple tool calls concurrently using a thread pool."""
    import concurrent.futures
    import os
    import random as _stdlib_random
    import time as _stdlib_time

    _time = time_mod if time_mod is not None else _stdlib_time
    _logger = logger_obj if logger_obj is not None else logging.getLogger("run_agent")
    _random = random_mod if random_mod is not None else _stdlib_random

    tool_calls = assistant_message.tool_calls
    num_tools = len(tool_calls)

    # ── Pre-flight: interrupt check ──────────────────────────────────
    if runtime._interrupt_requested:
        print(f"{runtime.log_prefix}⚡ Interrupt: skipping {num_tools} tool call(s)")
        for tc in tool_calls:
            messages.append(build_cancelled_tool_message(tc))
        return

    # ── Parse args + pre-execution bookkeeping ───────────────────────
    parsed_calls = []  # list of (tool_call, function_name, function_args)
    for tool_call in tool_calls:
        function_name = tool_call.function.name

        # Reset nudge counters
        if function_name == "memory":
            runtime._turns_since_memory = 0
        elif function_name == "skill_manage":
            runtime._iters_since_skill = 0

        function_args = parse_tool_call_arguments(tool_call.function.arguments)

        # Checkpoint for file-mutating tools
        if function_name in ("write_file", "patch") and runtime._checkpoint_mgr.enabled:
            try:
                file_path = function_args.get("path", "")
                if file_path:
                    work_dir = runtime._checkpoint_mgr.get_working_dir_for_path(file_path)
                    runtime._checkpoint_mgr.ensure_checkpoint(work_dir, f"before {function_name}")
            except Exception:
                pass

        # Checkpoint before destructive terminal commands
        if function_name == "terminal" and runtime._checkpoint_mgr.enabled:
            try:
                cmd = function_args.get("command", "")
                if is_destructive_command(cmd):
                    cwd = function_args.get("workdir") or os.getenv("TERMINAL_CWD", os.getcwd())
                    runtime._checkpoint_mgr.ensure_checkpoint(cwd, f"before terminal: {cmd[:60]}")
            except Exception:
                pass

        parsed_calls.append((tool_call, function_name, function_args))

    # ── Logging / callbacks ──────────────────────────────────────────
    tool_names_str = ", ".join(name for _, name, _ in parsed_calls)
    if not runtime.quiet_mode:
        print(f"  ⚡ Concurrent: {num_tools} tool calls — {tool_names_str}")
        for i, (_tc, name, args) in enumerate(parsed_calls, 1):
            args_str = json.dumps(args, ensure_ascii=False)
            if runtime.verbose_logging:
                print(f"  📞 Tool {i}: {name}({list(args.keys())})")
                print(f"     Args: {args_str}")
            else:
                args_preview = args_str[: runtime.log_prefix_chars] + "..." if len(args_str) > runtime.log_prefix_chars else args_str
                print(f"  📞 Tool {i}: {name}({list(args.keys())}) - {args_preview}")

    for _tc, name, args in parsed_calls:
        if runtime.tool_progress_callback:
            try:
                preview = build_tool_preview_fn(name, args)
                runtime.tool_progress_callback("tool.started", name, preview, args)
            except Exception as cb_err:
                logging.debug(f"Tool progress callback error: {cb_err}")

    for tc, name, args in parsed_calls:
        if runtime.tool_start_callback:
            try:
                runtime.tool_start_callback(tc.id, name, args)
            except Exception as cb_err:
                logging.debug(f"Tool start callback error: {cb_err}")

    # ── Concurrent execution ─────────────────────────────────────────
    results: list[Any] = [None] * num_tools

    def _run_tool(index: int, tool_call: Any, function_name: str, function_args: dict) -> None:
        """Worker function executed in a thread."""
        start = _time.time()
        try:
            result = runtime._invoke_tool(function_name, function_args, effective_task_id, tool_call.id)
        except Exception as tool_error:
            result = f"Error executing tool '{function_name}': {tool_error}"
            _logger.error("_invoke_tool raised for %s: %s", function_name, tool_error, exc_info=True)
        duration = _time.time() - start
        is_error, _ = detect_tool_failure_fn(function_name, result)
        if is_error:
            _logger.info("tool %s failed (%.2fs): %s", function_name, duration, result[:200])
        else:
            _logger.info("tool %s completed (%.2fs, %d chars)", function_name, duration, len(result))
        results[index] = (function_name, function_args, result, duration, is_error)

    spinner = None
    if runtime.quiet_mode and not runtime.tool_progress_callback and runtime._should_start_quiet_spinner():
        face = _random.choice(kawaii_spinner_cls.KAWAII_WAITING)
        spinner = kawaii_spinner_cls(f"{face} ⚡ running {num_tools} tools concurrently", spinner_type="dots", print_fn=runtime._print_fn)
        spinner.start()

    try:
        max_workers = min(num_tools, max_tool_workers)
        with concurrent.futures.ThreadPoolExecutor(max_workers=max_workers) as executor:
            futures = []
            for i, (tc, name, args) in enumerate(parsed_calls):
                f = executor.submit(_run_tool, i, tc, name, args)
                futures.append(f)

            concurrent.futures.wait(futures)
    finally:
        if spinner:
            completed = sum(1 for r in results if r is not None)
            total_dur = sum(r[3] for r in results if r is not None)
            spinner.stop(f"⚡ {completed}/{num_tools} tools completed in {total_dur:.1f}s total")

    # ── Post-execution: display per-tool results ─────────────────────
    for i, (tc, name, args) in enumerate(parsed_calls):
        r = results[i]
        if r is None:
            function_result = f"Error executing tool '{name}': thread did not return a result"
            tool_duration = 0.0
        else:
            function_name, function_args, function_result, tool_duration, is_error = r

            if is_error:
                result_preview = function_result[:200] if len(function_result) > 200 else function_result
                _logger.warning("Tool %s returned error (%.2fs): %s", function_name, tool_duration, result_preview)

            if runtime.tool_progress_callback:
                try:
                    runtime.tool_progress_callback(
                        "tool.completed",
                        function_name,
                        None,
                        None,
                        duration=tool_duration,
                        is_error=is_error,
                    )
                except Exception as cb_err:
                    logging.debug(f"Tool progress callback error: {cb_err}")

            if runtime.verbose_logging:
                logging.debug(f"Tool {function_name} completed in {tool_duration:.2f}s")
                logging.debug(f"Tool result ({len(function_result)} chars): {function_result}")

        if runtime.quiet_mode:
            cute_msg = get_cute_tool_message_fn(name, args, tool_duration, result=function_result)
            runtime._safe_print(f"  {cute_msg}")
        elif not runtime.quiet_mode:
            if runtime.verbose_logging:
                print(f"  ✅ Tool {i + 1} completed in {tool_duration:.2f}s")
                print(f"     Result: {function_result}")
            else:
                response_preview = (
                    function_result[: runtime.log_prefix_chars] + "..."
                    if len(function_result) > runtime.log_prefix_chars
                    else function_result
                )
                print(f"  ✅ Tool {i + 1} completed in {tool_duration:.2f}s - {response_preview}")

        runtime._current_tool = None
        runtime._touch_activity(f"tool completed: {name} ({tool_duration:.1f}s)")

        if runtime.tool_complete_callback:
            try:
                runtime.tool_complete_callback(tc.id, name, args, function_result)
            except Exception as cb_err:
                logging.debug(f"Tool complete callback error: {cb_err}")

        function_result = maybe_persist_tool_result_fn(
            content=function_result,
            tool_name=name,
            tool_use_id=tc.id,
            env=get_active_env_fn(effective_task_id),
        )

        function_result = _apply_output_budget(name, function_result, getattr(runtime, "session_id", None))

        subdir_hints = runtime._subdirectory_hints.check_tool_call(name, args)
        if subdir_hints:
            function_result += subdir_hints

        tool_msg = {
            "role": "tool",
            "content": function_result,
            "tool_call_id": tc.id,
        }
        messages.append(tool_msg)

    # ── Per-turn aggregate budget enforcement ─────────────────────────
    num_tools = len(parsed_calls)
    if num_tools > 0:
        turn_tool_msgs = messages[-num_tools:]
        enforce_turn_budget_fn(turn_tool_msgs, env=get_active_env_fn(effective_task_id))

    # ── Budget pressure injection ────────────────────────────────────
    budget_warning = runtime._get_budget_warning(api_call_count)
    if budget_warning and messages and messages[-1].get("role") == "tool":
        last_content = messages[-1]["content"]
        try:
            parsed = json.loads(last_content)
            if isinstance(parsed, dict):
                parsed["_budget_warning"] = budget_warning
                messages[-1]["content"] = json.dumps(parsed, ensure_ascii=False)
            else:
                messages[-1]["content"] = last_content + f"\n\n{budget_warning}"
        except (json.JSONDecodeError, TypeError):
            messages[-1]["content"] = last_content + f"\n\n{budget_warning}"
        if not runtime.quiet_mode:
            remaining = runtime.max_iterations - api_call_count
            tier = "⚠️  WARNING" if remaining <= runtime.max_iterations * 0.1 else "💡 CAUTION"
            print(f"{runtime.log_prefix}{tier}: {remaining} iterations remaining")


def execute_tool_calls_sequential(
    runtime: ToolExecutionRuntime,
    assistant_message: Any,
    messages: list,
    effective_task_id: str,
    api_call_count: int = 0,
    *,
    time_mod: Any = None,
    logger_obj: Any = None,
    random_mod: Any = None,
    kawaii_spinner_cls: Any = None,
    build_tool_preview_fn: Callable[..., Any],
    detect_tool_failure_fn: Callable[..., Any],
    get_cute_tool_message_fn: Callable[..., Any],
    get_tool_emoji_fn: Callable[..., Any],
    handle_function_call_fn: Callable[..., Any],
    maybe_persist_tool_result_fn: Callable[..., Any],
    enforce_turn_budget_fn: Callable[..., Any],
    get_active_env_fn: Callable[..., Any],
) -> None:
    """Execute tool calls sequentially."""
    import os
    import random as _stdlib_random
    import time as _stdlib_time

    _time = time_mod if time_mod is not None else _stdlib_time
    _logger = logger_obj if logger_obj is not None else logging.getLogger("run_agent")
    _random = random_mod if random_mod is not None else _stdlib_random

    for i, tool_call in enumerate(assistant_message.tool_calls, 1):
        if runtime._interrupt_requested:
            remaining_calls = assistant_message.tool_calls[i - 1 :]
            if remaining_calls:
                runtime._vprint(f"{runtime.log_prefix}⚡ Interrupt: skipping {len(remaining_calls)} tool call(s)", force=True)
            for skipped_tc in remaining_calls:
                messages.append(build_cancelled_tool_message(skipped_tc))
            break

        function_name = tool_call.function.name

        if function_name == "memory":
            runtime._turns_since_memory = 0
        elif function_name == "skill_manage":
            runtime._iters_since_skill = 0

        try:
            function_args = json.loads(tool_call.function.arguments)
        except json.JSONDecodeError as e:
            logging.warning(f"Unexpected JSON error after validation: {e}")
            function_args = {}
        if not isinstance(function_args, dict):
            function_args = {}

        if not runtime.quiet_mode:
            args_str = json.dumps(function_args, ensure_ascii=False)
            if runtime.verbose_logging:
                print(f"  📞 Tool {i}: {function_name}({list(function_args.keys())})")
                print(f"     Args: {args_str}")
            else:
                args_preview = args_str[: runtime.log_prefix_chars] + "..." if len(args_str) > runtime.log_prefix_chars else args_str
                print(f"  📞 Tool {i}: {function_name}({list(function_args.keys())}) - {args_preview}")

        runtime._current_tool = function_name
        runtime._touch_activity(f"executing tool: {function_name}")

        if runtime.tool_progress_callback:
            try:
                preview = build_tool_preview_fn(function_name, function_args)
                runtime.tool_progress_callback("tool.started", function_name, preview, function_args)
            except Exception as cb_err:
                logging.debug(f"Tool progress callback error: {cb_err}")

        if runtime.tool_start_callback:
            try:
                runtime.tool_start_callback(tool_call.id, function_name, function_args)
            except Exception as cb_err:
                logging.debug(f"Tool start callback error: {cb_err}")

        if function_name in ("write_file", "patch") and runtime._checkpoint_mgr.enabled:
            try:
                file_path = function_args.get("path", "")
                if file_path:
                    work_dir = runtime._checkpoint_mgr.get_working_dir_for_path(file_path)
                    runtime._checkpoint_mgr.ensure_checkpoint(work_dir, f"before {function_name}")
            except Exception:
                pass

        if function_name == "terminal" and runtime._checkpoint_mgr.enabled:
            try:
                cmd = function_args.get("command", "")
                if is_destructive_command(cmd):
                    cwd = function_args.get("workdir") or os.getenv("TERMINAL_CWD", os.getcwd())
                    runtime._checkpoint_mgr.ensure_checkpoint(cwd, f"before terminal: {cmd[:60]}")
            except Exception:
                pass

        tool_start_time = _time.time()

        if function_name == "todo":
            from tools.todo_tool import todo_tool as _todo_tool

            function_result = _todo_tool(
                todos=function_args.get("todos"),
                merge=function_args.get("merge", False),
                store=runtime._todo_store,
            )
            tool_duration = _time.time() - tool_start_time
            if runtime.quiet_mode:
                runtime._vprint(f"  {get_cute_tool_message_fn('todo', function_args, tool_duration, result=function_result)}")
        elif function_name == "session_search":
            if not runtime._session_db:
                function_result = json.dumps({"success": False, "error": "Session database not available."})
            else:
                from tools.session_search_tool import session_search as _session_search

                function_result = _session_search(
                    query=function_args.get("query", ""),
                    role_filter=function_args.get("role_filter"),
                    limit=function_args.get("limit", 3),
                    db=runtime._session_db,
                    current_session_id=runtime.session_id,
                )
            tool_duration = _time.time() - tool_start_time
            if runtime.quiet_mode:
                runtime._vprint(f"  {get_cute_tool_message_fn('session_search', function_args, tool_duration, result=function_result)}")
        elif function_name == "memory":
            target = function_args.get("target", "memory")
            from tools.memory_tool import memory_tool as _memory_tool

            function_result = _memory_tool(
                action=function_args.get("action"),
                target=target,
                content=function_args.get("content"),
                old_text=function_args.get("old_text"),
                store=runtime._memory_store,
            )
            runtime._notify_memory_provider_of_write(function_args, function_result)
            tool_duration = _time.time() - tool_start_time
            if runtime.quiet_mode:
                runtime._vprint(f"  {get_cute_tool_message_fn('memory', function_args, tool_duration, result=function_result)}")
        elif function_name == "clarify":
            from tools.clarify_tool import clarify_tool as _clarify_tool

            function_result = _clarify_tool(
                question=function_args.get("question", ""),
                choices=function_args.get("choices"),
                callback=runtime.clarify_callback,
            )
            tool_duration = _time.time() - tool_start_time
            if runtime.quiet_mode:
                runtime._vprint(f"  {get_cute_tool_message_fn('clarify', function_args, tool_duration, result=function_result)}")
        elif function_name == "delegate_task":
            from tools.delegate_tool import delegate_task as _delegate_task

            tasks_arg = function_args.get("tasks")
            if tasks_arg and isinstance(tasks_arg, list):
                spinner_label = f"🔀 delegating {len(tasks_arg)} tasks"
            else:
                goal_preview = (function_args.get("goal") or "")[:30]
                spinner_label = f"🔀 {goal_preview}" if goal_preview else "🔀 delegating"
            spinner = None
            if runtime.quiet_mode and not runtime.tool_progress_callback and runtime._should_start_quiet_spinner():
                face = _random.choice(kawaii_spinner_cls.KAWAII_WAITING)
                spinner = kawaii_spinner_cls(f"{face} {spinner_label}", spinner_type="dots", print_fn=runtime._print_fn)
                spinner.start()
            runtime._delegate_spinner = spinner
            _delegate_result = None
            try:
                function_result = _delegate_task(
                    goal=function_args.get("goal"),
                    context=function_args.get("context"),
                    toolsets=function_args.get("toolsets"),
                    tasks=tasks_arg,
                    max_iterations=function_args.get("max_iterations"),
                    parent_agent=runtime,
                )
                _delegate_result = function_result
            finally:
                runtime._delegate_spinner = None
                tool_duration = _time.time() - tool_start_time
                cute_msg = get_cute_tool_message_fn("delegate_task", function_args, tool_duration, result=_delegate_result)
                if spinner:
                    spinner.stop(cute_msg)
                elif runtime.quiet_mode:
                    runtime._vprint(f"  {cute_msg}")
        elif runtime._memory_manager and runtime._memory_manager.has_tool(function_name):
            spinner = None
            if runtime.quiet_mode and not runtime.tool_progress_callback:
                face = _random.choice(kawaii_spinner_cls.KAWAII_WAITING)
                emoji = get_tool_emoji_fn(function_name)
                preview = build_tool_preview_fn(function_name, function_args) or function_name
                spinner = kawaii_spinner_cls(f"{face} {emoji} {preview}", spinner_type="dots", print_fn=runtime._print_fn)
                spinner.start()
            _mem_result = None
            try:
                function_result = runtime._memory_manager.handle_tool_call(function_name, function_args)
                _mem_result = function_result
            except Exception as tool_error:
                function_result = json.dumps({"error": f"Memory tool '{function_name}' failed: {tool_error}"})
                _logger.error("memory_manager.handle_tool_call raised for %s: %s", function_name, tool_error, exc_info=True)
            finally:
                tool_duration = _time.time() - tool_start_time
                cute_msg = get_cute_tool_message_fn(function_name, function_args, tool_duration, result=_mem_result)
                if spinner:
                    spinner.stop(cute_msg)
                elif runtime.quiet_mode:
                    runtime._vprint(f"  {cute_msg}")
        elif runtime.quiet_mode:
            spinner = None
            if not runtime.tool_progress_callback:
                face = _random.choice(kawaii_spinner_cls.KAWAII_WAITING)
                emoji = get_tool_emoji_fn(function_name)
                preview = build_tool_preview_fn(function_name, function_args) or function_name
                spinner = kawaii_spinner_cls(f"{face} {emoji} {preview}", spinner_type="dots", print_fn=runtime._print_fn)
                spinner.start()
            _spinner_result = None
            try:
                function_result = handle_function_call_fn(
                    function_name,
                    function_args,
                    effective_task_id,
                    tool_call_id=tool_call.id,
                    session_id=runtime.session_id or "",
                    enabled_tools=list(runtime.valid_tool_names) if runtime.valid_tool_names else None,
                )
                _spinner_result = function_result
            except Exception as tool_error:
                function_result = f"Error executing tool '{function_name}': {tool_error}"
                _logger.error("handle_function_call raised for %s: %s", function_name, tool_error, exc_info=True)
            finally:
                tool_duration = _time.time() - tool_start_time
                cute_msg = get_cute_tool_message_fn(function_name, function_args, tool_duration, result=_spinner_result)
                if spinner:
                    spinner.stop(cute_msg)
                else:
                    runtime._vprint(f"  {cute_msg}")
        else:
            try:
                function_result = handle_function_call_fn(
                    function_name,
                    function_args,
                    effective_task_id,
                    tool_call_id=tool_call.id,
                    session_id=runtime.session_id or "",
                    enabled_tools=list(runtime.valid_tool_names) if runtime.valid_tool_names else None,
                )
            except Exception as tool_error:
                function_result = f"Error executing tool '{function_name}': {tool_error}"
                _logger.error("handle_function_call raised for %s: %s", function_name, tool_error, exc_info=True)
            tool_duration = _time.time() - tool_start_time

        result_preview = (
            function_result if runtime.verbose_logging else (function_result[:200] if len(function_result) > 200 else function_result)
        )

        _is_error_result, _ = detect_tool_failure_fn(function_name, function_result)
        if _is_error_result:
            _logger.warning("Tool %s returned error (%.2fs): %s", function_name, tool_duration, result_preview)
        else:
            _logger.info("tool %s completed (%.2fs, %d chars)", function_name, tool_duration, len(function_result))

        if runtime.tool_progress_callback:
            try:
                runtime.tool_progress_callback(
                    "tool.completed",
                    function_name,
                    None,
                    None,
                    duration=tool_duration,
                    is_error=_is_error_result,
                )
            except Exception as cb_err:
                logging.debug(f"Tool progress callback error: {cb_err}")

        runtime._current_tool = None
        runtime._touch_activity(f"tool completed: {function_name} ({tool_duration:.1f}s)")

        if runtime.verbose_logging:
            logging.debug(f"Tool {function_name} completed in {tool_duration:.2f}s")
            logging.debug(f"Tool result ({len(function_result)} chars): {function_result}")

        if runtime.tool_complete_callback:
            try:
                runtime.tool_complete_callback(tool_call.id, function_name, function_args, function_result)
            except Exception as cb_err:
                logging.debug(f"Tool complete callback error: {cb_err}")

        function_result = maybe_persist_tool_result_fn(
            content=function_result,
            tool_name=function_name,
            tool_use_id=tool_call.id,
            env=get_active_env_fn(effective_task_id),
        )

        function_result = _apply_output_budget(function_name, function_result, getattr(runtime, "session_id", None))

        subdir_hints = runtime._subdirectory_hints.check_tool_call(function_name, function_args)
        if subdir_hints:
            function_result += subdir_hints

        tool_msg = {"role": "tool", "content": function_result, "tool_call_id": tool_call.id}
        messages.append(tool_msg)

        if not runtime.quiet_mode:
            if runtime.verbose_logging:
                print(f"  ✅ Tool {i} completed in {tool_duration:.2f}s")
                print(f"     Result: {function_result}")
            else:
                response_preview = (
                    function_result[: runtime.log_prefix_chars] + "..."
                    if len(function_result) > runtime.log_prefix_chars
                    else function_result
                )
                print(f"  ✅ Tool {i} completed in {tool_duration:.2f}s - {response_preview}")

        if runtime._interrupt_requested and i < len(assistant_message.tool_calls):
            remaining = len(assistant_message.tool_calls) - i
            runtime._vprint(f"{runtime.log_prefix}⚡ Interrupt: skipping {remaining} remaining tool call(s)", force=True)
            for skipped_tc in assistant_message.tool_calls[i:]:
                skipped_name = skipped_tc.function.name
                skip_msg = {
                    "role": "tool",
                    "content": f"[Tool execution skipped — {skipped_name} was not started. User sent a new message]",
                    "tool_call_id": skipped_tc.id,
                }
                messages.append(skip_msg)
            break

        if runtime.tool_delay > 0 and i < len(assistant_message.tool_calls):
            _time.sleep(runtime.tool_delay)

    # ── Per-turn aggregate budget enforcement ─────────────────────────
    num_tools_seq = len(assistant_message.tool_calls)
    if num_tools_seq > 0:
        enforce_turn_budget_fn(messages[-num_tools_seq:], env=get_active_env_fn(effective_task_id))

    # ── Budget pressure injection ─────────────────────────────────
    budget_warning = runtime._get_budget_warning(api_call_count)
    if budget_warning and messages and messages[-1].get("role") == "tool":
        last_content = messages[-1]["content"]
        try:
            parsed = json.loads(last_content)
            if isinstance(parsed, dict):
                parsed["_budget_warning"] = budget_warning
                messages[-1]["content"] = json.dumps(parsed, ensure_ascii=False)
            else:
                messages[-1]["content"] = last_content + f"\n\n{budget_warning}"
        except (json.JSONDecodeError, TypeError):
            messages[-1]["content"] = last_content + f"\n\n{budget_warning}"
        if not runtime.quiet_mode:
            remaining = runtime.max_iterations - api_call_count
            tier = "⚠️  WARNING" if remaining <= runtime.max_iterations * 0.1 else "💡 CAUTION"
            print(f"{runtime.log_prefix}{tier}: {remaining} iterations remaining")
