# Stage 4.0 — P0 Baseline Report

**Holographic Memory Retrieval Baseline — Before Stage 4.1 P0 Enhancements**

**Status:** Research and measurement only. No production changes.
**Stage:** 4.0 (baseline establishment)
**Date:** 2026-12-15
**Git:** `main` @ `013eb562bde`
**Environment:** Python 3.13.18, SQLite 3.53.1 (FTS5 enabled), NumPy available

---

## 1. Purpose

Establish a reproducible performance and accuracy baseline for Holographic Memory retrieval
before implementing Stage 4.1 P0 improvements (trigram FTS5 index, set-based deletes +
p95/p99 instrumentation). All measurements use isolated temporary SQLite databases —
no production data was touched.

## 2. Environment

| Attribute | Value |
|-----------|-------|
| Git branch | `main` |
| Git HEAD | `013eb562bde` |
| Python | 3.13.18 (Clang 23.1.3) |
| SQLite | 3.53.1 |
| FTS5 | Enabled (`ENABLE_FTS5` compile option) |
| NumPy | Available (`hrr._HAS_NUMPY = True`) |
| HRR dimension | 1024 |
| Repeat runs | 3 (all deterministic, identical results) |

## 3. Test Corpus

**Fixture:** `plans/context-mode-holographic-update/stage4/gold_set_baseline.json`

| Attribute | Value |
|-----------|-------|
| Corpus facts | 20 |
| Test cases | 23 |
| Namespaces | 2 (`chat_alpha`, `chat_beta`) |
| Fact ID assignment | Deterministic (AUTOINCREMENT, corpus order 1–20) |

**Categories covered:**

| Category | Description | Facts | Cases |
|----------|-------------|-------|-------|
| `user_pref` | Natural-language preferences | 4 | 5 |
| `project` | Project/decision facts | 4 | 5 |
| `general` | General assertions | 2 | 3 |
| `traceback` | Python traceback | 1 | 1 |
| `test_output` | pytest output | 1 | 1 |
| `identifier` | EVM addresses, hashes, selectors, paths | 5 | 5 |
| `log` | Long repetitive diagnostic log | 1 | 1 |
| `json_outlier` | JSON array with rare outlier | 1 | 1 |
| `compressed_prompt` | Post-compaction compressed prompt | 1 | 1 |

**NOT covered in this baseline:**
- Superseded/stale facts (g) — `build_fixture_db()` does not support supersede; tested separately in `test_holographic_benchmark.py`
- Cross-namespace leakage attempts (h) — covered via namespace-scoped queries, but no deliberate cross-namespace attack cases
- Expired/deleted sources (j) — no deletion/retention scenario in baseline

## 4. Baseline Metrics

### 4.1 Accuracy

| Metric | Value | Target | Status |
|--------|-------|--------|--------|
| Recall@1 | 1.0000 | — | BASELINE |
| Recall@5 | 1.0000 | — | BASELINE |
| Recall@10 | 1.0000 | — | BASELINE |
| MRR@10 | 1.0000 | — | BASELINE |
| nDCG@10 | 1.0000 | — | BASELINE |
| Empty result rate | 0.0000 | — | BASELINE |
| Query error rate | 0.0000 | — | BASELINE |
| Exact-identifier Recall@5 | 1.0000 | Improve with trigram | BASELINE |

**Category breakdown (Recall@5 / MRR):**

| Category | Recall@5 | MRR | Queries |
|----------|----------|-----|---------|
| compressed_prompt | 1.000 | 1.000 | 1 |
| general | 1.000 | 1.000 | 3 |
| identifier | 1.000 | 1.000 | 5 |
| json_outlier | 1.000 | 1.000 | 1 |
| log | 1.000 | 1.000 | 1 |
| project | 1.000 | 1.000 | 5 |
| test_output | 1.000 | 1.000 | 1 |
| traceback | 1.000 | 1.000 | 1 |
| user_pref | 1.000 | 1.000 | 5 |

### 4.2 Namespace Isolation

| Metric | Value | Target | Status |
|--------|-------|--------|--------|
| Namespace leakage count | 0 | 0 | PASS |

All 23 queries returned results only from their own namespace. Zero cross-namespace leaks.

### 4.3 Performance

