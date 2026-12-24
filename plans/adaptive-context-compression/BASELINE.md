# Phase P0 — Baseline Audit and Regression Inventory

## Git state (recorded 2026-12-24)

- **HEAD:** `b8f4df62dcc95144fcda676f42421bdec1c58631` (main, origin/main, origin/HEAD)
- **Working tree:** clean (only the new `plans/adaptive-context-compression/` directory added)
- **Python:** 3.13.18 (`.venv`)
- **Pytest:** 9.0.3

## Supported test commands

Tests run directly via the venv interpreter (POSIX shell has no `source`):

```bash
.venv/bin/python -m pytest tests/ -q              # full suite (~3000 tests)
.venv/bin/python -m pytest tests/agent/ -q        # agent internals
.venv/bin/python -m pytest tests/run_agent/ -q    # agent conversation loop
.venv/bin/python -m pytest tests/tools/ -q        # tool-level tests
.venv/bin/python -m pytest tests/gateway/ -q      # gateway tests
.venv/bin/python -m pytest tests/hermes_cli/ -q   # CLI tests
```

Lint: `.venv/bin/python -m ruff check .`

## Baseline findings — existing implementation inventory

The codebase already contains a substantial context-management implementation. The following
areas are present and their P-numbered regression tests pass:

| Area | Existing module(s) | Covering tests | Status |
|------|-------------------|----------------|--------|
| Compression budget accounting | `agent/context_compressor.py` (`CompressionBudget`, `_compute_request_budget`) | `tests/agent/test_p10_compression_budget.py`, `tests/run_agent/test_p04_request_aware_compression.py` | PASS |
| Provider-specific context caps | `agent/model_metadata.py` (`get_model_context_length`) | `tests/agent/test_model_metadata.py`, `tests/agent/test_p10_compression_budget.py` | PASS |
| Request vs history-only estimation | `agent/model_metadata.py` (`estimate_request_tokens_rough`, `estimate_messages_tokens_rough`) | `tests/run_agent/test_context_token_tracking.py` | PASS |
| Fixed request overhead | `run_agent.py _compress_context` (system prompt, tool schemas, ephemeral, prefill, serialization) | `tests/run_agent/test_p04_request_aware_compression.py` | PASS |
| Protected recent messages / tail budget | `context_compressor.py` (`_find_tail_cut_by_tokens`, `protect_last_n`) | `tests/run_agent/test_compression_boundary.py` | PASS |
| Tool-result pruning | `context_compressor.py _prune_old_tool_results` (`protect_last_n * 3`) | `tests/run_agent/test_compressor_fallback_update.py` | PASS |
| Summary input/output budgets | `context_compressor.py _compute_summary_budget`, `max_summary_tokens` | `tests/run_agent/test_p04_request_aware_compression.py` | PASS |
| Compression retry / fallback | `context_compressor.py compress` (fallback route, cooldown, attempt fence) | `tests/run_agent/test_p05_bounded_recovery.py`, `tests/agent/test_p07_compression_recovery.py` | PASS |
| Atomic session splitting / persistence | `run_agent.py _compress_context` (`split_session_for_compression`), `hermes_state.py` | `tests/run_agent/test_p06a_atomic_publication.py` | PASS |
| Provider switching + cached context limits | `run_agent.py switch_model` (`refresh_model_limits`) | `tests/agent/test_p10_compression_budget.py` (test_switch_rederives_compression_limits) | PASS |
| Streaming watchdogs | `agent/streaming.py` (`StreamTimeouts`, `ModelStreamTimeout`, `run_stream_attempt`) | `tests/run_agent/test_grok_stream_recovery.py` | PASS |
| Recovery behavior | `agent/execution_state.py` (`_RecoveryCheckpoint`, `build_recovery_checkpoint`), `agent/recovery_runtime.py` | `tests/run_agent/test_p05_bounded_recovery.py`, `tests/run_agent/test_p11_recovery_state.py`, `tests/run_agent/test_p12_provider_recovery.py` | PASS |
| Holographic Memory injection | `run_agent.py` (prefetch_all, `build_memory_context_block`, `on_pre_compress`, `_holographic_recall_attribution`) | `tests/run_agent/test_memory_init.py`, `tests/agent/test_memory_plugin_e2e.py` | PASS |
| Request normalization (tool_choice without tools) | `agent/codex_adapter.py` (`normalize_responses_tool_payload`), `run_agent.py _responses_tool_params` | `tests/run_agent/test_p12_provider_recovery.py` | PASS |
| Context diagnostics | `agent/context_diagnostics.py`, `agent/context_breakdown.py`, CLI `/context`, `/context diagnose`, `/compress` | `tests/agent/test_context_diagnostics.py`, `tests/run_agent/test_p06e_context_diagnostics.py` | PASS |

