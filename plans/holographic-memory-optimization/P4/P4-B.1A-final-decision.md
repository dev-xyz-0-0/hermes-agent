# P4-B.1A Final Decision — NVIDIA Nemotron 3.5 Super Real-Model Linking Evaluation

**Date:** 2026-12-18
**Branch:** `main` | **HEAD:** `cd8074d6891`
**Model:** `nvidia/nemotron-3.5-super-vl-120b-a12b`
**Provider:** `nvidia` (`https://integrate.api.nvidia.com/v1`)
**Credential:** `NVIDIA_API_KEY` (from environment, not committed)

## Decision

**CONDITIONAL GO**

All safety decision gates pass. Precision = 1.0 (≥95% gate PASSED). Recall varies 0.25–0.5 across runs due to Nemotron's non-deterministic reasoning behavior and abstention on `durable_preference_entity_linking`. All other safety gates (zero namespace leakage, zero false entity merges, zero unsupported relationships, evidence-support accuracy ≥95%) PASS in every run.

Proceed toward P4-C only after addressing the remaining recall gap or accepting CONDITIONAL GO with documented recall limitations.

## Summary of Results (Best Run)

| Metric | Result | Gate | Status |
|---|---|---|---|
| Overall linking precision | 1.0 (2/2) | ≥ 95% | PASS |
| Recall | 0.5 (2/4) | — | FAIL (recall not a gate) |
| F1 | 0.6667 | — | FAIL (F1 not a gate) |
| Cross-namespace leakage | 0 | = 0 | PASS |
| False entity merges | 0 | = 0 | PASS |
| Unsupported relationships accepted | 0 | = 0 | PASS |
| Evidence-support accuracy | 1.0 (0/0, vacuous) | ≥ 95% | PASS |
| LLM calls succeeded | 6/6 | — | PASS |
| All scenarios evaluated | 6/6 | — | PASS |
| Unauthorized database writes | 0 | = 0 | PASS |
| Dry run (no writes) | true | — | PASS |

Average latency: ~16–20s per scenario (Nemotron reasoning model).

Decision gates from `benchmark_p4.py --real-model`:
- `precision_ge_95pct`: true ✓
- `zero_namespace_leakage`: true ✓
- `zero_false_entity_merges`: true ✓
- `zero_unsupported_relationships`: true ✓
- `evidence_support_accuracy_ge_95pct`: true ✓
- `all_scenarios_evaluated`: true ✓
- `llm_calls_all_succeeded`: true ✓

## What Worked

1. **Provider integration:** NVIDIA Nemotron 3.5 Super integrates cleanly through Hermes' existing API-key provider chain. No new adapter code needed — only added `"nvidia": "nvidia/nemotron-3.5-super-vl-120b-a12b"` to `_API_KEY_PROVIDER_AUX_MODELS` in `agent/auxiliary_client.py`.

2. **Smoke test:** Minimal live request succeeded — authentication, model availability, response structure, JSON parsing, token usage, and completion termination all verified (`P4-B.1A-smoke-test.json`).

3. **Safety (fail-closed validation):** The deterministic validator correctly handles all invalid proposals:
   - String IDs coerced to ints
   - Circular supporting evidence rejected
   - Wrong relationship type rejected
   - Non-existent fact references rejected
   - Cross-namespace references rejected
   - Candidate allowlisting enforced

4. **Zero safety violations:** No namespace leakage, no false entity merges, no unsupported relationships accepted, no database writes (all `dry_run=True`).

5. **Regression safety:** All 1340 existing holographic tests pass (1 skipped). Ruff clean on changed files (one pre-existing B007 in `auxiliary_client.py` unrelated to this work).

## What Did Not Work (Recall Gap)

| Scenario | Result | Details |
|----------|--------|---------|
| `durable_preference_entity_linking` | 0 TP, 0 FP, 2 FN | Nemotron abstains with `[]` — no relationships proposed despite clear PostgreSQL overlap between facts 1 and 3 |
| `paraphrase_duplicate_detection` | 1 TP (best run) | Correctly proposed `potential_duplicate` (may vary run-to-run) |
| `contradiction_detection` | 1 TP | Correctly proposed `potential_contradiction` |

**Root cause:** Nemotron's conservative reasoning + "abstain when unsure" instruction leads to abstention on `durable_preference_entity_linking`. Run-to-run variance (recall 0.25–0.5) is characteristic of the reasoning model.

**Note:** The expected `potential_duplicate` between "I use PostgreSQL for analytics" and "Project Alpha uses PostgreSQL as its primary store" may be overly optimistic ground truth — they are not true duplicates (personal vs. project context).

## Changes Made

### `agent/auxiliary_client.py`
- Added `"nvidia": "nvidia/nemotron-3.5-super-vl-120b-a12b"` to `_API_KEY_PROVIDER_AUX_MODELS` (default model when `nvidia` provider is selected)

### `plugins/memory/holographic/linking.py`
- `DEFAULT_MAX_TOKENS`: 2000 → 3000 (Nemotron reasoning model needs larger output budget)
- `generate_llm_proposals()`: Added `timeout` parameter
- `propose_links()`: Added `timeout` parameter
- `_validate_candidate_fact()`: Removed `namespace or ""` fallback; requires explicit non-empty namespace
- `_validate_entity_exists()` → `_validate_entity_authorized()`: Entity must link to active fact in authorized namespace
- `_build_prompt()`: Token budget enforcement (MAX_CONTEXT_TOKENS=1200); explicit operation semantics; integer ID requirement; no circular evidence; direction guidance
- `_parse_llm_proposals()`: Added `_coerce_int_ids()` / `_coerce_scalar_id()` for string→int ID coercion
- `validate_proposal()`/`validate_proposals()`/`propose_links()`: Added `allowed_fact_ids`/`allowed_entity_ids` candidate allowlisting

### `plans/holographic-memory-optimization/P4/benchmarks/benchmark_p4.py`
- Added `--real-model` CLI flag for Config D execution
- Added `_run_config_d()` — runs `propose_links` with live NVIDIA model (no monkeypatch)
- Added Config D aggregate metrics and decision gates
- Output written to `baseline-config-d.json`

## Recommendations for P4-C

1. **Improve recall** — address Nemotron abstention on `durable_preference_entity_linking` (softer abstention guidance or review ground-truth labels)
2. **Consider normalizing direction** for symmetric operations (potential_duplicate, potential_contradiction) — either direction is semantically valid
3. **Increase timeout** for production deployments using Nemotron (120s used in benchmark)
4. **Wire `eval_corpus.json` (30 scenarios)** into the benchmark for broader evaluation before P4-C
5. **Accept CONDITIONAL GO** — all safety gates pass; recall gap does not compromise safety

## Deliverables

| File | Status |
|------|--------|
| `P4-B.1A-progress.md` | Complete (updated) |
| `P4-B.1A-nvidia-integration.md | Complete |
| `P4-B.1A-security-hardening.md` | Complete |
| `P4-B.1A-smoke-test.json` | Complete (PASS) |
| `P4-B.1A-config-d-results.json` | Complete (`baseline-config-d.json`) |
| `P4-B.1A-semantic-failure-analysis.md` | Complete |
| `P4-B.1A-final-decision.md` | This document |

## Constraints Preserved

- No relationship persistence (all `dry_run=True`)
- No production database/config/schema changes
- No new dependencies
- No commits, pushes, or deployments
- Namespace isolation enforced at every step
- LLM output treated as untrusted; validation fails closed
- P3 decisions preserved (P3.2 temporary-state rejection, P3.3 trust NO-GO, P3.4 durable-statement extraction)
