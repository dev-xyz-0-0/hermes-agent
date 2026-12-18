# P4-A Baseline Analysis — Config A

## Summary

The P4-A benchmark foundation is complete and reproducible. Config A (the existing
deterministic Holographic Memory implementation, no P4 features enabled) was exercised
against labeled synthetic fixtures in isolated temporary SQLite databases.

**Result: 45 / 45 checks pass (100%), `all_passed: true`.** Config A is the established
baseline for P4 Relationship & Trust Intelligence.

## Baseline metrics (machine-readable: `baseline-config-a.json`)

| Category | Metric | Value |
|---|---|---|
| Retrieval | Recall@5 | 1.0 (10/10 queries) |
| Retrieval | MRR@10 | 1.0 |
| Retrieval | nDCG@10 | 1.0 |
| Retrieval | Namespace leakage count | 0 |
| Retrieval | Latency p50 / p95 / p99 (ms) | ~2.0 / ~2.2 / ~2.2 (wall-clock; varies slightly between runs) |
| Relationships | Traversal precision / recall / F1 | 1.0 / 1.0 / 1.0 (10/10 cases) |
| Relationships | False-link rate | 0.0 |
| Relationships | Duplicate-edge rate | 0.0 (0 dupes / 5 edges) |
| Relationships | Listing cases passed | 4 / 4 |
| Relationships | Entity-linking (consistent global id) | 2 / 2 |
| Lifecycle | Final-state cases | 6 / 6 (supersede + tombstone + hard-delete) |
| Lifecycle | Retrieval exclusion (superseded hidden) | 2 / 2 |
| Lifecycle | History (superseded queryable) | 1 / 1 |
| Trust | Default trust on insert | 0.5 (3/3) |
| Trust | Feedback adjustment (helpful +0.05, unhelpful -0.10) | 3/3 (A=0.55, B=0.40, C=0.55) |
| Trust | Ranking (trust descending, ties allowed) | 1 / 1 |
| Trust | min_trust filtering | 3 / 3 |
| Namespace | Dedup by (content, namespace) | 2 / 2 |
| Namespace | Search isolation | 4 / 4 |
| Namespace | List isolation | 2 / 2 |
| Performance | Retrieval latency p50 / p95 / p99 (ms) | ~2.1 / ~2.5 / ~2.5 |
| Performance | DB size / fact count | 4096 bytes / 12 facts |

## Measurable vs not measurable in Config A

**Measurable (implemented in Config A):** all metrics in the table above — retrieval
quality, relationship traversal/listing/entity-linking, lifecycle supersession/forgetting,
trust distribution/feedback/ranking/min_trust, namespace isolation, and latency.

**Not measurable in Config A (require future P4 implementations):**
- LLM-assisted same-entity/alias proposals and duplicate/paraphrase fact proposals (P4.2)
- LLM-assisted cleanup/consolidation and supersede/forget decisions (P4.3)
- Relationship-aware graph-expansion recall and multi-hop relevance via traversal (P4.4)
- Evidence-based trust adjustments and trust/confidence separation (P4.5)
- LLM call latency/token cost and maintenance run latency (P4.2/P4.3/P4.6)

These are explicitly documented as "not measurable" in `baseline-config-a.json` so they
are not mistaken for gaps or failures.

## Key observations about Config A behavior

1. **Traversal is bidirectional.** `relationships.traverse` adds both the source and
   target of each edge to the frontier (see `plugins/memory/holographic/relationships.py`,
   BFS loop). A traversal from `Nightjar` therefore reaches `Alice Smith` and `Bob Chen`
   via incoming `works_on` edges, not only `PostgreSQL` via the outgoing `uses` edge.
   This is existing, intended behavior — the baseline fixtures encode it as such.

2. **`list_relationships(direction="both")` returns incoming + outgoing.** `Nightjar`
   has two incoming `works_on` edges and zero outgoing; a "both" listing returns 2.
   This matches the implementation and is encoded in the baseline.

3. **FTS5 uses implicit AND for multi-term queries.** A query like `PostgreSQL database`
   matches only facts containing both terms, so `tenant_a` returns fact 1 (PostgreSQL)
   but not fact 3 (MySQL). The baseline fixtures reflect this.

