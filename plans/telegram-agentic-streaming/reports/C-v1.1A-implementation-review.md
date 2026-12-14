# C v1.1A — Implementation Review

**Class:** VERIFIED BY SOURCE  
**Commit baseline:** `8b9815f801eeabe1e94ba62c7df2b3a96f0c6294` (`main`)  
**Production change surface:** `gateway/run.py` only (+ tests)

## Scope of production change

C v1 / C v1.1 modify **shared gateway progress wiring** inside `GatewayRunner._run_agent`, not Telegram-only code.

| Component | Path | Telegram-only? |
|---|---|---|
| Progress queue + `progress_callback` | `gateway/run.py` | **No** — all platforms with tool_progress ≠ off (except WEBHOOK forced off) |
| `GatewayStreamConsumer` | unchanged | No (shared edit transport) |
| `TelegramAdapter` | unchanged | n/a |
| AIAgent fire helpers | unchanged | n/a |
| Provider parsers | unchanged | n/a |
| Recovery / compression | unchanged | n/a |

**Implication:** Discord/Slack/etc. that use the same `_run_agent` path also receive `tool.completed` lines and optional tool_gen/reasoning when flags match. This is intentional reuse, not a Telegram fork.

## Trace: tool.completed

```text
tool_executor (seq/concurrent)
  -> tool_progress_callback("tool.completed", name, None, None, duration=, is_error=)
  -> GatewayRunner.progress_callback
       always updates _record_task_runtime
       if progress_queue: enqueue "✅|❌ {name} · {dur}"
  -> send_progress_messages (async, 1.5s edit throttle)
  -> adapter.edit_message / send
```

Producer: `agent/tool_executor.py` (~840–845 sequential; concurrent equivalent).  
`is_error` from `_detect_tool_failure` (`agent/display.py:770–815`).

## Trace: tool_gen_callback

```text
streaming _fire_tool_gen_started(name)  [CC/Anthropic; Codex silent]
  -> agent.tool_gen_callback
  -> _tool_gen_callback_sync
  -> progress_queue "⏳ … preparing {name}…"
```

Registration (per turn, after agent cache resolve):

```text
agent.tool_gen_callback = _tool_gen_callback_sync
  iff stream_delta_cb is not None AND tool_progress_enabled
else None   # clears stale cached-agent callbacks
```

Evidence: `gateway/run.py` ~8077–8080; `run_agent.py:3289–3302`.

## Trace: reasoning_callback

```text
provider delta -> _fire_reasoning_delta(text)
  -> agent.reasoning_callback
  -> _reasoning_callback_sync (buffer + cap)
  -> _emit_reasoning_progress (1.5s throttle)
  -> progress_queue "💭 {tail}"
end of run_conversation finally:
  -> _emit_reasoning_progress(force=True)  # C v1.1 fix
```

Registration:

```text
agent.reasoning_callback = _reasoning_callback_sync
  iff _show_reasoning AND tool_progress_enabled
else None
```

Payload sources (displayable text only — no encrypted Codex items):

- CC: `delta.reasoning_content` / `delta.reasoning` (`agent/streaming.py`)
- Anthropic: `thinking_delta`
- Codex: reasoning event deltas via `fire_reasoning_delta_fn`

## GatewayStreamConsumer interaction

Unchanged. Segment break still `stream_delta_callback(None)`. Progress messages remain a **separate** editable progress bubble; stream drafts remain separate consumer messages. Tool-boundary `_NEW_SEGMENT` still resets stream message id so text continues below progress.

## Callback cleanup / agent reuse

| Concern | Behavior |
|---|---|
| Cached agent | Per-turn reassignment of callbacks |
| Flags off | Explicit `None` assignment (no stale retain) |
| Turn-local throttle state | Closures recreated each `_run_agent` call |
| Concurrent sessions | Separate `_run_agent` invocations → separate queues/state |

## Provider fallback / recovery

No production touch to recovery_runtime, fallback_runtime, stream timeout paths, or compression. Progress callbacks remain exception-isolated (`except` / debug) so renderer failures do not trigger fallback.

## Defects found in review → corrected in C v1.1

| ID | Defect | Fix |
|---|---|---|
| D1 | Reasoning last fragment lost if never reached 1.5s throttle | `_emit_reasoning_progress(force=True)` in `finally` after `run_conversation` |
| D2 | Unbounded reasoning buffer under long CoT | Cap 4000 chars + emitted-len clamp |
| D3 | `reasoning_callback` wired when `tool_progress=off` (no-op / wasted fire) | Gate on `tool_progress_enabled` too |

## Assessment

C v1 architecture is sound: callback reuse, queue bridge, no event bus. Hardening fixes above are small and regression-tested.
