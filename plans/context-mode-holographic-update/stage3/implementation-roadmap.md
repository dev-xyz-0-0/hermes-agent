# Stage 3 Report 3 — Implementation Roadmap

**Context Mode vs Holographic Memory — Prioritized Implementation Roadmap**

**Status:** Research and planning only. No production changes.
**Authoritative implementation:** `plugins/memory/holographic/`
**Input:** Stage 2 audit (`stage2/holographic_memory_audit.md`), Report 1 gap analysis (`stage3/algorithm-gap-analysis.md`), Report 2 benchmark plan (`stage3/benchmark-plan.md`), Context Mode technical guide (`context_mode_algorithm_technical_guide.md`).

---

## 0. Decision Summary

**Recommendation: CONDITIONAL GO for Stage 4**, gated on benchmark evidence per enhancement.

Stage 4 should proceed only for P0 enhancements (trigram FTS5 index, set-based deletes + p95/p99 instrumentation) that pass their benchmark acceptance criteria against the current baseline. P1 (RRF ablation, MMR+line units) is optional pending P0 results. P2 (structural chunking) is benchmark-justified only. REJECT items (compaction in Holographic, tool-output archiving in the fact store, shape detection without archiving) are explicitly excluded.

No production changes occur in Stage 3. All enhancements require benchmark evidence before implementation (guide L237–239).

---

## 1. Priority Classification

| Priority | Item | Algorithm | Classification | Benchmark-gated? |
|----------|------|-----------|----------------|------------------|
| **P0** | Trigram FTS5 index (`facts_fts_tri`) | C1 | ENHANCE | Yes — exact-identifier Recall@5 must improve |
| **P0** | Set-based deletes + p95/p99 instrumentation | H | ENHANCE | Yes — no latency regression, correct bulk cleanup |
| **P1** | RRF ranking ablation | C2 | ENHANCE | Yes — must beat weighted-sum baseline |
| **P1** | MMR diversified recall + line units | G / B | NEW | Depends on B (line units); MMR over whole facts optional |
| **P2** | Structural chunking (opt-in, never replaces atomic) | B | NEW / REJECT-replace | Yes — must preserve atomic bound, not reject long content |
| **REJECT** | Shape detection (E) without archiving (A) | E / A | NEW / REJECT | N/A — wrong dataset (tool output ≠ facts) |
| **REJECT** | Compaction / weighted pinned state in Holographic | F | REJECT | N/A — Hermes owns compaction (`run_agent.py`) |
| **REJECT** | Tool-output archiving in fact store (A) | A | REJECT | N/A — facts ≠ untrusted evidence |

---

## 2. Target Architecture — Approved Enhancements

### P0-1: Trigram FTS5 Index (Algorithm C1)

**Goal:** Exact-identifier recall for hashes, EVM addresses, Solidity selectors, file paths, code symbols — queries destroyed by default FTS5 tokenization.

**Integration points:**

| File | Location | Change |
|------|----------|--------|
| `store.py:_init_db()` | L537–591 | Add contentless FTS5 trigram table `facts_fts_tri` sharing `fact_id` rowids with `facts`; trigger to keep it in sync on insert/update/delete |
| `store.py:_detect_schema_generation()` | L613–650 | Account for `facts_fts_tri` in schema classification |
| `store.py:_migrate_drop_global_content_unique()` | L925–1041 | Idempotent no-op for existing DBs (trigram table created fresh) |
| `retrieval.py:FactRetriever._fts_candidates()` | Called from `search()` L105 | Add trigram candidate path; union/reconcile with Porter results |
| `retrieval.py:FactRetriever.search()` | L73–210 | Optional `trigram_weight` / `use_trigram` config; merge trigram candidates before rerank |

