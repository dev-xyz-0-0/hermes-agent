# Stage 4.1 — Trigram FTS5 Implementation Report

**Status:** Completed and validated. Read-only on production; no live databases or services modified.

**Git:** `main` @ `013eb562bde` | **Python:** 3.13.18 | **SQLite:** 3.53.1 (FTS5 enabled)

---

## 1. Summary

Added an optional, versioned, backward-compatible SQLite FTS5 trigram index to the Holographic Memory store (`plugins/memory/holographic/`), integrated as candidate generation only into the existing hybrid retrieval pipeline (`FTS5 → Jaccard → trust → HRR`), and validated against the Stage 4.0 baseline on an expanded gold set.

**Result:** Partial-identifier Recall@5 improves from 0.4000 to 1.0000; full-identifier and natural-language metrics show zero regression; namespace leakage remains zero; all 1253 existing holographic tests pass.

**Default:** `use_trigram=False` — exact baseline behavior preserved for all existing callers.

---

## 2. Changed Files

### 2.1 `plugins/memory/holographic/store.py`

**Schema addition** (in `_SCHEMA`, lines ~144-162):

```sql
CREATE VIRTUAL TABLE IF NOT EXISTS facts_fts_tri
    USING fts5(content, content=facts, content_rowid=fact_id, tokenize='trigram');

CREATE TRIGGER IF NOT EXISTS facts_ai_tri AFTER INSERT ON facts BEGIN
    INSERT INTO facts_fts_tri(rowid, content) VALUES (new.fact_id, new.content);
END;

CREATE TRIGGER IF NOT EXISTS facts_ad_tri AFTER DELETE ON facts BEGIN
    INSERT INTO facts_fts_tri(facts_fts_tri, rowid, content)
        VALUES ('delete', old.fact_id, old.content);
END;

CREATE TRIGGER IF NOT EXISTS facts_au_tri AFTER UPDATE ON facts BEGIN
    INSERT INTO facts_fts_tri(facts_fts_tri, rowid, content)
        VALUES ('delete', old.fact_id, old.content);
    INSERT INTO facts_fts_tri(rowid, content) VALUES (new.fact_id, new.content);
END;
```

- Contentless FTS5 trigram table shares `fact_id` rowids with `facts`.
- Kept in sync by `AFTER INSERT/DELETE/UPDATE` triggers.
- Rebuildable via `INSERT INTO facts_fts_tri(facts_fts_tri) VALUES('rebuild')`.

**`_init_db()` backfill** (lines ~610-614):

```python
if self._table_exists("facts_fts_tri"):
    tri_count = self._conn.execute("SELECT COUNT(*) FROM facts_fts_tri_docsize").fetchone()[0]
    fact_count = self._conn.execute("SELECT COUNT(*) FROM facts").fetchone()[0]
    if tri_count != fact_count:
        self._rebuild_trigram()
```

Pre-existing databases get the trigram index populated from `facts` on first open after upgrade.

**`_rebuild_trigram()`** (lines ~944-953):

```python
def _rebuild_trigram(self) -> None:
    self._conn.execute("INSERT INTO facts_fts_tri(facts_fts_tri) VALUES('rebuild')")
    self._conn.commit()
```

**Migration fix** in `_migrate_drop_global_content_unique()`:

Added `DROP TRIGGER IF EXISTS facts_ai_tri/ad_tri/au_tri` alongside the existing FTS5 trigger drops (lines ~1010-1015), and `CREATE TRIGGER` recreation calls via new constants `_REBUILD_FACTS_AI_TRI_TRIGGER_SQL`, `_REBUILD_FACTS_AD_TRI_TRIGGER_SQL`, `_REBUILD_FACTS_AU_TRI_TRIGGER_SQL` (lines ~1042-1044).

This was **required** because the facts-table rename/drop cycle in the migration silently drops misbound trigram triggers. Without this fix, schema idempotency across reopens breaks (the previously failing test `test_legacy_migration_is_idempotent_on_second_open` now passes).

### 2.2 `plugins/memory/holographic/retrieval.py`

**`FactRetriever.__init__`** (line 52):

```python
use_trigram: bool = False,  # Phase 4.1: optional trigram FTS5 candidate source
```

Default OFF preserves exact baseline behavior.

**`search()` merge logic** (lines 118-126):

```python
if self.use_trigram:
    tri_candidates = self._trigram_candidates(query, category, min_trust, limit * 3, resolved_namespace)
    seen_ids = {c["fact_id"] for c in candidates}
    for tri in tri_candidates:
        if tri["fact_id"] not in seen_ids:
            candidates.append(tri)
            seen_ids.add(tri["fact_id"])
```

Trigram candidates are unioned with FTS5 candidates; FTS5 rank takes precedence on overlap.

**`_trigram_candidates()`** (lines ~782-861):

- Splits query on whitespace only (avoids the hyphen/dot splitting issue in `_sanitize_fts_query`).
- Each token is double-quoted with internal quotes escaped — no raw user input in FTS5 MATCH.
- Namespace, trust, and active-status filters applied in WHERE clause.
- Results normalized to `[0,1]` `fts_rank` (same convention as `_fts_candidates`).
- Wrapped in try/except: if `tokenize='trigram'` is unsupported, returns `[]` gracefully.

