"""Session JSON log and SQLite history persistence helpers for Hermes Agent.

Never imports ``run_agent``. ``AIAgent`` retains ownership of ``session_id``,
``_session_db``, ``_session_messages``, ``_last_flushed_db_idx``, and
``session_log_file``.
"""

import json
import logging
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

logger = logging.getLogger(__name__)


def apply_persist_user_message_override(
    messages: List[Dict],
    idx: Optional[int],
    override: Optional[str],
) -> None:
    """Rewrite the current-turn user message in-place before persistence/return."""
    if override is None or idx is None:
        return
    if 0 <= idx < len(messages):
        msg = messages[idx]
        if isinstance(msg, dict) and msg.get("role") == "user":
            msg["content"] = override


def flush_messages_to_session_db(
    session_db: Any,
    session_id: str,
    messages: List[Dict],
    conversation_history: Optional[List[Dict]] = None,
    *,
    last_flushed_db_idx: int = 0,
    platform: Optional[str] = None,
    model: str = "",
) -> int:
    """Persist un-flushed messages to the SQLite session store and return new index."""
    if not session_db:
        return last_flushed_db_idx
    try:
        session_db.ensure_session(
            session_id,
            source=platform or "cli",
            model=model,
        )
        start_idx = len(conversation_history) if conversation_history else 0
        flush_from = max(start_idx, last_flushed_db_idx)
        for msg in messages[flush_from:]:
            role = msg.get("role", "unknown")
            content = msg.get("content")
            tool_calls_data = None
            if hasattr(msg, "tool_calls") and msg.tool_calls:
                tool_calls_data = [
                    {"name": tc.function.name, "arguments": tc.function.arguments}
                    for tc in msg.tool_calls
                ]
            elif isinstance(msg.get("tool_calls"), list):
                tool_calls_data = msg["tool_calls"]
            session_db.append_message(
                session_id=session_id,
                role=role,
                content=content,
                tool_name=msg.get("tool_name"),
                tool_calls=tool_calls_data,
                tool_call_id=msg.get("tool_call_id"),
                finish_reason=msg.get("finish_reason"),
                reasoning=msg.get("reasoning") if role == "assistant" else None,
                reasoning_details=msg.get("reasoning_details") if role == "assistant" else None,
                codex_reasoning_items=msg.get("codex_reasoning_items") if role == "assistant" else None,
            )
        return len(messages)
    except Exception as e:
        logger.warning("Session DB append_message failed: %s", e)
        return last_flushed_db_idx


def save_session_log(
    messages: Optional[List[Dict[str, Any]]],
    *,
    session_log_file: Path,
    session_id: str,
    model: str,
    base_url: str,
    platform: Optional[str],
    session_start: datetime,
    cached_system_prompt: Optional[str],
    tools: Optional[List[Dict[str, Any]]],
    verbose_logging: bool = False,
    clean_content_fn: Optional[Callable[[str], str]] = None,
    atomic_write_fn: Optional[Callable[..., Any]] = None,
) -> None:
    """Save the full raw session to a JSON file, guarding against clobbering larger logs."""
    if not messages:
        return

    try:
        cleaned = []
        for msg in messages:
            if msg.get("role") == "assistant" and msg.get("content"):
                msg = dict(msg)
                msg["content"] = clean_content_fn(msg["content"]) if clean_content_fn else msg["content"]
            cleaned.append(msg)

        if session_log_file.exists():
            try:
                existing = json.loads(session_log_file.read_text(encoding="utf-8"))
                existing_count = existing.get("message_count", len(existing.get("messages", [])))
                if existing_count > len(cleaned):
                    logging.debug(
                        "Skipping session log overwrite: existing has %d messages, current has %d",
                        existing_count,
                        len(cleaned),
                    )
                    return
            except Exception:
                pass  # corrupted existing file — allow the overwrite

        entry = {
            "session_id": session_id,
            "model": model,
            "base_url": base_url,
            "platform": platform,
            "session_start": session_start.isoformat(),
            "last_updated": datetime.now().isoformat(),
            "system_prompt": cached_system_prompt or "",
            "tools": tools or [],
            "message_count": len(cleaned),
            "messages": cleaned,
        }

        if atomic_write_fn is not None:
            atomic_write_fn(
                session_log_file,
                entry,
                indent=2,
                default=str,
            )
    except Exception as e:
        if verbose_logging:
            logging.warning(f"Failed to save session log: {e}")
