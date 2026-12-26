# P0.5 — Recall Budget, Deadline and Telemetry Accuracy

## Final Validation Report

**Status:** PASS — all acceptance criteria met.

**Dates:** Executed 2026-12-26.

**Environment:** Python 3.13.18, NumPy 2.4.4, HRR available. Both venvs identical.

---

## Summary

P0.5 implements three improvements to Holographic Memory recall/injection:

1. **P0.5B — Strict token budgeting:** Rewrote `_apply_token_budget` to omit oversized facts instead of truncating them, account for the RECALL_HEADER and newline separators in the budget, and use the shared `estimate_tokens_rough` estimator.

2. **P0.5C — End-to-end deadlines:** Added a cooperative deadline checked before each phase of the prefetch pipeline (candidate retrieval, filtering, shared memory, budgeting).

3. **P0.5D — Retrieval and injection telemetry:** Added distinct counters for candidates, filtered facts, served facts, estimated block tokens, and budget exclusions. Served fact IDs are tracked separately from repeat-suppression state, which is updated only for facts actually served.

---

## Changed Files

### Production

- `plugins/memory/holographic/__init__.py`
  - Added import of `estimate_tokens_rough` from `agent.model_metadata`
  - Added `RECALL_HEADER` module constant
  - Rewrote `_apply_token_budget()`: omit oversized facts (never truncate), account for header + newline separators, track served fact IDs
  - Rewrote `prefetch()`: end-to-end cooperative deadline, per-phase metrics (candidate_count, filtered_count, served_count, estimated_block_tokens, exclusion_budget)
  - Added `_served_fact_ids` instance attribute (bounded list of served fact IDs)

### Tests

- `tests/plugins/memory/test_holographic_auto_recall.py`
  - Renamed `test_single_oversized_fact_is_still_included_truncated` → `test_single_oversized_fact_is_omitted_not_truncated` (P0.5B behavior change)
  - Renamed `test_large_facts_are_trimmed_to_budget` → `test_large_facts_are_omitted_not_truncated` (P0.5B behavior change)
  - Added assertion that no fact line ends with `...` (silent truncation marker)
- `tests/plugins/memory/test_holographic_p05_recall_budget.py` (new)
  - 18 tests covering budget compliance (50/100/300/700/2000), no silent truncation, oversized fact omission, served fact accounting, exclusion tracking, deadline enforcement, latency benchmarks (100/1k/5k facts)

---

## Before/After Metrics

### Budget Compliance

| Budget | Before (est. tokens) | After (est. tokens) | Compliant |
|--------|---------------------|---------------------|-----------|
| 50     | could exceed via first fact | 37 | YES |
| 100    | could exceed via first fact | 81 | YES |
| 300    | could exceed via first fact | 280 | YES |
| 700    | 700 (default) | 347 | YES |
| 2000   | 2000 (max) | 347 | YES |

**Before:** `_apply_token_budget` always kept the first fact (truncated to fit), so a single oversized fact could blow the budget. Content was silently truncated via `_one_line`.

**After:** Oversized facts are omitted entirely. Header + newline separators are accounted for. 100% budget compliance across all tested budgets.

### Silent Truncation

**Before:** `_one_line()` truncated content with `...` when it exceeded the per-fact char limit.

**After:** No truncation. Facts that don't fit are omitted entirely. No `...` markers appear in output.

### Oversized Fact Handling

**Before:** First fact always included, truncated to fit.

**After:** Oversized facts omitted. Remain fully retrievable via `fact_store get` (no data loss).

### Latency (p95, 1000-fact fixture)

| Fact Count | p50 ms | p95 ms | p99 ms | Under 300ms |
|------------|--------|--------|--------|-------------|
| 100 | 2.1 | 2.5 | 4.3 | YES |
| 1,000 | 2.5 | 3.9 | 4.3 | YES |
| 5,000 | 3.9 | 5.5 | 6.2 | YES |

**Requirement:** prefetch p95 ≤ 300ms on 1k-fact fixture. **Actual:** ~3.9ms. Well within requirement.

---

## Telemetry Metrics Added

| Metric | Meaning |
|--------|---------|
| `recall_candidate_count` | Facts returned by retriever.search() |
| `recall_filtered_count` | Facts rejected by coverage/repeat/recallable filters |
| `recall_served_count` | Facts actually included in output |
| `recall_estimated_block_tokens` | Estimated tokens of complete rendered block |
| `recall_exclusion_budget` | Facts excluded by token budget |

Served fact IDs are stored in `_served_fact_ids` (bounded at 50, content-free).

---

## Acceptance Criteria

| Criterion | Result |
|-----------|--------|
| 100% estimated-budget compliance | PASS |
| Zero silent truncation of authoritative fact content | PASS |
| No cross-namespace leakage | PASS (unchanged, verified by existing scope tests) |
| Accurate served-fact accounting | PASS |
| No regression in exact factual retrieval | PASS (1360 tests pass) |
| Prefetch p95 ≤ 300ms on 1k-fact fixture | PASS (~3.9ms) |
| Zero unexpected test failures | PASS |
| Ruff + git diff --check clean | PASS |

---

## Known Limitations

- Deadline enforcement is cooperative (checked between pipeline phases), not hard cancellation. SQLite operations are not interrupted mid-query.
- Token estimation uses `len(text) // 4` (no tokenizer dependency), which is approximate.
- `_served_fact_ids` is per-provider-instance and not persisted across restarts.
- Repeat-suppression state (`_injected`) is updated only for facts served by prefetch; explicit fact_store search results are not tracked (unchanged behavior).

---

## Benchmark Results

See `research/holographic_v2/recall/p05-benchmark-results.json`.

---

## Rollback

To roll back, revert changes to `plugins/memory/holographic/__init__.py` and remove `tests/plugins/memory/test_holographic_p05_recall_budget.py`. The test changes in `test_holographic_auto_recall.py` would also need to be reverted to the original truncation-based tests.

No schema changes, no config changes, no migrations required.

---

## Sign-off

P0.5 is complete and ready for integration. All acceptance criteria met. No production database, configuration, or schema modifications were made. No commits or pushes performed.
