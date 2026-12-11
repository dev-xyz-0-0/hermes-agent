# `run_agent.py` Refactoring Progress

**Primary Target:** `run_agent.py` (10,652 lines at Phase 0 baseline; 9,535 lines after P3.4)
**Current Phase:** Phase 3.4 — Error Formatting & Diagnostics (**COMPLETE**)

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
