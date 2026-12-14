# C v1.2A — Git Baseline and CodeGraph

| Item | Value |
|---|---|
| Branch | `main` |
| HEAD | `8b9815f801eeabe1e94ba62c7df2b3a96f0c6294` |
| Production files | `gateway/run.py` |
| Test files | `tests/gateway/test_run_progress_topics.py` |
| Planning | `plans/telegram-agentic-streaming/` (untracked) |
| CodeGraph | synced after C v1.2 edits |

## Commands

```bash
git status --short
git branch --show-current
git rev-parse HEAD
git diff --stat
git diff --check
codegraph status
codegraph sync
```

## Diff size (after C v1.2 isolation)

Approximately +600/−22 across `gateway/run.py` and progress tests (C v1 + C v1.1 + C v1.2 combined uncommitted).

## Notes

- No unrelated working-tree production files besides the two above.
- Pre-existing ruff `event` undefined / E402 imports remain untouched (out of scope).
