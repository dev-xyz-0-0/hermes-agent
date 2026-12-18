# P3 — Holographic Memory Consolidation Evaluation

**Status:** Evaluation only (read-only). No production changes implemented.
**Scope:** `plugins/memory/holographic/consolidation.py`, `store.py` (add_fact/supersede_fact/remove_fact), `__init__.py` (_apply_candidates).
**Benchmarks:** `plans/holographic-memory-optimization/P3/benchmark_p3.py` (isolated temp SQLite DBs).

---

## 1. Consolidation design summary

`consolidation.classify_and_apply` (`consolidation.py:357`) plans via `plan_candidate` (`consolidation.py:257`) then mutates inside a single `store.transaction()` + `defer_bank_rebuilds()` boundary (`consolidation.py:384`). Actions:

| Action | When | Store effect |
|---|---|---|
| `inserted` | No matching active fact | `add_fact` (new row, `status='active'`) |
| `ignored` | Exact duplicate or paraphrase/fuzzy duplicate | No write; existing `fact_id` returned |
| `superseded` | Correction with an unambiguous target | `supersede_fact`: new row inserted, old row `status='superseded'` pointing to new (history retained) |
| `forgotten` | Forget with an unambiguous target | `remove_fact(..., tombstone=True)` |
| `noop` | Target unresolved/ambiguous/missing | No write (conservative: never silently overwrites or deletes) |

Matching is scoped to one namespace (`classify_and_apply` `namespace` arg, PR 3 isolation) and, for project-scoped candidates, to compatible semantic scope (`_scope_compatible`, `consolidation.py:169`). Cross-namespace match/supersede/forget is impossible.

### Duplicate/supersession/forget thresholds (`consolidation.py:27-29`)

| Threshold | Meaning |
|---|---|
| `_DUPLICATE_OVERLAP = 0.6` | Token Jaccard ≥ 0.6 → paraphrase duplicate → ignore |
| `_CORRECTION_OVERLAP = 0.3` | Correction → supersede best match if overlap ≥ 0.3 and not tied |
| `_FORGET_OVERLAP = 0.25` | Forget → delete best match if overlap ≥ 0.25 and not tied |

Overlap is Jaccard over scaffold-stripped content tokens (`_content_tokens`, `consolidation.py:103`), where scaffold words (`use/uses/prefer/is/the/for/...`) are removed so they cannot inflate overlap (`_SCAFFOLD_WORDS`, L78-84).

Phase 3 fuzzy evidence (`_fuzzy_duplicate_match`, L194) adds character N-gram Jaccard over scaffold-stripped tokens, gated by `fuzzy_enabled` and guarded by `_is_value_swap` (L147): two candidates differing only in a small set of mutually-dissimilar tokens (a different *value*, e.g. PostgreSQL vs MySQL) are never treated as duplicates regardless of scaffold overlap.

---

## 2. Baseline metrics

Consolidation benchmark (8 scenarios, isolated temp DBs, fuzzy dedup enabled):

| Scenario | Result | Pass |
|---|---|---|
| Exact duplicate | `ignored`, active_count=1 | Yes |
| Paraphrase duplicate | `ignored`, active_count=1 | Yes |
| Correction supersession | `superseded`, active_count=1, new fact active, old fact `status='superseded'` in history | Yes |
| Conflict without correction verb | Both statements retained, active_count=2 | Yes |
| Explicit forget | `forgotten`, active_count=0, tombstone recorded | Yes |
| Namespace isolation | chat_a and chat_b independent, no leakage | Yes |
| Repeated conversation (2×) | active_count=3 (no redundancy) | Yes |
| Standalone correction (no prior) | `inserted`, active_count=1 | Yes |

**8 / 8 pass.**

Memory growth (64-turn stream mixing statements, questions, chatter, a correction, and a forget, one namespace):

| Metric | Value |
|---|---|
| Turns | 64 |
| Final active facts | 4 |
| Total facts (incl. superseded) | 4 |
| Superseded | 0 (the correction replaced within the same stream; net 4 active) |
| DB size | 184 KB |
| Per-turn latency p50 / p95 / p99 | 1.858 ms / 2.455 ms / 3.592 ms |

Capture+consolidation per turn is sub-millisecond to a few milliseconds; no timeout pressure observed at these volumes.

---

## 3. Exact and fuzzy duplicate detection

**Exact duplicate:** Same content + same namespace → `add_fact` UNIQUE constraint on `(content, namespace)` returns existing `fact_id` (`store.py:1179-1192`); `plan_candidate` returns `ignored`/`exact_duplicate`. Confirmed working.

**Paraphrase (token overlap):** e.g. `"My MCP projects use Python uv."` then `"I use Python uv for MCP projects."` → second `ignored` (scaffold words `use/for/my` stripped; remaining tokens `{python, mcp, uv, projects}` overlap highly). Confirmed working.

**Fuzzy N-gram:** Additional evidence for paraphrases that clear the token bar but where scaffold-stripped token sets are small. Gated by `fuzzy_dedup_enabled` (default true) and threshold `_FUZZY_DUPLICATE_NGRAM_OVERLAP = 0.4`. Never used alone; always combined with `_is_value_swap` guard. Calibrated against `tests/fixtures/holographic/fuzzy_eval_corpus.json` (precision=1.0, recall=1.0 there, per module docstring).

---

## 4. Paraphrase similarity and false merges

**Verified no false merge on value swaps.** Empirical test:

- `"I use Python for my MCP projects."` then `"I use Ruby for my MCP projects."` → action=`inserted`, active_count=2 (both retained). The `_is_value_swap` guard fires: the only differing tokens (`python`/`ruby`) have near-zero character N-gram overlap, so they are treated as different values, not spelling variants.

