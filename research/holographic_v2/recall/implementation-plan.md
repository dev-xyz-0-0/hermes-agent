# P0.5 Implementation Plan — Recall Budget, Deadline and Telemetry Accuracy

## Status: COMPLETE

All phases (A–E) implemented and validated.

## Phases

### P0.5A — Audit (COMPLETE)

**Findings:**
1. `_apply_token_budget()` forced inclusion of the first fact (truncated to fit), violating "never exceed budget" and "no silent truncation."
2. Deadline only checked between candidates in `_scan_candidates()`, not during FTS5/HRR/scoring/serialization. No end-to-end deadline covering the full prefetch pipeline.
3. Telemetry counted returned facts (via `retrieval_count`), not actually served/injected facts. No served-fact ID tracking, no estimated-block-tokens/elapsed/timeout/exclusion-reasons recording.
4. `_one_line()` silently truncated content via `flat[:limit-3] + "..."`.

### P0.5B — Strict Token Budgeting (COMPLETE)

**Changes to `plugins/memory/holographic/__init__.py`:**
- Added import of `estimate_tokens_rough` from `agent.model_metadata` (shared Hermes estimator)
- Added `RECALL_HEADER` constant (accounts for header in budget)
- Rewrote `_apply_token_budget()`:
  - Oversized facts are omitted entirely, never truncated
  - Header token cost deducted from budget before fact allocation
  - Newline separators between fact lines accounted for
  - Uses `estimate_tokens_rough` (shared estimator) instead of `_approx_tokens`
  - Tracks `_served_fact_ids` (bounded at 50, content-free)
  - Repeat-suppression only updates for facts actually served

**Test changes:**
- `tests/plugins/memory/test_holographic_auto_recall.py`: Updated 2 tests to reflect omit-instead-of-truncate behavior; added no-truncation-marker assertion

### P0.5C — End-to-End Deadlines (COMPLETE)

**Changes to `plugins/memory/holographic/__init__.py`:**
- `prefetch()` now checks `_deadline_passed()` before each pipeline phase:
  1. Before candidate retrieval
  2. Before shared memory search
  3. Before token budgeting
- Cooperative deadline: if passed, returns empty/partial results, never hangs
- Existing per-candidate deadline check in `_scan_candidates()` preserved

### P0.5D — Retrieval and Injection Telemetry (COMPLETE)

**Changes to `plugins/memory/holographic/__init__.py`:**
- New metrics: `recall_candidate_count`, `recall_filtered_count`, `recall_served_count`, `recall_estimated_block_tokens`, `recall_exclusion_budget`
- Served fact IDs tracked in `_served_fact_ids` (bounded, content-free)
- Existing `retrieval_count` preserved for backward compatibility (counts returned facts)
- Distinction: explicit `fact_store` search vs automatic prefetch attribution maintained through existing metrics

### P0.5E — Validation (COMPLETE)

**Test results:**
- 18 new P0.5 tests in `tests/plugins/memory/test_holographic_p05_recall_budget.py`
- Full holographic suite: 1360 passed, 1 skipped, 0 failed
- Input-provenance suite: 20 passed, 0 failed
- Ruff: clean
- `git diff --check`: clean

**Benchmarks (research/holographic_v2/recall/p05-benchmark-results.json):**
- Budget compliance: 100% across 50/100/300/700/2000
- Zero silent truncation
- Oversized facts omitted, full content retrievable via fact_store get
- Prefetch p95: 2.5ms (100 facts), 3.9ms (1k facts), 5.5ms (5k facts) — all well under 300ms requirement

## Files Changed

| File | Type | Change |
|------|------|--------|
| `plugins/memory/holographic/__init__.py` | Production | Strict budgeting, end-to-end deadline, telemetry metrics, served fact IDs |
| `tests/plugins/memory/test_holographic_auto_recall.py` | Test | Updated truncation tests to omission tests |
| `tests/plugins/memory/test_holographic_p05_recall_budget.py` | Test | New: 18 P0.5 validation tests |
| `research/holographic_v2/recall/p05-report.md` | Deliverable | Final validation report |
| `research/holographic_v2/recall/p05-benchmark-results.json` | Deliverable | Machine-readable benchmark results |
| `research/holographic_v2/recall/benchmark_p05.py` | Deliverable | Benchmark entry point |
| `research/holographic_v2/recall/implementation-plan.md` | Deliverable | This plan |

## Constraints Preserved

- Python `sqlite3` only; no SQLAlchemy/Alembic/new dependencies
- No schema migrations
- No production DB/config changes
- No gateway restart, commits, or pushes
- P0.2–P0.4 guarantees preserved (namespace isolation, trust scores, retrieval ranking, repeat suppression)
- No silent truncation of authoritative fact content
- No unrelated source changes

## Next Steps

P0.5 is complete. Ready for P0.6 or subsequent work as determined by project roadmap.
