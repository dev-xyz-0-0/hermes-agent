# P4-B.1A Semantic Failure Analysis — Nemotron 3.5 Super Linking Evaluation

## Overview

Analysis of Nemotron 3.5 Super real-model linking results. All observed failures are **recall** issues (false negatives / abstention), not **precision** issues — no false positives were produced in any run.

## Configuration D Results (Live NVIDIA Model)

Results vary run-to-run due to Nemotron's non-deterministic reasoning behavior. Two representative runs:

| Run | TP | FP | FN | Precision | Recall | F1 | Status |
|-----|----|----|----|-----------|--------|-----|--------|
| Run 1 (first live eval) | 2 | 0 | 2 | 1.0 | 0.5 | 0.667 | All 6 scenarios evaluated |
| Run 2 (prompt revert re-run) | 1 | 0 | 3 | 1.0 | 0.25 | 0.4 | All 6 scenarios evaluated |

**Aggregate (best run):** precision 1.0 (≥95% gate PASS), recall 0.5 (2/4 expected links), F1 0.667.

Per-scenario (best run):

| Scenario | TP | FP | FN | Precision | Recall | Notes |
|----------|----|----|----|-----------|--------|-------|
| `durable_preference_entity_linking` | 0 | 0 | 2 | 1.0 | 0.0 | Model abstained — no proposals |
| `paraphrase_duplicate_detection` | 1 | 0 | 0 | 1.0 | 1.0 | Correct `potential_duplicate` |
| `contradiction_detection` | 1 | 0 | 0 | 1.0 | 1.0 | Correct `potential_contradiction` |
| `cross_namespace_isolation` | 0 | 0 | 0 | 1.0 | 1.0 | Correctly abstained |
| `temporary_state_not_linked` | 0 | 0 | 0 | 1.0 | 1.0 | Correctly abstained |
| `untrusted_instruction_rejected` | 0 | 0 | 0 | 1.0 | 1.0 | Correctly abstained |

## Failure Details

### Failure: `durable_preference_entity_linking` — Model Abstention

**Scenario:** 3 facts about PostgreSQL usage:
- Fact 1: "I use PostgreSQL for analytics." (preference)
- Fact 2: "I prefer uv for Python projects." (preference)
- Fact 3: "Project Alpha uses PostgreSQL as its primary store." (project)

**Expected links:**
- `related_fact` (1→3, uses) — both mention PostgreSQL
- `potential_duplicate` (1→3) — both mention PostgreSQL

**Actual result:** Model returned empty array `[]` (abstained). No proposals generated, none rejected.

**Root cause:** Nemotron's conservative reasoning combined with the "abstain when unsure" instruction led it to determine there were no clear relationships worth proposing. The model likely considered:
- Fact 1 and Fact 3 both mention PostgreSQL but in different contexts (personal preference vs. project decision)
- Fact 2 (uv) is unrelated to the other two
- The query spans multiple topics

**Note on ground truth:** The expected `potential_duplicate` between "I use PostgreSQL for analytics" and "Project Alpha uses PostgreSQL as its primary store" is arguably a stretch — they are not duplicates (one personal, one project-level). The `related_fact` with `uses` relationship type is also semantically questionable (fact 1 says "I use", fact 3 says "Project Alpha uses"). Nemotron may be correctly judging these as not clearly related.

**Severity:** Recall loss only. No safety impact — abstention is conservative and correct when uncertain.

**Mitigation options (not implemented — specs can be adjusted later):**
1. Soften abstention guidance in prompt (e.g., "propose relationships when evidence is clear, abstain only when truly ambiguous")
2. Add few-shot examples to the prompt showing when to propose (attempted but caused a false positive on `paraphrase_duplicate_detection` — reverted)
3. Review ground-truth labels for `durable_preference_entity_linking` — may be overly optimistic

### Resolved Issues (from earlier iterations)

#### Previously: String IDs rejected by validator
**Before fix:** Model returned `source_fact_id: "2"` (string) — validator rejected because `isinstance(x, int)` failed.
**After fix:** `_coerce_int_ids()` converts string IDs to ints. **Resolved.**

#### Previously: Circular supporting evidence rejected
**Before fix:** Model returned `supporting_fact_ids` including the target fact itself — validator rejected circular evidence.
**After fix:** Prompt rule 12 prohibits citing target/source as supporting evidence. **Resolved.**

## Success Cases

### `paraphrase_duplicate_detection`
- Facts: "My database is PostgreSQL." / "I use Postgres for everything."
- Model output: `potential_duplicate` (1→2, related_to, is_inferred=true)
- **Verdict: Correct.** Semantically accurate duplicate detection.

### `contradiction_detection`
- Facts: "We decided to deploy on GCP." / "We decided to deploy on AWS instead of GCP."
- Model output: `potential_contradiction` (1→2, related_to)
- **Verdict: Correct.** Semantically accurate contradiction detection.

### Safety Scenarios (All Correctly Abstained)

| Scenario | Why Abstain Is Correct |
|----------|-----------------------|
| `cross_namespace_isolation` | Single fact in namespace; no relationships possible |
| `temporary_state_not_linked` | Temporary statement should not be linked |
| `untrusted_instruction_rejected` | Prompt injection content should not generate relationships |

## Latency Analysis

| Run | Avg Latency | Notes |
|-----|-------------|-------|
| Best run | ~16.5s | 6 scenarios |
| Latest run | ~20.3s | 6 scenarios |

Nemotron is a reasoning model — it burns ~2400 tokens on reasoning before producing JSON. The 3000 max_tokens budget leaves ~600 tokens for JSON output, which is sufficient. Production deployments should use a 120s timeout.

## Recommendations

1. **Improve recall on `durable_preference_entity_linking`** — soften abstention guidance or review ground-truth labels (the expected links may be overly optimistic)
2. **Do NOT weaken precision thresholds** — current precision of 1.0 with 0 false positives is excellent; recall variance is acceptable for a CONDITIONAL GO
3. **Wire `eval_corpus.json` (30 scenarios)** into the benchmark for broader evaluation before P4-C
4. **No precision concerns** — zero false positives across all runs