**Design notes (independent implementation, not copied from Context Mode):**
- Contentless FTS5 trigram table: `CREATE VIRTUAL TABLE facts_fts_tri USING fts5(content, content='facts', content_rowid='fact_id', tokenize='trigram')`.
- Rowid = `fact_id`, so join back to `facts` for trust/namespace filtering (same pattern as `facts_fts`).
- Triggers on `facts` (INSERT/UPDATE/DELETE) keep `facts_fts_tri` consistent — single source of truth remains `facts`.
- No Porter tokenizer (HRR already handles semantic similarity; Porter is lower value). Keep default tokenizer for `facts_fts`, add trigram only for `facts_fts_tri`.

**Benchmark acceptance (from benchmark-plan.md):**
- Exact-identifier match (Recall@5 for category (d) queries) must improve vs. baseline.
- p50/p95 retrieval latency: no regression.
- Indexing speed: no significant regression (trigram write amplification measured).
- SQLite size: ≤ baseline + expected trigram overhead (~15–30%).

**Risks & mitigations:**
| Risk | Mitigation |
|------|------------|
| Write amplification on every fact insert | Measure in batch ingestion (`batch.py`); optional `use_trigram` flag to disable |
| Index drift (FTS table out of sync with `facts`) | Triggers + `verify()` in `maintenance.py`; rebuild command |
| Query-path complexity | Gate behind config flag; default off until benchmark-approved |

---

### P0-2: Set-Based Deletes + p95/p99 Instrumentation (Algorithm H)

**Goal:** Operational safety for bulk retention/cleanup; catch FTS/deletion regressions early.

**Integration points:**

| File | Location | Change |
|------|----------|--------|
| `store.py` | New method `delete_facts_by_namespace(namespace)` / `delete_expired_sources(source_ids)` | Temp-table set-based pattern: collect target IDs into temp table, one DELETE per table (facts, facts_fts, facts_fts_tri), drop temp |
| `diagnostics.py` | New `_check_performance()` | p95/p99 timing histograms for search/insert/delete/cleanup |
| `maintenance.py` | New `retention_cleanup()` operation | Bulk retention using set-based deletes, gated by `maintenance_lock()` |

