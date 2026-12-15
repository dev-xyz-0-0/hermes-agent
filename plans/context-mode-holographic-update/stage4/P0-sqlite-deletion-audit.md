# Stage 4.2 — SQLite Deletion Audit

**Scope:** `plugins/memory/holographic/` only
**Status:** Research and audit only. No production changes.
**Git:** `main` @ `013eb562bde` | **Python:** 3.13.18 | **SQLite:** 3.53.1 (FTS5 enabled)

---

## 1. Purpose

Audit all deletion paths in the Holographic Memory store to identify inefficient
per-fact deletion loops, FTS5 scans, and other SQLite anti-patterns that would
benefit from set-based SQL or bounded-batch replacement. This document is the
evidence base for Stage 4.2 Phase B (implementation) and Phase C (validation).

---

## 2. Deletion Paths Audited

### 2.1 `MemoryStore.remove_fact()` — `store.py:1655-1707`

**Decorator:** `@_atomic_fact_mutation` — wraps the entire method in a
`transaction()` + `defer_bank_rebuilds()` context (single SQLite transaction,
bank rebuilds deferred until commit).

**Operations (in order):**

| Step | Operation | SQL pattern | Set-based? |
|------|-----------|-------------|------------|
| 1 | Authorize target | `SELECT ... FROM facts WHERE fact_id = ? AND namespace = ?` | Yes (single row) |
| 2 | Invalidate relationship evidence | `invalidate_relationships_for_fact(fact_id, namespace)` | Partial (see 2.2) |
| 3 | Delete fact-entity links | `DELETE FROM fact_entities WHERE fact_id = ?` | Yes |
| 4 | Delete fact row | `DELETE FROM facts WHERE fact_id = ?` | Yes |
| 5 | Insert tombstone | `INSERT OR REPLACE INTO forgotten_facts ...` | Yes (single row) |
| 6 | Commit + rebuild bank | `_maybe_commit()` + `rebuild_bank()` | Yes |

**Assessment:** `remove_fact()` itself is already set-based for its own
statements. The only non-set-based work is delegated to
`invalidate_relationships_for_fact()`. No FTS5 scans occur here — FTS5
triggers (`facts_ad_tri`) fire automatically on the `DELETE FROM facts`.

**Namespace isolation:** Fact row is loaded with namespace filter
(`namespace = ?`), so wrong-namespace fact_ids raise `FactUnavailableError`
before any delete occurs.

---

### 2.2 `MemoryStore.invalidate_relationships_for_fact()` — `store.py:2348-2438`

**Called by:** `remove_fact()` (always, before `DELETE FROM facts`).

**Operations:**

| Step | Operation | SQL pattern | Set-based? |
|------|-----------|-------------|------------|
| 1 | Select affected evidence | `SELECT relationship_id FROM relationship_evidence WHERE fact_id = ? [AND namespace = ?]` | Yes |
| 2 | Delete evidence rows | `DELETE FROM relationship_evidence WHERE fact_id = ? [AND namespace = ?]` | Yes |
| 3 | Clear legacy `source_fact_id` | `UPDATE entity_relationships SET source_fact_id = NULL WHERE source_fact_id = ? [AND namespace = ?]` | Yes |
| 4 | Clear legacy `target_fact_id` | `UPDATE entity_relationships SET target_fact_id = NULL WHERE target_fact_id = ? [AND namespace = ?]` | Yes |
| 5 | **Per-edge evidence count + delete** | `SELECT COUNT(*) FROM relationship_evidence WHERE relationship_id = ?` then `DELETE FROM entity_relationships WHERE relationship_id = ?` | **NO — per-edge loop** |
| 6 | **Per-edge confidence recalc** | `SELECT namespace FROM entity_relationships WHERE relationship_id = ?` then `_recalculate_relationship_confidence(...)` | **NO — per-edge loop** |

**Lines 2419-2427 — the per-edge loop:**

```python
deleted_edges = 0
for row in affected:
    rid = row["relationship_id"]
    remaining = self._conn.execute(
        "SELECT COUNT(*) FROM relationship_evidence WHERE relationship_id = ?",
        (rid,),
    ).fetchone()[0]
    if remaining == 0:
        cur = self._conn.execute("DELETE FROM entity_relationships WHERE relationship_id = ?", (rid,))
        deleted_edges += cur.rowcount
    else:
        edge_row = self._conn.execute(
            "SELECT namespace FROM entity_relationships WHERE relationship_id = ?",
            (rid,),
        ).fetchone()
        if edge_row is not None:
            self._recalculate_relationship_confidence(rid, edge_row["namespace"] or "")
```

