# P0.3 Holographic Mutation Implementation Plan

Status: P0.3A audit/design complete; implementation not started  
Prerequisite: P0.2A–P0.2F storage reliability checkpoint remains preserved

## P0.3A checkpoint

### Completed

- Traced every production add, update, supersede, forget/remove, share, automatic capture, legacy extraction, built-in import and batch path with CodeGraph and source inspection.
- Mapped SQLite transaction, savepoint, implicit commit and deferred-bank behavior.
- Reproduced the relationship foreign-key failure on direct fact removal.
- Reproduced active stale relationships after supersede and material update.
- Confirmed that relationship upsert overwrites prior fact evidence and cannot model multiple supporting facts.
- Audited facts, FTS5, entities, provenance, HRR vectors/banks, relationships, telemetry and tombstones.
- Reproduced cross-namespace restore deletion and orphaned provenance/relationship rows on a synthetic database.
- Defined the unified mutation boundary, invalidation rules and failure-injection matrix.

### Gate result

**FAIL for implementation readiness without remediation.** P0.3B must first add tests and the unified mutation layer. Native restore should remain blocked for scoped tombstone cases until P0.3C repairs staging lifecycle consistency.

## Proposed phases

### P0.3B — Unified mutation service and tests

Goal: make runtime fact mutations atomic without a schema migration.

1. Add a small internal mutation service (proposed module: `plugins/memory/holographic/mutations.py`).
2. Make it the only provider-level route for add, metadata/content update, supersede, forget and share.
3. Wrap each logical operation in:

   ```python
   with store.transaction(), store.defer_bank_rebuilds():
       ...
   ```

4. Keep `MemoryStore` as the storage primitive; do not duplicate SQL or P0.2 validation.
5. Include provenance in the same transaction.
6. For forget, call relationship invalidation before `remove_fact` inside the same transaction.
7. For supersede and material content update, mark referenced relationships stale inside the same transaction.
8. Distinguish created-versus-existing add results so duplicate provenance and tool status are accurate.
9. Route these callers through the service:
   - `HolographicMemoryProvider._handle_fact_store`
   - `_handle_share_action`
   - `_apply_candidates` / `consolidation.classify_and_apply`
   - `on_memory_write`
   - `_auto_extract_facts`
   - `import_builtin_memories`
   - `batch.ingest_candidates_batch`
10. Preserve `transaction()` and `defer_bank_rebuilds()` nesting, including existing atomic import/batch performance.
11. Add a read-only consolidation lookup so failed planning does not durably increment retrieval counts, or guarantee the existing search occurs inside the mutation transaction.
12. Tighten `upsert_relationship` error handling so only the composite unique conflict takes the update branch; preserve unrelated FK/integrity errors.
13. Validate non-null relationship evidence facts are active and belong to the exact relationship namespace.
14. Require active targets for update, supersede, remove and share; add an explicit duplicate-against-superseded-history policy and tests.

No schema change is needed or authorized for this phase.

### P0.3C — Restore and maintenance mutation integrity

Goal: make offline mutations obey the same lifecycle invariants.

1. Change the internal tombstone transfer contract from `set[hash]` to scoped `(hash, namespace)` pairs. This is an API correction, not an on-disk schema change.
2. Merge current scoped tombstone rows into staging so deletion protection survives restore.
3. Enable foreign keys on restore staging connections.
4. Apply scoped relationship invalidation before staging fact deletion.
5. Ensure `fact_sources`, `fact_entities`, FTS rows and supersession links are consistent after the sweep.
6. Rebuild affected HRR banks from remaining active vectors on staging.
7. Run `integrity_check`, `foreign_key_check`, FTS validation and diagnostics before file replacement.
8. Do not replace the live database if any staging validation fails.
9. Wrap relationship backfill in a transaction so backup plus rerunnability is not the only partial-write defense.
10. Evaluate transaction wrapping for vector/bank maintenance; retain bounded/idempotent behavior and backups.

No production migration is required.

### P0.3D — Multi-fact relationship evidence decision

Goal: decide whether exclusive evidence is sufficient or normalized evidence is required.

