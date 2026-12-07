# Holographic Mutation Lifecycle Contract

Status: proposed P0.3 design; not implemented  
Applies to: facts, FTS5, entities, provenance, HRR vectors/banks, relationships, telemetry and tombstones

## Atomic unit

Every logical mutation must execute as one outer unit:

```python
with store.transaction(), store.defer_bank_rebuilds():
    # validate and authorize before this block where possible
    # mutate facts and every dependent table
    # record provenance
    # relationship lifecycle action
    # queue affected HRR banks
# deferred banks rebuild before transaction commit
```

The context order is normative. `defer_bank_rebuilds()` must exit first so its rebuilds remain inside `transaction()`. Any exception from any stage, including vector encoding, provenance insertion, relationship mutation, bank rebuild or final commit, means the mutation did not occur and all observable tables equal the pre-mutation snapshot.

Nested `transaction()` is permitted for reuse but is not a savepoint. Code inside the service must not catch a nested mutation exception and continue the outer transaction. Expected collisions may use the existing `_savepoint()` mechanism.

## Common preconditions

Before writes:

1. resolve identity and namespace; fail closed if absent;
2. authorize shared-memory operations and category allowlists;
3. run the centralized `validate_atomic_fact` policy;
4. run the existing security firewall/credential checks;
5. load the target fact with an exact namespace predicate and required status;
6. validate relationship evidence facts belong to the relationship namespace;
7. compute the list of affected `(namespace, category)` banks.

Validation failure must not change retrieval counters, timestamps, telemetry or any database table. Consolidation matching currently uses side-effecting search and should gain a read-only matching mode or run wholly inside the mutation transaction.

All user-facing update, supersede, remove and share targets must be `status='active'`. Superseded rows are immutable history except through the existing history read path. Duplicate add against superseded identical content requires an explicit policy before implementation (reject with a clear historical collision, or an audited reactivation transition); silently returning a superseded ID is not success.

## State-transition matrix

| Operation | Fact state | Derived content state | Relationship rule | Provenance | Tombstone | Telemetry |
|---|---|---|---|---|---|---|
| Add new | create active fact | FTS trigger, entities, HRR vector, bank | no edge inferred synchronously | insert source in same transaction | none | none |
| Add duplicate | no fact change | no derived rebuild | none | append source only if duplicate provenance is intended and authorized | none | none |
| Metadata update | same active fact; tags/category/trust change | FTS follows tags; rebuild old/new category banks if category changes | preserve | append update source | none | retain |
| Content update, byte-identical after policy normalization | timestamp/metadata only as requested | no entity/vector rebuild required | preserve | append update source | none | retain |
| Material content update | replace content on same active ID | FTS, entity links, vector and affected banks all derive from new content | mark every edge referencing this fact stale | append update source | none | retain historical events |
| Supersede | old becomes superseded and points to new active fact | build all new derived state; rebuild affected banks | mark edges evidenced by old fact stale | source belongs to new fact | none | retain old events as history |
| Forget/remove | hard-delete active target | FTS delete, entity links, provenance, vector and bank reconcile | invalidate evidence before fact delete; under current schema delete whole referenced edge | none after deletion | insert `(content_hash, namespace)` | retain content-free historical event IDs by explicit policy, or null them in a separately approved policy change |
| Share | copy authorized active content to `__shared__` | normal add lifecycle in shared namespace | do not copy edges implicitly | insert `via=share` in same transaction | none | none |
| Import/batch | apply the appropriate row above per item | one final rebuild per affected bank | same rules; no bypass | same transaction | same rules | planning must be rollback-contained |

## Relationship invalidation rules

### Current schema contract

The current edge has only `source_fact_id` and `target_fact_id`; it cannot represent an arbitrary evidence set. Until normalized evidence exists:

- **Add:** no action. Relationship extraction remains out of the synchronous path.
- **Metadata-only update:** preserve edges.
- **Material content update:** set every active edge whose `source_fact_id` or `target_fact_id` matches to `stale`. Entity-set equality is not sufficient proof that the proposition remains true.
- **Supersede:** stale edges referencing the old fact before commit. Never transfer evidence automatically to the new fact.
- **Forget:** delete every edge referencing the fact before deleting the fact row. Both operations occur in the same transaction.
- **Share:** do not copy relationships or evidence. Shared relationship publication, if ever added, requires its own allowlist and evidence copy policy.
- **Relationship re-upsert:** reactivates an edge only after validating that every non-null evidence fact is active and in the exact edge namespace.
- **Malformed cross-namespace legacy edge:** fail the fact mutation closed with a diagnostic that identifies only IDs/digests; do not silently delete another namespace's edge.

### Future normalized evidence contract

A justified follow-up migration may add:

```text
relationship_evidence
  relationship_id -> entity_relationships.relationship_id
  fact_id          -> facts.fact_id
  role             = source | target | supporting
  status           = active | stale
  created_at / updated_at
  PRIMARY KEY (relationship_id, fact_id, role)
```

Then lifecycle becomes evidence-specific:

- material update/supersede marks only that fact's evidence stale;
- forget removes only that fact's evidence;
- an edge remains active while at least one active evidence row remains;
- an edge becomes stale (supersede/update) or is deleted (forget) only when no active evidence remains;
- namespace equality between edge and evidence fact is mandatory.

No migration is authorized by P0.3A.

## Component invariants

### Facts and FTS5

- After commit, every `facts` row has exactly its current content/tags in external-content FTS5.
- Rollback restores both because FTS mutations are triggers in the same SQLite transaction.
- Superseded facts may remain indexed for history but normal retrieval must continue applying status filters.

### Entities and fact links

