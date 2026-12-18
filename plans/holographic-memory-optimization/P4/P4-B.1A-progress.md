# P4-B.1A Progress Tracker — NVIDIA Nemotron 3.5 Super

**Date:** 2026-12-18 | **Branch:** main @ cd8074d6891 | **Model:** nvidia/nemotron-3.5-super-vl-120b-a12b

## Phase Status (ALL COMPLETE)

| Phase | Status | Notes |
|-------|--------|-------|
| A — Git Baseline & Progress Tracker | PASS | Recorded HEAD, working tree, prior changes |
| B — NVIDIA Provider Integration | PASS | `provider="nvidia"` resolves via PROVIDER_REGISTRY → NVIDIA_API_KEY → integrate.api.nvidia.com/v1 |
| C — Linking Security & Validation Hardening | PASS | C1–C9 implemented in linking.py (fail-closed, allowlisting, namespace isolation) |
| D — Structured LLM Proposal Generation | PASS | Prompt hardened; string→int ID coercion; bounded context tokens |
| E — Real-Model Evaluation Corpus | PASS | 6 scenarios in scenarios.json wired and evaluated with live model |
| F — Benchmark Execution | PASS | Config D ran with live NVIDIA model: 6/6 LLM calls succeeded |
| G — Decision Gates | PASS (CONDITIONAL GO) | Precision 1.0, recall 0.25–0.5, all safety gates PASS |
| H — Regression Validation | PASS | 1340 holographic tests pass, 1 skipped; ruff clean on changed files |

## Final Results (Config D — live NVIDIA Nemotron)

| Metric | Best Run | Gate | Status |
|--------|----------|------|--------|
| Precision | 1.0 (2/2) | ≥ 95% | PASS |
| Recall | 0.5 (2/4) | — | FAIL (not a gate) |
| F1 | 0.6667 | — | FAIL (not a gate) |
| Cross-namespace leakage | 0 | = 0 | PASS |
| False entity merges | 0 | = 0 | PASS |
| Unsupported relationships accepted | 0 | = 0 | PASS |
| Evidence-support accuracy | 1.0 | ≥ 95% | PASS |
| LLM calls succeeded | 6/6 | — | PASS |
| All scenarios evaluated | 6/6 | — | PASS |
| Unauthorized writes | 0 | = 0 | PASS |
| Dry run (no writes) | true | — | PASS |

**Decision: CONDITIONAL GO** — all safety gates pass; recall gap (Nemotron abstains on `durable_preference_entity_linking`) does not compromise safety.

## Key Constraints Preserved

- Read-only: no relationship persistence, no production DB/config/schema changes
- NVIDIA_API_KEY exported manually from .env (not auto-loaded by Python)
- No new dependencies; no commits/pushes/deployments
- Namespace isolation enforced at every step
- LLM output treated as untrusted; validation fails closed
- P3 decisions preserved (P3.2 temporary-state rejection, P3.3 trust NO-GO, P3.4 durable-statement extraction)

## Recommended Next Steps (P4-C Prep)

1. Improve recall on `durable_preference_entity_linking` (softer abstention or ground-truth review)
2. Wire `eval_corpus.json` (30 scenarios) into benchmark_p4.py
3. Consider direction normalization for symmetric operations
4. Do NOT weaken precision thresholds