**Inefficiency:** For each evidence row referencing the forgotten fact, the
code executes up to 3 additional queries (COUNT, SELECT namespace, optional
UPDATE via `_recalculate_relationship_confidence`). If a fact has N evidence
rows across M distinct relationships, this is O(N) round-trips, many of which
are redundant (same `relationship_id` appears multiple times in `affected`).

**Set-based replacement:**

```sql
-- Delete edges with zero remaining evidence (set-based)
DELETE FROM entity_relationships
WHERE relationship_id IN (
    SELECT er.relationship_id
    FROM entity_relationships er
    LEFT JOIN relationship_evidence re ON re.relationship_id = er.relationship_id
    WHERE re.relationship_id IS NULL
)
```

```sql
-- Recalculate confidence for surviving edges (set-based)
UPDATE entity_relationships
SET confidence = (
    SELECT MAX(re.confidence) FROM relationship_evidence re
    WHERE re.relationship_id = entity_relationships.relationship_id
)
WHERE relationship_id IN (
    SELECT re.relationship_id FROM relationship_evidence re
    WHERE re.fact_id = ?  -- the forgotten fact
    GROUP BY re.relationship_id HAVING COUNT(*) > 0
)
```

**FK constraint:** `relationship_evidence.fact_id` → `facts.fact_id` ON DELETE
CASCADE. `remove_fact()` calls `invalidate_relationships_for_fact()` BEFORE
`DELETE FROM facts`, so the FK is satisfied. This ordering must be preserved.

**Namespace isolation:** Evidence rows are selected/deleted with `namespace = ?`
filter when a namespace is provided, preventing cross-namespace edge invalidation.

---

### 2.3 `MemoryStore.prune_retrieval_events()` — `store.py:2615-2644`

**Already set-based — good pattern to follow:**

```sql
DELETE FROM retrieval_events WHERE rowid IN (
    SELECT rowid FROM retrieval_events
    ORDER BY created_at ASC, rowid ASC
    LIMIT ?
)
```

Single statement, bounded by `LIMIT`, no per-row loop. This is the template
to replicate for other per-row deletion patterns.

---

### 2.4 `consolidation.classify_and_apply()` — `consolidation.py:357-402`

**Calls `store.remove_fact()` per forgotten fact.** The loop is in the caller
(`classify_and_apply` → `plan_candidate` → action="forgotten" →
`store.remove_fact()`), not inside `remove_fact()` itself. Each `remove_fact()`
is already atomic (`@_atomic_fact_mutation`).

**Assessment:** No per-fact loop *inside* a single transaction that could be
consolidated. Each forget is its own transaction. If a batch of facts needs
forgetting, the caller could wrap them in an outer `store.transaction()` —
but `classify_and_apply()` already opens its own `transaction()` + 
`defer_bank_rebuilds()` boundary, so multiple calls from a batch loop would
each be separate transactions. This is a caller-level concern, not a
`store.py` internals concern.

---

### 2.5 `maintenance.rebuild_banks()` — `maintenance.py:416-494`

**Apply path (lines 483-486) — per-orphan DELETE loop:**

```python
orphans = sorted(existing - expected)
for name in orphans:
    conn.execute("DELETE FROM memory_banks WHERE bank_name = ?", (name,))
```

**Inefficiency:** One DELETE statement per orphan bank. If there are N orphan
banks, that's N round-trips. Could be replaced with:

```sql
DELETE FROM memory_banks WHERE bank_name IN (?, ?, ...)
```

**Dry-run path (lines 443-463):** Read-only, no deletion. Not a target.

**Assessment:** Low cardinality (orphan banks are rare — only when an entire
namespace/category has no active facts), so the performance impact is small.
Still a clean set-based replacement candidate.

---

### 2.6 FTS5 Trigger Synchronization

Trigram FTS5 (Stage 4.1) adds `facts_ai_tri` / `facts_ad_tri` / `facts_au_tri`
triggers that fire automatically on INSERT/DELETE/UPDATE of `facts`. No
explicit sync code needed in deletion paths — triggers handle it.

