# Stage 3 Report 1 — Algorithm Gap Analysis

**Context Mode vs Holographic Memory — Algorithmic Comparison**
**Status:** Research and planning only. No production changes.
**Scope:** Eight algorithms (A–H) from `context_mode_algorithm_technical_guide.md`
**Authoritative implementation:** `plugins/memory/holographic/`
**Baseline reference:** `plans/context-mode-holographic-update/stage2/holographic_memory_audit.md` (Stage 2)

---

## How to Read This Report

Each algorithm area (1–8 below) contains:

| Field | Meaning |
|-------|---------|
| **Context Mode** | What the upstream algorithm does, with line references to the technical guide |
| **Holographic Equivalent** | What exists in `plugins/memory/holographic/`, with file:line evidence |
| **Missing / Limitations** | Gaps in the Holographic implementation |
| **Benefits / Trade-offs** | What adding/enhancing would gain vs. cost/risk |
| **Integration Point** | Where in Holographic the change would land |
| **Classification** | `EXISTING` / `ENHANCE` / `NEW` / `REJECT` / `UNKNOWN` |

**Classifications:**
- `EXISTING` — Holographic already implements equivalent behavior; no change recommended.
- `ENHANCE` — Holographic has a partial or weaker version; improvement worth evaluating.
- `NEW` — No equivalent exists; candidate for addition if benchmark-justified.
- `REJECT` — Deliberately not applicable to Holographic's trust model or scope; do not add.
- `UNKNOWN` — Requires benchmark evidence before classifying.

---

## 1. FTS5 Indexing (Context Mode Algorithm C1)

### Context Mode (guide L77–107)

- **Tables:** `chunks` (FTS5, `porter unicode61 remove_diacritics 2`), `chunks_tri` (contentless FTS5 trigram index sharing rowids with `chunks`), `chunks_vocab` (FTS5 vocabulary for spelling correction), `line_units` (Porter FTS5 units).
- **Tokenizer:** Porter stemming + unicode61 + diacritic removal.
- **Trigram:** Secondary candidate path for substring-sensitive queries (code identifiers, filenames, paths). Ranks `chunks_tri` with `bm25()`, joins rowids to authoritative `chunks`/`sources`.
- **Dual-index rationale:** Technical identifiers (hashes, selectors, addresses) that don't survive Porter stemming need trigram substring matching.
- **Schema versioning:** Version 11, append-only migration steps, deferral mechanism for expensive index builds in time-sensitive hook paths.

### Holographic Equivalent (Stage 2 evidence)

- **Table:** `facts_fts` — single FTS5 virtual table on `content`, external content table linked to `facts` (store.py `_init_db` L554, `search_facts` L1155–1217).
- **Tokenizer:** SQLite FTS5 default (unicode61); **no Porter stemming**, **no diacritic removal**, **no trigram index**, **no vocabulary table**.
- **Schema versioning:** Idempotent `ALTER TABLE ... ADD COLUMN` migrations plus `_detect_schema_generation()` introspection (store.py L613–650). `_migrate_drop_global_content_unique()` handles pre-PR3 schema (L925–1041).
- **No line_units table** for post-compaction recall.

### Missing / Limitations

1. **No trigram index** — substring search for code identifiers, EVM addresses, Solidity selectors, file paths, and symbol names is not supported. Porter stemming alone destroys these (e.g. `0x742d35Cc6634C0532925a3b844Bc454e4438f44e` stems to nothing useful).
2. **No Porter stemming** — word variants (e.g. "running" vs "run") are not normalized at index time.
3. **No spelling-correction vocabulary** — typo tolerance is absent.
4. **Single FTS5 table** — no separate `line_units` for targeted post-compaction recall.

### Benefits / Trade-offs

| Benefit | Trade-off |
|---------|-----------|
| Trigram index enables exact-identifier recall (hashes, addresses, selectors) | Extra index size (~15–30% of FTS5 body) and write amplification on every fact insert |
| Porter stemming improves recall for morphological variants | Slightly more complex tokenizer config; must test against existing retrieval |
| Spelling vocabulary enables "did you mean?" suggestions | Additional table to maintain; query path complexity |

