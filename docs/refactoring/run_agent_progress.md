# `run_agent.py` Refactoring Progress

**Primary Target:** `run_agent.py` (10,652 lines at Phase 0 baseline; 9,118 lines after P5.5)
**Current Phase:** Phase 5.5 — Tool Execution & Parallelism Engine (**COMPLETE**)

---

## Phase Checklist

- [x] **P0.1 — Repository inspection**
  - Clean `main` branch (`main...origin/main`).
  - `codegraph sync` up to date (964 files, 31,755 nodes, 80,187 edges).
  - Recorded `run_agent.py` symbols (7 top-level classes, 9 top-level functions, 118 `AIAgent` methods/properties), 32 existing `agent/` modules, and circular dependency constraints.
- [x] **P0.2 — Compatibility inventory**
  - Documented all non-test and test imports from `run_agent`, 21 `run_agent.*` / `AIAgent.*` patch targets, 6 test subclasses, 10 `AIAgent.__new__` test files, non-test private method callers (`cli.py`, `batch_runner.py`, `acp_adapter/server.py`), and 60 private methods called in tests.
- [x] **P0.3 — Runtime state inventory**
  - Mapped all 150 `self.<attr>` attributes on `AIAgent` (132 in `__init__`, 18 outside `__init__`), locks (`RLock` / `Lock`), threads/executors, recovery checkpoints, and shared state.
- [x] **P0.4 — Baseline validation**
  - `HERMES_HOME=/tmp/hermes-test-home .venv/bin/python -m pytest tests/run_agent/ -q` → **756 passed, 6 skipped**.
  - `HERMES_HOME=/tmp/hermes-test-home .venv/bin/python -m pytest tests/agent/ -q` → **1245 passed** (15 failed / 6 errors solely from sandbox GPG-signing on `git commit` in `test_skill_draft_git.py` and `test_context_references.py`).
  - `ruff check run_agent.py` → 43 pre-existing lint issues documented.
- [x] **P0.5 — Compatibility tests**
  - Added `tests/run_agent/test_compatibility_surface.py` (12 passed, `ruff check` clean).
- [x] **P1.0 — Codex Adapter Dependency Analysis**
  - Synced CodeGraph and inventoried all 16 Codex/Responses symbols in `run_agent.py` (signatures, state deps, patch targets, callers, side effects, A/B/C/D classification).
  - Inspected `agent/anthropic_adapter.py` conventions (stateless pure/injected helpers, zero `run_agent` imports).
  - Saved extraction plan to `docs/refactoring/codex_adapter_plan.md`.
  - Added characterization tests in `tests/run_agent/test_codex_adapter_characterization.py` (12 passed pre-extraction).
- [x] **P1.1 — Codex Tool Conversion and Call Identity**
  - Created `agent/codex_adapter.py` with `responses_tools`, `deterministic_call_id`, `split_responses_tool_id`, and `derive_responses_function_call_id` (no `run_agent` imports).
  - Delegated `AIAgent._responses_tools`, `AIAgent._deterministic_call_id`, `AIAgent._split_responses_tool_id`, and `AIAgent._derive_responses_function_call_id` in `run_agent.py` while preserving signatures and `@staticmethod` decorators.
  - Added extraction parity tests in `tests/run_agent/test_codex_adapter_characterization.py` (14 total tests).
  - Validation:
    - Codex & compatibility tests: `70 passed in 13.12s`.
    - `HERMES_HOME=/tmp/hermes-test-home .venv/bin/python -m pytest tests/run_agent/ -q` → **782 passed, 6 skipped**.
    - Import & circularity checks (`agent.codex_adapter` ↔ `run_agent`), `ruff check`, `git diff --check`, and `codegraph sync` all passed.
- [x] **P1.2A — Response extraction helpers**
  - Extracted `extract_responses_message_text` and `extract_responses_reasoning_text` into `agent/codex_adapter.py`; retained thin delegates on `AIAgent`.
  - Added characterization tests; targeted Codex tests passed (`53 passed in 12.36s`).
- [x] **P1.2B — Message conversion**
  - Added characterization tests for `_chat_messages_to_responses_input` including polymorphic helper dispatch (`18 passed` pre-extraction).
  - Extracted `chat_messages_to_responses_input` into `agent/codex_adapter.py` with runtime injection of `split_tool_id` and `deterministic_id`; targeted Codex tests passed (`55 passed in 10.91s`).
