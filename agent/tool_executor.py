"""Tool execution, safety, and parallelism helpers for Hermes Agent.

Never imports ``run_agent``. ``AIAgent`` retains ownership of agent-wide
state, tool registry references, memory providers, and thread-pool budgets.
"""

import json
import logging
import os
import re
from pathlib import Path
from typing import Any, Callable, Optional

logger = logging.getLogger(__name__)

_NEVER_PARALLEL_TOOLS = frozenset({"clarify"})

_PARALLEL_SAFE_TOOLS = frozenset({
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
})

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
        memory_manager.on_memory_write(
            action, target, content or "", metadata=metadata
        )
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
            return execute_sequential_fn(
                assistant_message, messages, effective_task_id, api_call_count
            )
        return execute_concurrent_fn(
            assistant_message, messages, effective_task_id, api_call_count
        )
    finally:
        set_executing_fn(False)


def build_cancelled_tool_message(tool_call: Any) -> dict:
    """Build the standard tool-result message for an interrupted tool call."""
    return {
        "role": "tool",
        "content": (
            f"[Tool execution cancelled — {tool_call.function.name} "
            "was skipped due to user interrupt]"
        ),
        "tool_call_id": tool_call.id,
    }


def parse_tool_call_arguments(raw_arguments: Any) -> dict:
    """Parse tool-call JSON arguments, returning {} on malformed or non-dict input."""
    try:
        parsed = json.loads(raw_arguments)
    except (json.JSONDecodeError, TypeError):
        return {}
    return parsed if isinstance(parsed, dict) else {}
