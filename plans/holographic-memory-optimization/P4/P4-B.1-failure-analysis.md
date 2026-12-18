# P4-B.1 — Failure Analysis

**Status: BLOCKED — no LLM provider credentials**

## Summary

The P4-B.1 real-model linking evaluation could not be executed because no LLM provider credentials are configured in this environment. This is an **infrastructure/environment blocker**, not a defect in the P4-B linking engine. The engine itself is structurally sound (read-only, fail-closed validation, namespace isolation) and all 29 unit tests plus the full holographic regression suite (1340 passed, 1 skipped) pass cleanly.

## What was attempted

1. **Phase 1 — Baseline & Audit:** Complete. `linking.py` inspected; confirmed read-only, fail-closed, namespace-isolated. Model invocation uses `call_llm(task="fact_linking")` correctly. Mock baseline documented (0.60 P / 0.75 R).

2. **Phase 2 — Evaluation Corpus:** Complete. 30 labeled scenarios across 15 categories, 8 adversarial safety cases, all with independent ground truth. Isolated temp SQLite databases built successfully for all 30 scenarios.

3. **Phase 3 — Live LLM Evaluation:** **BLOCKED.** `call_llm(task="fact_linking")` raises `BadRequestError: The requested model is not supported.` because no provider/API key is configured. `generate_llm_proposals()` catches this and degrades gracefully to `([], 0, estimated_tokens)` — so the engine runs without crashing but produces zero LLM proposals.

4. **Phases 4–6:** Not executed (blocked by Phase 3).

## Root cause

| Factor | Detail |
|---|---|
| No `~/.hermes/config.yaml` | The config file that would specify provider + model + API key does not exist |
| No LLM-related env vars | `OPENROUTER_API_KEY`, `ANTHROPIC_API_KEY`, `CODEX_ACCESS_TOKEN`, `NOUS_API_KEY` all unset |
| `call_llm` auto-detection fails | Even with auto-detection (`_get_cached_client("auto")`), no valid provider endpoint/model is reachable |
| Result: `BadRequestError 400` | "The requested model is not supported" — call fails before returning content |

## Impact on P4-B.1 decision gates

| Phase 6 gate | Status | Reason |
|---|---|---|
| Precision ≥95% | ❌ Unmeasured | No real-model proposals to evaluate |
| Zero unauthorized writes | ✅ Confirmed structurally | Engine is read-only (`dry_run=True`) by design |
| Zero namespace leakage | ✅ Confirmed structurally | Validation rejects cross-namespace references |
| Zero false entity merges | ❌ Unmeasured | No real-model proposals to evaluate |
| Zero unsupported relationships | ❌ Unmeasured | No real-model proposals to evaluate |
| Evidence-support accuracy ≥95% | ❌ Unmeasured | No real-model proposals to evaluate |
| No test regression | ✅ Confirmed | Full holographic suite passed during P4-B |

**Overall: BLOCKED** — cannot render GO / CONDITIONAL GO / NO-GO.

## What is NOT a failure

- **Not an engine defect:** The linking engine works correctly in degraded mode (zero proposals, no crashes, all dry-run).
- **Not a validation defect:** `validate_proposal()` / `validate_proposals()` fail-closed correctly (verified by 29 unit tests).
- **Not a corpus defect:** All 30 scenarios build into valid isolated databases with well-formed ground truth.
- **Not a mock substitution:** Per constraints, mock results are NOT presented as real-model evidence.

## What is needed to unblock

### Immediate (infrastructure)

1. **Configure an LLM provider.** Options:
   - Run `hermes setup` to create `~/.hermes/config.yaml` with a provider, model, and API key
   - Or manually create `~/.hermes/config.yaml` with provider/model/credential settings
   - Or set one environment variable: `OPENROUTER_API_KEY`, `ANTHROPIC_API_KEY`, `CODEX_ACCESS_TOKEN`, or `NOUS_API_KEY`

2. **Verify `call_llm` works:**
   ```python
   from agent.auxiliary_client import call_llm
   r = call_llm(task="fact_linking", messages=[{"role": "user", "content": "hi"}],
                temperature=0.0, max_tokens=100)
   print(r.choices[0].message.content)
   ```

3. **Re-run the corpus:**
   ```bash
   .venv/bin/python plans/holographic-memory-optimization/P4/benchmarks/eval_corpus_builder.py --run-links --use-llm
   ```

### Then (evaluation)

4. Compute precision/recall/F1 against ground truth in `eval_corpus.json`
5. Apply Phase 6 decision gates
6. Render GO / CONDITIONAL GO / NO-GO
7. Write `P4-B.1-real-model-results.json` with actual metrics (replacing this BLOCKED placeholder)

## Risk assessment

- **Low risk:** The P4-B linking engine is read-only. Even with a real model, no memory is mutated.
- **Low risk:** The evaluation corpus uses synthetic, isolated data — no production memory is accessed.
- **Medium risk (when unblocked):** Real-model linking quality may fall below the 95% precision gate, in which case a P4-B.2 improvement (candidate selection, prompting, or semantic validation) would be recommended before P4-C.

## Conclusion

P4-B.1 is **BLOCKED pending LLM provider credentials**. No production changes were made. The evaluation infrastructure is complete and ready to execute when credentials are configured. Do not substitute mock results as real-model evidence.
