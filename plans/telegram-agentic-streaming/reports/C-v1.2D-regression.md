# C v1.2D — Final Regression

**Policy:** sequential suites only (one pytest invocation at a time).

## Results

| Suite | Command | Result | Evidence |
|---|---|---|---|
| Progress + isolation | `pytest tests/gateway/test_run_progress_topics.py -q -n0` | **25 passed** (~92s) | `evidence/C-v1.2/progress-isolation.txt` |
| Targeted stream/TG | progress + stream_consumer + update_streaming + verbose + TG approval/clarify/format + streaming + subagent progress | **270 passed** (~45s) | `evidence/C-v1.2/targeted-regression.txt` |
| Full gateway | `pytest tests/gateway/ -q` | **2387 passed, 4 skipped** (~120s) | `evidence/C-v1.2/full-gateway.txt` |
| Agent + error_classifier + ACP | `pytest tests/run_agent/ tests/agent/test_error_classifier.py tests/acp/ -q` | **1216 passed, 6 skipped** (~80s) | `evidence/C-v1.2/broader-agent-acp.txt` |
| Ruff changed files | `ruff check gateway/run.py tests/gateway/test_run_progress_topics.py` | pre-existing only (10) | `evidence/C-v1.2/ruff.txt` |

## vs C v1.1 baselines

| Surface | C v1.1 | C v1.2 |
|---|---|---|
| Progress file | 19 | **25** (+isolation) |
| Targeted | 264 | **270** |
| Gateway | 2381 / 4 skip | **2387** / 4 skip (+6 new tests) |
| Agent+ACP | 1216 / 6 skip | **1216** / 6 skip |

## Failures

**Zero new failures.** Skips pre-existing. Warnings: third-party lark_oapi (pre-existing).

## Full-repo offline suite

Full `tests/` monolith not re-run in C v1.2 after sequential gateway+agent coverage (time/resource). Covered the ordered requirement surfaces: gateway complete, agent runtime, streaming, recovery-adjacent within run_agent, ACP. If required before tag: run `.venv/bin/python -m pytest tests/ -q` as a **single** subsequent command.

## No live network

No live Telegram, no live provider calls, no gateway restart, no config mutation.
