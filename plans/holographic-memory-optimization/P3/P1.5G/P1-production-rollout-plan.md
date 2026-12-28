# P1 Production Rollout Plan

**Phase:** P1 (Unified Memory Ingestion & Review)
**Status:** PLANNED — conditional rollout; LLM-assisted review NOT included
**Branch:** main @ 0788f0e2cc8
**Date:** 2026-12-28
**Environment:** Development only; no production changes in this document

---

## 1. Rollout Scope

**In scope (GO):**
- Deterministic P1.5 lint engine (`lint.py`): 8 read-only lint checks (duplicates, contradictions, stale facts, missing provenance, invalid evidence, trust/usefulness/anomalies, capacity pressure).
- Pruning plan generation (`plan_pruning()`): read-only plan; no mutations.
- `fact_store` actions `"lint"` and `"plan_pruning"`: read-only.
- `apply_pruning_plan()`: operator-only mutation path (`confirm=true` + gate enabled).

**Out of scope (NO-GO):**
- Nemotron 3.5 Super LLM-assisted memory review (`memory_review_enabled`). Remains `false`.
- Scheduled/automatic maintenance (`maintenance_scheduling_enabled`). Remains `false`.
- Automatic pruning, forgetting, demotion, or trust adjustment.

---

## 2. Feature Gates (Default = OFF)

| Config key | Default | Effect when false |
|------------|---------|-------------------|
| `memory_lint_enabled` | `false` | `lint_memory()` and `plan_pruning()` are no-ops |
| `memory_review_enabled` | `false` | LLM review proposals are not generated |
| `maintenance_scheduling_enabled` | `false` | No scheduled maintenance runs |

All P1.5 features are disabled by default. **No production behavior changes** unless an operator explicitly flips gates.

---

## 3. Staged Rollout

### Stage 1 — Opt-in deterministic lint (read-only)
- Operator sets `memory_lint_enabled=true` in `~/.hermes/config.yaml`.
- Run `fact_store(action="lint")` manually against isolated/test namespaces first.
- Verify findings are accurate and expected; no mutations occur.
- **Duration:** Minimum 1 week of operator validation in non-production namespaces.

### Stage 2 — Read-only pruning plan (no mutation)
- Operator runs `fact_store(action="plan_pruning")` to generate a pruning plan.
- Review the plan: which facts would be merged/archived/demoted/superseded/forgotten.
- Verify namespace isolation and protected-category exclusion (security/durable facts protected).
- **Duration:** Minimum 1 week of plan review.

### Stage 3 — Operator-gated apply (mutation)
- Operator calls `apply_pruning_plan(confirm=true)` against a single non-production namespace.
- Verify backup was taken via `backup.py` before apply.
- Verify only intended mutations occurred; no cross-namespace leakage.
- **Duration:** Minimum 2 weeks of gradual namespace expansion.

### Stage 4 — Broader enablement (optional)
- Only after Stages 1–3 succeed across multiple namespaces.
- LLM-assisted review remains `memory_review_enabled=false` (NO-GO).
- Scheduled maintenance remains `maintenance_scheduling_enabled=false`.

**Rollback at any stage:** Set `memory_lint_enabled=false`. Restore from `backup.py` snapshot if mutations were applied.

---

## 4. Operator Requirements

Before enabling any P1.5 feature in production:

1. **Backup verified:** `plugins/memory/holographic/backup.py` snapshot taken and restorable.
2. **Isolated validation:** Run lint/plan_pruning against a test namespace mirroring production shape.
3. **Namespace audit:** Confirm no cross-namespace reads or writes in lint output.
4. **Protected categories:** Confirm security/durable facts are excluded from pruning candidates.
5. **Rollback rehearsed:** Operator can restore from backup and disable the gate.

---

## 5. Rollback Plan

| Trigger | Action | Result |
|---------|--------|--------|
| Unexpected findings or mutations | Set `memory_lint_enabled=false` | All lint/pruning becomes no-op immediately |
| Data integrity concern | Restore `backup.py` snapshot | Pre-pruning state recovered |
| LLM review quality issue | Keep `memory_review_enabled=false` | No LLM review path active (NO-GO decision) |
| Schema concern | None needed | No schema migrations introduced in P1 |

---

## 6. Success Metrics (Post-Rollout)

- Zero cross-namespace leakage incidents.
- Zero unintended fact mutations (trust, content, status).
- Backup/restore verified at least once before any `apply_pruning_plan(confirm=true)`.
- Lint findings precision ≥ 0.75 (deterministic baseline) in production namespaces.
- Operator confirms plan accuracy before each apply.

---

## 7. Explicitly NOT Approved

- Enabling `memory_review_enabled=true` (Nemotron LLM review: NO-GO, precision 0.75 / recall 0.33).
- Enabling `maintenance_scheduling_enabled=true` (no scheduled/automatic maintenance).
- Automatic fact deletion, tombstoning, or trust adjustment without `confirm=true`.
- Any production database/config/schema changes in this rollout.

---

## 8. Sign-off Checklist

- [ ] Full holographic regression suite green (1508 passed / 1 skipped / 0 failed)
- [ ] Ruff clean on all changed files
- [ ] `git diff --check` clean
- [ ] Feature gates default OFF
- [ ] `backup.py` tested and restorable
- [ ] Operator runbook documented (this plan)
- [ ] Rollback procedure defined (disable gate + restore backup)

**No commit, push, deploy, or restart is part of this plan.** These are separate operational decisions to be made by the operator after reviewing this plan.
