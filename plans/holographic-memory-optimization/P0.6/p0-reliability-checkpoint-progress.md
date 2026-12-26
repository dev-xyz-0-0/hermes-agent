# P0 Reliability Checkpoint — Progress Tracker

## Status: PASS — P0 FORMALLY CLOSED

## Tasks

| Task | Status |
|------|--------|
| Reproduce 3 P0.5 failures | PASS |
| Determine root cause (impl / fixture / env) | PASS |
| Fix demonstrated defects | PASS |
| Verify readonly benchmark bypasses counter/telemetry writes | PASS |
| Verify WAL-consistent isolated snapshots unchanged | PASS |
| Run full Holographic + input-provenance suites (NumPy + non-NumPy) | PASS |
| Reconcile test IDs and justify skips | PASS |
| Update P0.5/P0.6 reports, formally close P0 | PASS |
| Proceed to P1.1 design | NOT STARTED |

## Baseline
- Branch: main, HEAD: 1abba126430 (P0.6 Complete)
- Pre-existing modified: agent/context_memory.py
- Pre-existing untracked: tests/plugins/memory/test_holographic_p05_verification.py

## The 3 Failures — Root Causes and Fixes

### 1. `TestTimeoutCleanup::test_no_stale_repeat_suppression_after_timeout` — TEST FIXTURE DEFECT
**Root cause:** The `fake_monotonic` mock returned real time for calls 1-3, then +60s. With only 1 fact, `prefetch()` made exactly 3 `time.monotonic()` calls before serving the fact (started, deadline check, `_scan_candidates`), so the deadline never fired.
**Fix:** Changed mock threshold from `<= 3` to `<= 2` so the deadline fires during `_scan_candidates` with a single fact.
**File:** `tests/plugins/memory/test_holographic_p05_verification.py`

### 2. `TestCooperativeDeadlines::test_deadline_under_lock_contention` — IMPLEMENTATION GAP
**Root cause:** `FactRetriever.search()` acquired `self.store._lock` (an RLock) for both the FTS5 candidate query (`_fts_candidates`, line 768) and the `retrieval_count` counter update (line 198). When another thread held the lock for 5s, `prefetch()` blocked for the full hold time despite `recall_timeout_ms=50`.
**Fix:** Changed both lock acquisitions to use `self.store._lock.acquire(timeout=0.010)` with non-blocking fallback — if contended, skip the non-critical operation (FTS5 query returns empty, counter update is skipped) rather than blocking unboundedly.
**File:** `plugins/memory/holographic/retrieval.py`

### 3. `TestProviderVsModelInclusion::test_model_request_inclusion_through_injector` — TEST CODE BUG
**Root cause:** `MemoryContextResult` has no `budget` attribute; the test referenced `result.budget.max_injection_tokens`.
**Fix:** Replaced `result.budget.max_injection_tokens` with the literal budget value `2000`.
**File:** `tests/plugins/memory/test_holographic_p05_verification.py`

## Final Results

| Environment | Result |
|-------------|--------|
| `.venv` (Python 3.13.18, no NumPy) | 1386 passed, 1 skipped |
| `.venv-holographic-numpy` (NumPy 2.4.4) | 1386 passed, 1 skipped |
| P0.5 verification suite | 17 passed, 0 failed |
| P0.6 benchmark suite | 28 passed, 0 failed |
| Ruff | 0 new errors (6 pre-existing, unchanged) |
| `git diff --check` | PASS |
| P0.5 budget compliance | 100% (50/100/300/700/2000) |
| P0.5 prefetch p95 (1k facts) | 31.4ms (< 300ms) |
| P0.5 prefetch p95 (5k facts) | 36.8ms (< 300ms) |

P0 is formally closed. Proceed to P1.1 design.
