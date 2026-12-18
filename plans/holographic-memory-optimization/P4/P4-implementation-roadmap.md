# P4 — Implementation Roadmap (Holographic Memory LLM Knowledge Graph)

**Status:** Architecture / planning only. No production changes.
**Goal:** Evolve Holographic Memory into an intelligent knowledge management system that reuses and connects existing facts before creating new ones, using LLM reasoning gated by deterministic validation and explicit authorization.
**Guiding principle:** LLM proposes → deterministic validation → policy approval → atomic SQLite execution → audit logging. Model output is never executable.

---

## 1. Build on P3 (Do Not Reopen)

P3 is complete and validated. Preserve all P3 behavior:

| P3 item | Status | Roadmap requirement |
|---|---|---|
| P3.2 temporary-state rejection (`_RE_TEMPORARY_STATE`, `rejection_reason` → `"temporary_state"`) | GO, implemented | Preserved; capture.py unchanged by P4 |
| P3.3 trust calibration | NO-GO, NOT implemented | `store.py` trust init stays `default_trust`; no trust rework |
| P3.4 durable present-tense extraction (`currently`/`now`/`still` + `use`/`prefer`/`using`) | GO, implemented | Preserved; capture.py unchanged by P4 |
| P3.5 final validation | GO, complete | Full suite 1311 passed/1 skipped; Ruff clean |

P4 does NOT modify `capture.py`, `store.py` trust initialization, or `consolidation.py` unless a P4.7 benchmark justifies a narrow, additive change.

---

## 2. Feature Roadmap & Decisions

### Phase A — Foundation (read-only, zero production risk)

| Step | Work | Decision |
|---|---|---|
| A1 | Add P4 benchmark fixtures (isolated SQLite, labeled corpus, 7 categories) | GO |
| A2 | Implement P4.7 benchmark harness (measure A–E configs) | GO |
| A3 | Baseline run: existing deterministic capture/consolidation/retrieval | GO |

### Phase B — Relationship-Aware Retrieval (read-only expansion)

| Step | Work | Decision |
|---|---|---|
| B1 | Add bounded graph-expansion stage after `FactRetriever.search` (reuse `relationships.traverse`) | CONDITIONAL GO |
| B2 | Evidence validation + trust-aware reranking + context-budget dedup | CONDITIONAL GO |
| B3 | Benchmark E vs A; enable only if multi-hop Recall@5/MRR@10 improve with no precision regression; default OFF | CONDITIONAL GO |

### Phase C — LLM Fact & Entity Linking (proposals first)

| Step | Work | Decision |
|---|---|---|
| C1 | Read-only LLM linking proposals (P4.2), audit-recorded, not applied | CONDITIONAL GO |
| C2 | Deterministic validation (namespace, firewall, referential integrity, idempotency) | CONDITIONAL GO |
| C3 | Benchmark C vs A; linking precision/recall measured | CONDITIONAL GO |

### Phase D — LLM Memory Cleanup (authorization-gated)

| Step | Work | Decision |
|---|---|---|
| D1 | Read-only cleanup analysis + flag-for-verification (autonomous, no writes) | CONDITIONAL GO |
| D2 | Low-risk relationship adds under explicit allowlist + opt-in policy, `--apply` only | CONDITIONAL GO |
| D3 | High-risk (supersede/forget/merge) queued for explicit authorization; agent cannot self-approve | NO-GO for auto-apply |
| D4 | Benchmark D vs A; duplicate reduction without false merges | CONDITIONAL GO |

### Phase E — Autonomous Maintenance Orchestration

| Step | Work | Decision |
|---|---|---|
| E1 | Reuse `maintenance.py`: dry-run default, `fcntl.flock` lock, backup-before-write, exit codes | CONDITIONAL GO |
| E2 | Manual invocation via CLI; scheduled execution optional, NOT enabled by default | CONDITIONAL GO |
| E3 | Per-run caps, idempotency, transactional rollback, post-change retrieval re-evaluation | CONDITIONAL GO |
| E4 | Benchmark reliability (idempotency, rollback, lock contention) | CONDITIONAL GO |

### Phase F — Evidence-Based Trust (P4.5B, gated)

| Step | Work | Decision |
|---|---|---|
| F1 | Document six trust concepts (no code change) | GO |
| F2 | Only if P4.7 shows ranking benefit: bounded, offline-evaluated trust adjustments preserving `default_trust`, [0,1] clamping, no circular amplification | CONDITIONAL GO (benchmark-gated) |

---

## 3. Decision Summary (GO / CONDITIONAL GO / NO-GO)

| Feature | Decision | Conditions |
|---|---|---|
| Benchmark fixtures + harness (A) | GO | No production risk; isolated fixtures |
| Relationship-aware retrieval (B) | CONDITIONAL GO | Read-only, default OFF, bounds enforced, multi-hop metrics improve |
| LLM fact/entity linking — proposals (C) | CONDITIONAL GO | Read-only, audit recorded, deterministic validation |
| LLM cleanup — read-only + flagging (D1) | CONDITIONAL GO | No writes, autonomous analysis OK |
| LLM cleanup — low-risk auto-apply (D2) | CONDITIONAL GO | `--apply` only, explicit allowlist, opt-in policy |
| LLM cleanup — high-risk auto-apply (D3) | NO-GO | Requires explicit authorization; agent cannot self-approve |
| Autonomous maintenance orchestration (E) | CONDITIONAL GO | `dry_run` default, manual first, scheduled off by default, caps + rollback |
| Evidence-based trust adjustments (F) | CONDITIONAL GO | Benchmark-gated; preserve `default_trust`, [0,1], no circular amplification |