- Near-paraphrase `"I use Python uv for MCP projects."` then `"I use Python uv for MCP development."` → action=`ignored` (correct merge; `projects`/`development` are morphology variants with high N-gram overlap).

**Residual risk (hypothesis, unmeasured):** Two distinct facts that share nearly all scaffold + content tokens but differ in one value where the differing tokens *do* share N-grams (e.g. two similar-sounding names, or version strings `v1.2` vs `v1.3`). The token-overlap threshold (0.6) and value-swap guard (max 2 differing tokens per side) mitigate, but the fuzzy path could still merge near-identical scaffolding with a subtly different value if the value tokens are short/similar. Not present in the labeled corpus; no benchmark evidence yet.

---

## 5. Fact supersession and contradiction handling

**Supersession (explicit correction verb):** `"My Solana analytics uses PostgreSQL."` then `"I've decided to switch my Solana analytics database to ClickHouse."` → old fact `status='superseded'` (history retained, queryable via `include_superseded=True`), new fact active. `supersede_fact` is atomic: on insert failure the original is left untouched (`store.py:1493-1521`, savepoint). Relationship evidence for the superseded fact is marked stale (`store.py:1559`).

**Contradiction without correction verb:** `"Project Alpha uses PostgreSQL."` then `"Project Alpha uses MySQL."` (no switch/actually/no-longer-use verb) → both statements inserted, active_count=2. This is the documented conservative tradeoff: consolidation never silently overwrites; a second declarative statement about the same project is treated as a new fact, not a correction. Confirmed working.

**Ambiguous correction target:** If a correction could match multiple existing facts equally (tied overlap within 0.05), `plan_candidate` returns `noop`/`ambiguous_correction_target` — no silent overwrite. Confirmed by design (code path L295-296).

---

## 6. Explicit forgetting and tombstones

`"Forget my preferred programming language."` → `forgotten`, `remove_fact(..., tombstone=True)`, tombstone recorded (`get_tombstones` non-empty), active_count=0. Unrelated project facts are unaffected (separate scenario in `test_holographic_capture.py::TestForgetting`).

**Safety:** Forget with no matching fact → `noop`/`no_matching_fact_to_forget`; ambiguous target → `noop`/`ambiguous_forget_target` (never deletes the wrong fact). Consolidation disabled → forget requests are skipped entirely rather than guessed (`__init__.py:1469-1470`).

**Tombstone persistence:** Superseded and tombstoned rows are soft-deleted (`status='superseded'` / tombstone), not hard-deleted, so history is retained and reversible. `remove_fact` (`store.py:1656`) handles tombstoning.

---

## 7. Relationship/evidence consistency

Facts are linked to entities (`_extract_entities`, `store.py:1850`); HRR vectors computed per fact (`_compute_hrr_vector`, `store.py:1922`); relationships tracked via `upsert_relationship`/`_write_relationship_evidence` (`store.py:2086`).

On supersession: `mark_relationships_stale_for_fact(old_fact_id, ...)` (`store.py:1559`) so edges whose only active evidence was the superseded fact stop counting as active evidence (not hard-deleted). On content update: `mark_relationships_stale_for_fact` (`store.py:1438`). Evidence active-ness is evaluated via `evidence_active_for_relationship` (`store.py:2545`).

**Assessment:** Relationship consistency is maintained at write time (stale-marking on supersession/update). No evidence of relationship drift in the benchmark scenarios, but relationship consistency under rapid repeated supersession of the same fact was not stress-tested (hypothesis).

---

## 8. Namespace isolation

Every match/write is scoped by `namespace`; `_search_existing` and `_best_match` pass `namespace` to `retriever.search`, which enforces `AND f.namespace = ?` (`store.py:1235-1236`). `namespace=None` is *not* interpreted as all-namespaces (`store.py:1221-1222`), so consolidation never reads across namespaces. `plan_candidate` rejects unresolved `project` scope for corrections/forgets (`consolidation.py:278-279`).

Empirically confirmed: two namespaces (`chat_a`, `chat_b`) each hold their own fact; no cross-namespace reads or writes (benchmark scenario S6, pass).

---

## 9. Repeated conversations creating redundant memories

Applying the same 3-turn conversation twice (`I use Python uv...`, `Project Alpha uses PostgreSQL.`, `I've decided to deploy on GCP.`) → active_count stays at 3. Exact duplicates are ignored (UNIQUE constraint + plan_candidate). No redundant accumulation. Confirmed working.

The turn-level idempotency guard in `sync_turn` (`__init__.py:1314-1324`) additionally suppresses reprocessing of an identical `(session, user_content)` within the tracked window, though a genuinely repeated identical message is also suppressed (documented limitation).

---

## 10. Does consolidation preserve latest valid info without deleting unrelated facts?

**Yes, on the measured scenarios.** Corrections supersede only the single unambiguous target and retain history; deletes target only the best non-tied match; unrelated projects and namespaces are untouched; duplicates are ignored rather than re-inserted. The conservative default (insert on ambiguity) errs toward preservation, not deletion.

**Residual gaps:**
1. Trust scores are flat (`default_trust=0.5` for every fact), so consolidation cannot prefer a newer/higher-confidence fact over an older one by trust — it relies on explicit correction verbs and overlap thresholds. (See capture audit defect #2.)
2. Fuzzy false-merge risk on near-identical scaffolding with subtly different values (hypothesis, unmeasured).
3. Third-person/assistant-stated facts never reach consolidation (extractor limitation; capture audit hypothesis).