The existing `facts_ai` / `facts_ad` / `facts_au` triggers similarly keep
`facts_fts` in sync automatically.

**Migration consideration:** `_migrate_drop_global_content_unique()` explicitly
drops and recreates all six triggers around the facts-table rename cycle.
Any new deletion-path changes must not interfere with trigger synchronization.

---

## 3. Optimization Targets (Priority Order)

| # | Target | File:Lines | Pattern | Set-based replacement | Impact |
|---|--------|------------|---------|----------------------|--------|
| 1 | `invalidate_relationships_for_fact()` per-edge loop | `store.py:2419-2427` | Per-edge COUNT + DELETE + SELECT + UPDATE | Single DELETE with IN-subquery + single UPDATE with scalar subquery | Medium (O(N) round-trips → O(1)) |
| 2 | `rebuild_banks()` orphan DELETE loop | `maintenance.py:483-486` | Per-orphan DELETE | Single DELETE with IN-clause | Low (rare, small N) |

---

## 4. Constraints & Safety Requirements

1. **Atomicity:** `remove_fact()` is decorated with `@_atomic_fact_mutation`.
   Any set-based refactor must keep the entire method inside the same
   `transaction()` + `defer_bank_rebuilds()` boundary. The tombstone write,
   fact DELETE, and relationship invalidation must commit or roll back as one
   unit.

2. **FK ordering:** `invalidate_relationships_for_fact()` must run BEFORE
   `DELETE FROM facts` (FK: `relationship_evidence.fact_id` → `facts.fact_id`).
   The per-edge DELETE from `entity_relationships` also references `facts` via
   legacy `source_fact_id`/`target_fact_id` columns, which are NULLed before
   the fact row is deleted.

3. **Namespace isolation:** All deletion SQL must preserve the `namespace = ?`
   filter. Cross-namespace deletion must remain impossible.

4. **Tombstone policy:** `remove_fact(tombstone=True)` records the content hash
   in `forgotten_facts`. This must be preserved unchanged.

5. **Bank rebuild:** `rebuild_bank(category, namespace)` is called after each
   `remove_fact()`. Must remain unchanged.

6. **No new dependencies:** Pure Python `sqlite3` only.

7. **Tests must pass:** Full holographic test suite (1253 tests) must pass
   after changes.

---

## 5. Benchmark Plan for Deletion Performance

Measure using isolated temporary SQLite databases:

1. **Per-fact delete baseline:** Insert N facts, call `remove_fact()` N times
   (each in its own transaction), measure total time and per-delete latency.

2. **Set-based delete comparison:** Insert N facts, delete them using a
   set-based pattern (single transaction with multiple `DELETE ... WHERE
   fact_id IN (...)` statements), measure total time.

3. **Relationship invalidation:** Insert N facts with M relationship edges,
   call `invalidate_relationships_for_fact()` for each fact, measure per-edge
   overhead before/after optimization.

4. **FTS5/trigram sync verification:** After bulk delete, verify
   `facts_fts_docsize` and `facts_fts_tri_docsize` match `facts` row count.

5. **`PRAGMA integrity_check`** and `PRAGMA foreign_key_check` after deletion.

---

## 6. Known Good Patterns Already in Codebase

- `prune_retrieval_events()` — set-based LIMIT delete (`store.py:2633-2642`)
- `_atomic_fact_mutation` decorator — transaction + deferred bank rebuilds
  (`store.py:272-286`)
- `defer_bank_rebuilds()` context — collapses repeated `rebuild_bank()` calls
  (`store.py:500-534`)
- Idempotent migrations with `IF NOT EXISTS` / `IF EXISTS` throughout
  (`store.py:_init_db()`, `_migrate_drop_global_content_unique()`)

---

## 7. Next Steps

1. Write deletion benchmark script (temp DB, per-fact vs set-based).
2. Benchmark existing deletion performance (baseline).
3. Implement set-based deletion in `invalidate_relationships_for_fact()`.
4. Implement set-based orphan DELETE in `maintenance.rebuild_banks()`.
5. Add p99 to `benchmark.py` `_run_queries()` output.
6. Run full holographic test suite + integrity checks.
7. Write remaining deliverables (results JSON, comparison MD, implementation report).
8. GO / CONDITIONAL GO / NO-GO recommendation.