- `fact_entities` for an active fact equals extraction from the exact persisted normalized content.
- Material update replaces the complete link set atomically.
- Global `entities` may remain orphaned; this is existing behavior and not a P0.3 pruning task.
- Fact deletion removes all `fact_entities` before/with the fact within the same transaction.

### Provenance

- A newly created fact must not commit without its required source row.
- Update and supersede provenance must describe the committed target fact.
- Forget deletes provenance through the existing `ON DELETE CASCADE` with foreign keys enabled.
- A duplicate add may append provenance to the existing fact, but the mutation result must distinguish `created` from `existing` so callers do not report a false insertion.

### HRR vectors and banks

- With NumPy: active persisted content, extracted entities and `hrr_vector` must be from the same normalized content; every affected bank equals a full rebuild over active vectors at commit.
- Without NumPy: vector and bank stages are documented no-ops; all relational, FTS, provenance, relationship and tombstone atomicity still applies.
- A bank rebuild exception rolls back the whole logical mutation.
- Deferred rebuilding must never be used across independently committed mutations without a recovery guarantee.

### Tombstones and restore

- Tombstone identity is the pair `(content_hash, namespace)`, never hash alone.
- Restore must pass scoped pairs through every layer.
- Live tombstone rows must be merged into staging, not merely consumed for a one-time sweep, so future restores cannot reactivate the same content.
- The staging connection must enable foreign keys and apply relationship invalidation, provenance cleanup, fact/entity cleanup, FTS reconciliation, supersession-link reconciliation and bank rebuild before the atomic file swap.
- `PRAGMA foreign_key_check`, FTS consistency and bank diagnostics must pass on staging before replacement.
- Forgetting content in namespace A must not remove identical content from namespace B.

### Telemetry and counters

- Fact mutation itself must not generate retrieval telemetry.
- Consolidation matching must not durably increment `retrieval_count` if the mutation rolls back.
- Existing content-free `retrieval_events` have no fact foreign key. Proposed P0.3 default: retain them as historical algorithm events even when `fact_id` no longer resolves, document that state, and do not classify it as an FK violation. Any deletion/nulling policy is a separate privacy/product decision.

## Failure-injection matrix

Every test takes an exact pre-mutation snapshot and compares it after the injected exception. Snapshots include `facts`, FTS query results, `entities`, `fact_entities`, `fact_sources`, `forgotten_facts`, `entity_relationships`, `memory_banks`, `retrieval_events`, `PRAGMA foreign_key_check`, and store transaction/deferred-bank internal state.

| Stage | Injection | Required assertion |
|---|---|---|
| centralized validation | oversized/unsafe/invalid content | zero SQL changes and no counter/timestamp change |
| target authorization | wrong namespace, superseded target, disallowed shared category | fail closed; all snapshots identical |
| fact insert/update | connection proxy raises on fact SQL | FTS and all tables unchanged |
| FTS trigger | temporary test trigger abort | fact SQL and all later stages roll back |
| entity extraction | monkeypatch `_extract_entities` to raise | fact/FTS not committed |
| entity resolution/link | raise on Nth `_resolve_entity`/`_link_fact_entity` | no partial entities or links; pre-existing entities unchanged |
| HRR encode (NumPy) | raise from `hrr.encode_fact` | fact, FTS, entities and provenance roll back |
| HRR vector write | raise on `UPDATE facts SET hrr_vector` | same rollback guarantee |
| relationship stale/delete | raise on lifecycle helper | fact mutation and all derived state roll back |
| tombstone insertion | raise on `forgotten_facts` insert | forgotten fact and relationship remain active; no tombstone |
| provenance insertion | raise on `fact_sources` insert | new/update/supersede/share mutation rolls back |
| bank rebuild (NumPy) | raise from `hrr.bundle` and bank upsert | fact/vector/relationships/provenance/tombstone roll back; pending set empty |
| commit | connection proxy raises on outer commit | rollback attempted; reopen DB equals pre-snapshot |
| nested transaction | inner failure propagated and separately caught misuse case | service never commits inner partial work; document/savepoint behavior |
| duplicate/collision savepoint | unique collision and unrelated FK `IntegrityError` | collision converges; FK error remains the original error and changes nothing |
| atomic batch item N | fail each stage after N-1 successes | all items and banks roll back; `committed=False` |
| non-atomic batch item N | fail each stage | only completed items commit; each completed item has a consistent bank; result accurately reports failure |
| restore scoped sweep | same content in two namespaces | only exact `(hash, namespace)` is removed |
| restore dependencies | forgotten fact has source, relationship, supersession and bank | staging has no orphans/stale bank and passes diagnostics before swap |

### Environment matrix

Run every non-vector injection in both environments. NumPy-only vector/bank injections must run in the approved isolated NumPy environment; their skips in the non-NumPy environment must explicitly say that the documented degraded mode has no vector/bank stage. Add inverse assertions that no-NumPy successful mutations create neither `hrr_vector` nor `memory_banks` while preserving every other invariant.

## Acceptance contract for implementation

1. No public mutation returns success or error after committing only a subset of its lifecycle.
2. Direct removal of a referenced fact succeeds atomically through the service, with the policy-required relationship invalidation.
3. Supersede and material update never leave active edges supported only by inactive/changed evidence.
4. Every authorized write remains namespace-scoped; shared writes remain explicit and allowlisted.
5. Exact P0.2 content, firewall, get-action and derived-index behavior remains unchanged on successful writes.
6. NumPy and non-NumPy suites have zero unexpected failures; skips are dependency-specific and justified.
7. No schema change is introduced with the mutation service. Multi-evidence schema work requires a separate approved migration phase.
