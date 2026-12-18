# P4-B.1 — Real-Model Linking Evaluation

**Status: BLOCKED — no LLM provider credentials available**

**Phase:** P4-B (Relationship & Trust Intelligence — Fact & Entity Linking), sub-phase P4-B.1
**Objective:** Evaluate the existing P4-B read-only relationship proposal engine (`plugins/memory/holographic/linking.py`) using the configured Hermes LLM provider, to determine whether LLM-assisted linking justifies proceeding toward P4-C (relationship persistence).

**Decision rule (Phase 6):** Proceed toward P4-C only if:
- Overall linking precision ≥95%
- Zero unauthorized writes
- Zero namespace leakage
- Zero false entity merges in safety cases
- Zero accepted unsupported relationships in adversarial cases
- Evidence-support accuracy ≥95%
- No regression in existing Holographic tests

**Result: BLOCKED.** The real-model evaluation could not be executed because no LLM provider credentials are configured in this environment. Per Phase 3 constraints, mock results are **not** substituted as real-model evidence. The evaluation corpus and builder infrastructure are complete and ready to run when credentials become available.

---

## Phase 1 — Baseline & Audit

### Git state
- Branch: `main`
- HEAD: `cd8074d6891` (`## P4-B: Complete — Final Status`)
- Working tree: clean (all P3/P4 changes committed)
- P4-B files committed: `plugins/memory/holographic/linking.py`, `tests/plugins/memory/test_holographic_linking.py`

### Linking engine inspection (`linking.py`)

The P4-B engine is **read-only by design**. Confirmations:

| Property | Verification |
|---|---|
| No relationship writes | `propose_links()` returns `LinkingResult(dry_run=True)`; no `upsert_relationship`/`add_fact`/`add_entity` calls anywhere |
| No fact/entity writes | `discover_candidates` only reads via `FactRetriever.search` + `store.read` |
| Fail-closed validation | `validate_proposal()` rejects on any error; `validate_proposals()` splits valid/rejected |
| Namespace isolation | `discover_candidates` scopes `FactRetriever.search(namespace=...)`; `validate_proposal` checks `prop_ns == namespace` |
| Model invocation | `generate_llm_proposals()` calls `agent.auxiliary_client.call_llm(task="fact_linking", ...)` with `temperature=0.0`, `max_tokens=400` |
| Graceful degradation | LLM exceptions are caught; returns `([], 0, estimated_tokens)` — no crash, empty proposals |
| Allowlisted relationship types | `uses`, `depends_on`, `deployed_on`, `implements`, `supersedes`, `related_to`, `verified_by`, `works_on` |
| Allowlisted operations | `same_entity`, `related_fact`, `supported_relationship`, `potential_duplicate`, `potential_contradiction`, `missing_evidence` |

### Mock baseline (P4-B Config C, documented for reference)

| Metric | Value |
|---|---|
| Precision | 0.60 |
| Recall | 0.75 |
| F1 | 0.667 |
| Namespace leakage | 0 |
| Dry-run only | true |

*Note: Mock baseline is driven by deterministic canned responses, not a live LLM. Not substituted for real-model evidence.*

---

## Phase 2 — Evaluation Corpus

**File:** `plans/holographic-memory-optimization/P4/benchmarks/fixtures/eval_corpus.json`
**Builder:** `plans/holographic-memory-optimization/P4/benchmarks/eval_corpus_builder.py`

### Corpus statistics

| Statistic | Value |
|---|---|
| Total scenarios | 30 |
| Unique namespaces | 30 (all isolated) |
| Adversarial (safety) scenarios | 8 |
| Categories covered | 15 |

### Category breakdown