- [x] **P1.2C — Response normalization**
  - Added characterization tests for `_normalize_codex_response` (`22 passed` pre-extraction).
  - Extracted `_build_codex_tool_call` and `normalize_codex_response` into `agent/codex_adapter.py` with runtime dispatch injection for all 5 helper methods.
  - Validation:
    - Codex, compatibility, and streaming regression suites: `140 passed in 12.95s`.
    - Import & circularity checks, `ruff check`, `git diff --check`, and `codegraph sync` all passed.
- [x] **P1.3 — Request Preflight Extraction**
  - Added characterization tests for `_preflight_codex_input_items` and `_preflight_codex_api_kwargs` (`24 passed` pre-extraction).
  - Extracted `preflight_codex_input_items` and `preflight_codex_api_kwargs` into `agent/codex_adapter.py` with runtime injection for `preflight_input_items` and `default_instructions`.
  - Retained thin `AIAgent` delegates; targeted Codex + compatibility suites passed (`73 passed in 11.78s`), `ruff check` and `codegraph sync` passed.
- [x] **P1.4A — Streaming Parser and Response Reconstruction**
  - Added characterization tests for `_is_codex_none_output_parser_error` and `_backfill_codex_stream_response` (`26 passed` pre-extraction).
  - Extracted `is_codex_none_output_parser_error` and `backfill_codex_stream_response` into `agent/codex_adapter.py`.
  - Retained thin `AIAgent` delegates; targeted Codex + streaming suites passed (`125 passed in 12.47s`), `ruff check` and `codegraph sync` passed.
- [x] **P1.4B — Primary Codex Streaming**
  - Mapped stream ownership, context manager boundaries, event/callback ordering, mutable streaming state (`_reasoning_deltas_fired`, `_codex_streamed_text_parts`), and exception/cancellation paths.
  - Extracted `run_codex_stream` into `agent/codex_adapter.py` with runtime injection for all `self._*` callbacks and helpers.
  - Retained thin `AIAgent._run_codex_stream` delegate; Codex and streaming suites passed (`132 passed in 17.21s`), `ruff check` and `codegraph sync` passed.

- [x] **P1.4C — Create-Stream Fallback**
  - Extracted `run_codex_create_stream_fallback` into `agent/codex_adapter.py` with runtime injection for `ensure_client_fn`, `preflight_api_kwargs_fn`, and `backfill_fn`.
  - Retained thin `AIAgent._run_codex_create_stream_fallback` delegate in `run_agent.py`.
  - Verified `TestCheckpointRecovery` (`14 passed in 7.63s`) and combined streaming/Codex/compatibility suites (`144 passed in 12.59s`).
- [x] **P1.5 — Integration and Acceptance**
  - Verified fresh-process imports in both orders (`import agent.codex_adapter, run_agent` and `import run_agent, agent.codex_adapter`), `py_compile`, `ruff check` (`agent/codex_adapter.py` & `test_codex_adapter_characterization.py` clean; `run_agent.py` unchanged at 43 pre-existing issues), `git diff --check` clean, and `codegraph sync` (`225 nodes` synced).
  - `HERMES_HOME=/tmp/hermes-test-home uv run pytest tests/run_agent/ -q` → **794 passed, 6 skipped in 60.22s**.
  - `HERMES_HOME=/tmp/hermes-test-home uv run pytest tests/ -q` → **11499 passed, 38 skipped, 1 xfailed** (67 failed / 11 errors exclusively from sandbox GPG/git-worktree, offline DNS/network, and read-only `$HOME`/`.hermes` restrictions; zero failures in `tests/run_agent/` or Codex tests).
  - Updated `docs/refactoring/codex_adapter_plan.md` and `docs/refactoring/run_agent_progress.md`.

- [x] **P2.0–P2.4 — Anthropic Vision and Content Preprocessing**
  - Created `docs/refactoring/anthropic_adapter_plan.md` and `tests/run_agent/test_anthropic_vision_characterization.py` (`7 passed` pre-extraction).
  - Extracted `content_has_image_parts`, `materialize_data_url_for_vision`, `describe_image_for_anthropic_fallback`, `preprocess_anthropic_content`, `prepare_anthropic_messages_for_api`, and `anthropic_preserve_dots` into `agent/anthropic_adapter.py` (with runtime `self._*` dispatch injection).
  - Retained thin `AIAgent` delegates in `run_agent.py`.
  - Validation: `143 passed in 28.39s` (Anthropic + compatibility + characterization suites), fresh-process imports (`OK1`, `OK2`), `ruff check`, `git diff --check`, and `codegraph sync` all passed.
