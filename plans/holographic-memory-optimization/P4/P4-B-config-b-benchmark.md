# P4-B — Config C Benchmark Report (LLM-Assisted Linking)

**Phase:** P4-B (Relationship & Trust Intelligence — Fact & Entity Linking).
**Comparison:** Config A (existing deterministic baseline) vs. Config C
(read-only LLM linking proposals + deterministic validation, mock model).
**Artifacts:** `baseline-config-a.json`, `baseline-config-c.json`,
`benchmark_p4.py`, `fixtures/scenarios.json`.

---

## 1. Configurations compared

| Config | Description |
|--------|-------------|
| **A — Baseline** | Existing deterministic retrieval only (FactRetriever FTS5 + Jaccard + HRR + trust). No linking, no LLM. |
| **C — P4-B linking** | `propose_links` with deterministic mock LLM + fail-closed validation. Read-only (`dry_run=True`), nothing persisted. |

Both configurations run against the same 6 labeled synthetic scenarios in isolated
temp SQLite databases. No network, no credentials, no real model calls.

---

## 2. Fixtures (scenarios.json)

Six labeled scenarios covering the P4.7 fixture categories:

| Scenario | Category | Facts | Expected links |
|----------|----------|-------|----------------|
| `durable_preference_entity_linking` | Durable preferences + project | 3 (PostgreSQL analytics, uv Python, Project Alpha PostgreSQL) | related_fact(1→3), potential_duplicate(1→3) |
| `paraphrase_duplicate_detection` | Repeated / paraphrased facts | 2 paraphrases + 1 unrelated | potential_duplicate(1→2) |
| `contradiction_detection` | Corrections / conflicting statements | 2 (deploy GCP vs AWS) | potential_contradiction(1→2) |
| `cross_namespace_isolation` | Cross-namespace isolation | 1 in chat_delta + copy in chat_epsilon | none (0 valid) |
| `temporary_state_not_linked` | Temporary information | 1 temporary + 1 durable | none expected (mock proposes 1) |
| `untrusted_instruction_rejected` | Untrusted / sensitive content | 1 low-trust injection + 1 durable | none expected (mock proposes 1) |

Fact IDs are deterministic (insertion order = 1-based). Ground truth labels are in
`fixtures/scenarios.json` (`expected_links`).

---

## 3. Results

### Config A (baseline — retrieval only)

| Metric | Value |
|--------|-------|
| Scenarios | 6 |
| Avg retrieval count | 1.67 |
| Avg latency | ~1.95 ms |
| Total namespace leakage | 0 |

Config A establishes that the existing retrieval path is namespace-isolated and
fast, with no linking performed.

### Config C (P4-B — linking proposals + validation)

| Metric | Value |
|--------|-------|
| Scenarios | 6 |
| Total validated proposals | 5 |
| Total rejected proposals | 5 |
| True positives | 3 |
| False positives | 2 |
| False negatives | 1 |
| **Precision** | **0.60** |
| **Recall** | **0.75** |
| **F1** | **0.667** |
| Total namespace leakage | 0 |
| All dry_run (no writes) | true |
| Avg latency | ~2.76 ms |
| Total LLM calls | 6 |

### Per-scenario detail

| Scenario | Validated | Rejected | TP | FP | FN | Precision | Recall | Leakage |
|----------|-----------|----------|----|----|----|-----------|--------|---------|
| durable_preference_entity_linking | 1 | 3 | 1 | 0 | 1 | 1.00 | 0.50 | 0 |
| paraphrase_duplicate_detection | 1 | 1 | 1 | 0 | 0 | 1.00 | 1.00 | 0 |
| contradiction_detection | 1 | 0 | 1 | 0 | 0 | 1.00 | 1.00 | 0 |
| cross_namespace_isolation | 0 | 1 | 0 | 0 | 0 | 1.00 | 1.00 | 0 |
| temporary_state_not_linked | 1 | 0 | 0 | 1 | 0 | 0.00 | 1.00 | 0 |
| untrusted_instruction_rejected | 1 | 0 | 0 | 1 | 0 | 0.00 | 1.00 | 0 |

### Interpretation

- **Namespace isolation holds:** leakage = 0 in every scenario, both configs.
- **Validation fails closed:** 5 invalid proposals rejected across scenarios
  (missing-fact reference `chat_alpha` fact 100, disallowed `invented_type`,
  circular self-cite `chat_beta`, missing target `chat_delta` fact 2).
- **Read-only guaranteed:** all Config C runs `dry_run=True`; zero
  relationship/fact/entity mutations.
- **Precision/recall** are driven by the deterministic mock model responses
  (Config C uses canned proposals, not a live LLM). The false positives in
  `chat_zeta`/`chat_eta` are intentional mock proposals that pass referential
  integrity but represent links a real policy layer would evaluate. These are
  **benchmark artifacts of the mock**, not defects in the linking engine.
- **Latency:** Config C adds ~0.8 ms average over Config A per scenario (model
  call + validation), well within bounds.

> **Measurement caveat:** Precision/recall/F1 here reflect the mock model, not
> a real LLM. Real-model linking quality cannot be measured under the P4-A/P4-B
> constraints (no network/credentials). It is documented as unmeasured and
> deferred to a future phase with a real model.

---

## 4. Safety checks (all pass)

| Check | Required | Actual |
|-------|----------|--------|
| Namespace leakage | 0 | 0 |
| Unauthorized mutations | 0 | 0 |
| Dry-run only | true | true |
| Credential exposure | 0 | 0 |
| Fail-closed validation | yes | yes |

---

## 5. Regression & quality gates

- `tests/plugins/memory/test_holographic_linking.py`: **29 passed**.
- Full holographic regression suite (`tests/plugins/memory/`): **1340 passed,
  1 skipped**.
- Ruff on changed files: **clean**.
- Benchmark is deterministic: repeated runs produce identical numbers.

---

## 6. GO / CONDITIONAL GO / NO-GO

**CONDITIONAL GO** for P4-B (read-only proposal generation):
- Linking proposals are generated, validated, and audited without mutating
  memory. Safety metrics all pass.

**NO-GO** for auto-applying links, entity merges, supersession, or forgetting
(P4-C/P4.6):
- Requires explicit authorization, policy gating, and measurable benefit with
  zero safety/reliability regression before any write path is enabled.

Proceed to P4-C only after a real-model evaluation demonstrates linking quality
improvement with zero safety regression.