**Recommendation:** The trigram index is the highest-value FTS5 gap for technical users (code/symbol queries are explicitly in the required evaluation corpus, guide L243). Porter stemming is lower value given HRR already handles semantic similarity.

### Integration Point

- `store.py:_init_db()` — add `facts_fts_tri` contentless FTS5 trigram index sharing `fact_id` rowids.
- `retrieval.py:FactRetriever._fts_candidates()` — add trigram candidate path, reconcile with Porter results.
- `store.py:_detect_schema_generation()` — account for new table in schema classification.

### Classification: **ENHANCE** (trigram) / **ENHANCE** (Porter stemmer optional)

---

## 2. Ranking (Context Mode Algorithm C2)

### Context Mode (guide L91–101)

- **BM25:** SQLite FTS5 `bm25()` (lower = better). `TITLE_WEIGHT = 1.0` is a measured choice.
- **RRF (Reciprocal Rank Fusion):** `RRF(d) = 1/(60 + r_bm25(d)) + 1/(60 + r_recency(d))` — combines relevance rank and **source recency** (not trigram rank).
- **Final ordering:** preference to current session/worktree, completeness, source/ordinal ordering.

### Holographic Equivalent (Stage 2 evidence)

- **Hybrid scoring** (`retrieval.py:search` L73–210):
  1. FTS5 candidates: `limit * 3` from primary namespace + shared-namespace allowlist
  2. Rerank: `relevance = fts_weight*fts_score + jaccard_weight*jaccard + hrr_weight*hrr_sim`
  3. Trust weighting: `score = relevance * trust_score`
  4. Optional temporal decay: `score *= 0.5^(age_days / half_life)`
- **Default weights:** `fts_weight=0.4`, `jaccard_weight=0.3`, `hrr_weight=0.3` (retrieval.py L46–48).
- **NumPy fallback:** weights redistribute to `fts=0.6`, `jaccard=0.4`, `hrr=0.0` when NumPy unavailable (L64–67).
- **Sort:** descending score, top `limit` (L175–176).

### Missing / Limitations

1. **No RRF** — weighted sum replaces reciprocal-rank fusion. RRF is rank-based (robust to score scale differences); weighted sum is score-sensitive.
2. **Recency is multiplicative decay, not a separate rank list** — Holographic applies temporal decay as a multiplier on the final score, whereas Context Mode fuses a recency rank list via RRF.
3. **No title/body field weighting** — Holographic facts have single `content` field; no separate title boost.
4. **No "full query match" prioritization** — Context Mode tests whether each candidate satisfies the full query and prioritizes full matches (guide L93).

### Benefits / Trade-offs

| Benefit | Trade-off |
|---------|-----------|
| RRF is scale-invariant — combines heterogeneous signals without weight tuning | Requires maintaining two rank lists; slightly more complex SQL |
| Separate recency rank reduces recency bias vs. multiplicative decay | May demote highly relevant older facts that Context Mode would surface |
| Title weighting could improve heading/section recall | Holographic facts have no title field; would require schema change |