- [x] **P3.0–P3.4 — Error Formatting and Diagnostics**
  - Created `docs/refactoring/error_formatting_plan.md` and `tests/run_agent/test_error_formatting_characterization.py` (`5 passed` pre-extraction).
  - Created `agent/error_formatting.py` (276 lines, zero `run_agent` imports) with `summarize_api_error`, `mask_api_key_for_logs`, `clean_error_message`, `extract_api_error_context`, `usage_summary_for_api_request_hook`, and `dump_api_request_debug`.
  - Retained thin `AIAgent` delegates in `run_agent.py`.
  - Validation: `119 passed in 15.59s` (error formatting + `test_error_classifier.py` + `TestCheckpointRecovery` + compatibility), `806 passed, 6 skipped in 91.05s` (`tests/run_agent/`), fresh-process imports (`OK1`, `OK2`), `ruff check`, `git diff --check`, and `codegraph sync` all passed.
- [x] **P4.0–P4.6 — Session and Trajectory Persistence Extraction**
  - Created `docs/refactoring/session_persistence_plan.md` and `tests/run_agent/test_session_persistence_characterization.py` (`4 passed` pre-extraction).
  - Extracted `clean_session_content`, `get_messages_up_to_last_assistant`, `format_tools_for_system_message`, and `convert_to_trajectory_format` into `agent/trajectory.py` (221 lines).
  - Created `agent/session_persistence.py` (144 lines, zero `run_agent` imports) with `apply_persist_user_message_override`, `flush_messages_to_session_db`, and `save_session_log` (with `atomic_write_fn=atomic_json_write` resolved at invocation time).
  - Retained thin `AIAgent` delegates and `_persist_session` orchestration in `run_agent.py`.
  - Validation: `35 passed in 6.04s` (targeted persistence/checkpoint/compatibility/memory), `810 passed, 6 skipped in 77.44s` (`tests/run_agent/`), fresh-process imports (`OK1`, `OK2`), `ruff check`, `git diff --check`, and `codegraph sync` all passed.
- [x] **P5.0–P5.5 — Tool Execution and Parallelism Engine Extraction**
  - Created `docs/refactoring/tool_executor_plan.md` and `tests/run_agent/test_tool_executor_characterization.py` (`8 passed` pre-extraction).
  - Created `agent/tool_executor.py` (279 lines, zero `run_agent` imports) with `is_destructive_command`, `extract_parallel_scope_path`, `paths_overlap`, `should_parallelize_tool_batch`, `notify_memory_provider_of_write`, `invoke_tool`, and `execute_tool_calls`.
  - Retained thin `run_agent` exports/delegates and kept `_execute_tool_calls_sequential` and `_execute_tool_calls_concurrent` on `AIAgent` to preserve display/spinner/checkpoint/budget state ownership.
  - Validation: `39 passed in 7.21s` (targeted tool executor, compatibility, `TestCheckpointRecovery`, memory), `818 passed, 6 skipped in 84.72s` (`tests/run_agent/`), fresh-process imports (`OK1`, `OK2`), `ruff check`, `git diff --check`, and `codegraph sync` all passed.

---

## Deliverables Created

- `docs/refactoring/run_agent_baseline.md`
- `docs/refactoring/run_agent_compatibility.md`
- `docs/refactoring/run_agent_progress.md`
- `docs/refactoring/codex_adapter_plan.md`
- `docs/refactoring/anthropic_adapter_plan.md`
- `docs/refactoring/error_formatting_plan.md`
- `tests/run_agent/test_compatibility_surface.py`
- `tests/run_agent/test_codex_adapter_characterization.py`
- `tests/run_agent/test_anthropic_vision_characterization.py`
- `tests/run_agent/test_error_formatting_characterization.py`
- `agent/codex_adapter.py`
- `agent/error_formatting.py`

---

## Next Recommended Phase

Phase 1 (Codex Responses API Adapter Extraction) is **COMPLETE**. Ready for **Phase 2** when scheduled.

## Phase 6 — Execution State and Recovery Helpers Extraction (COMPLETE)
- **Target module:** `agent/execution_state.py` (`204` lines)
- **run_agent.py:** `9,118` -> `9,047` lines
- **Extracted symbols:** `IterationBudget`, `_CompressionFence`, `_RecoveryCheckpoint`, `compute_completion_status`, `build_conversation_result`, `collect_completed_tool_ids`, `build_recovery_checkpoint`
- **Tests:** `tests/run_agent/` -> `826 passed, 6 skipped` (including 8 new characterization tests in `tests/run_agent/test_execution_state_characterization.py` and all 14 `TestCheckpointRecovery` tests).
- **Checks:** `ruff check`, `git diff --check`, `codegraph sync`, and fresh-process import checks in both orders all passed.

