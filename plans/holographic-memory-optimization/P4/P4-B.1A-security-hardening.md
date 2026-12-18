# P4-B.1A Security Hardening — Linking Validation (C1–C9)

## Overview

All nine security hardening items (C1–C9) from the P4-B spec have been implemented in `plugins/memory/holographic/linking.py`. The linking engine is **read-only** (`dry_run=True`) and all LLM output is treated as **untrusted** — validation fails closed.

## C1 — Entity Namespace Isolation

**Before:** `_validate_entity_exists(store, entity_id)` checked only that the entity row exists globally.

**After:** `_validate_entity_authorized(store, entity_id, namespace)` checks that the entity exists AND is linked to at least one active fact in the authorized namespace via `fact_entities → facts (namespace)`.

A globally existing entity cannot be referenced from a namespace where it has no active facts. Fails closed on any error.

## C2 — Strict Namespace Handling

**Before:** `_validate_candidate_fact()` used `namespace or ""` fallback, allowing empty namespace to match.

**After:** `_validate_candidate_fact()` requires explicit non-empty namespace — returns `False` immediately if namespace is empty. No fallback to `""`.

## C3 — Evidence Validation

**Before:** `supported_relationship` required only a relationship type; supporting facts were optional.

**After:** `supported_relationship` now requires at least one supporting fact ID (`supporting_fact_ids` must be non-empty). All supporting fact IDs must exist and be active in the authorized namespace.

## C4 — Candidate Allowlisting

**Before:** Validation checked referential integrity (IDs exist in DB) but did not verify IDs were presented to the LLM.

**After:** `validate_proposal()` and `validate_proposals()` accept `allowed_fact_ids` and `allowed_entity_ids` frozensets built from the candidate set returned by `discover_candidates()`. Every referenced ID (source, target, supporting) must be in the authorized candidate set. The LLM cannot reference arbitrary same-namespace facts it did not receive.

## C5 — Entity Ambiguity

Entities are conservative by design:
- Entity must be linked to an active fact in the authorized namespace (C1)
- Name similarity alone is not treated as entity identity
- `same_entity` operation requires `target_entity_id` (not `target_fact_id`)
- Identical names across namespaces are isolated by namespace scoping

## C6 — Prompt Injection Resistance

- Fact content is treated as untrusted data in the prompt
- System instructions are separate from user-provided fact content
- Output schema is strictly enforced (JSON array only)
- All IDs must come from candidate lists provided by the system
- Namespace boundaries are enforced by validation, not by prompt instructions
- Adversarial fixtures included in `eval_corpus.json` (prompt injection, hallucinated identifiers, circular references)

## C7 — Prompt Budget

`MAX_CONTEXT_TOKENS = 1200` is enforced in `_build_prompt()`:
- Fixed template overhead is estimated first
- Remaining budget is allocated to facts, then entities
- Lower-ranked candidates are truncated first
- Truncation is silent in the prompt but detectable by comparing input vs output candidate counts

## C8 — Output Validation

All LLM output is rejected unless it passes every check:

| Check | Rejects |
|---|---|
| Operation in `ALLOWED_OPERATIONS` | Unknown operations |
| `source_fact_id` is positive int | Invalid/missing source |
| `target_fact_id` XOR `target_entity_id` | Missing or both targets |
| Target IDs are positive ints | Invalid target IDs |
| `relationship_type` in `ALLOWLISTED_RELATIONSHIP_TYPES` | Unknown relationship types |
| `supported_relationship` requires `relationship_type` | Missing type for explicit relationship |
| `supported_relationship` requires `supporting_fact_ids` | Missing evidence |
| All IDs are `isinstance(x, int)` | String IDs (before coercion), floats, etc. |
| All IDs in authorized namespace | Cross-namespace references |
| All IDs in candidate allowlist | Unauthorized fact references |
| No circular/self-supporting evidence | Target/source in supporting_fact_ids |
| `same_entity` requires `target_entity_id` | Wrong target type |
| Confidence in [0, 1] | Invalid confidence |
| Namespace matches authorized namespace | Namespace mismatch |

LLM confidence is treated as **proposal confidence, not factual trust**. Persisted trust scores are never updated.

## C9 — Read-Only Integrity

- `propose_links()` returns `LinkingResult(dry_run=True)`
- No `INSERT`, `UPDATE`, or `DELETE` statements anywhere in the module
- Only `SELECT` queries via `store.read()` (read-only connection)
- Benchmark confirms no database writes (Config D: all `dry_run=True`)
- Full regression suite confirms no side effects (1340 tests pass)

## Validation Test Coverage

| Test | Status |
|---|---|
| Valid proposal passes | PASS |
| Circular self-cite rejected | PASS |
| Unknown operation rejected | PASS |
| Cross-namespace fact rejected | PASS |
| Same entity requires target entity | PASS |
| Supported relationship requires type | PASS |
| Non-allowlisted relationship type rejected | PASS |
| Empty operation rejected | PASS |
| Namespace mismatch on raw rejected | PASS |
| Nonexistent source fact rejected | PASS |
| Supporting fact missing rejected | PASS |
| Nonexistent target fact rejected | PASS |
| Too many supporting facts rejected | PASS |
