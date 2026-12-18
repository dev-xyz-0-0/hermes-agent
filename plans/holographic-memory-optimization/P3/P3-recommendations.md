# P3 — Holographic Memory: Recommendations

**Status:** Evaluation only. No production changes implemented. Recommendations are ranked by expected quality improvement, implementation complexity, risk of memory corruption/false capture, runtime/token overhead, and backward compatibility. All are small, deterministic changes; none require new dependencies or model calls.

---

## Baseline metrics (from `P3-benchmark-results.json`)

| Area | Metric | Value |
|---|---|---|
| Capture (rules, 120 cases) | Precision | 0.9524 |
| Capture (rules, 120 cases) | Recall | 1.0000 |
| Capture (rules, 120 cases) | False capture rate | 0.0500 |
| Capture latency | p50 / p95 / p99 | 0.015 ms / 0.031 ms / 0.103 ms |
| Consolidation | Scenarios passed | 8 / 8 |
| Memory growth | 64 turns → active facts | 4 |
| Memory growth | DB size | 184 KB |
| Memory growth | Per-turn latency p50/p95/p99 | 1.858 / 2.455 / 3.592 ms |

Existing regression corpus (`test_holographic_capture_eval.py`, 40 cases): precision=1.00, recall=0.95 (single miss = a credential, intentionally not extracted; firewall rejects it anyway).

---

## Confirmed defects (fix first)

### D1. False capture of temporary/incidental state
**Evidence:** `"I'm using SQLite just for this one test run."` captured as durable `statement` (confidence 0.7) in 3/3 repeats. Root cause: `i'?m\s+using\b` in `_RE_STATEMENT` (`capture.py:62-70`) matches incidental usage; no temporal/temporary filter exists; `_fact_problem` does not reject it (not a secret), so it is written to SQLite.

**Fix:** Add a rejection signal for time-bound/incidental usage. Extend `_looks_rejectable` / `rejection_reason` (`capture.py:167-206`) with a pattern for temporary-state language (`just for this (one )?(test|run|session|time)`, `for now`, `temporarily`, `right now`, `currently trying`) → reason `temporary_state`. Keep it narrow to avoid suppressing durable habits like "I currently use X" (which is durable). Validate against the existing labeled corpus before enabling.

**Rank:** Quality impact high (direct false captures), complexity low, risk low (adds rejections only), overhead nil, backward compatible.

### D2. Flat trust scores (no trust-score differentiation)
**Evidence:** `add_fact(..., confidence=0.9)` → `trust_score = default_trust = 0.5` (`store.py:1175`, `__init__.py:922`). `confidence` is stored separately but never influences trust. Recall/search (`min_trust=0.3`) cannot prefer high-confidence captures.

**Fix:** Seed `trust_score` from the candidate's `confidence` (clamped to [0,1]) instead of always `default_trust`, when an explicit confidence is provided. Keep `default_trust` as the fallback for explicit `fact_store` writes without confidence. Re-clamp on trust_delta updates (already done via `_clamp_trust`, `store.py:1414`).

**Rank:** Quality impact medium (improves recall ranking and trust differentiation), complexity low, risk low (only changes initial trust of auto-captured facts), overhead nil, backward compatible (existing facts keep their trust; only new captures differ).

---

## Additional improvements (small, deterministic)

### I1. Surface capture/rejection diagnostics in `diagnostics` without content
The `_diagnostics` stub (`__init__.py:1989`) already exposes counters (`capture_accepted`, `capture_rejected`, `capture_duplicate`, `consolidation_*`) when `diagnostics_enabled=true`, but does not break down rejection *reasons* or capture *categories*. Adding a sanitized rejection-reason histogram and per-category accepted/rejected counts (no fact content) would close the "gaps in diagnostics and quality measurement" item from Phase 4.

**Rank:** Quality impact medium (observability enables future tuning), complexity low, risk nil, overhead nil.

### I2. Make hybrid fallback unable to increase false captures
Hybrid only supplements rules (never suppresses). If rules emit a false positive (D1), hybrid cannot remove it. After fixing D1, hybrid's marginal value on the current corpus is nil (rules already recall=1.0). Consider gating hybrid so it only adds candidates whose content passes `_fact_problem` AND is not already covered by an active fact — already true via `classify_and_apply`, but the *decision to call the model* could skip utterances that look like temporary state (same signal as D1), saving tokens/latency.

**Rank:** Quality impact low, complexity low, risk nil, overhead positive (fewer model calls).

### I3. Explicit-forget ergonomics for unscoped targets
Forget with no matching fact → `noop`/`no_matching_fact_to_forget`. This is safe (no wrong deletion) but may feel like forgotten requests are ignored. No change needed for correctness; consider a soft confirmation in UX only.

**Rank:** Not a defect; no code change.

---

## What NOT to change (preserve)

- **SQLite / FTS5 / HRR / trust scoring / namespace isolation:** All confirmed working; consolidation never matches/writes across namespace; superseded history retained; tombstones used.
- **Conservative correction semantics:** No silent overwrite without an explicit, unambiguous target. Do not loosen `_CORRECTION_OVERLAP` or auto-merge conflicting statements.
- **Write firewall (`_fact_problem`):** Credentials and injection attempts are rejected at write; defense in depth confirmed working. Do not move credential detection into extraction (single decision point is correct).
- **Capture timeout as soft deadline:** Appropriate for the critical path; do not make it a hard interrupt.

---

## Prioritized improvement summary

| Rank | ID | Change | Quality impact | Complexity | Corruption/false-capture risk | Overhead | Backward compat |
|---|---|---|---|---|---|---|---|
| 1 | D1 | Reject temporary-state captures in `rejection_reason` | High | Low | Low | None | Compatible |
| 2 | D2 | Seed `trust_score` from `confidence` | Medium | Low | Low | None | Compatible |
| 3 | I1 | Sanitized rejection-reason/category diagnostics | Medium | Low | None | None | Compatible |
| 4 | I2 | Skip hybrid model call on temporary-state utterances | Low | Low | None | Saves tokens/latency | Compatible |

---

## Final recommendation: CONDITIONAL GO

**CONDITIONAL GO** — proceed to implement D1 and D2 (and optionally I1/I2), each gated on benchmark evidence.

Rationale:
- The capture pipeline is fast (sub-millisecond), deterministic, and the write firewall blocks credentials/injection. Consolidation correctly handles exact/paraphrase duplicates, corrections, forgetting, namespace isolation, and repeated conversations (8/8 benchmark scenarios pass).
- The two confirmed defects (false capture of temporary state; flat trust scores) are small, well-localized, low-risk fixes with clear before/after metrics.
- No new dependencies, no model calls, no schema changes, no production state touched.

Conditions before any implementation:
1. Re-run `benchmark_p3.py` plus `tests/plugins/memory/test_holographic_capture_eval.py` and `tests/plugins/memory/test_holographic_capture.py` after each change to confirm no regression in precision/recall and that the 8 consolidation scenarios still pass.
2. Validate D1's temporary-state pattern against the full labeled corpus (including `"I currently use X"`-style durable habits) to ensure recall does not drop.
3. Validate D2 does not break `min_trust`-based recall tests or any test asserting `trust_score == default_trust` for new facts.

Do not implement broad architectural changes (embedding models, new dedup engines, schema migration) without new benchmark evidence showing a measurable gap they would close.