---

## 4. Integration Points (No New Dependencies)

All P4 work reuses existing Hermes infrastructure:

- `plugins/memory/holographic/store.py` — `add_fact`, `supersede_fact`, `remove_fact`, `record_feedback`, `search_facts`, `list_facts`, `get_history`, relationship primitives, `transaction()`.
- `plugins/memory/holographic/retrieval.py` — `FactRetriever.search` (FTS5 + Jaccard + HRR + trust).
- `plugins/memory/holographic/relationships.py` — `upsert_relationship`, `list_relationships`, `traverse` (bounded BFS), `RelationshipEdge`, `TraversalLimits`.
- `plugins/memory/holographic/consolidation.py` — `classify_and_apply` (token overlap + fuzzy n-gram).
- `plugins/memory/holographic/capture.py` — `extract_candidates`, `candidates_from_json`, `rejection_reason`, `eligible_for_hybrid`, `FactCandidate`.
- `plugins/memory/holographic/__init__.py` — `HolographicMemoryProvider`, `sync_turn`, `_run_hybrid_capture` (uses `call_llm(task="memory_capture")`), `_apply_candidates`.
- `plugins/memory/holographic/maintenance.py` — dry-run contract, `fcntl.flock` lock, backup-before-write, exit codes.
- `plugins/memory/holographic/diagnostics.py` / `telemetry.py` — diagnostics and content-free telemetry.
- `agent/auxiliary_client.py` — `call_llm(task=...)` with timeout/temperature.
- `hermes_constants.get_hermes_home()` / `display_hermes_home()` — profile-safe paths.
- `scope.RetrievalScope` / `MaintenanceScope` — namespace authorization.

**No new dependencies.** No SQLAlchemy, Alembic, or separate agent framework. No new vector database. No schema migration (additive-only if any new column is ever justified).

---

## 5. Risk & Rollback

| Risk | Mitigation |
|---|---|
| Memory corruption from LLM output | All writes through typed, validated, namespace-scoped primitives; LLM = untrusted proposal only |
| Namespace leakage | Every operation requires `namespace` or `RetrievalScope`/`MaintenanceScope`; `None` rejected |
| Unauthorized high-risk mutation | Supersede/forget/merge require explicit authorization; agent cannot self-approve |
| Partial mutation on failure | Single `store.transaction()` per batch; roll back entire batch |
| History reactivation after restore | Tombstones in `forgotten_facts` keyed by `(content_hash, namespace)` |
| Unbounded scan / latency | Per-run caps on facts, groups, model calls, tokens, deadline |
| Credentials to LLM | Redact via `_fact_problem`/`redact_secret_shapes` before prompt |
| Concurrency | `fcntl.flock(LOCK_EX | LOCK_NB)` maintenance lock; fail-fast |
| Rollback | Backup-before-write (`create_backup` + `verify_backup`); abort on failure |

**Rollback plan:** Every maintenance/write batch is preceded by a verified backup. On failure, restore the backup. All P4 features default to OFF or `dry_run`, so a problematic feature can be disabled by config without a code rollback.

---

## 6. Acceptance Criteria (Before Any P4 Feature Is Enabled)

- [ ] P3 behavior fully preserved: capture.py, store.py trust init, consolidation.py unchanged (unless P4.7 justifies a narrow additive change).
- [ ] All benchmarks run on isolated temporary SQLite databases (never `~/.hermes`).
- [ ] Safety metrics = 0 for every configuration: namespace leakage, unauthorized mutations, credential exposure.
- [ ] Reliability verified: idempotency, transaction rollback, lock fail-fast.
- [ ] Each feature demonstrates measurable benefit on its target metric with no regression.
- [ ] Ruff clean on all changed files.
- [ ] Full Holographic regression suite passes (excluding documented unrelated failures).
- [ ] Each opt-in feature defaults to OFF / `dry_run`.
- [ ] `P4.7-benchmark-results.json` records per-config metrics and GO/CONDITIONAL GO/NO-GO decisions.

---

## 7. Order of Work (Recommended)

1. **P4.1** (done) — architecture audit.
2. **P4.2–P4.6** (done) — feature designs.
3. **P4.7** (done) — benchmark plan.
4. Implement Phase A (fixtures + harness + baseline).
5. Implement Phase B (relationship-aware retrieval), benchmark, gate on metrics.
6. Implement Phase C (linking proposals), benchmark, gate.
7. Implement Phase D (cleanup, authorization-gated), benchmark, gate.
8. Implement Phase E (maintenance orchestration), benchmark reliability.
9. Implement Phase F (trust) ONLY if P4.7 justifies it.
10. Write `P4-implementation-roadmap.md` (this document) and per-phase `P4.x-*.md` deliverables.

Stop before implementation of any production change until the corresponding benchmark gate is passed.
