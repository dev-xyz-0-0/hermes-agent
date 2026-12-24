# Phase P8 — Final integration and regression validation

## Status: PENDING

## Mandatory verification
- Full test suite: `.venv/bin/python -m pytest tests/ -q`
- Lint: `.venv/bin/python -m ruff check .`
- Git diff check: `git diff --check`
- Git status: `git status --short`

## Targeted suites
Context compression, context budgeting, auxiliary provider routing, provider authentication,
model switching, streaming adapters, error classification, session persistence, gateway,
Telegram, Holographic Memory, tool execution, configuration validation.

## Final acceptance gates
- Legacy mode remains backward compatible
- Adaptive mode is configurable and operational
- Full request budgets validated before dispatch
- Tool outputs are bounded
- Externalized artifacts remain retrievable and isolated
- Incremental compression preserves active task state
- Deterministic recovery works without a summarizer when feasible
- Streaming and compression failures independently classified
- Provider fallback remains bounded
- Session persistence remains atomic
- Memory namespace isolation intact
- All new mandatory tests pass
- Existing regression tests pass or pre-existing failures documented

## Remaining work
- Run full regression suite
- Document results in FINAL_REPORT.md
- Update PROGRESS.md