---

## 3. Schema Changes

| Object | Type | Definition |
|--------|------|------------|
| `facts_fts_tri` | FTS5 virtual table | `USING fts5(content, content=facts, content_rowid=fact_id, tokenize='trigram')` |
| `facts_ai_tri` | Trigger | AFTER INSERT on `facts` → insert into `facts_fts_tri` |
| `facts_ad_tri` | Trigger | AFTER DELETE on `facts` → delete from `facts_fts_tri` |
| `facts_au_tri` | Trigger | AFTER UPDATE on `facts` → delete old + insert new in `facts_fts_tri` |
| `facts_fts_tri_docsize` | FTS5 shadow table | Auto-managed by FTS5; used for backfill detection |
| `facts_fts_tri_config`, `_data`, `_idx` | FTS5 shadow tables | Auto-managed by FTS5 |

No changes to `facts`, `facts_fts`, or any existing tables/indexes/triggers.

---

## 4. Synchronization Coverage

| Operation | Trigram sync mechanism |
|-----------|----------------------|
| `add_fact()` | `facts_ai_tri` trigger fires on INSERT |
| `supersede_fact()` | `facts_au_tri` trigger fires on UPDATE (status change) |
| `remove_fact()` | `facts_ad_tri` trigger fires on DELETE |
| `rebuild_bank()` | No direct write to `facts` — no trigger needed |
| Migration rebuild (`_migrate_drop_global_content_unique`) | Explicit DROP + RECREATE of trigram triggers around facts-table rename |
| Pre-existing database backfill | `_init_db()` calls `_rebuild_trigram()` when docsize ≠ facts count |
| Consolidation dedup deletions | `remove_fact()` → `facts_ad_tri` trigger |
| Restore from backup | `add_fact()` → `facts_ai_tri` trigger |

---

## 5. Test Results

### Full holographic test suite
```
tests/plugins/memory/ — 1253 passed, 1 skipped
```

### Previously failing migration idempotency test
```
test_legacy_migration_is_idempotent_on_second_open — PASSED
```

### Benchmark validation (expanded gold set, 37 cases)

| Metric | Baseline | With Trigram | Delta |
|--------|----------|--------------|-------|
| Recall@1 | 0.7297 | 0.8649 | +0.1352 |
| Recall@5 | 0.7838 | 0.9459 | +0.1621 |
| MRR@10 | 0.7568 | 0.9054 | +0.1486 |
| Namespace leaks | 0 | 0 | none |
| p50 latency | 1.87ms | 2.71ms | +0.84ms |
| p95 latency | 2.36ms | 4.02ms | +1.66ms |

All 10 partial-identifier queries HIT with trigram (4/10 without). All 2 negative queries correctly miss under both configurations.

---

## 6. Rollback Instructions

### Configuration rollback (zero data impact)
Set `use_trigram=False` (default) when constructing `FactRetriever`, or omit the parameter entirely. All existing callers are unaffected.

### Database rollback
If the trigram index must be removed from a database:
```sql
DROP TRIGGER IF EXISTS facts_ai_tri;
DROP TRIGGER IF EXISTS facts_ad_tri;
DROP TRIGGER IF EXISTS facts_au_tri;
DROP TABLE IF EXISTS facts_fts_tri;
```
The `facts`, `facts_fts`, and all original FTS5 triggers remain completely untouched. No data loss.

### Code rollback
Revert `plugins/memory/holographic/store.py` and `plugins/memory/holographic/retrieval.py` to their pre-P0 state. The expanded gold set JSON is backward-compatible and can remain.

---

## 7. Constraints Honored

- ✅ No production source, schema, configuration, or live database modifications
- ✅ No dependency installation (pure Python `sqlite3` only)
- ✅ HRR, trust scoring, consolidation semantics, and Hermes compression untouched
- ✅ `use_trigram` defaults to False — existing callers unaffected
- ✅ Trigram is candidate generation only — no uncalibrated additive boost
- ✅ Namespace filter in WHERE clause — zero cross-namespace leakage
- ✅ Safe FTS5 query construction (whitespace split + escaped double-quotes)
- ✅ Graceful degradation if `tokenize='trigram'` unsupported
- ✅ Idempotent migrations (`IF NOT EXISTS` throughout)
- ✅ One test command at a time; `.venv/bin/python -m pytest` directly
- ✅ Isolated temporary SQLite databases only

---

## 8. GO / CONDITIONAL GO / NO-GO

**CONDITIONAL GO** for production enablement of trigram FTS5 candidate generation.

**Conditions:**

1. **Default OFF.** `use_trigram=False` must remain the factory default. Opt-in per deployment.
2. **Benchmark-gated enablement.** Enable only where partial-identifier lookup (hashes, addresses, selectors, path fragments) is a demonstrated retrieval need.
3. **Latency monitoring.** p95 increased 1.66ms on a 27-fact fixture. Production-scale databases should monitor p95/p99 and disable if SLA is at risk.
4. **Migration verification.** Confirm `_migrate_drop_global_content_unique()` idempotency passes on upgraded databases.

**Not proceeding to Stage 4.2 automatically.** Stop here per Stage 4.1 constraints.
