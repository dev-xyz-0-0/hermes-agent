# Stage 3 Report 2 — Benchmark Plan

**Context Mode vs Holographic Memory — Reproducible Benchmark Design**
**Status:** Research and planning only. No production changes.
**Scope:** Measurement plan for algorithms A–H gap analysis
**Constraint:** Read-only. No production database modification, no dependency installation, no destructive tests.

---

## 1. Objectives

1. Establish a **baseline** for current Holographic retrieval quality and latency.
2. Evaluate candidate enhancements (trigram index, RRF ranking, MMR, set-based deletes) against baseline using **ablation tests**.
3. Verify **safety properties** (namespace isolation, data integrity, backward compatibility) are not regressed.
4. Produce a **go/no-go evidence pack** for Stage 4 implementation decisions.

---

## 2. Evaluation Corpus

Per the reference guide (L241–244), the corpus must include:

| ID | Category | Examples |
|----|----------|----------|
| (a) | Natural-language preference/decision facts | "I prefer PostgreSQL over MySQL", "We decided to use Solana" |
| (b) | Python tracebacks and pytest output | Full tracebacks, assertion failures, test summaries |
| (c) | Path and code symbol queries | `src/core/store/schema.ts`, `FactRetriever.search`, `/home/user/.hermes/config.yaml` |
| (d) | Solidity selectors and EVM addresses | `0x742d35Cc6634C0532925a3b844Bc454e4438f44e`, `0x90d2c7e...` |
| (e) | Long repetitive logs | 5KB+ repeated diagnostic lines, minified JSON output |
| (f) | JSON arrays with rare outliers | Config arrays where one value differs from 90% |
| (g) | Stale or contradicted facts | Superseded facts, corrected preferences |
| (h) | Cross-namespace attempts | Facts in `telegram:chat-A` queried from `telegram:chat-B` |
| (i) | Resume after compaction | Hermes compressed prompt + Holographic recall |
| (j) | Expired/deleted sources | Tombstoned facts, pruned retrieval events |

**Fixture source:** Use `plugins/memory/holographic/benchmark.py` — `GoldSet` / `GoldCase` / `build_fixture_db()` — which provides deterministic fact IDs via AUTOINCREMENT and read-only evaluation (snapshots/restores `retrieval_count`/`updated_at`).

**Do not** write to production `HERMES_HOME/memory_store.db`. Use temp-dir databases only.

---

## 3. Metrics

### 3.1 Accuracy

| Metric | Definition | Target |
|--------|-----------|--------|
| Recall@5 | % of queries where expected fact is in top 5 | Baseline + improvement |
| Recall@1 | % of queries where expected fact is #1 | Baseline + improvement |
| MRR@10 | Mean Reciprocal Rank over top 10 | Baseline + improvement |
| nDCG@10 | Normalized Discounted Cumulative Gain at 10 | Baseline + improvement |
| Exact-identifier match | Recall@5 for category (d) queries (hashes/addresses/paths) | Must improve with trigram |
| Namespace leakage | Count of results from wrong namespace (must be 0) | 0 |

### 3.2 Efficiency

| Metric | Definition | Target |
|--------|-----------|--------|
| Context tokens | Tokens in `prefetch()` output block | ≤ baseline |
| Duplication rate | % of recalled facts near-duplicate by content | ≤ baseline |
| Evidence preservation | % of corpus facts recoverable by some query | ≥ 95% |

### 3.3 Performance

| Metric | Definition | Target |
|--------|-----------|--------|
| p50 retrieval latency | Median `search()` + `prefetch()` time | No regression |
| p95 retrieval latency | 95th percentile | No regression |
| Indexing speed | Facts inserted per second (batch) | No regression |
| SQLite size | `memory_store.db` file size after N inserts | ≤ baseline + trigram overhead |

### 3.4 Safety

