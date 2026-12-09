# P0.3 Holographic Mutation Implementation Plan

Status: P0.3C.2 namespace-safe backup and restore complete and dual-environment validated; P0.3D.1 relationship evidence design checkpoint complete; P0.3D.2A relationship evidence schema and transactional migration IMPLEMENTED and dual-environment validated; P0.3D.2B relationship evidence lifecycle integration IMPLEMENTED and dual-environment validated; P0.3D.2C relationship evidence consumer and restore integration IMPLEMENTED and dual-environment validated; P0.3E/F final mutation integrity validation COMPLETE and dual-environment validated — ALL P0.3 acceptance criteria PASS

Prerequisite: P0.2A–P0.2F storage reliability checkpoint remains preserved; P0.3B transaction boundary remains preserved; P0.3C.1 mutation authorization complete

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

**P0.3B transaction ownership, P0.3C.1 mutation authorization, and P0.3C.2 namespace-safe backup and restore are implemented and dual-environment validated.** P0.3D.1 relationship evidence design checkpoint complete (normalized `relationship_evidence` approved; implementation pending separate approval). Relationship lifecycle integration remains outstanding pending that approval.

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

### P0.3C — Restore and maintenance mutation integrity

Status: **PASS** (implementation + NumPy + non-NumPy complete suites).

Goal: make offline mutations obey the same lifecycle invariants.

Completed:

1. Tombstone transfer contract changed from `set[hash]` to scoped `(hash, namespace)` pairs (`_normalize_tombstones`, `get_tombstone_pairs`). API correction only — no on-disk schema change.
2. Live tombstones merged into staging via `INSERT OR REPLACE` so deletion protection survives restore.
3. Foreign keys enabled on restore staging connections (`PRAGMA foreign_keys=ON`).
4. Scoped relationship invalidation applied before staging fact deletion.
5. `fact_sources` cascade-deleted via `ON DELETE CASCADE`; `fact_entities` and FTS rows reconciled after the sweep.
6. HRR banks rebuilt for affected `(namespace, category)` pairs on staging; orphan banks deleted. NumPy recomputes vectors; non-NumPy is a documented no-op.
7. `integrity_check`, `foreign_key_check`, FTS parity, orphan detection and bank diagnostics run on staging before file replacement.
8. Live database not replaced if any staging validation fails — rollback + staging removal, live DB untouched.
9. Staging restore runs in a single `BEGIN IMMEDIATE` transaction with commit/rollback — equivalent to P0.3B transaction guarantees.
10. Maintenance locking (`fcntl.flock` on sidecar lock file), WAL checkpoint (`PRAGMA wal_checkpoint(TRUNCATE)`), SHM/WAL sidecar cleanup, and exclusive-ownership check (`BEGIN IMMEDIATE` reserved lock) all implemented.

No production migration is required.

### P0.3D — Multi-fact relationship evidence decision

Status: P0.3D.1 design checkpoint COMPLETE (design only). P0.3D.2A IMPLEMENTED and dual-environment validated.
Goal: normalized relationship_evidence table with transactional migration, namespace enforcement, and idempotent forward migration.

P0.3D.1 decision: normalized relationship_evidence table approved over single-evidence. See research/holographic_v2/mutation/P0.3D.1-evidence-design.md and P0.3D.1-schema-proposal.sql.

P0.3D.2A implementation completed:
1. relationship_evidence table created additively (IF NOT EXISTS) with 3 indexes
   and a namespace-consistency BEFORE INSERT trigger in
   MemoryStore._migrate_entity_relationships().
2. Forward migration carries existing source_fact_id/target_fact_id values
   forward via JOIN facts (same namespace), fabricating nothing for NULL or
   cross-namespace/dangling references. Idempotent via UNIQUE(...) + INSERT OR IGNORE.
3. upsert_relationship() pre-validates cross-namespace/missing fact refs before
   any write; writes evidence idempotently via _write_relationship_evidence();
   captures relationship_id in both insert and update paths.
4. invalidate_relationships_for_fact() deletes evidence rows, clears legacy
   source_fact_id/target_fact_id FK columns, hard-deletes zero-evidence edges.
5. mark_relationships_stale_for_fact() evaluates active evidence count per edge;
   marks edge stale when zero active evidence remains; returns count.
6. evidence_active_for_relationship(relationship_id, namespace) helper added.
7. Legacy source_fact_id/target_fact_id columns preserved untouched during
   compatibility period; application logic (not the legacy columns) is authoritative.

Deliverables:
- research/holographic_v2/mutation/P0.3D.1-evidence-design.md
- research/holographic_v2/mutation/P0.3D.1-schema-proposal.sql (updated: trigger + rollback non-lossless note)
- research/holographic_v2/mutation/P0.3D.2A-migration-report.md (NEW)
- research/holographic_v2/mutation/P0.3D.2A-validation-results.json (NEW)
- tests/plugins/memory/test_holographic_relationship_evidence.py (23 tests)

