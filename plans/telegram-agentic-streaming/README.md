# Telegram Agentic Streaming

**Status:** C v1.2 COMPLETE · **CONDITIONAL GO** (Telegram-isolated)  
**Baseline commit:** `8b9815f801eeabe1e94ba62c7df2b3a96f0c6294` (`main`)

## What shipped (uncommitted)

Enhanced gateway progress for **Telegram only**:

| Surface | Default-ish behavior |
|---|---|
| tool.started | existing multi-platform |
| tool.completed ✅/❌ + duration | **Telegram** |
| ⏳ preparing (streaming) | **Telegram** |
| live 💭 (show_reasoning) | **Telegram** |

Discord/Slack/WhatsApp/Signal retain pre-C v1 started-only chat progress.

## Key docs

| Doc | Purpose |
|---|---|
| `reports/C-v1.2H-release-readiness.md` | GO decision |
| `reports/C-v1.2E-deployment-config.md` | Config + rollback |
| `reports/C-v1.2F-live-smoke-checklist.md` | Manual smoke (not run) |
| `handover.md` | Operator handoff |

## Production files

- `gateway/run.py`
- `tests/gateway/test_run_progress_topics.py`

## Stop

Awaiting approval to commit, deploy, or run live smoke.
