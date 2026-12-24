# Test Matrix

## New tests to add

| Test file | Coverage | Phase |
|---|---|---|
| `tests/test_adaptive_context_budget.py` | Utilization bands, hysteresis, cooldowns, no double-counting | P1 |
| `tests/test_adaptive_context_policy.py` | Policy boundaries, model-switch recalculation, output reservation | P1 |
| `tests/test_dynamic_tool_context.py` | Tool discovery, active-tool pinning, no permission bypass | P1 |
| `tests/test_rolling_summary.py` | Structured checkpoint, incremental updates | P3 |
| `tests/test_incremental_compression.py` | Incremental boundaries, summary budgets, tail protection | P3 |
| `tests/test_compression_generation_fence.py` | Generation fencing, stale rejection, concurrent safety | P3 |
| `tests/test_context_memory_integration.py` | Memory-enabled/disabled, namespace isolation, injection budget | P4 |
| `tests/test_memory_context_budget.py` | Budget enforcement, dedup, trust scores | P4 |

## Existing tests that must continue to pass

| Test file | Coverage | Phase |
|---|---|---|
| `tests/test_tool_output_budget.py` | Tool output budgets | P2 |
| `tests/test_context_artifacts.py` | Artifact store | P2 |
| `tests/test_context_pruning.py` | Token-budget pruning | P2 |
| `tests/agent/test_context_compressor.py` | Compressor core | P1/P2 |
| `tests/agent/test_p10_compression_budget.py` | Budget accounting | P1 |
| `tests/run_agent/test_p04_request_aware_compression.py` | Request-aware compression | P1 |
| `tests/run_agent/test_p05_bounded_recovery.py` | Bounded recovery | P5 |
| `tests/run_agent/test_p06*` | Streaming/atomic/dispatch | P6 |
| `tests/run_agent/test_p08_core_compression.py` | Core compression | P2 |
| `tests/agent/test_p07_compression_recovery.py` | Compression recovery | P5 |
| `tests/agent/test_p09_provider_recovery.py` | Provider recovery | P5 |
| `tests/agent/test_p12_provider_recovery.py` | Provider recovery | P5/P6 |

## Mandatory verification gates

- `.venv/bin/python -m pytest tests/ -q` — full suite
- `.venv/bin/python -m ruff check .` — lint
- `git diff --check` — whitespace
- `git status --short` — working tree