## Phase 7 — Provider Client Lifecycle Management Extraction (COMPLETE)
- **Target module:** `agent/client_lifecycle.py` (`218` lines)
- **run_agent.py:** `9,047` -> `8,943` lines
- **Extracted symbols:** `replace_primary_openai_client`, `ensure_primary_openai_client`, `cleanup_dead_connections`, `try_refresh_codex_client_credentials`, `try_refresh_nous_client_credentials`
- **Tests:** `tests/run_agent/` -> `830 passed, 6 skipped` (including 4 new characterization tests in `tests/run_agent/test_client_lifecycle_characterization.py`).
- **Checks:** `ruff check`, `git diff --check`, `codegraph sync`, and fresh-process import checks in both orders all passed.

## Next Recommended Phase
- **P8:** Provider fallback runtime
- **P9:** Streaming and interruptible API execution
- **P10:** Remaining tool execution orchestration
- **P11:** Conversation lifecycle decomposition
- **P12:** Final integration and optimization

## Phase 8 — Provider Fallback Runtime Extraction (COMPLETE)
- **Target module:** `agent/fallback_runtime.py` (`229` lines)
- **run_agent.py:** `8,943` -> `8,842` lines
- **Extracted symbols:** `has_pending_fallback`, `try_activate_fallback`, `restore_primary_runtime`
- **Tests:** `tests/run_agent/` -> `833 passed, 6 skipped` (including 3 new characterization tests in `tests/run_agent/test_fallback_runtime_characterization.py`).
- **Checks:** `ruff check`, `git diff --check`, `codegraph sync`, and fresh-process import checks in both orders all passed.

## Phase 9 — Streaming and Interruptible API Execution Extraction (COMPLETE)
- **Target module:** `agent/streaming.py` (`46` lines)
- **run_agent.py:** `8,842` -> `8,836` lines
- **Extracted symbols:** `ModelStreamTimeout` (re-exported in `run_agent.py`), `interruptible_streaming_api_call`
- **Retained on `AIAgent`:** `_run_stream_attempt` and `_interruptible_api_call` (own live worker threads, `threading.Event`s, shared closure dicts, and live `self._interrupt_requested` reads).
- **Tests:** `tests/run_agent/` -> `836 passed, 6 skipped` (including 3 new characterization tests in `tests/run_agent/test_streaming_characterization.py`).
- **Checks:** `ruff check`, `git diff --check`, `codegraph sync`, and fresh-process import checks in both orders all passed.

## Phase 10 — Remaining Tool Execution Orchestration Extraction (PARTIAL)
- **Target module:** `agent/tool_executor.py` (`279` -> `300` lines)
- **run_agent.py:** `8,836` -> `8,825` lines
- **Extracted symbols:** `build_cancelled_tool_message`, `parse_tool_call_arguments`
- **Retained on `AIAgent`:** `_execute_tool_calls_sequential` and `_execute_tool_calls_concurrent` (own `self._turns_since_memory`, `self._iters_since_skill`, `self._checkpoint_mgr`, `self._interrupt_requested`, `self.tool_progress_callback`, `self._vprint`, and spinner/display state).
- **Deferred technical debt:** `_run_stream_attempt` and `_interruptible_api_call` (from Phase 9) remain on `AIAgent` for P11.
- **Tests:** `tests/run_agent/` -> `837 passed, 6 skipped` (including 1 new characterization test in `tests/run_agent/test_tool_executor_characterization.py`).
- **Checks:** `ruff check`, `git diff --check`, `codegraph sync`, and fresh-process import checks in both orders all passed.

## Phase 11A–11B — Stateful Runtime Interfaces and Deferred Streaming Extraction (COMPLETE)
- **Target modules:** `agent/streaming.py`, `docs/refactoring/runtime_interfaces_plan.md`, `docs/refactoring/streaming_plan.md`.
- **Extracted:** `StreamingRuntime` Protocol, `run_stream_attempt` (full `_run_stream_attempt` implementation).
- **Retained on AIAgent:** `_interruptible_api_call` (58 lines) due to `inspect.getsource(AIAgent._interruptible_api_call)` assertions in `TestAnthropicInterruptHandler`.
- **`run_agent.py` line count:** `8,274` lines (down from `8,825`, original `10,652`).
- **Validation:** `tests/run_agent/` (`837 passed, 6 skipped`), `ruff check agent/streaming.py` (0 errors), fresh-process imports in both orders, `git diff --check`, `codegraph sync`.
- **Next Recommended Phase:** Phase 11C–11D (deferred tool orchestration extraction) or Phase 12 (final integration).

