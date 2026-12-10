# `run_agent.py` Compatibility Inventory (Phase 0)

**Date:** 2026-12-10

---

## 1. Non-Test Imports from `run_agent`

| File | Line | Import |
|---|---:|---|
| `acp_adapter/session.py` | 433 | `from run_agent import AIAgent` |
| `batch_runner.py` | 38 | `from run_agent import AIAgent` |
| `cli.py` | 563 | `from run_agent import AIAgent` |
| `cli.py` | 6639 | `from run_agent import _sanitize_surrogates` |
| `cron/scheduler.py` | 715 | `from run_agent import AIAgent` |
| `gateway/builtin_hooks/boot_md.py` | 48 | `from run_agent import AIAgent` |
| `gateway/platforms/api_server.py` | 428 | `from run_agent import AIAgent` |
| `gateway/run.py` | 672, 2850, 4982, 5151, 5466, 7275 | `from run_agent import AIAgent` |
| `rl_cli.py` | 55 | `from run_agent import AIAgent` |
| `tools/delegate_tool.py` | 222 | `from run_agent import AIAgent` |

---

## 2. Test Imports from `run_agent` (48 files)

Exported symbols imported by tests that **must remain importable from `run_agent`** with preserved identities:

- `AIAgent`
- `IterationBudget`
- `ModelStreamTimeout`
- `_CompressionControl`
- `_SafeWriter`
- `_extract_parallel_scope_path`
- `_paths_overlap`
- `_should_parallelize_tool_batch`
- `_strip_budget_warnings_from_history`

Additionally, `_sanitize_surrogates` is imported by `cli.py`, and `_RecoveryCheckpoint` is part of the internal recovery contract.

---

## 3. Patch & Monkeypatch Targets on `run_agent.*`

All extracted helpers/classes called by `run_agent.py` must resolve these attributes from the `run_agent` module at **invocation time** (not import time), or remain bound on `AIAgent` / `run_agent`:

- **Module-level dependencies patched in tests:**
  - `run_agent.OpenAI` (22 test files)
  - `run_agent.get_tool_definitions` (19 test files)
  - `run_agent.check_toolset_requirements` (18 test files)
  - `run_agent.handle_function_call` (4 test files)
  - `run_agent._hermes_home` (2 test files)
  - `run_agent.fetch_model_metadata` (2 test files)
  - `run_agent._set_interrupt` (1 test file)
  - `run_agent.atomic_json_write` (1 test file)
  - `run_agent.build_nous_subscription_prompt` (1 test file)
  - `run_agent.build_skills_system_prompt` (1 test file)
  - `run_agent.get_toolset_for_tool` (1 test file)
  - `run_agent.jittered_backoff` (1 test file)
  - `run_agent.time` (1 test file)
- **`AIAgent` class/method patch targets:**
  - `run_agent.AIAgent` (14 test files)
  - `run_agent.AIAgent.__init__` (3 test files)
  - `run_agent.AIAgent._build_system_prompt` (2 test files)
  - `run_agent.AIAgent.run_conversation` (2 test files)
  - `run_agent.AIAgent._interruptible_api_call` (2 test files)
  - `run_agent.AIAgent._interruptible_streaming_api_call` (1 test file)
  - `run_agent.AIAgent._create_request_openai_client` (1 test file)
  - `run_agent.AIAgent._close_request_openai_client` (1 test file)

---

## 4. Direct Calls to `AIAgent` Private Methods Outside `run_agent.py`

### Non-Test Callers
- `acp_adapter/server.py`, `cli.py` → `agent._compress_context(...)`
- `batch_runner.py` → `agent._convert_to_trajectory_format(...)`
- `cli.py` → `agent._invalidate_system_prompt(...)`
- `cli.py` → `agent._persist_session(...)`

### Test Callers
- **10 test files** construct minimal agents via `AIAgent.__new__(AIAgent)` without running `__init__`.
- **60 distinct private methods** on `AIAgent` are called directly by tests (including `_build_api_kwargs`, `_build_assistant_message`, `_build_system_prompt`, `_compress_context`, `_execute_tool_calls*`, `_extract_reasoning`, `_flush_messages_to_session_db`, `_handle_max_iterations`, `_interruptible_*api_call`, `_normalize_codex_response`, `_preflight_codex_*`, `_recover_with_credential_pool`, `_restore_primary_runtime`, `_run_codex_*`, `_sanitize_api_messages`, `_try_activate_fallback`, `_try_recover_primary_transport`, `_try_refresh_*_client_credentials`, etc.).
- Therefore, extracted helpers must be delegated to from thin `AIAgent` methods (preserving method names, signatures, and `self` state mutations) rather than deleting or renaming those methods.

---

## 5. `AIAgent` Subclasses

Found 6 test subclasses (all in tests, none in production code):
- `tests/run_agent/test_context_token_tracking.py`: `class _A(run_agent.AIAgent)`
- `tests/run_agent/test_anthropic_error_handling.py`: `class _Agent(run_agent.AIAgent)`, `_Auth401ThenSuccessAgent`, `_Auth401AlwaysFailAgent`, `_PromptTooLongThenSuccessAgent`
- `tests/cron/test_codex_execution_paths.py`: `class _Codex401ThenSuccessAgent(run_agent.AIAgent)`

---

## 6. Preserved Public Signatures & Properties

- `AIAgent.base_url` (`@property` + `@base_url.setter`, sets `self._base_url` and `self._base_url_lower`)
- `AIAgent.is_interrupted` (`@property`)
- `AIAgent.__init__(self, base_url=None, api_key=None, provider=None, api_mode=None, acp_command=None, acp_args=None, command=None, args=None, model='', max_iterations=90, tool_delay=1.0, enabled_toolsets=None, disabled_toolsets=None, save_trajectories=False, verbose_logging=False, quiet_mode=False, ephemeral_system_prompt=None, log_prefix_chars=100, log_prefix='', providers_allowed=None, providers_ignored=None, providers_order=None, provider_sort=None, provider_require_parameters=False, provider_data_collection=None, session_id=None, tool_progress_callback=None, tool_start_callback=None, tool_complete_callback=None, thinking_callback=None, reasoning_callback=None, clarify_callback=None, step_callback=None, stream_delta_callback=None, tool_gen_callback=None, status_callback=None, max_tokens=None, reasoning_config=None, prefill_messages=None, platform=None, user_id=None, chat_id=None, thread_id=None, skip_context_files=False, skip_memory=False, session_db=None, parent_session_id=None, iteration_budget=None, fallback_model=None, credential_pool=None, checkpoints_enabled=False, checkpoint_max_snapshots=50, pass_session_id=False, persist_session=True)`
- `AIAgent.reset_session_state(self)`
- `AIAgent.switch_model(self, new_model, new_provider, api_key='', base_url='', api_mode='')`
- `AIAgent.interrupt(self, message: str = None) -> None`
- `AIAgent.clear_interrupt(self) -> None`
- `AIAgent.get_activity_summary(self) -> dict`
- `AIAgent.shutdown_memory_provider(self, messages: list = None) -> None`
- `AIAgent.release_memory_provider(self) -> None`
- `AIAgent.flush_memories(self, messages: list = None, min_turns: int = None)`
- `AIAgent.run_conversation(self, user_message: str, system_message: str = None, conversation_history: List[Dict[str, Any]] = None, task_id: str = None, stream_callback: Optional[callable] = None, persist_user_message: Optional[str] = None) -> Dict[str, Any]`
- `AIAgent.chat(self, message: str, stream_callback: Optional[callable] = None) -> str`
