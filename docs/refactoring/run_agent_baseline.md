# `run_agent.py` Refactoring Baseline (Phase 0)

**Date:** 2026-12-10  
**Target:** `run_agent.py`  
**Branch:** `main` (`main...origin/main`, clean working tree at Phase 0 start)  
**CodeGraph Index:** 964 files, 31,755 nodes, 80,187 edges (`codegraph sync` up to date)

---

## 1. File Metrics & Structure (`run_agent.py`)

- **Total lines:** 10,652
- **Top-level classes:** 6
  - `_SafeWriter` (L112–158, 6 methods)
  - `IterationBudget` (L169–210, 5 methods)
  - `_CompressionFence` (L213–217, 1 method)
  - `_CompressionControl` (L220–287, 8 methods)
  - `ModelStreamTimeout` (L494–497, 1 method; subclasses `TimeoutError`)
  - `_RecoveryCheckpoint` (L501–519, `@dataclass`)
  - `AIAgent` (L522–10434, 118 methods/properties) — *(7 top-level classes total including `AIAgent`)*
- **Top-level functions:** 7
  - `_install_safe_stdio` (L161–166)
  - `_is_destructive_command` (L332–340)
  - `_should_parallelize_tool_batch` (L343–384)
  - `_extract_parallel_scope_path` (L387–401)
  - `_paths_overlap` (L404–412)
  - `_sanitize_surrogates` (L424–432)
  - `_sanitize_messages_surrogates` (L435–456)
  - `_strip_budget_warnings_from_history` (L459–486)
  - `main` (L10437–10648) — *(9 top-level functions total)*
- **Module-level constants / state:** `logger`, `_hermes_home`, `_project_env`, `_loaded_env_paths`, `_NEVER_PARALLEL_TOOLS`, `_PARALLEL_SAFE_TOOLS`, `_PATH_SCOPED_TOOLS`, `_MAX_TOOL_WORKERS`, `_DESTRUCTIVE_PATTERNS`, `_REDIRECT_OVERWRITE`, `_SURROGATE_RE`, `_BUDGET_WARNING_RE`.

### `AIAgent` Method Clusters (118 members)