P0.3D.2A validated:
- venv (NumPy 2.4.4): complete Holographic + input-provenance suites PASS
- .venv (no NumPy): complete Holographic + input-provenance suites PASS
- Ruff clean on store.py and test file

This is not part of P0.3A/B/C/C.1/C.2. Graph-assisted recall,
memory pruning, and hierarchical context compilation remain deferred pending
separate approval.

Open questions pending approval:
- Whether source_fact_id/target_fact_id remain populated on new writes long-term.
- Whether edge status is computed on the fly via join or stored and maintained.

## Test implementation status

### Authorization and atomicity helpers

- `test_holographic_mutation_atomicity.py` — transaction rollback, deferred banks, reader isolation, cross-namespace rollback.
- `test_holographic_mutation_authorization.py` — active-target authorization, historical forget, shared-read ≠ mutate, fail-closed identity, TOCTOU, indistinguishable unavailable responses, snapshot equality on rejection.

### Focused suites retained

- `test_holographic_relationships.py`, `test_holographic_batch.py`, `test_holographic_relationship_evidence.py`, `test_holographic_storage_policy.py`, `test_holographic_restore_maintenance.py`, `test_holographic_reliability_stage4.py`
- `tests/agent/test_memory_input_provenance.py`

### Required environment runs

1. `.venv` without NumPy: complete Holographic + input-provenance — **PASS** (1121 passed, 45 skipped, 0 failed; collected 1166).
2. `venv` with NumPy: same suites — **PASS** (1165 passed, 1 skipped, 0 failed; collected 1166).
3. Collection reconciled against P0.3C.2/P0.3D.2A/2B/2C (1166); skips justified and not counted as passes. All 45 no-NumPy skips are NumPy-dependent HRR/bank tests.
4. Ruff and `git diff --check` — **PASS** (0 new violations; 5 pre-existing).

## Acceptance criteria

| ID | Criterion | Current status |
|---|---|---|
| M1 | Every provider mutation uses one centralized transaction policy | **PASS** |
| M2 | Add/update/supersede derived state and provenance commit atomically | **PASS (NumPy + non-NumPy)** |
| M3 | Forget of a referenced fact succeeds with atomic relationship invalidation | **PASS — P0.3D.2B lifecycle integration complete; invalidate_relationships_for_fact clears legacy FK hint columns before fact DELETE; FK failure rolls back cleanly** |
| M4 | Supersede/material update cannot leave unsupported active relationships | **PASS — P0.3D.2B marks edges stale when no active evidence remains; P0.3D.2C diagnostics detect unsupported active relationships as errors; material update re-evaluates evidence via mark_relationships_stale_for_fact inside the atomic transaction** |
| M5 | Multiple evidence ownership has an explicit, lossless contract | **PASS — normalized relationship_evidence implemented, dual-environment validated** |
| M6 | Atomic batch/import reuse remains correct and performant | **PASS (NumPy + non-NumPy)** |
| M7 | Namespace isolation and shared-memory allowlists remain enforced | **PASS (runtime mutation/read authorization + restore scoped tombstones)** |
| M8 | Restore sweep leaves no provenance, relationship, FTS, supersession or bank inconsistency | **PASS — staging validation catches orphans; live DB untouched on failure** |
| M9 | Failure at every mutation stage restores the exact pre-state | **PASS (atomicity + authorization rejection snapshots)** |
| M10 | NumPy and non-NumPy complete suites pass with justified skips | **PASS** |
| M11 | P0.2 storage limits, firewall, full-content get and namespace rules remain unchanged | **PASS** |
| M12 | No unapproved schema change | **PASS** |
| M13 | Active-only mutation targets; no silent history reactivation | **PASS (P0.3C.1)** |
| M14 | Missing/unauthorized mutation responses are indistinguishable | **PASS (P0.3C.1)** |
| M15 | Shared-memory read does not grant mutation | **PASS (P0.3C.1)** |
| **P0.3E/F** | Final mutation integrity validation — all criteria verified in both environments | **PASS — 1165 passed/1 skipped (NumPy), 1121 passed/45 skipped (no NumPy), 0 failed; Ruff 0 new violations; git diff --check PASS** |

Skipped or unimplemented criteria are not classified as passed.

## Non-goals

- No pruning or automatic fact merging/deletion policy.
- No hierarchical context compilation.
- No new HRR representation.
- No resource storage or automatic oversized-content splitting.
- No direct model-facing relationship mutation tool.
- No production database mutation or migration during P0.3A/B/C.1/C.2/E/F.
- No restore remediation inside P0.3C.1 (done in P0.3C.2).
- No relationship evidence schema inside P0.3C.1/C.2 (P0.3D only, separate approval).
- No graph-assisted recall, pruning, or hierarchical context compilation (deferred pending separate approval).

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

## P0.3 Closure

P0.3 is **formally closed**. All acceptance criteria M1–M15 are PASS across both dependency environments (NumPy and non-NumPy). All 15 validation objectives are PASS. Zero test failures in either environment. Ruff reports 0 new violations. `git diff --check` PASS. P0.4 can begin.
