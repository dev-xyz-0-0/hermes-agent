# P0.11 recovery and compression state

- [x] Trace builder, post-tool recovery, SDK dispatch and compression state on 57dbb7b.
- [x] Independently run the reported Grok summary failure case on unchanged source. It passed in 6.28 seconds.
- [x] Reproduce eight failing cases and two passing controls on the original implementation.
- [x] Patch and verify request and compression behavior. All ten initial cases passed after the fix.
- [x] Run the related regression suites and assess rollout.

## Findings and implementation

The Responses builder selected `auto` even when conversion returned no tools. Summary calls can also remove the list after building a payload. The existing xAI retry after committed tools already cleared tools and requested `none`, but retained the parallel-call flag. These findings reproduce the inconsistent request locally. No live 400 response was solicited.

- `run_agent.py` derives tools, choice and parallel calling together. It also applies that policy when installing the memory tool and when disabling tools after a committed batch. The final stream boundary normalizes absent or empty tools and preserves explicit selections on enabled requests. No retry, callback or execution rules changed.
- `agent/context_compressor.py` resets the two display fields under the attempt lock, including for skipped attempts. Manual attempts publish `manual`. Grok passes the actual cap into compression and publishes its preflight diagnostics after the call returns.
- `tests/run_agent/test_p11_recovery_state.py` uses the existing virtual-clock Grok harness, SDK mock transport and short tool history. The 90,000-token test cap yields an 81,000-token recovery target. A rebuilt 85,000-token candidate is rejected and the transcript is preserved.
- The existing successful mutation path clears both usage anchors via `install_usage_anchor(self, None)` and records the rebuilt local estimate. Regression coverage checks the refreshed value against the measured candidate. No additional invalidation was needed.

## Offline contract check

The installed OpenAI 2.33.0 Responses SDK declares an array of tools, the choices `none`, `auto` and `required`, and a boolean parallel-call option. The actual SDK serialized requests through an HTTPX mock transport. Tool-free requests carried an empty array, `none` and false. A valid function kept `auto` and true. Both kept `store=false`. This verifies client-side compatibility only. Live xAI server acceptance requires an approved staging check.

## Regression results and readiness

The related suites passed all 612 tests in 107.70 seconds, including the ten new cases. Both `test_grok_preflight_handles_summary_failure[None]` and its Telegram variant passed. The reported failure did not reproduce on the baseline or in the patched suite. Existing tests were unchanged. Ruff found no new issues. The existing 55 run_agent.py diagnostics matched the baseline by rule and message. Git whitespace checks passed.

Reproduction command from the activated environment with temporary home directories and external HTTP disabled

```sh
python -m pytest -n0 -q tests/run_agent/test_p0*.py tests/run_agent/test_p11_recovery_state.py tests/agent/test_p0*.py tests/agent/test_p10_compression_budget.py tests/agent/test_context_diagnostics.py tests/agent/test_usage_anchor.py tests/agent/test_context_compressor.py tests/agent/test_compression_fallback.py tests/gateway/test_context_command.py tests/run_agent/test_*codex*.py tests/run_agent/test_grok*.py tests/run_agent/test_streaming*.py tests/run_agent/test_context*.py tests/run_agent/test_compression*.py
```

**GO for staging.** Before production rollout, confirm provider acceptance of a tool-free Responses request and check a manual compression following Grok preflight on an approved staging session. The full repository suite was outside this targeted run. No live API probes, commits, pushes or restarts were performed.

## Pre-push validation

The full offline suite with four workers recorded 12,128 passes, 109 skips, one expected failure and six failures in unchanged holographic viewer tests. The 100,000-fact seed timed out and five browser cases encountered an empty namespace dropdown. Five of the six passed on serial rerun. The hidden-tab case failed again in the workspace but passed in separate clean archives of both 57dbb7b and the staged P0.11 tree. All six passed on rerun, though the full parallel run was not clean. No viewer source, timeouts or assertions changed.