4. **Trust ties are not ordered strictly.** `Fact A` and `Fact C` tie at 0.55 after
   feedback; their relative order depends on candidate/FTS order. The baseline ranking
   check asserts the trust-descending property (non-increasing scores) plus the correct
   content set, rather than a fragile strict order among ties.

5. **Tombstones require the forgotten fact to exist.** The lifecycle fixture originally
   referenced a `remove` for a fact that was never added, so `remove_fact` never ran and
   no tombstone was recorded. The baseline fixture now adds the fact first; tombstone
   recording (via `content_hash` in `forgotten_facts`) works as implemented.

## Fixture corrections made during P4-A

The following fixture ground-truth errors were found and corrected (no production code
changed — Config A behavior is the baseline by definition):

- `p4a_relationships.json`: Nightjar traversal expectation now includes incoming-edge
  targets (`Alice Smith`, `Bob Chen`); Nightjar `works_on` listing `direction="both"`
  expectation corrected from 0 to 2.
- `p4a_namespace.json`: search-isolation `expected_ids` corrected to `[1]` / `[2]`
  (FTS5 implicit AND means MySQL/MongoDB facts do not match `PostgreSQL database`).
- `p4a_trust.json`: `min_trust=0.5` expectation corrected from 3 to 2 (post-feedback,
  `Fact B` = 0.40 is excluded).
- `p4a_lifecycle.json`: added the missing `add` op for `A temporary fact to forget.`
  before the `remove`, so the tombstone path is actually exercised.
- `benchmark_p4.py`: `build_relationship_db` now resolves edge entities via
  `store._resolve_entity(name)` (creates if missing) instead of relying on auto-extracted
  entities, since single-word entity names (`PostgreSQL`, `Nightjar`) are not
  auto-extracted from fact content. `eval_relationships` traversal now uses
  `TraversalLimits(max_depth=...)` instead of the nonexistent `max_depth` kwarg.
  `eval_trust` ranking check made tie-robust. `eval_namespace` builds the DB from the
  fixture's `facts` list directly (namespace fixtures are not gold sets with `cases`).

## Determinism

The harness was run twice. All metric values and pass/fail results are byte-identical
across runs (excluding `generated_at_utc`). Only wall-clock latency fields vary
(millisecond-level system noise), which is expected and excluded from the pass/fail
determinism criterion.

## Regression suite

`.venv/bin/python -m pytest tests/plugins/memory/ -q` → **1311 passed, 1 skipped**.
P4-A introduces no production changes, so the existing regression suite is unaffected.

Ruff on `benchmark_p4.py`: **clean** (E/F/B rules).

## Limitations

- Config A baseline uses small synthetic fixtures (12 facts, 5 edges) — representative
  but not production-scale. Latency numbers are microbenchmarks on tiny DBs.
- HRR dimension is 32 (test setting), not production dimensionality.
- The trust ranking check tolerates ties; it does not assert a deterministic secondary
  sort among equal-trust facts (none is guaranteed by Config A).
- No LLM is involved in Config A; all "not measurable" P4 metrics remain unverified
  until P4-B implements LLM-assisted linking/cleanup/retrieval/trust.

## GO / CONDITIONAL GO / NO-GO for P4-B

**GO — proceed to P4-B.**

Rationale:
- The benchmark foundation is reproducible, deterministic (modulo wall-clock latency),
  and fully green: 45/45 checks pass.
- Config A is unchanged; no production code, config, schema, or database was modified.
- All P4-A acceptance criteria are met: isolated temp SQLite, no production access,
  no new dependencies, no model calls, explicit namespace isolation, accurate ground
  truth, measurable-vs-not-measurable distinction documented.
- The harness provides a valid, labeled reference point against which P4-B (LLM-assisted
  linking/cleanup/retrieval/trust) can demonstrate measurable benefit before any
  production behavior is enabled.

No implementation of P4-B features is undertaken in this phase, per the P4-A scope
(architecture/benchmark foundation only, stop before implementation).
