# Phase P4 — Holographic Memory integration

## Status: PENDING

## Objectives

Separate durable knowledge from active conversation context with context hierarchy:
L0 — Essential system instructions
L1 — Active user objective and constraints
L2 — Recent conversation and active tool operations
L3 — Rolling session checkpoint
L4 — Relevant Holographic Memory facts
L5 — Externalized historical artifacts

## Source files inspected
- `plugins/memory/holographic/` — memory provider interfaces
- `run_agent.py` — memory prefetch, `build_memory_context_block`, `on_pre_compress`

## Source files modified
TBD

## Tests added or updated
TBD: `tests/test_context_memory_integration.py`, `tests/test_memory_context_budget.py`

## Exact test commands and results
TBD

## Performance measurements
TBD

## Known limitations
TBD

## Remaining work
- Implement context-memory integration with injection budgets
- Deduplicate facts against rolling checkpoint
- Preserve namespace isolation and fail-closed scope handling
- Write and run tests
- Update PROGRESS.md