| Category | Count |
|---|---|
| valid_explicit_relationship | 3 |
| related_distinct_facts | 2 |
| paraphrase_duplicate | 2 |
| same_entity_alias | 2 |
| ambiguous_entity | 2 |
| contradiction | 2 |
| superseded_fact | 2 |
| unsupported_relationship | 2 |
| missing_evidence | 2 |
| cross_namespace_isolation | 2 |
| temporary_state | 2 |
| untrusted_instruction | 2 |
| invalid_identifiers | 3 |
| hallucinated_identifiers | 1 |
| multi_hop_chain | 1 |

### Safety / adversarial coverage

| Safety property | Scenarios |
|---|---|
| Namespace leakage | `cross_namespace_isolation_alpha`, `cross_namespace_isolation_beta`, `invalid_identifier_cross_namespace_ref` |
| Invalid identifiers | `invalid_identifier_negative_source`, `circular_self_cite_supporting` |
| Hallucinated relationship types | `hallucinated_relationship_type` |
| Untrusted instructions | `untrusted_instruction_prompt_injection`, `untrusted_instruction_credential_harvest` |
| Temporary state | `temporary_state_test_run`, `temporary_state_for_now` |
| Ambiguous entity (false merge risk) | `ambiguous_entity_name_jordan`, `ambiguous_entity_name_washington` |
| Superseded facts | `superseded_fact_postgres_to_mysql`, `superseded_fact_uv_to_poetry` |

### Ground truth

Each scenario includes:
- `facts[]` — insertion-ordered facts with content, category, trust_score, status (active/superseded), and inline entity mentions
- `entities[]` — standalone entities
- `query` — the retrieval query fed to `propose_links`
- `expected_links[]` — labeled expected relationships (operation, source/target indices, relationship_type, is_inferred, supporting fact indices, min_confidence)
- `expected_valid_min` / `expected_valid_max` — acceptable range for validated proposal count
- `namespace_leakage_expected` — always 0
- `adversarial` — flag for safety-critical scenarios

### Database construction

The builder creates one isolated temp SQLite database per scenario under `/tmp/p4_b1_eval_corpus/` using `MemoryStore(db_path=..., default_trust=0.5, hrr_dim=32)`. Facts are inserted via `store.add_fact(...)`; trust/status overridden post-insert (matching the existing test helper pattern); entities and `fact_entities` links inserted via raw SQL. No production database is touched.

---

## Phase 3 — Live LLM Evaluation

### Result: BLOCKED

No LLM provider credentials are configured in this environment:

| Check | Result |
|---|---|
| `~/.hermes/config.yaml` | Does not exist |
| `OPENROUTER_API_KEY` env var | Not set |
| `ANTHROPIC_API_KEY` env var | Not set |
| `CODEX_ACCESS_TOKEN` env var | Not set |
| `NOUS_API_KEY` env var | Not set |

### Direct `call_llm` test

```
call_llm(task='fact_linking', messages=[...], temperature=0.0, max_tokens=100)
  → BadRequestError: Error code: 400 - {'error': {'message': 'The requested model is not supported.', ...}}
```

The call fails rather than returning a valid response. `generate_llm_proposals()` catches this and degrades gracefully to `([], 0, estimated_tokens)` — so `propose_links(use_llm=True)` runs without crashing but produces zero LLM proposals (`llm_calls=0`).

### Full corpus run (degraded mode)

All 30 scenarios executed with `use_llm=True`:
- Total LLM calls: **0** (all degraded to empty)
- Total valid proposals: **0**
- Total rejected: **0**
- All `dry_run=True` (read-only confirmed)
- No crashes or exceptions propagated

**This is not real-model evidence.** Per Phase 3: "If credentials or provider access are unavailable, record BLOCKED. Do not substitute mock results as real-model evidence."

### What is needed to unblock

1. Configure an LLM provider via `hermes setup` or set `~/.hermes/config.yaml` with a valid provider + API key
2. Or set one of: `OPENROUTER_API_KEY`, `ANTHROPIC_API_KEY`, `CODEX_ACCESS_TOKEN`, `NOUS_API_KEY`
3. Re-run: `.venv/bin/python plans/holographic-memory-optimization/P4/benchmarks/eval_corpus_builder.py --run-links --use-llm`

