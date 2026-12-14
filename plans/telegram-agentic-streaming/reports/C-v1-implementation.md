# C v1 Implementation — Agentic Progress Callbacks

**Date:** 2026-12-14  
**Approval:** Option C  
**Scope:** tool.completed rendering + optional live reasoning + tool-gen behind existing flags

## Changes

### `gateway/run.py`

1. **`_enqueue_progress` helper** — shared dedup/enqueue for progress lines.
2. **`progress_callback`** now handles:
   - `tool.started` (unchanged behavior)
   - `tool.completed` → `✅ tool · 1.2s` or `❌ tool · 0.4s`
   - skips `_thinking` / `reasoning.available` / `_`-prefixed names
3. **`_tool_gen_callback_sync`** — `⏳ emoji preparing tool…` when streaming **and** tool progress enabled.
4. **`_reasoning_callback_sync`** — throttled (1.5s) `💭` tail snippets when `display.show_reasoning` is true.
5. Per-turn assignment:
   - `agent.reasoning_callback = _reasoning_callback_sync` iff `_show_reasoning`
   - `agent.tool_gen_callback = _tool_gen_callback_sync` iff stream consumer active and tool progress on
   - cleared to `None` when flags off (safe for agent cache reuse)

### `tests/gateway/test_run_progress_topics.py`

- New `LifecycleAgent` + three C v1 tests:
  - completed success/failure lines
  - tool_gen only when streaming on
  - live reasoning snippets when show_reasoning on
- Hardened topic test emoji assertion (registry-dependent glyph)

## Gating (explicit flags, no new config keys)

| Feature | Gate |
|---|---|
| tool.completed chat lines | `display.tool_progress != off` (default `all`) |
| tool_gen preparing line | tool progress on **and** `streaming.enabled` |
| live reasoning snippets | tool progress on **and** `display.show_reasoning` |

Post-hoc final reasoning prepend (`_handle_message_with_agent`) remains unchanged.

## Validation

```text
tests/gateway/test_run_progress_topics.py
tests/gateway/test_stream_consumer.py
tests/gateway/test_update_streaming.py
tests/gateway/test_verbose_command.py
tests/gateway/test_telegram_approval_buttons.py
tests/gateway/test_telegram_clarify_buttons.py
→ 99 passed
```

Evidence: `evidence/tests/c-v1-gateway-regression.txt`, `c-v1-progress.txt`

## Non-goals (still out of scope)

- New event bus
- Provider stream parser changes
- Always-on raw tool args
- Recovery policy / compression changes
- Default-on streaming flip

## Follow-ups (optional)

- Live Telegram flood soak with streaming + progress + reasoning all on
- Optional: suppress post-hoc reasoning when live snippets already shown
- Option A docs for `streaming.enabled` / `show_reasoning`