1. Build fixtures where two facts independently support the same edge.
2. Define confidence/strength aggregation and evidence provenance semantics.
3. If normalized evidence is approved, design and review a `relationship_evidence` table migration with rollback/compatibility behavior.
4. Keep namespace equality mandatory between edge and evidence facts.
5. Do not overload `source_fact_id`/`target_fact_id` with comma lists or JSON.

This is the only proposed phase that may justify a schema change. It requires separate approval and is not part of P0.3A/B/C.

## Test implementation plan

### Snapshot helper

Create a test-only canonical snapshot capturing, in stable order:

- facts including raw HRR bytes and timestamps where relevant;
- exact FTS results/index integrity;
- entities and fact links;
- fact sources;
- forgotten facts;
- memory banks including raw vector bytes/count/dimension;
- relationships including status and evidence IDs;
- retrieval events;
- `PRAGMA foreign_key_check`;
- `_txn_depth`, `_defer_bank_rebuild_depth`, and pending rebuild pairs after an operation.

### Focused suites

- New: `tests/plugins/memory/test_holographic_mutation_atomicity.py`
- Extend: `test_holographic_relationships.py`
- Extend: `test_holographic_batch.py`
- Extend: `test_holographic_storage_policy.py`
- Extend: `test_holographic_restore_maintenance.py`
- Retain: `tests/agent/test_memory_input_provenance.py`

Inject failures at validation, fact SQL/FTS, entity extraction/resolution/linking, HRR encoding/vector write, relationship invalidation, tombstone insertion, provenance insertion, bank rebuild and outer commit. Run add, update, supersede, forget, share, import and batch variants.

### Required environment runs

1. Project environment without NumPy: complete Holographic suite plus input-provenance suite.
2. Existing approved isolated NumPy environment: same suites.
3. NumPy-only bank/vector tests; explicitly justified skips without NumPy.
4. Temporary-database smoke flow covering add → update → supersede → relationship → forget → backup/restore diagnostics.
5. Ruff comparison against the P0.2F baseline and `git diff --check`.

## Acceptance criteria

| ID | Criterion | P0.3A status |
|---|---|---|
| M1 | Every provider mutation uses one centralized transaction policy | **FAIL — designed, not implemented** |
| M2 | Add/update/supersede derived state and provenance commit atomically | **FAIL** |
| M3 | Forget of a referenced fact succeeds with atomic relationship invalidation | **FAIL — FK failure reproduced** |
| M4 | Supersede/material update cannot leave unsupported active relationships | **FAIL — stale edges reproduced** |
| M5 | Multiple evidence ownership has an explicit, lossless contract | **FAIL — current upsert overwrites evidence** |
| M6 | Atomic batch/import reuse remains correct and performant | **PASS for current tested behavior; relationship rules outstanding** |
| M7 | Namespace isolation and shared-memory allowlists remain enforced | **FAIL for restore scoped tombstones; runtime fact paths otherwise preserved** |
| M8 | Restore sweep leaves no provenance, relationship, FTS, supersession or bank inconsistency | **FAIL — orphans reproduced** |
| M9 | Failure at every mutation stage restores the exact pre-state | **BLOCKED pending P0.3B tests/implementation** |
| M10 | NumPy and non-NumPy complete suites pass with justified skips | **BLOCKED pending implementation** |
| M11 | P0.2 storage limits, firewall, full-content get and namespace rules remain unchanged | **PASS in audit; mandatory regression gate** |
| M12 | No unapproved schema change | **PASS** |

Skipped or unimplemented criteria are not classified as passed.

## Non-goals

- No pruning or automatic fact merging/deletion policy.
- No hierarchical context compilation.
- No new HRR representation.
- No resource storage or automatic oversized-content splitting.
- No direct model-facing relationship mutation tool.
- No production database mutation or migration during P0.3A.

## Implementation cautions

- Do not make `MemoryStore` import provider policy; keep dependency direction clean.
- Do not call private `store._conn`/`store._lock` from new provider orchestration when a scoped store method can express the operation.
- Do not catch exceptions inside the atomic boundary unless rolling back to an explicit savepoint or re-raising.
- Do not pair `defer_bank_rebuilds()` with independently committing item mutations.
- Do not infer semantic equivalence from unchanged entity sets on content update.
- Do not discard namespaces when transporting tombstones.
- Do not treat every `sqlite3.IntegrityError` as a duplicate-key collision.
