# P0.3 Holographic Mutation Implementation Plan

Status: P0.3C.1 mutation authorization complete and dual-environment validated; P0.3C restore still outstanding

Prerequisite: P0.2A–P0.2F storage reliability checkpoint remains preserved; P0.3B transaction boundary remains preserved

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

**P0.3B transaction ownership and P0.3C.1 mutation authorization are implemented and dual-environment validated.** Native restore remains blocked for scoped tombstone cases until the remaining P0.3C restore work. Relationship lifecycle integration also remains outstanding.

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
5. Included provider provenance in the same transaction for tool, share, capture, mirror, import and batch paths.
6. Kept consolidation matching and its retrieval-count side effects inside the mutation transaction.
7. Preserved atomic batch/import deferral and changed non-atomic batch to one complete fact/bank transaction per item.
8. Added deterministic failure-injection coverage and dual-environment complete suite validation.

### P0.3C.1 — Mutation authorization and target status validation

Status: **PASS** (implementation + NumPy + non-NumPy complete suites).

Completed:

1. Centralized mutation target authorization in `MemoryStore._load_mutation_target`.
2. Added `FactUnavailableError` / `FACT_UNAVAILABLE_MESSAGE` so missing, wrong-namespace and inactive targets are indistinguishable.
3. Required `status='active'` for update, supersede, ordinary remove, share and feedback inside the existing transaction/lock boundary.
4. Preserved explicit namespace-scoped historical forgetting via `remove_fact(..., historical=True)` (namespace required).
5. Prevented shared-memory read rights from granting mutation access (update/remove/feedback/share remain own-namespace only).
6. Prevented silent reactivation of superseded facts on update/supersede/add-collision/share/feedback.
7. Kept unresolved multi-tenant identity fail-closed with no global fallback.
8. Mapped provider tool failures to the same unavailable JSON already used by `fact_store get`.
9. Added `tests/plugins/memory/test_holographic_mutation_authorization.py` covering namespace, inactive, shared, TOCTOU, historical forget and snapshot rollback.
10. Validated complete Holographic + input-provenance suites:
    - `venv` (NumPy 2.4.4): 1078 passed, 1 skipped (collected 1079)
    - `.venv` (no NumPy): 1035 passed, 44 skipped (collected 1079)
    - Delta vs P0.3B: +14 collected/+14 passed from the new authorization file; skip counts unchanged.

No schema change. No restore remediation. No relationship evidence migration.

### P0.3C — Restore and maintenance mutation integrity (remaining)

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

This is the only proposed phase that may justify a schema change. It requires separate approval and is not part of P0.3A/B/C/C.1.

## Test implementation status

### Authorization and atomicity helpers

- `test_holographic_mutation_atomicity.py` — transaction rollback, deferred banks, reader isolation, cross-namespace rollback.
- `test_holographic_mutation_authorization.py` — active-target authorization, historical forget, shared-read ≠ mutate, fail-closed identity, TOCTOU, indistinguishable unavailable responses, snapshot equality on rejection.

### Focused suites retained

- `test_holographic_relationships.py`, `test_holographic_batch.py`, `test_holographic_storage_policy.py`, `test_holographic_restore_maintenance.py`, `test_holographic_reliability_stage4.py`
- `tests/agent/test_memory_input_provenance.py`

### Required environment runs

1. `.venv` without NumPy: complete Holographic + input-provenance — **PASS** (1035 passed, 44 skipped).
2. `venv` with NumPy: same suites — **PASS** (1078 passed, 1 skipped).
3. Collection reconciled against P0.3B (+14 authorization tests); skips justified and not counted as passes.
4. Ruff and `git diff --check` — **PASS**.

## Acceptance criteria

| ID | Criterion | Current status |
|---|---|---|
| M1 | Every provider mutation uses one centralized transaction policy | **PASS for current fact/provenance paths** |
| M2 | Add/update/supersede derived state and provenance commit atomically | **PASS (NumPy + non-NumPy)** |
| M3 | Forget of a referenced fact succeeds with atomic relationship invalidation | **FAIL — lifecycle integration not done; FK failure still rolls back cleanly; ordinary remove now requires active target** |
| M4 | Supersede/material update cannot leave unsupported active relationships | **FAIL — lifecycle integration remains outstanding** |
| M5 | Multiple evidence ownership has an explicit, lossless contract | **FAIL — current upsert overwrites evidence** |
| M6 | Atomic batch/import reuse remains correct and performant | **PASS (NumPy + non-NumPy)** |
| M7 | Namespace isolation and shared-memory allowlists remain enforced | **PASS for runtime mutation/read authorization; FAIL for restore scoped tombstones** |
| M8 | Restore sweep leaves no provenance, relationship, FTS, supersession or bank inconsistency | **FAIL — orphans reproduced; remaining P0.3C** |
| M9 | Failure at every mutation stage restores the exact pre-state | **PASS (atomicity + authorization rejection snapshots)** |
| M10 | NumPy and non-NumPy complete suites pass with justified skips | **PASS** |
| M11 | P0.2 storage limits, firewall, full-content get and namespace rules remain unchanged | **PASS** |
| M12 | No unapproved schema change | **PASS** |
| M13 | Active-only mutation targets; no silent history reactivation | **PASS (P0.3C.1)** |
| M14 | Missing/unauthorized mutation responses are indistinguishable | **PASS (P0.3C.1)** |
| M15 | Shared-memory read does not grant mutation | **PASS (P0.3C.1)** |

Skipped or unimplemented criteria are not classified as passed.

## Non-goals

- No pruning or automatic fact merging/deletion policy.
- No hierarchical context compilation.
- No new HRR representation.
- No resource storage or automatic oversized-content splitting.
- No direct model-facing relationship mutation tool.
- No production database mutation or migration during P0.3A/B/C.1.
- No restore remediation inside P0.3C.1.
- No relationship evidence schema inside P0.3C.1.

## Implementation cautions

- Do not make `MemoryStore` import provider policy; keep dependency direction clean.
- Do not call private `store._conn`/`store._lock` from new provider orchestration when a scoped store method can express the operation.
- Do not catch exceptions inside the atomic boundary unless rolling back to an explicit savepoint or re-raising.
- Do not pair `defer_bank_rebuilds()` with independently committing item mutations.
- Do not infer semantic equivalence from unchanged entity sets on content update.
- Do not discard namespaces when transporting tombstones.
- Do not treat every `sqlite3.IntegrityError` as a duplicate-key collision.
- Do not distinguish missing vs unauthorized vs inactive mutation targets in public tool errors.
- Do not expose ordinary tool remove as a superseded-history eraser; historical forget must be explicit and namespace-scoped.
