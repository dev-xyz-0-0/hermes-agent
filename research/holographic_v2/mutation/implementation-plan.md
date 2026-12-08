# P0.3 Holographic Mutation Implementation Plan

Status: P0.3B transaction-boundary implementation and dual-environment validation complete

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

**P0.3B remediation is implemented and validated for transaction ownership and rollback safety in both NumPy and non-NumPy environments.** Native restore remains blocked for scoped tombstone cases until P0.3C repairs staging lifecycle consistency. Relationship lifecycle integration also remains outstanding and is not implied by P0.3B's safe rollback of the current foreign-key failure.

## Proposed phases

### P0.3B — Atomic transaction boundaries and rollback safety

Status: **PASS** (implementation + NumPy + non-NumPy complete suites).

Completed:

1. Added one internal atomic wrapper around the existing store primitives; no parallel SQL implementation or schema was introduced.
2. Made standalone add, update, supersede and remove calls own this boundary:

   ```python
   with store.transaction(), store.defer_bank_rebuilds():
       ...
   ```

3. Hardened nested ownership with rollback-only state, explicit `BEGIN IMMEDIATE`, commit-failure rollback and deterministic deferred-bank cleanup.
4. Kept `MemoryStore` as the storage primitive and preserved centralized P0.2 validation.
5. Included provider provenance in the same transaction for:
   - `HolographicMemoryProvider._handle_fact_store`
   - `_handle_share_action`
   - `_apply_candidates` / `consolidation.classify_and_apply`
   - `on_memory_write`
   - `_auto_extract_facts`
   - `import_builtin_memories`
   - `batch.ingest_candidates_batch`
6. Kept consolidation matching and its retrieval-count side effects inside the mutation transaction.
7. Preserved atomic batch/import deferral and changed non-atomic batch to one complete fact/bank transaction per item.
8. Added deterministic failure injection for fact/FTS, entity extraction/resolution, vector/bank stages, provenance, tombstone, nested failure, commit failure, referenced-fact removal, cross-namespace isolation, reader visibility and post-failure recovery.
9. Reproduced and fixed premature savepoint commit and deferred-read writer contention discovered during testing.
10. Finalized transaction regression coverage:
    - named HRR/failure injectors (`_fail(...)` and stage-specific named helpers);
    - `_snapshot()` covers authoritative + derived tables including raw HRR vector bytes;
    - `_assert_contexts_clean()` checks transaction, rollback-only and pending bank rebuild state;
    - bank order asserted only for the rebuild-before-commit contract;
    - multi-bank failure uses set membership, not assumed pair order;
    - scoped-bank rebuild spies count only actual outer rebuilds under deferred flush.
11. Validated complete Holographic + input-provenance suites in:
    - `venv` (NumPy 2.4.4): 1064 passed, 1 skipped
    - `.venv` (no NumPy): 1021 passed, 44 skipped

Outstanding from the broader P0.3A design, not implemented by this scoped phase:

1. Integrate relationship invalidation before forget and relationship staling on supersede/material update.
2. Distinguish created-versus-existing add results for duplicate provenance semantics.
3. Tighten `upsert_relationship` integrity-error classification and evidence namespace validation.
4. Require active mutation targets and define duplicate-against-superseded-history behavior.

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

## Test implementation status

### Snapshot helper

`test_holographic_mutation_atomicity.py` captures, in stable order:

- facts including raw HRR bytes and timestamps where relevant;
- exact FTS results/index integrity;
- entities and fact links;
- fact sources;
- forgotten facts;
- memory banks including raw vector bytes/count/dimension;
- relationships including status and evidence IDs;
- retrieval events (when present);
- `PRAGMA foreign_key_check`;
- post-operation context cleanliness via `_assert_contexts_clean()` for `_txn_depth`, `_txn_rollback_only`, `_defer_bank_rebuild_depth`, `_bank_rebuilds_failed`, and `_pending_bank_rebuilds`.

### Focused suites

- New/complete: `tests/plugins/memory/test_holographic_mutation_atomicity.py`
- Updated: `test_holographic_scoped_banks.py` (rebuild spies honor deferred flush)
- Retain/extend: `test_holographic_relationships.py`, `test_holographic_batch.py`, `test_holographic_storage_policy.py`, `test_holographic_restore_maintenance.py`
- Retain: `tests/agent/test_memory_input_provenance.py`

Inject failures at validation, fact SQL/FTS, entity extraction/resolution/linking, HRR encoding/vector write, relationship invalidation (expected current FK failure), tombstone insertion, provenance insertion, bank rebuild and outer commit. Run add, update, supersede, forget, share, import and batch variants.

### Required environment runs

1. Project environment without NumPy (`.venv`): complete Holographic suite plus input-provenance suite — **PASS** (1021 passed, 44 skipped).
2. Project environment with NumPy (`venv`): same suites — **PASS** (1064 passed, 1 skipped).
3. NumPy-only bank/vector tests executed; non-NumPy skips justified and not counted as passes.
4. Temporary-database smoke coverage inside atomicity suite: add → failure paths → recovery write; reader isolation; cross-namespace.
5. Ruff and `git diff --check` — **PASS**.

## Acceptance criteria

| ID | Criterion | Current status |
|---|---|---|
| M1 | Every provider mutation uses one centralized transaction policy | **PASS for current fact/provenance paths** |
| M2 | Add/update/supersede derived state and provenance commit atomically | **PASS (NumPy + non-NumPy)** |
| M3 | Forget of a referenced fact succeeds with atomic relationship invalidation | **FAIL — lifecycle integration not in P0.3B; FK failure now rolls back cleanly** |
| M4 | Supersede/material update cannot leave unsupported active relationships | **FAIL — lifecycle integration remains outstanding** |
| M5 | Multiple evidence ownership has an explicit, lossless contract | **FAIL — current upsert overwrites evidence** |
| M6 | Atomic batch/import reuse remains correct and performant | **PASS (NumPy + non-NumPy); relationship rules outstanding** |
| M7 | Namespace isolation and shared-memory allowlists remain enforced | **FAIL for restore scoped tombstones; runtime fact paths otherwise preserved** |
| M8 | Restore sweep leaves no provenance, relationship, FTS, supersession or bank inconsistency | **FAIL — orphans reproduced; P0.3C** |
| M9 | Failure at every mutation stage restores the exact pre-state | **PASS (NumPy + non-NumPy atomicity suite)** |
| M10 | NumPy and non-NumPy complete suites pass with justified skips | **PASS** |
| M11 | P0.2 storage limits, firewall, full-content get and namespace rules remain unchanged | **PASS in complete regressions** |
| M12 | No unapproved schema change | **PASS** |

Skipped or unimplemented criteria are not classified as passed.

## Non-goals

- No pruning or automatic fact merging/deletion policy.
- No hierarchical context compilation.
- No new HRR representation.
- No resource storage or automatic oversized-content splitting.
- No direct model-facing relationship mutation tool.
- No production database mutation or migration during P0.3A or P0.3B.

## Implementation cautions

- Do not make `MemoryStore` import provider policy; keep dependency direction clean.
- Do not call private `store._conn`/`store._lock` from new provider orchestration when a scoped store method can express the operation.
- Do not catch exceptions inside the atomic boundary unless rolling back to an explicit savepoint or re-raising.
- Do not pair `defer_bank_rebuilds()` with independently committing item mutations.
- Do not infer semantic equivalence from unchanged entity sets on content update.
- Do not discard namespaces when transporting tombstones.
- Do not treat every `sqlite3.IntegrityError` as a duplicate-key collision.
