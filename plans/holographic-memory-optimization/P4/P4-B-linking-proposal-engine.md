# P4-B — LLM-Assisted Fact & Entity Linking (Proposal Engine)

**Phase:** P4 (Relationship & Trust Intelligence), step B.
**Status:** Implemented, validated, read-only. No production changes.
**Implementation:** `plugins/memory/holographic/linking.py` (new file).
**Tests:** `tests/plugins/memory/test_holographic_linking.py` (29 tests, all pass).
**Benchmarks:** `plans/holographic-memory-optimization/P4/benchmarks/` (Config A baseline + Config C linking).

---

## 1. Objective

Implement a **read-only, LLM-assisted relationship proposal engine** that identifies
meaningful connections among existing Holographic facts and entities without
modifying persistent memory.

Primary principle (from P4.2 design): **Reuse existing facts and entities before
proposing new ones.** The LLM may reason about semantic relationships, aliases,
dependencies, and contradictions, but it must not modify persistent memory.

All LLM output is treated as an **untrusted proposal** that must pass deterministic
validation before being considered for any later mutation phase (P4-C or manual
review).

---

## 2. Scope (what P4-B includes / excludes)

### Included (this phase)
- Typed, validated proposal schema (`LinkingProposal`, `LinkingResult`).
- Bounded, namespace-scoped candidate discovery (`discover_candidates`) reusing
  `FactRetriever` (FTS5 + Jaccard + HRR + trust) and store entity lookups.
- LLM proposal generation (`generate_llm_proposals`) via existing Hermes
  `agent.auxiliary_client.call_llm` with bounded prompts, temperature 0.0.
- Deterministic fail-closed validation (`validate_proposal`, `validate_proposals`).
- Read-only orchestration (`propose_links`) — `dry_run=True`, nothing persisted.
- Benchmark foundation (P4-A Config A baseline + P4-B Config C with mock LLM).
- Focused regression tests + full holographic suite + ruff.

### Excluded (deferred to P4-C / P4.6)
- Relationship/fact/entity **persistence** (no `upsert_relationship`, no `_link_fact_entity` calls here).
- Entity alias merging or auto-consolidation.
- Supersession or forgetting triggered by linking.
- Autonomous maintenance orchestration.
- Relationship-aware retrieval (P4.4).
- Evidence-based trust adjustments (P4.5).

---

## 3. Design

### 3.1 Proposal schema (B1)

`LinkingProposal` (frozen dataclass) fields:

| Field | Meaning |
|-------|---------|
| `operation` | One of `ALLOWED_OPERATIONS` |
| `source_fact_id` | Anchor fact (must exist, active, in namespace) |
| `target_fact_id` | Related fact (mutually exclusive with target_entity_id) |
| `target_entity_id` | Related entity (mutually exclusive with target_fact_id) |
| `relationship_type` | Must be in `ALLOWLISTED_RELATIONSHIP_TYPES` when set |
| `supporting_fact_ids` | Evidence fact IDs (max `MAX_SUPPORTING_FACTS`=5) |
| `is_inferred` | True when deduced, not explicitly stated |
| `confidence` | LLM proposal confidence in [0,1] — NOT factual trust |
| `explanation` | One short sentence grounded in provided text |
| `namespace` | Authorized namespace (enforced by validation) |

`ALLOWED_OPERATIONS`:
`same_entity`, `related_fact`, `supported_relationship`, `potential_duplicate`,
`potential_contradiction`, `missing_evidence`.

`ALLOWLISTED_RELATIONSHIP_TYPES`:
`uses`, `depends_on`, `deployed_on`, `implements`, `supersedes`, `related_to`,
`verified_by`, `works_on`.

`LinkingProposal.__post_init__` validates all invariants (positive IDs, mutual
exclusion of targets, allowlisted relationship type, confidence range, namespace
non-empty, supporting count bound).

### 3.2 Candidate discovery (B2)

`discover_candidates(store, query, namespace, max_facts, max_entities, min_trust)`:

- Reuses `FactRetriever.search` (existing FTS5 + Jaccard + HRR + trust hybrid
  retrieval) scoped to the authorized `namespace` only — never cross-namespace.
- Returns only active, eligible facts.
- Resolves entities linked to candidate facts via `fact_entities`, bounded by
  `max_entities`.
- Does NOT create new facts or entities.
- Bounds: `MAX_CANDIDATE_FACTS=20`, `MAX_CANDIDATE_ENTITIES=15`.

### 3.3 LLM proposal generation (B3)

`generate_llm_proposals(...)`:

- Uses existing `agent.auxiliary_client.call_llm(task="fact_linking", ...)`.
- Prompt is bounded (`MAX_CONTEXT_TOKENS=1200` rough estimate), temperature
  `DEFAULT_TEMPERATURE=0.0` for determinism.
- All candidate fact/entity IDs are provided; the LLM may only reference those
  IDs.
- On any LLM failure (no provider, malformed output, timeout), returns
  `([], calls, tokens)` — graceful degradation, no crash.
- All LLM output is untrusted.

### 3.4 Deterministic validation (B4)

`validate_proposal(store, raw, namespace)` — fails closed. Every check is
deterministic, no LLM involvement:

1. `operation` in `ALLOWED_OPERATIONS`.
2. `source_fact_id` / target IDs are positive integers; exactly one target set.
3. `relationship_type` allowlisted when present.
4. `supported_relationship` requires a `relationship_type`.
5. `supporting_fact_ids` is a list of positive ints, ≤ `MAX_SUPPORTING_FACTS`.
6. `confidence` in [0,1].
7. Proposal `namespace` == authorized `namespace`.
8. **Referential integrity:** `source_fact_id` and `target_fact_id` must exist,
   be active (`status='active'`), and belong to the authorized namespace.
   `target_entity_id` must exist in `entities`.
