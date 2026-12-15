# Stage 4.0 — P0 Benchmark Gaps

**Missing Test Cases and Instrumentation Needed for Stage 4.1 P0 Evaluation**

**Status:** Research and planning only. No production changes.
**Stage:** 4.0 (baseline gap identification)

---

## 1. Purpose

Identify what is missing from the current baseline benchmark infrastructure and test
coverage before Stage 4.1 implements P0 enhancements (trigram FTS5 index, set-based
deletes, p95/p99 instrumentation). These gaps must be addressed to produce a
meaningful go/no-go evidence pack.

---

## 2. Missing Test Cases

### 2.1 Partial Exact-Identifier Queries (Critical for Trigram Evaluation)

**Gap:** The baseline gold set only tests *full* identifiers that appear verbatim in
fact content (e.g., complete EVM address `0x742d35Cc6634C0532925a3b844Bc454e4438f44e`).
All 5 identifier queries score Recall@5 = 1.0 on the current baseline, providing no
headroom for trigram to improve.

**Needed:** Add queries that use partial/truncated identifiers:
- `0x742d35` (first 10 chars of EVM address)
- `35Cc6634` (middle substring of EVM address)
- `0xa9059cbb` (function selector alone — already tested as part of longer query)
- `schema.ts` (partial file path)
- `.hermes/config.yaml` (partial config path)

**Expected behavior:** Without trigram, FTS5 tokenization splits hex strings and paths
into tokens that may not match partial queries. With trigram, substring matching
should recover the fact.

**Files to modify:** `plans/context-mode-holographic-update/stage4/gold_set_baseline.json`
(add cases with `category: "identifier"` and partial-match queries)

### 2.2 Superseded / Stale Fact Handling

**Gap:** The baseline does not test retrieval behavior when a fact has been superseded.
The existing test suite (`test_holographic_benchmark.py::test_active_eligible_superseded_excluded`)
covers this at the unit level, but the baseline gold set doesn't include superseded
facts in its corpus.

**Needed:** Add a superseded fact with the same content as an active fact, then verify
the query returns the active fact (not the superseded one) and that the superseded fact
is excluded from results.

**Files to modify:** Requires `build_fixture_db()` to support a `superseded` field in
corpus entries, or a separate fixture DB built via `store.supersede_fact()`.

### 2.3 Cross-Namespace Leakage Attack Cases

**Gap:** The baseline tests namespace-scoped queries (each query specifies its own
namespace) but doesn't test deliberate cross-namespace leakage — e.g., querying
`chat_alpha` and verifying that no `chat_beta` facts appear even when the same content
exists in both namespaces.

**Needed:** Add cases where the same content exists in both namespaces, query one
namespace, and verify zero results from the other namespace. The `count_namespace_leakage()`
helper already exists; the baseline just needs these cases.

**Files to modify:** `plans/context-mode-holographic-update/stage4/gold_set_baseline.json`

### 2.4 Post-Compaction Recall (Compressed Prompt)

**Gap:** The baseline has one `compressed_prompt` fact but doesn't simulate the actual
compaction flow (Hermes compresses context, then Holographic recalls relevant facts).
This is category (i) from the benchmark plan.

**Needed:** A scenario where a compressed prompt is used as the query, verifying that
Holographic recall surfaces facts that were part of the original conversation but
summarized in the compressed prompt.

**Files to modify:** `plans/context-mode-holographic-update/stage4/gold_set_baseline.json`
(expanded compressed_prompt cases)

### 2.5 Expired / Deleted Sources (Set-Based Delete Evaluation)

**Gap:** No bulk deletion or retention scenario exists in the baseline. This is needed
to evaluate set-based deletes (P0 enhancement H).

**Needed:** Insert N facts, then delete them in bulk using a set-based pattern, and
measure:
- Deletion latency (per-fact vs. set-based)
- FTS5 index consistency after bulk delete
- Namespace isolation during bulk delete

**Files to modify:** New test script or fixture; `store.py` would need set-based delete
methods (to be implemented in Stage 4.1).

### 2.6 Large-Scale Database for Realistic Latency

**Gap:** The baseline uses 20 facts. Latency measurements (p50 ~3ms) are not
representative of production databases with thousands of facts.

**Needed:** A larger fixture (1,000–10,000 facts) to measure realistic p50/p95/p99
latency and indexing throughput. This provides a meaningful baseline for comparing
P0 enhancement performance.

**Files to modify:** New fixture generator script

---

## 3. Missing Instrumentation

### 3.1 p99 Latency

**Gap:** The existing `run_benchmark()` in `benchmark.py` only reports p50 and p95
latency. p99 is needed for the Stage 3 acceptance criteria (p50/p95/p99).

**Workaround:** The Stage 4.0 baseline script computes p99 from per-query latencies
across repeat runs, but this is not part of the reusable `run_benchmark()` API.

**Needed:** Add p99 to `run_benchmark()` output in `benchmark.py`.

### 3.2 nDCG@10

**Gap:** `run_benchmark()` does not compute nDCG@10. The baseline script computes it
from per-query ranks, but it's not part of the reusable API.

**Needed:** Add nDCG@10 to `run_benchmark()` output in `benchmark.py`.

### 3.3 Indexing Throughput and DB Size

**Gap:** `run_benchmark()` does not measure indexing throughput (facts/sec) or
database size. These are needed to evaluate the storage overhead of a trigram index.

**Needed:** Add optional `indexing_stats` to `run_benchmark()` output, or a separate
measurement helper.

### 3.4 Per-Category Metrics

**Gap:** `run_benchmark()` reports aggregate metrics only. Per-category breakdown
(computed by the baseline script) is needed to identify which query types benefit
from trigram indexing.

**Needed:** Add per-category metrics to `run_benchmark()` output, or keep as a
post-processing step in the baseline script.

### 3.5 FTS5 Index Consistency Check

**Gap:** No automated check that the FTS5 index is consistent with the `facts` table
after inserts/updates/deletes. This is important for validating set-based deletes and
trigram trigger consistency.

**Needed:** A `verify_fts_consistency()` helper that compares `COUNT(*)` from `facts`
vs. `facts_fts_docsize` (and `facts_fts_tri` when added).

---

## 4. Gap Summary Table

| Gap | Severity | Needed for | How to Address |
|-----|----------|------------|----------------|
| Partial identifier queries | Critical | Trigram FTS5 evaluation | Add cases to gold set JSON |
| Superseded fact scenarios | High | Stale fact recall | Extend `build_fixture_db()` or separate fixture |
| Cross-namespace attack cases | High | Namespace isolation validation | Add cases to gold set JSON |
| Large-scale fixture | Medium | Realistic latency baseline | New fixture generator (1K–10K facts) |
| p99 in `run_benchmark()` | Medium | P0 acceptance criteria | Modify `benchmark.py` |
| nDCG@10 in `run_benchmark()` | Medium | Accuracy acceptance criteria | Modify `benchmark.py` |
| Indexing throughput/DB size | Medium | Trigram storage overhead | Add to `benchmark.py` or baseline script |
| Per-category metrics | Low | Category-specific analysis | Post-processing (already in baseline script) |
| FTS5 consistency check | Low | Set-based delete validation | New helper function |

---

## 5. Recommendation

**Address gaps 1–4 (missing test cases) before Stage 4.1 implementation.** Without
partial identifier queries, the trigram FTS5 evaluation has no headroom to demonstrate
improvement. Without superseded/cross-namespace cases, we can't verify that P0 changes
don't regress existing behavior.

**Address gaps 5–8 (instrumentation) during Stage 4.1 implementation.** These enhance
measurement quality but don't block the initial P0 implementation.
