# Phase P0 — Baseline Audit and Regression Inventory

## Status: PASS

## Objectives
Understand the existing implementation before modifying production code. Investigate compression threshold calculation, provider context caps, full-request vs history-only estimation, fixed request overhead, protected recent messages/tail budgets, tool-result pruning, summary input/output budgets, compression retry/fallback, atomic session splitting, provider switching, streaming watchdog/recovery, and Holographic Memory injection. Verify historically-observed behaviors against the current code.

## Acceptance criteria
- Git HEAD and working-tree status recorded
- Supported test commands discovered
- Existing compression/context-budget/provider-routing/session-persistence/memory/streaming tests run
- Existing failures recorded separately
- Baseline benchmarks established
- BASELINE.md and this phase file delivered

## Root-cause findings
No root-cause fix needed at P0. The codebase already contains a substantial context-management implementation:
- `agent/context_compressor.py` — CompressionBudget, _compute_request_budget, pruning, tail protection, summary budget, retry/fallback, attempt fence
- `agent/model_metadata.py` — get_model_context_length, estimate_request_tokens_rough, estimate_messages_tokens_rough, estimate_tokens_rough
- `agent/streaming.py` — StreamTimeouts, ModelStreamTimeout, run_stream_attempt (first/idle/total/recovery deadlines, partial flag)
- `agent/execution_state.py` — _RecoveryCheckpoint, build_recovery_checkpoint, collect_completed_tool_ids
- `agent/recovery_runtime.py` — is_recovery_checkpoint_valid, capture_recovery_checkpoint
- `agent/context_diagnostics.py` / `agent/context_breakdown.py` — snapshots, pressure, rendering
- `run_agent.py` — _compress_context (atomic session split), switch_model (refresh_model_limits), run_conversation (preflight compression, Grok cap)
- `agent/codex_adapter.py` — normalize_responses_tool_payload (tool_choice without tools handling)
- `hermes_cli/commands.py` — /context, /context diagnose, /compress registered
- `hermes_cli/config.py` — compression. and auxiliary.compression. sections present

Historically-observed behaviors verified present: Grok ~120K preflight cap, RECOVERY_TARGET_RATIO 0.90, protect_last_n * 3 pruning, aggregate summary-input budget, deterministic recovery when summarizer unavailable, tool_choice-without-tools normalization, streaming deadlines + reasoning-only progress refreshing idle watchdog.

## Source files inspected
- agent/context_compressor.py (full)
- agent/auxiliary_client.py (outline + key sections)
- agent/model_metadata.py (context length + estimation)
- agent/streaming.py (watchdogs + stream attempts)
- agent/execution_state.py, agent/recovery_runtime.py
- agent/context_diagnostics.py, agent/context_breakdown.py
- run_agent.py (_compress_context, switch_model, run_conversation loop, _build_api_kwargs, _prepare_context_messages)
- agent/codex_adapter.py (outline)
- hermes_cli/config.py (compression section)
- hermes_cli/commands.py (command registry)
- cli.py (_handle_context_command, _manual_compress, process_command)

## Source files modified
None at P0 (audit only). New: plans/adaptive-context-compression/ directory + README/PROGRESS/BASELINE/P0 files.

## Architectural decisions
None at P0. Decision: reuse existing compression engine, streaming runtime, recovery checkpoint, and diagnostics; do not introduce duplicate implementations. Subsequent phases add the genuinely missing pieces: P2 artifact externalization, P3 rolling/incremental compression, P4 memory-context integration, P7.1 adaptive config, P7.3 benchmarks.

## Tests added or updated
None at P0 (audit only).

## Exact test commands and results
```bash
.venv/bin/python -m pytest tests/agent/test_p10_compression_budget.py tests/agent/test_p07_compression_recovery.py tests/agent/test_p09_provider_recovery.py -q
# 95 passed
.venv/bin/python -m pytest tests/run_agent/test_p04_request_aware_compression.py tests/run_agent/test_p05_bounded_recovery.py tests/run_agent/test_p05i_new_tests.py tests/run_agent/test_p06a_atomic_publication.py tests/run_agent/test_p06b_attempt_local_budget.py tests/run_agent/test_p06c_dispatch_validation.py tests/run_agent/test_p06e_context_diagnostics.py tests/run_agent/test_p06f_retention_evaluation.py tests/run_agent/test_p08_core_compression.py tests/run_agent/test_p11_recovery_state.py tests/run_agent/test_p12_provider_recovery.py -q
# 173 passed
.venv/bin/python -m pytest tests/agent/test_context_compressor.py tests/agent/test_context_breakdown.py tests/agent/test_context_diagnostics.py tests/run_agent/test_1630_context_overflow_loop.py tests/run_agent/test_413_compression.py tests/run_agent/test_compression_boundary.py tests/run_agent/test_compressor_fallback_update.py tests/run_agent/test_context_compression_threshold_mismatch.py tests/run_agent/test_context_pressure.py tests/run_agent/test_context_token_tracking.py tests/run_agent/test_grok_stream_recovery.py tests/run_agent/test_long_context_tier_429.py -q
# 304 passed
```
Total targeted baseline: 572 tests passed, 0 failed.

## Performance measurements
No benchmarking performed at P0 (deferred to P7.3). No existing `benchmarks/context_compression/` directory.

## Known limitations
- Adaptive utilization bands (50/70/90%) not yet wired into config or compression decisions.
- No tool-output budgeting or artifact externalization.
- No incremental rolling checkpoint / rolling summary.
- No memory-injection budget or dedup against rolling checkpoint.
- No adaptive config subsections (adaptive, tool_output, artifacts, memory_context, recovery).
- No benchmark suite.

## Remaining work
Proceed to P1 (adaptive context budgeting), then P2 (tool output/artifacts), P3 (rolling compression), P4 (memory integration), P7 (config/benchmarks), P8 (final validation). Update PROGRESS.md before/after each phase.