| Metric | Value | Target | Status |
|--------|-------|--------|--------|
| Latency p50 | 3.00 ms | No regression (baseline) | BASELINE |
| Latency p95 | 3.97 ms | No regression (baseline) | BASELINE |
| Latency p99 | 6.80 ms | No regression (baseline) | BASELINE |
| Indexing throughput | ~97 facts/sec | No regression (baseline) | BASELINE |
| Database size | 446,464 bytes (~436 KB) | ≤ baseline + trigram overhead | BASELINE |

### 4.4 Strategy Breakdown (all strategies score 1.0 on this easy fixture)

| Strategy | Recall@5 | MRR | p50 | p95 |
|----------|----------|-----|-----|-----|
| FTS5 only | 1.000 | 1.000 | 1.98 ms | 2.93 ms |
| Jaccard only | 1.000 | 1.000 | 1.99 ms | 2.71 ms |
| HRR only | 1.000 | 1.000 | 3.05 ms | 3.84 ms |
| Default (weighted) | 1.000 | 1.000 | 3.00 ms | 3.97 ms |

### 4.5 Temporal Decay

| Variant | Recall@5 | MRR |
|---------|----------|-----|
| Disabled (half_life=0) | 1.000 | 1.000 |
| Enabled (half_life=30 days) | 1.000 | 1.000 |

## 5. Observations

1. **Perfect recall on all 23 queries.** This is expected — the fixture is small (20 facts) and each query is an unambiguous keyword match for its expected fact. This baseline demonstrates correctness, not retrieval quality under production-scale conditions.

2. **Exact-identifier recall is 1.0**, but only because the queries use *full* identifiers that appear verbatim in fact content (e.g., the complete EVM address `0x742d35Cc6634C0532925a3b844Bc454e4438f44e`). Partial identifier queries (e.g., `0x742d35` or `35Cc6634`) were **not tested** — these are the queries that would benefit from a trigram FTS5 index.

3. **All three individual strategies (FTS5, Jaccard, HRR) achieve perfect recall independently.** This means the fixture doesn't discriminate between ranking strategies — the baseline can't tell us whether RRF would improve over weighted sum.

4. **Namespace isolation works correctly** — zero leakage across `chat_alpha` and `chat_beta`.

5. **Latency is very low** (p50 ~3ms) but on a 20-fact database. Production databases will be orders of magnitude larger.

6. **Database size is 446KB for 20 facts** — dominated by HRR vector storage (1024 dims) and FTS5 overhead. A trigram index would add ~15–30% to FTS5 size.

## 6. Results File

Raw measurements: `plans/context-mode-holographic-update/stage4/P0-baseline-results.json`

## 7. Acceptance Criteria Comparison

| Acceptance Criterion (from benchmark-plan.md) | Baseline Value | Status |
|-----------------------------------------------|----------------|--------|
| Namespace leakage = 0 | 0 | PASS |
| Exact-identifier Recall@5 must improve with trigram | 1.0 (full identifiers only) | NOT MEASURED (partial identifiers untested) |
| Recall@5 baseline established | 1.0000 | BASELINE |
| MRR@10 baseline established | 1.0000 | BASELINE |
| nDCG@10 baseline established | 1.0000 | BASELINE |
| p50/p95 latency no regression | 3.00 / 3.97 ms | BASELINE |
| Indexing speed no regression | ~97 facts/sec | BASELINE (small sample) |
| SQLite size ≤ baseline + trigram overhead | 446,464 bytes | BASELINE |

## 8. GO / CONDITIONAL GO / NO-GO for Stage 4.1

**CONDITIONAL GO** for Stage 4.1 P0 implementation, with the following conditions:

1. **Trigram FTS5 index** — GO to implement and benchmark. The baseline shows perfect recall on full identifiers, but partial identifier recall is NOT MEASURED and is the primary value proposition of trigram indexing. Must demonstrate improved Recall@5 on partial-identifier queries before adoption.

2. **Set-based deletes + p95/p99 instrumentation** — GO to implement and benchmark. Low risk, operational safety value. Baseline p99 (6.80ms) provides a comparison point.

3. **RRF ranking ablation** — DEFERRED. Baseline can't discriminate between strategies (all score 1.0 on this easy fixture). A more discriminating fixture is needed before RRF ablation is meaningful.

4. **MMR + line units** — DEFERRED. Depends on structural chunking (P2) which is benchmark-justified only.

**Next step:** Implement P0 enhancements (trigram FTS5, set-based deletes, p95/p99 instrumentation), then re-run this baseline to compare. Acceptance requires: exact-identifier Recall@5 improves on partial-identifier queries, namespace leakage remains 0, and p50/p95/p99 latency shows no regression.
