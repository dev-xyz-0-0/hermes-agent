# Session and Trajectory Persistence Extraction Plan (Phase 4.0)

**Date:** 2026-12-11  
**Target Modules:** `agent/trajectory.py` (P4.1–P4.3), `agent/session_persistence.py` (P4.4)  
**Source Module:** `run_agent.py`

---

## 1. Symbol Inventory & Classification

| Symbol (in `run_agent.py`) | Signature | Class | `AIAgent` State Deps | Runtime / Patch Targets | Side Effects |
|---|---|---|---|---|---|
| `_clean_session_content` | `@staticmethod (content: str) -> str` | **A** | None | `convert_scratchpad_to_think` | Pure |
| `_format_tools_for_system_message` | `(self) -> str` | **A** | `self.tools` | None | Pure |
| `_get_messages_up_to_last_assistant` | `(self, messages: List[Dict]) -> List[Dict]` | **A** | None | None | Pure |
| `_convert_to_trajectory_format` | `(self, messages, user_query, completed) -> List[Dict[str, Any]]` | **B** | `self.tools` (via `_format_tools_for_system_message`) | `self._format_tools_for_system_message`, `convert_scratchpad_to_think` | Pure |
| `_save_trajectory` | `(self, messages, user_query, completed)` | **C** | `self.save_trajectories`, `self.model` | `self._convert_to_trajectory_format`, `_save_trajectory_to_file` | Appends JSONL file |
| `_apply_persist_user_message_override` | `(self, messages: List[Dict]) -> None` | **A** | `self._persist_user_message_idx`, `self._persist_user_message_override` | None | Mutates `messages[idx]["content"]` in-place |
| `_flush_messages_to_session_db` | `(self, messages, conversation_history=None)` | **D** | `self._session_db`, `self.session_id`, `self.platform`, `self.model`, `self._last_flushed_db_idx` | `self._apply_persist_user_message_override`, `self._session_db.ensure_session`, `append_message` | Writes SQLite, updates `_last_flushed_db_idx` |
| `_save_session_log` | `(self, messages=None)` | **C** | `self._session_messages`, `self.session_log_file`, `self.session_id`, `self.model`, `self.base_url`, `self.platform`, `self.session_start`, `self._cached_system_prompt`, `self.tools`, `self.verbose_logging` | `self._clean_session_content`, `run_agent.atomic_json_write` | Atomic JSON write to `session_log_file` |
| `_persist_session` | `(self, messages, conversation_history=None)` | **E** | `self.persist_session`, `self._session_messages` | `self._apply_persist_user_message_override`, `self._save_session_log`, `self._flush_messages_to_session_db` | Orchestrates JSON + SQLite persistence |

---

## 2. Extraction Targets

- **P4.1–P4.3 (`agent/trajectory.py`):** `clean_session_content`, `format_tools_for_system_message`, `get_messages_up_to_last_assistant`, `convert_to_trajectory_format` (with `format_tools_fn` injection). `save_trajectory` already lives in `agent/trajectory.py`.
- **P4.4 (`agent/session_persistence.py`):** `apply_persist_user_message_override`, `flush_messages_to_session_db`, `save_session_log` (with `atomic_write_fn=atomic_json_write` resolved at invocation time).
- **`AIAgent` remains the sole owner** of `session_id`, `_session_db`, `_session_messages`, `_last_flushed_db_idx`, `session_log_file`, and `_persist_session` orchestration.