## Historically-observed behaviors — verified against current code

| Historical observation | Current-code reality |
|------------------------|----------------------|
| Grok app-side preflight cap ~120,000 tokens | Present: `HERMES_GROK_CONTEXT_CAP` default 120000, applied in `_compress_context` and the Grok preflight branch in `run_conversation` |
| Recovery target 90% of effective threshold | Present: `RECOVERY_TARGET_RATIO = 0.90` in `context_compressor.py` |
| Fixed overhead ~42,000–52,000 tokens | Config-driven; measured per-request via `_compress_context` overhead inputs and reported in diagnostics (`fixed_request_overhead_tokens`) |
| `protect_last_n * 3` in tool-result pruning | Present: `_prune_old_tool_results` called with `protect_tail_count=self.protect_last_n * 3` |
| Per-message char truncation without aggregate summary-input budget | Present: `_serialize_for_summary` truncates per-message to 3000 chars; `_compute_summary_budget` provides aggregate summary-input budgeting |
| Compression dependent on external auxiliary model | Present but bounded: `resolve_checked_client` / fallback routes with cooldown; deterministic recovery path returns original messages when summarizer unavailable |
| Invalid requests with `tool_choice` without tools | Fixed: `normalize_responses_tool_payload` omits tools/tool_choice when none present; `_responses_tool_params([])` returns `{}` |
| Streaming failures: missing terminal events / reasoning-only progress | Present: `run_stream_attempt` tracks first/idle/total/recovery deadlines, `ModelStreamTimeout.partial` flag, reasoning deltas refresh idle watchdog |

## Gaps identified relative to the adaptive-context-compression plan

These areas have NO existing implementation or tests and are the target of subsequent phases:

1. **P2 — Tool-output budgeting & artifact externalization:** no `agent/tool_output_budget.py`, no `agent/context_artifacts.py`, no tests (`test_tool_output_budget.py`, `test_context_artifacts.py`, `test_context_pruning.py`).
2. **P3 — Incremental rolling compression:** no `agent/rolling_summary.py`, no tests (`test_rolling_summary.py`, `test_incremental_compression.py`, `test_compression_generation_fence.py`).
3. **P4 — Holographic Memory context integration:** memory prefetch exists, but no context-memory integration with injection budgets, dedup against rolling checkpoint, or dedicated namespace-isolation tests (`test_context_memory_integration.py`, `test_memory_context_budget.py`).
4. **P7.1 — Adaptive config:** config has `compression.` and `auxiliary.compression.` but no `adaptive`, `tool_output`, `artifacts`, `memory_context`, or `recovery` subsections.
5. **P7.3 — Benchmarks:** no `benchmarks/context_compression/` directory.

## Pre-existing failures

None found in the targeted compression/context/streaming/memory/recovery set (304 tests passed). A full-suite baseline is deferred to P8 to confirm no regressions are introduced by new work.

## Conclusion for P0

P0 is complete: the baseline is understood. Substantial P1/P5/P6/P7.2 infrastructure already exists and passes. Work proceeds to P1 (adaptive policy layer atop existing budget) with P2/P3/P4/P7 gaps as the primary implementation targets.
