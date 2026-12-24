# Phase P7 — Configuration, diagnostics and benchmarks

## Status: PENDING

## P7.1 — Configuration (MISSING)
Add adaptive config subsections to DEFAULT_CONFIG:
- compression.adaptive (enabled, prune_at, compress_at, emergency_at, recovery_target, cooldown_seconds)
- compression.rolling_summary (enabled, max_summary_tokens, min_recent_turns, max_tail_tokens)
- compression.tool_output (enabled, default_max_tokens, budgets)
- compression.artifacts (enabled, retention_days, max_session_storage_mb)
- compression.memory_context (enabled, max_injection_tokens, deduplicate)
- compression.recovery (deterministic_enabled, summary_idle_timeout, summary_hard_timeout, total_timeout, max_summary_fallbacks)

## P7.2 — Context diagnostics (EXISTS)
Already implemented: `agent/context_diagnostics.py`, `agent/context_breakdown.py`, CLI `/context`, `/context diagnose`, `/compress`.
Tests: `tests/agent/test_context_diagnostics.py`, `tests/run_agent/test_p06e_context_diagnostics.py` — PASS.

## P7.3 — Benchmarks (MISSING)
Create `benchmarks/context_compression/` with run_benchmarks.py, fixtures, results.

## Source files modified
TBD: `hermes_cli/config.py` (DEFAULT_CONFIG), `benchmarks/context_compression/run_benchmarks.py` (new)

## Tests added or updated
TBD

## Exact test commands and results
TBD

## Performance measurements
TBD

## Known limitations
TBD

## Remaining work
- Add adaptive config subsections to DEFAULT_CONFIG
- Create benchmark scenarios and runner
- Write and run tests
- Update PROGRESS.md
