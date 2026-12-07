# Holographic v2 Storage Integrity Implementation Plan

This plan updates the ordering for future work. It does not authorize or implement production migrations or the hierarchical context compiler.

## Completed foundation work

### P0.2A — Centralized storage policy (complete)

- `storage_policy.py` is authoritative for atomic-fact validation: 8,192
  Python characters and 32,768 UTF-8 bytes after outer-whitespace trimming.
- Add, update, supersede, capture, consolidation, batch ingestion, and provider
  tool writes reject invalid or oversized content explicitly. No accepted
  content is shortened to satisfy this policy.
- The former destructive 200-character capture/canonicalization ceiling is
  removed. The 2,000-character fuzzy-comparison evidence bound remains a
  classification-only limit and does not alter persisted content.

### P0.2C — Content and derived-index consistency (complete)

- `MemoryStore.update_fact()` now names one validated normalized value and
  passes that exact value to SQLite (and therefore FTS5), entity extraction,
  and HRR encoding.
- Consolidation, batch ingestion, and automatic capture plan and persist from
  the same normalized candidate value. Add and supersede already use the
  centralized value for persistence, entities, and HRR.
- Legacy canonical extraction no longer treats dots inside paths, filenames,
  hostnames, versions, or configuration values as sentence terminators.
- Rejected oversized and provider-firewall-unsafe add/update attempts are
  regression-tested against snapshots of facts, FTS5, entities and links,
  HRR vectors/banks, provenance, and tombstones.
- Boundary coverage scans unsafe content through character 8,192. Regression
  coverage includes Unicode, outer whitespace, multiline facts, EVM
  addresses, paths, commands, long hybrid candidates, namespace isolation,
  provenance, and the NumPy-enabled and FTS-only storage modes.

### P0.2D — Scoped full-content fact retrieval (complete)

- `fact_store get` returns one active fact's exact stored content, character
  length, explicit non-truncation status, category, tags, linked entities,
  trust score, active status, and sanitized timestamps.
- The store detail query requires an explicit namespace and uses SELECT-only
  access. It does not update retrieval counts, trust, timestamps, telemetry,
  or any other database state.
- Provider authorization checks the caller's namespace first. Shared fallback
  requires both shared-memory enablement and a category allowlist match.
  Missing, cross-namespace, superseded, forgotten, unauthorized shared, and
  firewall-unsafe legacy rows return the same unavailable response.
- Superseded facts remain available only through `history`; existing list and
  search response behavior is unchanged.
- Regression coverage includes the full 8,192-character boundary, Unicode,
  multiline content, exact EVM/path/command values, missing IDs, shared-memory
  gates, unsafe legacy content, supersession/history, tombstones, malformed
  legacy timestamps, fail-closed identity resolution, and read-only snapshots.

### P0.2E — Storage reliability checkpoint (validated, gate failed)

- The centralized write policy, removal of destructive content limits,
  content/FTS5/entity/HRR consistency, rejected-write atomicity, 8,192-character
  boundary, scoped `get`, and temporary health/retrieval smoke criteria pass.
- NumPy 2.4.4 was verified in an approved isolated `/tmp` environment. The
  focused NumPy storage matrix passed 87 tests with no skips.
- The overall checkpoint remains **FAIL**: the complete no-NumPy suite has
  four dependency-mode bank expectation failures plus 34 skips, and the
  complete NumPy suite has one 1,000-fact HRR performance timeout. Skips are
  not counted as passes.
- Ruff improved from 55 pre-P0.2 scoped findings to 49 current findings; every
  P0.2-changed Python file passes. Existing unrelated findings remain untouched.
- Full evidence and machine-readable results are in
  `P0.2E-validation-report.md` and `P0.2E-validation-results.json`.

Before treating the storage checkpoint as green, make dependency-mode tests
explicit and resolve or reframe the NumPy 1,000-fact performance gate. These
are validation/test-performance tasks, not authorization to implement pruning,
resource storage, or hierarchical context compilation.

### P0.2F — Regression and HRR performance remediation (complete)

- The four no-NumPy failures were confirmed as NumPy-only bank tests running
  against the documented FTS5-only degraded mode. They now use the existing
  `numpy_enabled` fixture instead of requiring bank rows that cannot exist.
- The 1,000-fact recall performance test now constructs its bulk fixture under
  `transaction()` and `defer_bank_rebuilds()`. Production retrieval behavior
  and the existing p95 ceiling are unchanged.
- Identical pre-P0.2/current benchmarks show the same rebuild counts and
  quadratic vector-processing counts. The timeout was repeated full-bank
  reconstruction during fixture setup, amplified by parallel-suite contention,
  rather than a new P0.2 algorithmic regression.
- Deferred benchmarks rebuild once and process N vectors: 100, 500, 1,000 and
  5,000 facts all preserve exact bank counts and dimensions. Exact incremental
  aggregation is deferred because the current phase-only bank representation
  discards the complex-sum magnitude required for lossless updates.
