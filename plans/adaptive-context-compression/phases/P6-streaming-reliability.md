# Phase P6 — Streaming reliability and watchdog separation

## Status: PASS (largely exists: test_p06* pass)

## Objectives

Separate compression, provider stalls and transport failures.

## Source files inspected
- `agent/streaming.py` — `StreamTimeouts`, `ModelStreamTimeout`, `run_stream_attempt`

## Tests
`tests/run_agent/test_p06a_atomic_publication.py`, `tests/run_agent/test_p06b_attempt_local_budget.py`, `tests/run_agent/test_p06c_dispatch_validation.py`, `tests/run_agent/test_p06e_context_diagnostics.py`, `tests/run_agent/test_p06f_retention_evaluation.py` — PASS.

## Remaining work
None — P6 infrastructure exists and passes.