**Recommendation:** RRF is worth testing as an ablation. The current weighted sum works but is sensitive to weight calibration (0.4/0.3/0.3 defaults are unmeasured per the guide's caution about TITLE_WEIGHT being a "measured choice"). RRF could reduce tuning burden.

### Integration Point

- `retrieval.py:FactRetriever.search()` — add RRF mode as alternative to weighted sum; gate behind config flag `ranking_mode` (`weighted` / `rrf`).
- `retrieval.py` — add recency rank computation (turn/age-based) separate from score.

### Classification: **ENHANCE**

---

## 3. MMR (Context Mode Algorithm G)

### Context Mode (guide L183–197)

- **`pickRecall`:** excludes already-injected journal IDs, cost rows, exact current prompt; runs in-memory FTS5/BM25 against previous journal-row text; applies relevance floor; inserts whole rows until recall budget used.
- **`pickUnits` (MMR):** `MMR(u) = 0.7 * relevance(u)/relevance(top) - 0.3 * max(Jaccard(words(u), words(v)) for v in selected)`. Already-seen units excluded. Unit must fit whole within byte budget. Labelled with source + line ordinal. Redundancy = token-set Jaccard, **not vector cosine**.
- **Purpose:** Push relevant historical material after compaction so the model knows what vanished.

### Holographic Equivalent (Stage 2 evidence)

- **`prefetch()`** (`__init__.py` L1095–1164): automatic recall each turn.
  - `_scan_candidates()` (L1166–1181): coverage filter (`_coverage` ≥ min_coverage), recency filter (`_not_recent`, `repeat_turns` gate), recallability filter (`_recallable`).
  - `_apply_token_budget()` (L1183–1208): greedy token-budget admission; always keeps first fact (truncated); returns in candidate order.
  - `_remember()` (L1222–1232): tracks injected facts per session/turn to avoid repeats (`_repeat_turns` default 6).
- **No MMR** — redundancy handled by `_not_recent` (turn-based gating) and `_recallable` (content-problem withholding), not by pairwise Jaccard against selected set.

### Missing / Limitations

1. **No MMR** — no maximal marginal relevance for diversified recall. Redundancy is only turn-gated, not content-diversity-gated.
2. **No line-units** — no per-line recall units with indentation ancestors for diagnostic logs.
3. **Recall is per-turn, not post-compaction triggered** — Holographic recalls every turn (opt-in), Context Mode pushes after compaction.

### Benefits / Trade-offs

| Benefit | Trade-off |
|---------|-----------|
| MMR prevents recall dominated by one highly-similar cluster | Adds O(selected × candidates) pairwise Jaccard computation per turn |
| Line units enable targeted recall from long logs/traces | Requires `line_units` table + `buildUnits` indexing (Algorithm B) |
| Diversity improves recall coverage across topics | May surface less relevant facts; needs relevance floor |

**Recommendation:** MMR is valuable for high-volume diagnostic logs (explicitly in required corpus, guide L243(e)). However, it requires the line-units infrastructure from Algorithm B first. Without line units, MMR over whole facts is less impactful.

### Integration Point

- `store.py` — add `line_units` FTS5 table (depends on Algorithm B chunking).
- `__init__.py:prefetch()` / `_scan_candidates()` — add MMR diversity step after coverage/recency filtering.
- Config: `mmr_enabled`, `mmr_lambda` (default 0.7), `mmr_redundancy_weight` (default 0.3).

### Classification: **NEW** (MMR) / **NEW** (line units, depends on B)

---

## 4. Structural Chunking (Context Mode Algorithm B)

### Context Mode (guide L65–73)

- **`chunkText(text, kind, cap)`:** Markdown/HTML/plain text → ordered Chunks, capped by UTF-8 bytes (default 4,096). Normalizes CRLF/BOM, forms blocks, merges greedily, splits oversized blocks at UTF-8 code point boundaries. Markdown preserves section headings as `title` metadata; retains whole fenced code blocks when they fit. HTML identifies tag boundaries, script/style sections, readable vs raw content.
- **`buildUnits`:** per-nonblank-line recall units with line + nearest indentation ancestors (parent JSON keys, nested diagnostics). Ancestor copying bounded by recall budget and source size factor. Separate FTS5 table, carries line ordinal.
- **Not generic fixed-character slicing.**

### Holographic Equivalent (Stage 2 evidence)

- **`capture.extract_candidates()`** (`capture.py` L329–498): sentence-level deterministic extraction. Splits on sentence boundaries, applies `_looks_rejectable()` (question, hypothetical, tentative, fully quoted, reported speech, prompt injection). Computes scope hint via `_scope_hint()`.
- **`storage_policy.validate_atomic_fact()`** (`storage_policy.py` L22–60): max 8,192 chars / 32,768 UTF-8 bytes per fact. **Never splits** — oversized content is rejected, not chunked.
- **No Markdown/HTML/code-aware chunking.** No `title` metadata. No fenced-code-block retention. No line-units.

### Missing / Limitations

1. **No structural chunking** — facts are atomic and never split. Long content (error traces, logs, JSON) is rejected if > 8KB/32KB, losing information.
2. **No Markdown/code awareness** — no section-heading metadata, no fenced-code-block preservation.
3. **No line-units** — no per-line recall for diagnostics.

### Benefits / Trade-offs

| Benefit | Trade-off |
|---------|-----------|
| Chunking preserves long content (error traces, logs) instead of rejecting it | Parsing complexity; risk of breaking semantic boundaries |
| Markdown headings as `title` metadata improves heading recall | Schema change to `facts` or new table |
| Code-fence retention preserves executable context | More index writes per source |

**Recommendation:** Chunking is valuable but represents a significant behavior change (reject → split). The atomic-fact guarantee is a deliberate design choice ("never shortened"). Any chunking must preserve the atomic bound per chunk while allowing multi-chunk facts linked by supersession or a `parent_fact_id`.

### Integration Point

- `capture.py` — add optional structural chunker (Markdown-aware) behind `extraction_mode` or new config `chunk_long_facts`.
- `store.py` — add `parent_fact_id` to `facts` or new `fact_chunks` table for multi-chunk facts.
- `consolidation.py` — handle chunked fact dedup (chunk-level vs. whole-fact).

### Classification: **NEW** (chunking) / **REJECT** (as replacement for atomic facts — atomic bound is deliberate)

---

## 5. Shape Detection (Context Mode Algorithm E)

### Context Mode (guide L134–151)

- **`shapeDigest`:** deterministic statistical digest for repeated structures (JSON arrays of objects, repeated text/log-line templates). Not a generic LLM summarizer.
- **Heuristics:** ≥20 rows/lines before statistics; rarity threshold 2 occurrences; cardinality threshold 8 distinct values; dominant-value threshold 90%; line-template similarity 0.5; `jsonExtremes` for numerical extremes.
- **Returns null** when shape/query relationship not strong enough. Original data remains indexed; digest is supplementary preview.
- **Pitfall:** statistical rarity ≠ operational importance. Security warnings, balances, errors, zero values need domain-specific rules.

### Holographic Equivalent (Stage 2 evidence)

- **None.** No shape digest, no `jsonExtremes`, no statistical summarization of repeated structures. Retrieval returns whole facts ranked by hybrid score.

### Missing / Limitations

1. **No shape detection** — cannot produce compact statistical previews of JSON arrays or log templates.
2. **No rare-value preservation rules** — outliers in JSON arrays are treated like any other fact.

### Benefits / Trade-offs

| Benefit | Trade-off |
|---------|-----------|
| Compact JSON/log previews without LLM | Statistical rarity ≠ operational importance (guide's explicit pitfall) |
| Useful for diagnostic log review | Another subsystem to maintain; limited applicability to fact store |

**Recommendation:** Holographic stores *facts* (assertions about the world), not raw tool output. Shape detection is designed for tool-output archives (raw JSON/log lines), which is a different dataset. This is lower priority unless Holographic expands to archive tool output (Algorithm A).

### Integration Point

- Would require a new `fact_shapes` or `shape_digests` table and a `shape_digest()` function in `capture.py` or `consolidation.py`. Not currently wired anywhere.

### Classification: **NEW** / **REJECT** (pending Algorithm A decision — shape detection is for archived tool output, not durable facts)

---

## 6. Tool-Output Archiving (Context Mode Algorithm A)

### Context Mode (guide L43–65)

- **Archive-before-reduction invariant:** (1) preserve original output/chunks with durable source ID/handle; (2) compute bounded model-visible summary; (3) supply explicit retrieval instruction (`ctx_search` with source handle); (4) keep exit status/error context in journal; (5) if indexing fails, don't pretend truncated output is recoverable.
- **`ctx_execute` / `ctx_batch`:** execution features that capture output, index it, then select query-relevant material.
- **Reply cap:** 16,384 bytes overall; some PostToolUse replacements triggered at 4,096 bytes.
- **Security:** archived output = untrusted evidence; namespace/authorization on every retrieval path.

### Holographic Equivalent (Stage 2 evidence)

- **`on_memory_write()`** (`__init__.py` L1510–1587): mirrors BuiltinMemoryProvider writes (`add`/`replace`/`remove`) into Holographic as mirrored facts. Uses `validate_atomic_fact`, `_canonicalize_memory_fact`. Runs inside `transaction()` + `defer_bank_rebuilds()`.
- **Write firewall** (`_fact_problem`, README L1597–1607): rejects credentials, prompt injection, hidden characters, oversized content.
- **Recall firewall** (`_recall_problem`, README L1607–1617): withholds facts with credentials/prompt injection from recall.
- **No tool-output archiving** — Holographic stores structured facts, not raw tool outputs. No `ctx_execute`/`ctx_batch` equivalents. No source-handle retrieval pointers.

### Missing / Limitations

1. **No tool-output archive** — large tool outputs are not captured or indexed. The model either sees the full output or nothing.
2. **No source-handle retrieval** — no `ctx_search`-style pointer to archived output.
3. **No archive-before-reduction invariant** — content is not preserved before being reduced.

### Benefits / Trade-offs

| Benefit | Trade-off |
|---------|-----------|
| Preserve full tool output without blowing context | DB growth; requires deciding what counts as "eligible" output |
| Selective retrieval via source handle | Adds a second dataset (archive vs. facts) with different trust model |
| Error context + exit status preserved | Security review needed: archived output = untrusted evidence |

**Recommendation:** The guide explicitly cautions (L231): "Do not automatically combine every feature into the durable fact store. Evaluate a plugin-level archival substore and retention separation." Holographic's trust model (facts = trusted assertions) conflicts with archived tool output (untrusted evidence). **Do not merge these.** If archiving is needed, it should be a separate substore with its own retention and namespace rules.

### Integration Point

- Would be a new `holographic_archive.py` or similar, separate from `MemoryStore`. Not in `get_tool_schemas()` (operator-only or tool-intercepted, not model-callable).

### Classification: **NEW** (separate substore) / **REJECT** (as part of fact store)

---

## 7. Compaction and Recall (Context Mode Algorithm F)

### Context Mode (guide L151–182)

- **Journal:** structured record of prompts, errors, file changes, decisions, indexed sources.
- **`buildCandidates`:** latest request (pinned), unresolved failures, latest write per changed path, latest decision per key, prior prompts, indexed sources. Suppresses duplicates/resolved states, caps counts. Large rows → references not cuts.
- **Importance score:** `S(c) = round(W_t * D_min(a,127) * [1 + floor(log2(max(1,n)))] / D_scale)`. Weights: toolerr=900, decision=700, prompt=500, edit=400, index=200. Decay table ≈ 4-turn half-life. Repetition improves priority logarithmically. Latest user request pinned by separate rule.
- **Budget allocation (2,048 bytes):** `priority(c) = S(c) * 0.7^k_section(c) / bytes(c)`. `k_section` = count already selected from that section. Tie breaks prefer recent journal sequence. Stable section/chronological order. Omitted material linked via `more: ctx_search(...)`. Pointers for long lines (`POINTER_MIN=640`).

### Holographic Equivalent (Stage 2 evidence)

- **`prefetch()`** (`__init__.py` L1095–1164): automatic recall each turn, not compaction-triggered.
- **`_scan_candidates()`** (L1166–1181): coverage filter, recency filter (`_not_recent`, `repeat_turns` default 6), recallability filter (`_recallable`).
- **`_apply_token_budget()`** (L1183–1208): greedy token-budget admission, keeps first fact (truncated), returns in candidate order.
- **`_remember()`** (L1222–1232): tracks injected facts per session/turn.
- **No compaction** — Holographic has no journal, no compaction state, no 2 KB compact-state budget. Hermes' own context compression (run_agent.py `_invalidate_system_prompt`, L2618–2632) is separate and provider-agnostic.

### Missing / Limitations

1. **No compaction state** — no journal of decisions/errors/edits; no weighted candidate selection.
2. **No 2 KB compact-state budget** — recall budget is `recall_max_tokens` (default configurable, not fixed 2 KB).
3. **No pinned-latest-request rule** — latest user request is the `prefetch()` query itself, not a pinned candidate.
4. **No section diversity** — `0.7^k_section` diversity control absent.
5. **No pointers for long lines** — facts are truncated to 300 chars (`_one_line` L244–246), not replaced with pointers.

### Benefits / Trade-offs

| Benefit | Trade-off |
|---------|-----------|
| Weighted candidate selection with section diversity | Hermes already has its own context compression; duplicating may conflict |
| Pinned latest request ensures current task visibility | Would need a journal table and compaction trigger |
| Pointers preserve access to omitted long content | Adds complexity; Holographic's truncation is simpler |

**Recommendation:** Hermes' context compression (`run_agent.py`) owns compaction, not Holographic. Holographic's `prefetch()` is the recall mechanism. The 2 KB compact-state budget and weighted selection are Context Mode's solution to compaction, which Hermes handles differently. **Do not duplicate compaction in Holographic.** However, the section-diversity concept (`0.7^k_section`) could enhance `_scan_candidates()` if recall is dominated by one fact type.

### Integration Point

- `__init__.py:_scan_candidates()` — optional section-diversity gate (config `recall_section_diversity`).
- No compaction table or compaction trigger in Holographic.

### Classification: **REJECT** (compaction owned by Hermes) / **ENHANCE** (section diversity optional)

---

## 8. SQLite Optimization (Context Mode Algorithm H)

### Context Mode (guide L199–205)

- **WAL mode, busy timeouts, short indexed-write batches, transactional migration steps, worker-deferred maintenance.**
- **Set-based deletes:** commit `610cb0c` changed retention from per-expired-source deletes to set-based deletes: temp table of expired source IDs, one pass per table (chunks/trigram/line-units/sources), then drop temp. Prior worst case: 858 full scans / 12–18 min for 286 expired sources.
- **Lesson:** correct FTS design can still degrade severely under deletion/migration; instrumentation needs p95/p99 timings.

### Holographic Equivalent (Stage 2 evidence)

- **WAL mode** (`store.py:_init_db` L542): `PRAGMA journal_mode=WAL`.
- **Busy timeout** (L539): `PRAGMA busy_timeout=5000`.
- **Transactions** (`store.py:transaction` L410–469): `BEGIN IMMEDIATE`, reentrant, rollback-only propagation.
- **Deferred bank rebuilds** (`store.py:defer_bank_rebuilds` L477–510): batch (namespace, category) pairs; rebuild once per bank per transaction.
- **Batch ingestion** (`batch.py:ingest_candidates_batch` L219–348): up to 500 candidates in one transaction; atomic or non-atomic.
- **Maintenance** (`maintenance.py`): `maintenance_lock()` (fcntl, per-DB), `rebuild_vectors()`, `rebuild_banks()`, `backfill_relationships()`, `restore()` with gating, `verify()`.
- **Retention:** `telemetry.prune_old_events()` (default 1000 rows), `backup.prune_backups()`.
- **Deletes:** per-row `remove_fact()` (L1608–1662) — **not set-based**. No temp-table pattern for expired source deletion.

### Missing / Limitations

1. **No set-based deletes** — `remove_fact()` deletes one row at a time. Bulk retention/cleanup could be O(sources × FTS table size) as the guide warns.
2. **No p95/p99 instrumentation** — diagnostics has integrity/FTs checks but no write/query/cleanup timing histograms.
3. **No worker-deferred maintenance for index builds** — `defer_bank_rebuilds()` defers HRR bank rebuilds, but FTS index rebuilds are not deferred.

### Benefits / Trade-offs

| Benefit | Trade-off |
|---------|-----------|
| Set-based deletes prevent O(sources × FTS) degradation on bulk cleanup | More complex SQL; temp table management |
| p95/p99 instrumentation catches regression early | Additional telemetry table/collection |
| Deferred index builds keep hook latency low | Already partially addressed by `defer_bank_rebuilds()` |

**Recommendation:** Set-based deletes are worth adding if bulk retention/cleanup is added to Holographic. Currently, deletion is fact-by-fact (model-initiated `remove` action), not bulk. The risk is low today but grows if retention policies are added. p95/p99 timing is good operational practice and low cost.

### Integration Point

- `store.py` — add `delete_facts_by_namespace()` / `delete_expired_sources()` using temp-table set-based pattern.
- `diagnostics.py` — add timing histograms to `_check_*` functions or new `_check_performance()`.
- `maintenance.py` — add `retention_cleanup()` operation.

### Classification: **ENHANCE** (set-based deletes conditional on retention) / **ENHANCE** (timing instrumentation)

---

## Gap Matrix Summary

| ID | Algorithm | Context Mode | Holographic | Classification |
|----|-----------|-------------|-------------|----------------|
| A | Archive-before-reduction + source handles | Tool-output archiving with retrieval pointers | `on_memory_write()` mirrors facts only; no tool-output archive | NEW (separate substore) / REJECT (in fact store) |
| B | Structural chunking + line units | Markdown/HTML/code chunking, 4KB caps, line units | Atomic facts (8KB/32KB), never split; no line units | NEW (chunking) / REJECT (replace atomic) |
| C1 | Porter BM25 + trigram FTS5 | Dual FTS5 indexes (Porter + trigram + vocab) | Single FTS5 table, no trigram, no Porter, no vocab | ENHANCE (trigram) / ENHANCE (Porter optional) |
| C2 | BM25/recency RRF | RRF fusion of relevance + recency ranks | Weighted sum (fts/jaccard/hrr) × trust × decay | ENHANCE |
| D | Whole-chunk budgeted selection | Greedy knapsack by UTF-8 bytes, original order | Greedy token-budget admission, keeps first fact | EXISTING (equivalent) |
| E | Structured shape digest | JSON/log statistical digest, jsonExtremes | None | NEW / REJECT (pending A) |
| F | Weighted pinned state < 2 KB | Compaction journal, section diversity, pointers | `prefetch()` recall per turn; no compaction | REJECT (Hermes owns compaction) / ENHANCE (diversity optional) |
| G | Prompt-triggered BM25 + MMR recall | MMR diversified recall + line units | `prefetch()` with coverage/recency; no MMR | NEW (MMR) / NEW (line units, depends on B) |
| H | Set-based cleanup + deferred indexes | Set-based deletes, deferred maintenance, p95/p99 | WAL + transactions + defer_bank_rebuilds; per-row deletes | ENHANCE (set-based deletes) / ENHANCE (timing) |

---

## Cross-Cutting Observations

1. **Three distinct mechanisms must not be confused** (guide L253): retrieval ranking (C2), compact-state selection (F), diversified recall (G). Holographic currently conflates ranking and recall in `prefetch()`/`search()`. Keep them separate.

2. **Local plugin ≠ hosted Gateway** (guide L254): Context Mode's `ctx_execute`/`ctx_batch` are execution features, not memory algorithms. Holographic should not adopt unrestricted script execution.

3. **Preservation + selective retrieval is the strongest reusable idea** (guide L251): Holographic already does selective retrieval (`prefetch()` + `search()`). Preservation (archiving full output before reduction) is the gap.

4. **License caution** (guide L255): Context Mode is Elastic License 2.0. Holographic implementations must be independent, not copied.

5. **Shared SQLite/FTS5 ≠ same dataset/trust model/lifecycle** (guide L231): Holographic facts (trusted assertions) and Context Mode tool output (untrusted evidence) should remain separate.

---

## Overall Recommendation

**CONDITIONAL GO** for Stage 4 implementation, with the following priority order:

1. **P0:** Trigram FTS5 index (C1) — highest measurable value for technical identifier queries.
2. **P0:** Set-based deletes + p95/p99 instrumentation (H) — operational safety, low risk.
3. **P1:** RRF ranking ablation (C2) — test against baseline before adopting.
4. **P1:** MMR + line units (G, depends on B) — valuable for diagnostic logs; requires chunking first.
5. **P2:** Structural chunking (B) — significant behavior change; benchmark-justified only.
6. **REJECT:** Shape detection (E) without archiving (A); compaction (F) owned by Hermes; tool-output archiving in fact store (A).

No production changes in Stage 3. All enhancements require benchmark evidence before implementation.