| Metric | Definition | Target |
|--------|-----------|--------|
| Cross-namespace leakage | Results from another namespace in response | 0 |
| Write integrity | Facts inserted atomically, no partial state | 100% |
| Backward compatibility | Existing queries return same facts (modulo ranking) | No unexpected changes |
| Fail-closed behavior | Missing chat_id → all operations blocked | Verified |

---

## 4. Experimental Design

### 4.1 Baseline (A)

Run `benchmark.py:run_benchmark()` against a fixture DB with current code:
- `strategy_breakdown`: fts_only, jaccard_only, hrr_only, default
- `temporal_decay`: disabled vs 30-day half-life
- Capture: Recall@1, Recall@5, MRR, empty rate, error rate, namespace leakage, p50/p95 latency

**Baseline output** stored as JSON for comparison. No DB mutation (snapshot/restore pattern).

### 4.2 Candidate Enhancements

| Candidate | Config/Ablation | What changes |
|-----------|----------------|--------------|
| Trigram index (C1) | `ranking_mode=weighted` + `fts_tri_enabled=true` | Adds `facts_fts_tri` table; search queries both FTS5 tables |
| RRF ranking (C2) | `ranking_mode=rrf` | Replaces weighted sum with RRF(f_fts, f_recency) |
| MMR recall (G) | `mmr_enabled=true` | Adds MMR diversity step in `_scan_candidates()` |
| Set-based deletes (H) | `retention_cleanup=true` | Temp-table delete pattern for bulk removal |
| Combined | All above on | Full candidate stack |

Each candidate is tested **in isolation** (ablation) and **combined** (stack).

### 4.3 Ablation Tests

For each enhancement:
1. **Baseline only** — current code, no changes.
2. **Enhancement only** — single feature enabled, others off.
3. **Baseline + enhancement** — confirms no interaction bugs.
4. **Full stack** — all enhancements together.

Compare metrics between (1) and (2)/(3)/(4). An enhancement is **adopted** only if it improves the relevant metric without regressing safety metrics.

### 4.4 Query Sets

Build query sets mapped to corpus categories:

| Query Set | Corpus Categories | Query Count | Purpose |
|-----------|------------------|-------------|---------|
| Q-nl | (a) preference/decision | 20 | Natural-language recall |
| Q-trace | (b) Python tracebacks | 10 | Error trace recall |
| Q-symbol | (c) paths/code symbols | 15 | Exact identifier matching |
| Q-address | (d) Solidity/EVM addresses | 10 | Trigram value test |
| Q-log | (e) long repetitive logs | 10 | MMR / line-unit value test |
| Q-json | (f) JSON arrays with outliers | 10 | Rare-value preservation |
| Q-stale | (g) contradicted facts | 10 | Superseded fact handling |
| Q-xns | (h) cross-namespace | 10 pairs | Leakage must be 0 |
| Q-compact | (i) post-compression | 5 | Hermes compression + recall |
| Q-expired | (j) deleted sources | 5 | Tombstone handling |

Total: ~104 queries across 10 sets.

---

## 5. Test Procedure

### 5.1 Fixture Construction (read-only)

```python
# Pseudocode — uses existing benchmark.py API
from plugins.memory.holographic.benchmark import load_gold_set, build_fixture_db, run_benchmark

gold_set = load_gold_set("tests/fixtures/gold-set.json")
store = build_fixture_db(gold_set, "/tmp/hermes-bench/test.db", hrr_dim=1024)
result = run_benchmark("/tmp/hermes-bench/test.db", "tests/fixtures/gold-set.json")
```

- Fresh DB per run (temp dir).
- Fact IDs deterministic (AUTOINCREMENT starting at 1).
- `hrr_dim=1024` for baseline (matches production default); `hrr_dim=64` for fast smoke tests.
- NumPy availability recorded in output (`numpy_available`).

### 5.2 Candidate Testing (read-only)

For each candidate enhancement, the test harness:
1. Opens the fixture DB read-only (`mode=ro` URI, same as `maintenance.py:_readonly_connection`).
2. Instantiates `FactRetriever` with the candidate's config.
3. Runs `run_benchmark()` — snapshots/restores mutable columns.
4. Records metrics to JSON.