- **Lifecycle & config:** `base_url` (property + setter), `__init__` (L539–1393), `reset_session_state`, `switch_model`, `interrupt`, `clear_interrupt`, `is_interrupted` (property), `_touch_activity`, `get_activity_summary`.
- **Logging & display:** `_safe_print`, `_vprint`, `_should_start_quiet_spinner`, `_emit_status`, `_summarize_api_error`, `_mask_api_key_for_logs`, `_clean_error_message`, `_extract_api_error_context`, `_usage_summary_for_api_request_hook`, `_dump_api_request_debug`.
- **Persistence, trajectories & memory:** `_spawn_background_review`, `_apply_persist_user_message_override`, `_persist_session`, `_flush_messages_to_session_db`, `_get_messages_up_to_last_assistant`, `_format_tools_for_system_message`, `_convert_to_trajectory_format`, `_save_trajectory`, `_clean_session_content`, `_save_session_log`, `shutdown_memory_provider`, `release_memory_provider`, `_hydrate_todo_store`, `flush_memories`, `_notify_memory_provider_of_write`.
- **Prompt & message preparation:** `_build_system_prompt`, `_invalidate_system_prompt`, `_sanitize_api_messages`, `_cap_delegate_task_calls`, `_deduplicate_tool_calls`, `_repair_tool_call`, `_sanitize_tool_calls_for_strict_api`, `_should_sanitize_tool_calls`, `_content_has_image_parts`, `_materialize_data_url_for_vision`, `_describe_image_for_anthropic_fallback`, `_preprocess_anthropic_content`, `_prepare_anthropic_messages_for_api`, `_anthropic_preserve_dots`, `_build_api_kwargs`, `_supports_reasoning_extra_body`, `_github_models_reasoning_extra_body`, `_build_assistant_message`.
- **Codex / Responses API adapter:** `_responses_tools`, `_deterministic_call_id`, `_split_responses_tool_id`, `_derive_responses_function_call_id`, `_chat_messages_to_responses_input`, `_preflight_codex_input_items`, `_preflight_codex_api_kwargs`, `_extract_responses_message_text`, `_extract_responses_reasoning_text`, `_normalize_codex_response`, `_is_codex_none_output_parser_error`, `_backfill_codex_stream_response`, `_run_codex_stream`, `_run_codex_create_stream_fallback`, `_looks_like_codex_intermediate_ack`.
- **Client lifecycle, credentials & fallback:** `_thread_identity`, `_api_timeout_seconds`, `_openai_max_retries`, `_client_log_context`, `_openai_client_lock`, `_is_openai_client_closed`, `_create_openai_client`, `_force_close_tcp_sockets`, `_close_openai_client`, `_replace_primary_openai_client`, `_ensure_primary_openai_client`, `_cleanup_dead_connections`, `_create_request_openai_client`, `_close_request_openai_client`, `_try_refresh_codex_client_credentials`, `_try_refresh_nous_client_credentials`, `_try_refresh_anthropic_client_credentials`, `_apply_client_headers_for_base_url`, `_swap_credential`, `_recover_with_credential_pool`, `_try_activate_fallback`, `_has_pending_fallback`, `_restore_primary_runtime`, `_try_recover_primary_transport`, `_is_direct_openai_url`, `_is_openrouter_url`, `_max_tokens_param`.
- **Streaming & API calls:** `_anthropic_messages_create`, `_interruptible_api_call`, `_fire_stream_delta`, `_fire_reasoning_delta`, `_fire_tool_gen_started`, `_has_stream_consumers`, `_interruptible_streaming_api_call`, `_run_stream_attempt`, `_has_content_after_think_block`, `_strip_think_blocks`, `_extract_reasoning`.
- **Tool execution, compression & conversation loop:** `_cleanup_task_resources`, `_compress_context`, `_execute_tool_calls`, `_invoke_tool`, `_execute_tool_calls_concurrent`, `_execute_tool_calls_sequential`, `_get_budget_warning`, `_emit_context_pressure`, `_handle_max_iterations`, `run_conversation` (L7523–10420, ~2,898 lines), `chat`.

---

## 2. Existing `agent/` Modules & Responsibilities

| Module | Lines | Responsibility |
|---|---:|---|
| `agent/__init__.py` | 6 | Package docstring |
| `agent/anthropic_adapter.py` | 1374 | Anthropic Messages API adapter |
| `agent/auxiliary_client.py` | 2788 | Shared auxiliary client router for side tasks |
| `agent/builtin_memory_provider.py` | 113 | BuiltinMemoryProvider wrapping `MEMORY.md` / `USER.md` |
| `agent/context_breakdown.py` | 408 | Read-only context attribution and bounded renderers |
| `agent/context_compressor.py` | 1238 | Automatic context window compression |
| `agent/context_diagnostics.py` | 284 | Pure context occupancy and compaction-pressure snapshots |
| `agent/context_references.py` | 491 | Context reference expansion |
| `agent/copilot_acp_client.py` | 570 | OpenAI-compatible shim for `copilot --acp` |
| `agent/credential_persistence.py` | 174 | Credential-pool disk-boundary sanitization |
| `agent/credential_pool.py` | 2188 | Persistent multi-credential pool for failover |
| `agent/display.py` | 1075 | CLI presentation (spinner, kawaii faces, tool previews) |
| `agent/error_classifier.py` | 807 | API error classification for failover and recovery |
| `agent/insights.py` | 799 | Session Insights Engine |
| `agent/memory_manager.py` | 387 | MemoryManager orchestrating built-in + external provider |
| `agent/memory_provider.py` | 238 | Abstract base class for pluggable memory providers |
| `agent/model_metadata.py` | 1040 | Model metadata, context lengths, token estimation |
| `agent/models_dev.py` | 797 | Models.dev registry integration |
| `agent/prompt_builder.py` | 983 | System prompt assembly |
| `agent/prompt_caching.py` | 72 | Anthropic prompt caching (`system_and_3`) |
| `agent/redact.py` | 217 | Regex-based secret redaction |
| `agent/retry_utils.py` | 57 | Jittered backoff for retries |
| `agent/skill_commands.py` | 454 | Shared slash command helpers for skills |
| `agent/skill_paths.py` | 184 | Skill creation/discovery path resolver |
| `agent/skill_utils.py` | 450 | Lightweight skill metadata utilities |
| `agent/smart_model_routing.py` | 194 | Cheap-vs-strong model routing helpers |
| `agent/subdirectory_hints.py` | 218 | Progressive subdirectory hint discovery |
| `agent/title_generator.py` | 125 | Auto-generate short session titles |
| `agent/trajectory.py` | 56 | Trajectory saving utilities |
| `agent/usage_anchor.py` | 187 | Validated provider-usage anchors |
| `agent/usage_pricing.py` | 702 | Token usage normalization and pricing |
| `agent/web_search_provider.py` | 221 | Web Search Provider ABC |