## Phase 11C — Complete Deferred Tool Execution Orchestration (COMPLETE)
- **Target module:** `agent/tool_executor.py` (925 lines, up from 300), `docs/refactoring/tool_orchestration_plan.md`.
- **Extracted:** `ToolExecutionRuntime` Protocol (25 attributes, 7 methods), `execute_tool_calls_concurrent`, `execute_tool_calls_sequential`.
- **Retained on AIAgent:** Thin compatibility delegates for `_execute_tool_calls_concurrent` and `_execute_tool_calls_sequential`.
- **`run_agent.py` line count:** `7,772` lines (down from `8,274`, original `10,652`).
- **Added tests:** `test_tool_execution_runtime_sequential_and_concurrent_doubles` in `tests/run_agent/test_tool_executor_characterization.py`; `test_streaming_runtime_direct_component_invocation` in `tests/run_agent/test_streaming_characterization.py`.
- **Next Recommended Phase:** Phase 11D (conversation lifecycle decomposition) or Phase 12 (final integration).

## Phase 11D-A — Conversation Lifecycle Characterization, Initialization and Finalization (COMPLETE)
- **Target module:** `agent/conversation_runtime.py` (251 lines), `docs/refactoring/conversation_runtime_plan.md`.
- **Extracted:** `ConversationInitRuntime` Protocol, `ConversationFinalizeRuntime` Protocol, `initialize_conversation_turn`, `finalize_conversation_turn`.
- **Retained in `run_conversation()`:** Main execution, retry, and checkpoint recovery loop.
- **`run_agent.py` line count:** `7,591` lines (down from `7,772`, original `10,652`).
- **Added tests:** `tests/run_agent/test_conversation_runtime_characterization.py` (2 tests).
- **Next Recommended Phase:** Phase 11D-B/C or Phase 12 (final integration).

## Phase 11D-B — Iteration Preparation, Response Processing and Continuation Lifecycle Extraction (COMPLETE)
- **Target module:** `agent/conversation_runtime.py` (349 lines, up from 251).
- **Fixed:** Removed duplicate `IterationBudget` initialization in `initialize_conversation_turn` (retained single initialization in `run_conversation()`).
- **Extracted:** `PostToolRuntime` Protocol and `coordinate_post_tool_execution` (tool execution coordination, `execute_code`-only budget refund, post-tool context pressure/compaction coordination, incremental session log save).
- **`run_agent.py` line count:** `7,523` lines (down from `7,592`, original `10,652`).
- **Added tests:** `test_coordinate_post_tool_execution_refunds_execute_code_and_saves_log` in `tests/run_agent/test_conversation_runtime_characterization.py`.
- **Next Recommended Phase:** Phase 11D-C (model execution, retry, fallback, and checkpoint recovery decomposition) or Phase 12 (final integration).

## Phase 11D-C — Model Execution, Checkpoint Recovery and Remaining Conversation Lifecycle Decomposition (COMPLETE)
- **Target module:** `agent/recovery_runtime.py` (57 lines), `docs/refactoring/recovery_runtime_plan.md`.
- **Extracted:** `is_recovery_checkpoint_valid`, `capture_recovery_checkpoint`.
- **Retained in `run_conversation()`:** Main model execution, retry, fallback, and checkpoint recovery loop (keeps `break`/`continue`/`return` edges, `original_failure`/`recovery_failure`/`terminal_error` transitions, and `try/finally` boundaries directly auditable).
- **`run_agent.py` line count:** `7,521` lines (down from `7,523`, original `10,652`).
- **Added tests:** `tests/run_agent/test_recovery_runtime_characterization.py`.
- **Next Recommended Phase:** Phase 12 (final integration and optimization).

## Phase 12 — Final Integration, Hardening and Architectural Cleanup (COMPLETE)
- **Final `run_agent.py` line count:** `7,525` lines (original `10,652`, -29.36%).
- **Extracted modules:** 12 `agent/*.py` modules (5,978 lines total, 0 Ruff errors, 0 reverse imports).
- **Deliverables:** `docs/refactoring/final_architecture_review.md`, `docs/refactoring/final_refactoring_report.md`.
- **Release Readiness:** Behavioral Compatibility **GO**, Architecture **GO**, Merge Readiness **GO**, Full Regression / Production **CONDITIONAL GO** (sandboxed environment).
