# P0.10 offline validation

- Before the patch, the budget and gateway reproducer had 5 failures and 25 passes. Two valid candidates returned the original history, the genuine overflow lacked rejection diagnostics, the Grok cap survived a switch, and the command chose the default model. The overflow itself was already rejected correctly.
- After the patch, 436 targeted tests passed in 44.69 seconds. Coverage includes P0.4 through P0.9 request budgets, recovery, provider routing, atomic publication, dispatch checks, retention, context tracking, gateway commands and model switching. The additional configuration tests exercise matching and mismatched global windows.
- Ruff reported zero issues in the compressor and both changed test files. The 55 findings in run_agent.py and 10 in gateway/run.py matched the baseline by rule and message. Git whitespace checks passed.
- All runs used temporary home and Hermes directories. External HTTP proxies pointed to an unused local port. The repository default excludes tests marked integration.

## Full suite

The first attempt exhausted filesystem inodes and was stopped after test setup errors. Its totals are excluded. The complete rerun used pytest's automatic cleanup of passing test directories and exited successfully in 513.03 seconds.

`python -m pytest -q -n4 --dist=loadfile -o tmp_path_retention_policy=failed --basetemp=$(mktemp -d) tests/`

**12,124 passed, 109 skipped, 1 expected failure, 0 failures and 0 errors.** Targeted tests are included in the full run.

## Readiness

GO for staged deployment based on offline regression coverage. Live session switching and provider accounting remain to be verified using the [deployment checks](implementation-report.md#deployment-checks). No commit, push or restart was performed.