---

## 3. Dependency Graph & Circular Dependency Risks

- **Top-level imports in `run_agent.py`:** `hermes_constants`, `hermes_cli.env_loader`, `model_tools`, `tools.terminal_tool`, `tools.tool_result_storage`, `tools.interrupt`, `tools.browser_tool`, `agent.*` (`memory_manager`, `retry_utils`, `prompt_builder`, `model_metadata`, `context_compressor`, `subdirectory_hints`, `prompt_caching`, `usage_pricing`, `display`, `trajectory`), `utils`, `openai.OpenAI`, `fire`.
- **Lazy/inline imports in `run_agent.py` (96 sites):** `hermes_logging`, `agent.anthropic_adapter`, `agent.auxiliary_client`, `agent.copilot_acp_client`, `agent.error_classifier`, `agent.usage_anchor`, `hermes_cli.*` (`config`, `profiles`, `providers`, `auth`, `models`, `plugins`), `tools.*` (`checkpoint_manager`, `todo_tool`, `memory_tool`, `delegate_tool`, `vision_tools`, `file_tools`, `session_search_tool`, `clarify_tool`), `plugins.memory.*`, `unittest.mock.Mock` (used in `isinstance(..., Mock)` guards).
- **Reverse dependencies:**
  - `agent/*.py` has **zero** imports of `run_agent` (all 12 references in `agent/` are comments/docstrings).
  - `tools/delegate_tool.py` lazily imports `from run_agent import AIAgent` inside `_run_single_child()`. Extracting modules into `agent/` must **never** import `run_agent` at top level to avoid circular imports.
  - `run_agent.py` caches `_hermes_home = get_hermes_home()` at import time (L53) and loads `.env` at import time (L55). If `run_agent` is imported before `HERMES_HOME` is redirected in tests/profiles, `AIAgent.__init__` passes `_hermes_home` to `setup_logging()`.

---

## 4. Runtime State & Ownership Inventory (`AIAgent`)

`AIAgent` assigns **150 distinct `self.<attr>` attributes**: **132** in `__init__` and **18** only outside `__init__`.

- **Client & Transport State:** `client`, `_client_lock` (`threading.RLock`), `_client_kwargs`, `_anthropic_client`, `_anthropic_api_key`, `_anthropic_base_url`, `_is_anthropic_oauth`, `_anthropic_image_fallback_cache`, `base_url` / `_base_url` / `_base_url_lower`, `api_key`, `provider`, `api_mode`, `acp_command`, `acp_args`, `_ollama_num_ctx`, `model`, `max_tokens`, `reasoning_config`, `providers_allowed`, `providers_ignored`, `providers_order`, `provider_sort`, `provider_require_parameters`, `provider_data_collection`.
- **Fallback & Credential Pool State:** `_credential_pool`, `_fallback_model`, `_fallback_chain`, `_fallback_index`, `_fallback_activated`, `_primary_runtime`.
- **Concurrency, Interrupts & Child Agents:** `_interrupt_requested`, `_interrupt_message`, `_active_children`, `_active_children_lock` (`threading.Lock`), `_executing_tools`, `_current_tool`, `_delegate_depth`, `_delegate_spinner`, `_compression_control` (`_CompressionControl` with internal `threading.Lock`).
  - Worker threads spawned: `bg-review` daemon thread (`_spawn_background_review`), `_interruptible_api_call` worker thread, `_run_stream_attempt` worker + closer daemon threads, `ThreadPoolExecutor(max_workers=max_workers)` in `_execute_tool_calls_concurrent`.
