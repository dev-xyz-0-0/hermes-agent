# Phase P1 — Unified context budgeting and dynamic overhead management

## Status: IN_PROGRESS

## Objectives

Implement accurate, provider-aware budgeting for the entire model request with adaptive utilization bands.

### P1.1 — Context budget accounting (EXISTS)
Already implemented: `agent/context_compressor.py` (`CompressionBudget`, `_compute_request_budget`), `agent/context_breakdown.py`, `agent/context_diagnostics.py`.
Tests: `tests/agent/test_p10_compression_budget.py`, `tests/run_agent/test_p04_request_aware_compression.py` — PASS.

### P1.2 — Adaptive compression policy (MISSING)
Implement configurable utilization bands:
| Utilization | Action |
|---|---|
| Below 50% | Normal execution |
| 50–70% | Deterministic pruning |
| 70–90% | Proactive incremental compression |
| 90–100% | Emergency recovery |
| At or above effective limit | Block oversized request until recovered |

Add hysteresis and cooldowns to prevent repeated compression around threshold boundaries.

### P1.3 — Dynamic tool schema management (INVESTIGATE)
Investigate whether existing tool discovery supports task-relevant schema loading.

## Source files inspected
- `agent/context_compressor.py` — `should_compress`, `should_compress_preflight`, `compress`
- `agent/context_budget.py` — does not exist yet
- `agent/context_policy.py` — does not exist yet
- `hermes_cli/config.py` — DEFAULT_CONFIG compression section

## Source files modified
TBD

## Tests added or updated
TBD: `tests/test_adaptive_context_budget.py`, `tests/test_adaptive_context_policy.py`

## Exact test commands and results
TBD

## Performance measurements
TBD

## Known limitations
TBD

## Remaining work
- Implement adaptive utilization bands in ContextCompressor
- Add hysteresis and cooldown configuration
- Integrate with should_compress/should_compress_preflight
- Write and run tests
- Update PROGRESS.md
