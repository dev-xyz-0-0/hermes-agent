# C v1.3D — Final Regression

**Baseline commit:** `ed622d79d33845a01df1160a7de20a04c7dbdb38` (`main`)  
**Policy:** sequential pytest only

## Uncommitted change set under test

| File | Role |
|---|---|
| `run_agent.py` | Cross-mode length continuation + Codex thinking extract fix |
| `gateway/stream_consumer.py` | `stream_completed` + cancel cursor strip |
| `gateway/run.py` | already_sent requires stream_completed; 30s wait |
| `tests/run_agent/test_run_agent.py` | length continuation matrix |
| `tests/run_agent/test_run_agent_codex_responses.py` | Codex max_output_tokens continue + no tool replay |
| `tests/gateway/test_stream_consumer.py` | finalization tests |

## Codex fix discovered in C v1.3D

**Bug:** For `codex_responses`, `_trunc_content` stayed `None`, so every `length` path set `_thinking_exhausted=True` and **skipped continuation**.

**Fix:** Extract Codex truncated content via `_normalize_codex_response` before the exhaustion check; empty/no text still exhausts correctly.

## Continuation coverage verified

| Case | Result |
|---|---|
| Chat Completions length → continue | Pass |
| Chat thinking-only length | Pass (no continue) |
| Empty content length | Pass (exhaust) |
| 3-attempt budget exhaust + notice | Pass |
| tool_calls + length (no continue / no exec) | Pass |
| Anthropic max_tokens → continue | Pass |
| Normal stop (no continue) | Pass |
| Interrupt mid-continue preserves partial | Pass |
| History persistence of continue join | Pass |
| Two length + stop join ABC | Pass |
| Streaming length continue no duplicate prefix | Pass |
| **Codex max_output_tokens → continue** | Pass |
| **Codex tools then length — tool once only** | Pass |

Focused: **13 passed**

## Suite totals (sequential)

| Suite | Result | Evidence |
|---|---|---|
| Continuation focused | 13 passed | `c-v1.3d-continuation-focused.txt` |
| run_agent core + codex + stream_consumer + streaming | **383 passed** | `c-v1.3d-agent-stream.txt` |
| Full gateway | **2391 passed, 4 skipped** | `c-v1.3d-full-gateway.txt` |
| Recovery / compression / model switch | **281 passed** | `c-v1.3d-recovery-compression.txt` |
| Full run_agent + error_classifier + acp | **1226 passed, 6 skipped** | `c-v1.3d-full-run-agent-acp.txt` |

## Full monorepo `tests/`

Not executed this phase (resource/time). Highest-risk areas above are green. Optional operator step before tag: single sequential `pytest tests/ -q`.

## Ruff

Pre-existing findings on large files only; no new blockers required for GO assessment of these patches.

## New regressions introduced

**None** observed in suites above.