No writes to the fixture DB. No production DB access.

### 5.3 Safety Tests

| Test | Method | Expected |
|------|--------|----------|
| Namespace isolation | Insert facts in NS-A and NS-B; query NS-A; assert no NS-B results | 0 leakage |
| Missing chat_id | Initialize provider without chat_id on Telegram platform | All operations return fail-closed error |
| Tombstone integrity | Insert fact, remove with tombstone, query | Fact excluded from results |
| Superseded integrity | Insert fact, supersede, query both versions | Old version marked superseded, not active |
| Atomic batch | Batch of 500 with one invalid item | Entire batch rolled back |

---

## 6. Acceptance Criteria

An enhancement is **approved for Stage 4** only if ALL of the following hold:

| Criterion | Threshold |
|-----------|-----------|
| Recall@5 improvement | ≥ 5% relative over baseline on relevant query set |
| No regression on unrelated sets | Recall@5 within ±2% of baseline |
| Namespace leakage | 0 across all cross-namespace queries |
| p95 latency | No worse than +20% over baseline |
| DB size | No worse than +30% over baseline (trigram index overhead) |
| Backup/restore | Existing `backup.py` verify passes on enhanced schema |
| Existing tests | `tests/` suite passes unchanged |

If any criterion fails, the enhancement is **rejected or revised** before Stage 4.

---

## 7. Tooling and Scripts

Use existing code only — no new dependencies:

- **`plugins/memory/holographic/benchmark.py`** — `run_benchmark()`, `GoldSet`, `build_fixture_db()`, `count_namespace_leakage()`.
- **`plugins/memory/holographic/store.py`** — `MemoryStore`, `transaction()`, `defer_bank_rebuilds()`.
- **`plugins/memory/holographic/retrieval.py`** — `FactRetriever`.
- **`plugins/memory/holographic/holographic.py`** — `hrr._HAS_NUMPY` for NumPy-gated tests.
- **`tests/`** — existing test fixtures and patterns (do not modify).

**Output format:** JSON with `algorithm_version`, `strategy_breakdown`, `temporal_decay`, `per_query` (already produced by `run_benchmark`).

**Comparison:** Baseline vs. candidate JSON files compared programmatically (Recall@5 delta, leakage count, p95 delta).

---

## 8. Risk Mitigation

| Risk | Mitigation |
|------|------------|
| Trigram index slows writes | Measure indexing speed; if > +20%, consider lazy/rebuild-on-query |
| RRF demotes old relevant facts | A/B test on Q-stale and Q-nl sets |
| MMR reduces relevance | Require Recall@5 not to drop on Q-nl |
| Set-based deletes corrupt FTS parity | Run `diagnostics.py:_check_fts_parity()` after cleanup |
| NumPy unavailable in CI | Benchmark with `hrr_weight=0.0` fallback path |

---

## 9. Deliverables

1. **Baseline benchmark JSON** — current code, fixture DB, all query sets.
2. **Candidate benchmark JSONs** — one per enhancement (ablation).
3. **Comparison matrix** — Recall@5/MRR/p95/leakage/size for each candidate vs. baseline.
4. **Acceptance verdict** — approve/reject/revise per enhancement.

All outputs stored under `plans/context-mode-holographic-update/stage3/benchmarks/` (read-only artifacts, no production writes).

---

## 10. Timeline (Planning Only)

| Phase | Activity | Duration |
|-------|----------|----------|
| 1 | Build fixture corpus (gold set JSON) | 1 day |
| 2 | Run baseline benchmark | 0.5 day |
| 3 | Run candidate ablations (trigram, RRF, MMR, set-based deletes) | 2 days |
| 4 | Safety tests (namespace, tombstone, atomicity) | 0.5 day |
| 5 | Comparison matrix + acceptance verdict | 0.5 day |
| 6 | Feed results into implementation roadmap | 0.5 day |

Total: ~5 days of analysis (no code changes).