9. Supporting facts must exist, be active, and be in the namespace.
10. **Circular inference:** a proposal cannot cite itself or its target as
    supporting evidence.
11. `same_entity` requires `target_entity_id`.

`validate_proposals` splits a list into `(valid, rejected)` with rejected
records including the raw input and reason for audit.

### 3.5 Read-only orchestration (B3+B4)

`propose_links(store, query, namespace, ..., use_llm=True)`:

1. Discovers bounded candidate facts/entities (no writes).
2. Optionally asks the LLM for proposals (untrusted output).
3. Validates every proposal deterministically (fail closed).
4. Caps at `MAX_PROPOSALS_PER_RUN=50`.
5. Returns `LinkingResult` with `dry_run=True` — **nothing is persisted**.

---

## 4. Namespace isolation

Namespace is an explicit parameter threaded through every function:
- `discover_candidates` filters `FactRetriever.search` by `namespace`.
- `validate_proposal` checks every referenced fact's `namespace` column.
- `propose_links` passes `namespace` to discovery and validation.

No function ever infers scope from an entity row or falls back to an unscoped
query. Cross-namespace references are rejected by validation. Verified by tests
(`TestDiscoverCandidates.test_excludes_other_namespace`,
`TestValidateProposal.test_cross_namespace_fact_rejected`) and benchmarks
(`total_namespace_leakage == 0`).

---

## 5. Safety / threat model

| Threat | Mitigation |
|--------|------------|
| LLM links facts across namespaces | Namespace check on every fact/entity ID; fail closed |
| LLM fabricates relationship types | Allowlist enforced in schema + validation |
| LLM cites non-existent IDs | Referential integrity check against SQLite |
| LLM self-cites / circular evidence | Rejected in validation |
| Model output mistaken for truth | `confidence` is proposal confidence, stored separately from `facts.trust_score` |
| Silent memory mutation | `propose_links` is `dry_run=True`; no write primitives called |
| Model failure corrupts memory | Exceptions swallowed; graceful degradation to empty proposals |
| Unbounded context/latency | Bounded candidate counts, token estimate, max proposals per run |

---

## 6. Benchmark results (Config A → Config C)

Measured on 6 labeled synthetic scenarios (isolated temp SQLite, deterministic
mock model — no network, no real LLM calls).

**Config A (deterministic baseline, retrieval only):**
- avg retrieval count: 1.67, avg latency: ~1.95 ms, namespace leakage: 0

**Config C (P4-B linking proposals + validation):**
- total validated: 5, total rejected: 5
- precision: 0.60, recall: 0.75, f1: 0.667
- true positives: 3, false positives: 2, false negatives: 1
- namespace leakage: 0
- all dry_run: true
- avg latency: ~2.76 ms, total LLM calls: 6

The validation pipeline correctly rejected: missing-fact references, disallowed
relationship types, circular self-cites, and cross-namespace references.

> **Note:** Precision/recall here reflect the deterministic mock model responses
> used for the benchmark (no live LLM). Real-model linking quality is documented
> as unmeasured under the P4-A/P4-B constraints (no network/credentials).

Full results: `P4-B-validation-results.json`, `baseline-config-a.json`,
`baseline-config-c.json`.

---

## 7. Test coverage

`tests/plugins/memory/test_holographic_linking.py` — 29 tests:

- `TestLinkingProposalSchema` — schema invariants (positive IDs, mutual exclusion,
  allowlisted types, confidence range, non-empty namespace).
- `TestValidateProposal` — valid proposal passes; unknown op, missing/nonexistent
  facts, cross-namespace, bad type, circular self-cite, same_entity without entity,
  supported_relationship without type, namespace mismatch, missing/too-many
  supporting facts all rejected.
- `TestValidateProposals` — valid/rejected split with audit records.
- `TestDiscoverCandidates` — namespace-scoped facts, excludes other namespace,
  resolves linked entities, bounded by max_facts.
- `TestProposeLinks` — dry_run=True with no writes, LLM failure degrades
  gracefully, use_llm=False makes no model calls.

Full holographic regression suite: **1340 passed, 1 skipped**. Ruff: clean.

---

## 8. Acceptance criteria (P4-B)

- [x] Every proposed fact/entity/edge reference validated against the caller's namespace before any write.
- [x] LLM output never sets policy fields; validation fails closed.
- [x] Supersession/forgetting never triggered by linking (read-only this phase).
- [x] Entity merges not auto-applied (not implemented this phase).
- [x] No writes: `dry_run=True`, zero relationship/fact/entity mutations.
- [x] Re-applying is idempotent (read-only; no state change).
- [x] No cross-namespace reads or writes (leakage = 0).
- [x] No credentials or unsafe content sent to the LLM (bounded candidate set only).
- [x] Existing P3 capture/consolidation behavior unchanged (no modifications to capture.py/consolidation.py/store.py).
- [x] Linking precision/recall measured on isolated SQLite fixtures (P4-A/P4-B benchmarks).

---

## 9. GO / CONDITIONAL GO / NO-GO

**CONDITIONAL GO** for the **read-only analysis + proposal** variant (P4-B complete):
- Generate LLM linking proposals and record them for review/audit without
  auto-applying mutations. Low risk, high signal.

**NO-GO** for auto-applying entity merges, supersessions, or forgetting via LLM
linking alone:
- Requires explicit authorization and policy gating (P4.3/P4.6) before any
  auto-apply. Do not implement auto-apply in this phase.

Proceed to P4-C (relationship persistence under explicit authorization) only
after demonstrating measurable benefit with zero safety/reliability regression.
