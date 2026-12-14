# C v1.2B — Telegram Platform Isolation

**Class:** VERIFIED BY SOURCE / VERIFIED BY TEST

## Problem

C v1/C v1.1 wired enhanced progress in shared `GatewayRunner._run_agent`, so Discord/Slack/etc. would also receive `tool.completed`, tool_gen, and live 💭 lines.

Original product scope is **Telegram**.

## Smallest safe mechanism

Reuse existing `source.platform == Platform.TELEGRAM` check (already used for webhook disable, thread metadata, long-run cards).

```python
tool_progress_enabled = progress_mode != "off" and source.platform != Platform.WEBHOOK
_agentic_progress = tool_progress_enabled and source.platform == Platform.TELEGRAM
```

| Surface | Gate |
|---|---|
| tool.started chat lines | `tool_progress_enabled` (all platforms, pre-C v1) |
| task runtime /status bookkeeping | all platforms (unchanged) |
| tool.completed chat lines | `_agentic_progress` (**Telegram only**) |
| tool_gen preparing | `_agentic_progress` ∧ streaming |
| live reasoning 💭 | `_agentic_progress` ∧ show_reasoning |
| stream token drafts | StreamingConfig (unchanged, multi-platform) |
| post-hoc reasoning prepend | show_reasoning (unchanged, multi-platform) |

No new platform abstraction, no duplicated `_run_agent`, no per-adapter forks.

## Behavior matrix

| Platform | started | completed | tool_gen | live 💭 |
|---|---|---|---|---|
| Telegram | Y* | Y* | Y† | Y‡ |
| Discord | Y* | N | N | N |
| Slack | Y* | N | N | N |
| WhatsApp | Y* | N | N | N |
| Signal | Y* | N | N | N |
| Webhook | N | N | N | N |

\* if tool_progress ≠ off  
† streaming on  
‡ show_reasoning on  

## Tests

| Test | Asserts |
|---|---|
| `test_telegram_still_receives_enhanced_progress` | TG completed + preparing + 💭 |
| `test_non_telegram_keeps_pre_c_v1_started_only_progress` | Discord/Slack/WhatsApp/Signal: started yes, enhanced no |
| `test_non_telegram_streaming_still_delivers_final_response` | Discord final_response intact |

**Result:** 25/25 progress file tests pass including isolation.

## Alternatives considered (not needed)

1. Duplicate entire progress stack per adapter — high cost.  
2. New config `display.agentic_progress_platforms` — deferred.  
3. Feature flag env — platform check is sufficient and matches scope.

**No stop for architecture** — isolation is a one-boolean plus gated callbacks.