**Design notes:**
- Current `remove_fact()` (store.py L1608–1662) deletes one row at a time — fine for model-initiated removal, inadequate for bulk retention.
- Set-based pattern mirrors Context Mode commit `610cb0c` lesson (independent implementation): temp table of IDs, one pass per table, then drop. Prevents O(sources × FTS table size) degradation.
- p95/p99 instrumentation is observation-only, never affects return values (consistent with telemetry.py's module docstring).

**Benchmark acceptance:**
- Bulk cleanup of N expired sources completes in O(N) scans, not O(N × tables).
- p50/p95 retrieval latency: no regression from instrumentation overhead.
- Namespace isolation preserved during bulk deletes (0 cross-namespace leaks).

**Risks & mitigations:**
| Risk | Mitigation |
|------|------------|
| Temp table left behind on failure | Use `DROP TABLE IF EXISTS` in finally block; transaction wraps all deletes |
| Instrumentation adds latency | Sampling-based histograms; observation-only, no return-value impact |
| Bulk delete violates namespace isolation | Same `namespace` WHERE clause as row-level deletes; tested in benchmark corpus (h) |

---

### P1-1: RRF Ranking Ablation (Algorithm C2)

**Goal:** Test whether Reciprocal Rank Fusion (relevance rank + recency rank) outperforms the current weighted sum (fts/jaccard/hrr × trust × decay).

**Integration points:**

| File | Location | Change |
|------|----------|--------|
| `retrieval.py:FactRetriever.search()` | L73–210 | Add `ranking_mode` config (`weighted` / `rrf`); RRF path computes two rank lists (BM25 rank, recency rank) and fuses `1/(60 + r_bm25) + 1/(60 + r_recency)` |
| `retrieval.py` | Weight defaults L46–48 | Preserve current defaults for `weighted` mode; RRF is weight-free |

**Design notes (independent):**
- Weighted sum is score-sensitive; RRF is scale-invariant and reduces tuning burden.
- Current temporal decay (`score *= 0.5^(age_days/half_life)`) becomes a separate recency rank list in RRF mode.
- Gate behind config flag; default remains `weighted` until ablation shows improvement.

**Benchmark acceptance:**
- MRR@10 and nDCG@10 must improve vs. weighted-sum baseline on the evaluation corpus (benchmark-plan.md §3).
- No recall degradation on category (a) natural-language facts.

**Risks & mitigations:**
| Risk | Mitigation |
|------|------------|
| RRF demotes highly relevant older facts | Ablation test must include older-relevant facts; keep weighted mode as fallback |
| Added complexity for marginal gain | Only adopt if ablation shows statistically significant improvement |

---

### P1-2: MMR Diversified Recall + Line Units (Algorithm G, depends on B)

**Goal:** Prevent recall dominated by one similar cluster; enable targeted recall from long logs/traces.

**Integration points:**

| File | Location | Change |
|------|----------|--------|
| `store.py` | New `line_units` FTS5 table (depends on structural chunking B) | Per-nonblank-line recall units with line ordinal + indentation ancestors |
| `__init__.py:_scan_candidates()` | L1166–1181 | Add MMR step after coverage/recency filtering: `MMR(u) = λ * relevance(u)/relevance(top) - (1-λ) * max(Jaccard(u, v) for v in selected)` |
| `__init__.py:prefetch()` | L1095–1164 | Optional `mmr_enabled`, `mmr_lambda` (default 0.7) config |

**Design notes:**
- Line units require structural chunking (B) first — MMR over whole facts is less impactful.
- Redundancy = token-set Jaccard, not vector cosine (consistent with Context Mode's design, independent implementation).
- Recall is per-turn, not post-compaction triggered (Hermes owns compaction).

**Benchmark acceptance:**
- Duplication rate (near-duplicate recalled facts) must decrease vs. baseline.
- Recall@5 must not decrease (relevance floor applied).

**Risks & mitigations:**
| Risk | Mitigation |
|------|------------|
| MMR surfaces less relevant facts | Relevance floor; λ configurable; ablation before adoption |
| Depends on chunking (B) which is P2 | Defer MMR until chunking benchmark evidence exists |

---

### P2: Structural Chunking (Algorithm B) — Benchmark-Justified Only

**Goal:** Preserve long content (error traces, logs, JSON) instead of rejecting it (>8KB/32KB atomic limit).

**Integration points:**

| File | Location | Change |
|------|----------|--------|
| `capture.py` | Optional structural chunker (Markdown-aware) | Behind `chunk_long_facts` config; never replaces atomic facts |
| `store.py` | Add `parent_fact_id` to `facts` or new `fact_chunks` table | Multi-chunk facts linked by supersession/parent |
| `consolidation.py` | Chunk-level dedup | Handle chunked fact dedup |

**Design notes:**
- Atomic bound is deliberate ("never shortened"). Chunking must preserve the per-chunk atomic bound while allowing multi-chunk facts.
- REJECT as replacement for atomic facts; ENHANCE only as opt-additive.

**Benchmark acceptance:**
- Evidence preservation (% corpus facts recoverable) must improve vs. baseline.
- No regression on short facts (category (a)).

---

## 3. Phased Implementation Plan

### Phase 1 — P0 (Trigram + Set-Based Deletes + Instrumentation)

**Goal:** Highest measurable value, lowest risk. Establish benchmark baseline first.

1. **Baseline measurement** — Run benchmark-plan.md corpus against current Holographic (no changes). Record Recall@5, MRR@10, p50/p95, indexing speed, SQLite size.
2. **Trigram FTS5 index** — Implement in `store.py` + `retrieval.py`. Benchmark: exact-identifier Recall@5 must improve; latency/no regression.
3. **Set-based deletes** — Implement in `store.py`. Benchmark: bulk cleanup O(N), no isolation leaks.
4. **p95/p99 instrumentation** — Add to `diagnostics.py`. Benchmark: no latency overhead.
5. **Go/no-go gate** — If all P0 acceptance criteria pass, approve P0 for production. If any fail, iterate or desccope.

**Exit criteria:** P0 benchmarks pass; decision recorded.

### Phase 2 — P1 (RRF Ablation, MMR+Line Units Optional)

**Goal:** Evaluate ranking and diversity improvements.

1. **RRF ablation** — Implement `ranking_mode` in `retrieval.py`. Benchmark: MRR@10/nDCG@10 vs. weighted baseline. Adopt only if improvement is statistically significant.
2. **Line units + MMR** — Only if P0+RRF complete and diagnostic-log recall (category (e)) shows duplication problems. Depends on structural chunking evidence.

**Exit criteria:** P1 items either adopted with benchmark evidence or explicitly deferred.

### Phase 3 — P2 (Structural Chunking) — Optional

**Goal:** Preserve long content. Only if benchmark shows atomic rejection is a real problem.

1. **Chunking prototype** — Opt-in `chunk_long_facts` in `capture.py`. Benchmark: evidence preservation improves, no short-fact regression.
2. **Adopt or reject** — Based on benchmark evidence.

**Exit criteria:** Adopted with evidence, or explicitly rejected.

---

## 4. Risks and Cross-Cutting Constraints

| Risk | Severity | Mitigation |
|------|----------|------------|
| Replacing working algorithms without benchmark evidence | High | Explicit gate: every enhancement requires benchmark acceptance (benchmark-plan.md) |
| Copying Context Mode source (Elastic License 2.0) | High | Independent implementation only; no code copied from Context Mode |
| Merging tool-output archiving (untrusted evidence) into fact store (trusted assertions) | High | Keep separate; REJECT merging (guide L231, gap analysis §6) |
| Adding compaction to Holographic (Hermes owns it) | High | REJECT compaction in Holographic; `prefetch()` is recall, not compaction |
| Breaking namespace isolation | High | All new code uses `namespace`/`scope` WHERE clauses; benchmark corpus (h) tests leakage = 0 |
| Hardcoding `~/.hermes` paths (breaks profiles) | Medium | Use `get_hermes_home()` / `display_hermes_home()` (project rule) |
| Running tests in parallel terminals | Medium | Project rule: one test run at a time; `.venv/bin/python -m pytest` directly |

---

## 5. Deliverables for Stage 4 (If Approved)

If Stage 4 is approved, the implementation should produce:

1. **`store.py`** — `facts_fts_tri` trigram table + triggers; set-based delete methods; schema generation updates.
2. **`retrieval.py`** — trigram candidate path; optional `ranking_mode` (weighted/rrf).
3. **`diagnostics.py`** — p95/p99 timing histograms.
4. **`maintenance.py`** — `retention_cleanup()` operation.
5. **Benchmark results** — baseline vs. candidate for each enhancement (per benchmark-plan.md).
6. **Decision record** — which enhancements adopted, which rejected, with evidence.

---

## 6. Final Recommendation: CONDITIONAL GO

**Stage 4 is conditionally approved, scoped to P0 only:**

| Item | Decision |
|------|----------|
| Trigram FTS5 index (C1) | **GO** — highest measurable value for technical identifier queries; benchmark-gated |
| Set-based deletes + p95/p99 (H) | **GO** — operational safety, low risk; benchmark-gated |
| RRF ranking ablation (C2) | **CONDITIONAL** — proceed only if P0 passes and ablation shows improvement |
| MMR + line units (G/B) | **DEFERRED** — depends on chunking evidence; revisit after P0 |
| Structural chunking (B) | **DEFERRED** — benchmark-justified only; significant behavior change |
| Shape detection (E) | **REJECT** — wrong dataset without archiving (A) |
| Compaction in Holographic (F) | **REJECT** — Hermes owns compaction (`run_agent.py`) |
| Tool-output archiving in fact store (A) | **REJECT** — facts ≠ untrusted evidence |

**Next step:** Execute Phase 1 baseline measurement using `plugins/memory/holographic/benchmark.py` (`GoldSet`/`GoldCase`/`build_fixture_db()`), then implement P0 enhancements and re-measure against the acceptance criteria in `benchmark-plan.md §3`.
