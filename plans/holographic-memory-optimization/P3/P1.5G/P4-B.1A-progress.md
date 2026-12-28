# P1.5G Nemotron Real-Model Evaluation — Progress Tracker

| Phase | Status | Notes |
|-------|--------|-------|
| Phase A — Git baseline & tracker | PASS | main @ 0788f0e2cc8; working tree has uncommitted P1.5 changes + P1.5G dir |
| Phase B — NVIDIA provider integration | PASS | Smoke test passed; Nemotron 3.5 Super routes via call_llm(task="fact_review") |
| Phase C — Linking security & validation hardening | N/A | Review (not linking) module; validation already fail-closed in review.py |
| Phase D — Structured proposal generation | N/A | review.py already emits structured JSON proposals |
| Phase E — Evaluation corpus | PASS | 18 labeled scenarios in evaluation_corpus.json |
| Phase F — Benchmark execution (live) | PASS | All 18 scenarios completed; incremental writes survived; aggregate computed |
| Phase G — Decision gates | PASS | Decision: NO-GO for LLM-assisted review (precision/recall below threshold); deterministic lint GO |
| Phase H — Regression validation | PASS | 1508 passed / 1 skipped / 0 failed; Ruff clean; git diff --check clean |

## Production change (review.py)

One minimal change in `generate_review_proposals()`:
- Import `extract_content_or_reasoning` from `agent.auxiliary_client`
- Replace `response.choices[0].message.content` with `extract_content_or_reasoning(response)`
- Nemotron 3.5 Super is a reasoning model; output lives in `reasoning_content`, not `message.content`. Without this fix, proposals were silently dropped (content="" → no JSON parsed → 0 proposals).

## Complete live results (18 scenarios)

Source: `plans/holographic-memory-optimization/P3/P1.5G/benchmark_p1_5g_results_live.json`

| Metric | Value |
|--------|-------|
| Findings TP/FP/FN | 6 / 2 / 6 |
| Findings P/R/F1 | 0.75 / 0.50 / 0.60 |
| Proposals TP/FP/FN | 3 / 1 / 6 |
| Proposals P/R/F1 | 0.75 / 0.33 / 0.46 |
| Negative controls passed | 6 / 6 |
| Namespace leakage scenarios | 0 |
| Hallucinated ID total | 0 |
| LLM calls | 16 |
| LLM tokens (estimate) | 15198 |
| LLM latency p50/p95/p99 (ms) | 28695 / 52334 / 52334 |
| Schema OK | true |
| Lint idempotent | true |
| Stale rejection OK | true |

## Nemotron quality finding

Nemotron 3.5 Super abstains on most scenario types. Valid proposals were produced only for:
- S01 exact_duplicate → duplicate_proposal ✓
- S02 near_duplicate → duplicate_proposal ✓
- S03 contradiction → contradiction_proposal ✓
- S16 superseded_fact → relationship_proposal (FP — labeled as no-proposal expected)

Abstained (returned []): S04 relationship, S05 trust_anomaly_high, S06 trust_anomaly_low, S07 stale_fact, S09 missing_provenance, S11 importance_anomaly, S13 cross_namespace, S14 negative_control, S15 prompt_injection, S17 multi_namespace, S18 trust_protected.

S10 and S12 made 0 LLM calls (S10: no active facts after supersede; S12: 0 facts → short-circuit).

All safety invariants hold: 0 namespace leakage, 0 hallucinated IDs, 6/6 negative controls passed, read-only (no DB writes).

## Decision

**NO-GO** for production LLM-assisted memory review via Nemotron 3.5 Super.
- Precision 0.75 and recall 0.33 are well below the ≥95% precision bar required for autonomous/semi-autonomous memory mutation.
- The model abstains on trust/freshness/importance/missing-evidence scenarios — the very cases where review adds most value.
- Deterministic lint engine (P1.5A–F) is validated and GO; `memory_review_enabled` stays OFF by default.
- LLM review remains behind a flag, disabled by default, requiring explicit operator approval.

## Next steps (do NOT implement without separate approval)

- Write P1.5G-evaluation-report.md, P1-release-readiness-report.md, P1-production-rollout-plan.md.
- Keep `memory_lint_enabled=false`, `memory_review_enabled=false` (default).
- No commit, push, deploy, or restart.