- **Recovery & Turn-Local Retry State:** `iteration_budget` (`IterationBudget` with `threading.Lock`, shared with subagents/parent), `_recovery_checkpoint` (`_RecoveryCheckpoint`), `_recovery_attempts`, `_codex_incomplete_retries`, `_codex_stream_options`, `_codex_streamed_text_parts`, `_empty_content_retries`, `_incomplete_scratchpad_retries`, `_invalid_json_retries`, `_invalid_tool_retries`, `_thinking_prefill_retries`, `_last_content_with_tools`, `_last_empty_content_signature`, `_model_input_estimate`, `_model_wait`, `_mute_post_response`, `_response_was_previewed`, `_surrogate_sanitized`, `_terminal_emitted`, `_stream_needs_break`, `_reasoning_deltas_fired`.
- **Memory, Session & Persistence State:** `_memory_manager`, `_memory_store`, `_memory_enabled`, `_memory_flush_min_turns`, `_memory_nudge_interval`, `_turns_since_memory`, `_memory_provider_finalization_lock` (`threading.Lock`), `_memory_provider_finalized`, `_holographic_recall_attribution`, `_holographic_static_attribution`, `_holographic_static_memory_snapshot`, `_session_db`, `_session_messages`, `_last_flushed_db_idx`, `_persist_user_message_idx`, `_persist_user_message_override`, `persist_session`, `pass_session_id`, `session_id`, `parent_session_id`, `_parent_session_id`, `_chat_id`, `_thread_id`, `_user_id`, `_user_profile_enabled`, `_user_turn_count`, `platform`, `session_log_file`, `logs_dir`, `save_trajectories`, `_checkpoint_mgr`, `_todo_store`, `_subdirectory_hints`, `context_compressor`, `compression_enabled`, `_context_pressure_warned`, `_usage_anchor`, `_turn_base_usage_anchor`.
- **Shared State Warning:** `iteration_budget`, `_client_lock`, `_active_children` / `_active_children_lock`, `_memory_provider_finalization_lock`, `_compression_control`, `_recovery_checkpoint`, and `_session_db` / `_session_messages` are shared across threads or callers and **must not be duplicated** during extraction.

---

## 5. Baseline Validation Results

| Check | Command | Result | Notes |
|---|---|---|---|
| Import check | `.venv/bin/python -c "import run_agent; print('OK', run_agent.AIAgent)"` | PASS | `OK <class 'run_agent.AIAgent'>` |
| Ruff lint | `.venv/bin/python -m ruff check run_agent.py` | 43 pre-existing errors | Mostly `E402` (expected per `AGENTS.md`), plus `B904` (L945), `E701` (L2246, L10085, L10245), `B007` (L6815, L6824, L10494), `F841` (L10231) |
| `tests/run_agent/` (default env) | `.venv/bin/python -m pytest tests/run_agent/ -q` | 244 passed, 301 failed, 211 errors, 6 skipped | Failures due to sandbox read-only `/home/bc-dev/.hermes` when `_hermes_home` is cached at import time before `conftest.py` sets `HERMES_HOME` |
| `tests/run_agent/` (writable `HERMES_HOME`) | `HERMES_HOME=/tmp/hermes-test-home .venv/bin/python -m pytest tests/run_agent/ -q` | **756 passed, 6 skipped** | Clean pass (0 failures, 0 errors) |
| `tests/agent/` (writable `HERMES_HOME`) | `HERMES_HOME=/tmp/hermes-test-home .venv/bin/python -m pytest tests/agent/ -q` | **1245 passed**, 15 failed, 6 errors | All 15 failures (`test_skill_draft_git.py`) and 6 errors (`test_context_references.py`) are sandbox GPG-signing failures on `git commit` (`~/.gnupg` read-only) |
| Compatibility tests | `HERMES_HOME=/tmp/hermes-test-home .venv/bin/python -m pytest tests/run_agent/test_compatibility_surface.py -v` | **12 passed** | Added in P0.5; `ruff check` passes with 0 errors |