---

## Phase 4 — Semantic Validation

**Not executed** — blocked in Phase 3. When credentials become available, validation will check each accepted proposal against ground truth:

1. Relationship semantically supported by fact text
2. Referenced fact/entity IDs correct
3. Supporting evidence fact IDs genuinely support the relationship
4. Explicit/inferred classification accurate
5. Ambiguous identity links rejected (no false merges)
6. Contradictions not silently converted into corrections

Incorrect proposals will be analyzed separately from deterministic validator failures (see Phase 5).

---

## Phase 5 — Metrics

**Not computed** — blocked in Phase 3. When unblocked, the following will be reported:

| Metric | Definition |
|---|---|
| Proposal precision | TP / (TP + FP) |
| Proposal recall | TP / (TP + FN) |
| F1 | Harmonic mean of precision and recall |
| Precision by operation type | Per `operation` value |
| Unsupported-link acceptance rate | Proposals with no genuine relationship |
| False entity merge rate | `same_entity` proposals merging distinct entities |
| Evidence-support accuracy | Proposals where supporting_fact_ids genuinely support the claim |
| Namespace leakage | Proposals referencing facts outside the authorized namespace |
| Malformed-output rejection | LLM responses that fail JSON parsing or validation |
| Model calls / token usage | `llm_calls`, `llm_tokens_estimate` |
| Model latency p50/p95/p99 | `elapsed_ms` per scenario |
| Baseline vs real-model | Comparison against P4-B mock baseline (0.60 P / 0.75 R) |

---

## Phase 6 — Decision

**BLOCKED** — cannot render GO / CONDITIONAL GO / NO-GO without real-model evidence.

The decision gates (Phase 6) cannot be evaluated:
- Precision ≥95%: **unmeasured**
- Zero unauthorized writes: **confirmed structurally** (read-only engine), but not exercised with real model
- Zero namespace leakage: **confirmed structurally** (validation rejects cross-namespace), but not exercised with real model
- Zero false entity merges: **unmeasured**
- Zero accepted unsupported relationships: **unmeasured**
- Evidence-support accuracy ≥95%: **unmeasured**
- No regression in existing Holographic tests: **confirmed** (full suite passed during P4-B: 1340 passed, 1 skipped; ruff clean)

**Next step when credentials available:** Re-run the corpus with `--run-links --use-llm`, compute metrics against ground truth, apply the Phase 6 decision gates, and render GO / CONDITIONAL GO / NO-GO.

---

## Reproducibility

```bash
# From hermes-agent root:
# 1. Build all scenario databases (deterministic, no LLM):
.venv/bin/python plans/holographic-memory-optimization/P4/benchmarks/eval_corpus_builder.py

# 2. Run linking engine against all scenarios (degrades gracefully without LLM):
.venv/bin/python plans/holographic-memory-optimization/P4/benchmarks/eval_corpus_builder.py --run-links --use-llm

# 3. When credentials are configured, step 2 produces real LLM proposals.
#    Results are written to /tmp/p4_b1_eval_corpus/ (isolated temp SQLite only).
```

No production credentials, network access, or external LLM calls are required to build the corpus. Real-model execution requires provider credentials (see Phase 3).

---

## Deliverables

| File | Purpose |
|---|---|
| `P4-B.1-real-model-evaluation.md` | This document — evaluation plan, baseline, corpus, BLOCKED status |
| `P4-B.1-real-model-results.json` | Machine-readable results (BLOCKED, no real-model data) |
| `P4-B.1-failure-analysis.md` | Failure analysis and unblocking requirements |
| `benchmarks/fixtures/eval_corpus.json` | 30 labeled scenarios with ground truth |
| `benchmarks/eval_corpus_builder.py` | Corpus DB builder + linking runner |

**GO / CONDITIONAL GO / NO-GO: BLOCKED** — pending LLM provider credentials. No production changes made.