- The reliability gate is now green: no-NumPy completed with 1,053 passes and
  38 justified NumPy-dependent skips; NumPy completed with 1,091 passes and no
  skips or failures. No timeout was increased and no production code changed.
- Evidence: `P0.2F-remediation-report.md` and `P0.2F-benchmark.json`.

P0.2E remains an accurate historical failed checkpoint; P0.2F resolves its
two blockers. This does not authorize resource storage, pruning, a new HRR bank
representation, schema migration, or hierarchical context compilation.

Outstanding work remains below. In particular, P0.2 does not add hashes,
resource storage, automatic splitting, pruning, or context compilation.

## Required phase order

### P1 — Storage integrity contract

- Define distinct constants/configuration for capture-source, resource, recall,
  list/search preview, and detail limits. The atomic-fact limit is complete.
- Extend explicit oversized diagnostics beyond the current typed rejection and
  batch/preview reports where operator visibility is still absent.
- Add exact length and SHA-256 integrity helpers and extend round-trip tests through backup/restore.
- Preserve the completed content/FTS5/entity/HRR consistency contract in every
  future write path.
- Acceptance gate: all integrity criteria in `P0.1-storage-truncation-audit.md` pass without a schema migration.

### P2 — Canonicalization separation

- Preserve original accepted content exactly.
- Introduce a versioned canonical form used only for deduplication/search comparison; never replace source content with it.
- Specify Unicode normalization (recommend NFC for canonical keys), whitespace handling, case folding, punctuation, and exact-value token protection.
- Store/provide provenance connecting original content, canonical key/version, and capture source.
- Re-evaluate fuzzy N-gram's 2,000-character evidence cap and eight-candidate consolidation window with explicit degraded-match diagnostics.
- Acceptance gate: equivalent prose can deduplicate without altering addresses, paths, commands, JSON, Unicode, or multiline source.

### P3 — Lossless oversized handling

- Design and separately approve migrations for resource and reference tables.
- Implement transactional semantic splitting for genuinely independent facts.
- Implement SQLite-backed resource storage for non-atomic documents, including byte length, SHA-256, media type, provenance, and FTS5 indexing.
- Extend the existing `fact_store get` contract with resource chunk retrieval
  before changing list/search output.
- Add backup, restore, namespace isolation, tombstone, viewer, and corruption tests for new tables.
- Acceptance gate: a failed split/resource write rolls back completely; successful writes reassemble byte-for-byte.

### P4 — Non-destructive memory pruning

- Run only after integrity and canonicalization are reliable.
- Define pruning as context eligibility/ranking, not database deletion or automatic merge.
- Exclude superseded and unsafe content, suppress repeated revisions, group likely duplicates as review suggestions, and enforce namespace/category/trust/time budgets.
- Produce explainable decisions (`included`, `deferred`, `withheld`, reason, score) and retain every stored fact/resource.
- Add operator review for deletion/merge candidates; no automatic fact deletion or merging.
- Acceptance gate: pruning is deterministic, bounded, auditable, and cannot mutate stored content.

### P5 — Hierarchical context compilation

- Begin only after P1–P4 acceptance gates pass.
- Compile from pruned, integrity-verified facts and resource references.
- Preserve stable fact/resource IDs, hashes, provenance, and a detail retrieval route in compiled context.
- Budget by tokenizer-aware units when available, with the current local approximation as a conservative fallback.
- Never compile a partial exact-value token; use a complete atomic claim or reference.

## Rollout and migration controls

- Take a validated native SQLite backup before any future migration.
- Use one transactional schema-version step per migration and validate fact/source/FTS row counts plus content hashes before commit.
- Provide a read-only preflight report with oversized rows, canonical collisions, invalid hashes, and proposed splits/resources.
- Do not migrate, delete, merge, restart the gateway, or push from this phase.
- Roll out tool detail first, then preview behavior, then higher capture/resource limits.

## Test matrix required before implementation completion

| Path | Long | Unicode | JSON | Multiline | Exact values | Namespace | Backup/restore |
|---|---:|---:|---:|---:|---:|---:|---:|
| Direct store insert/update/supersede | yes | yes | yes | yes | yes | yes | yes |
| Rule/hybrid capture | yes | yes | yes | yes | yes | yes | n/a |
| Batch/import | yes | yes | yes | yes | yes | yes | yes |
| FTS5 + HRR retrieval | yes | yes | yes | yes | yes | yes | after restore |
| Tool list/search/detail | preview/full | yes | yes | yes | yes | yes | n/a |
| Viewer list/detail/resource | preview/full | yes | yes | yes | yes | yes | n/a |
| Recall/pruning/compiler | reference-safe | yes | yes | yes | whole token | yes | n/a |

