# C v1.3B — Stream Finalization Investigation

**Class:** VERIFIED BY SOURCE (+ VERIFIED BY TEST after fix)

## Intended sequence

```text
provider deltas -> _fire_stream_delta -> consumer.on_delta (queue)
agent.run_conversation returns
run_sync: consumer.finish()  # enqueues _DONE
finally: await stream_task (was 5.0s, now 30.0s)
  consumer.run drains queue
  final edit without cursor
  stream_completed = True
gateway sets response["already_sent"] = True only if stream completed cleanly
base handler returns None -> no second send
```

## Critical code

| Symbol | Path | Role |
|---|---|---|
| `GatewayStreamConsumer.on_delta/finish/run` | `gateway/stream_consumer.py` | queue → edit/send |
| `_start_stream_consumer` | `gateway/run.py:8357` | create asyncio task |
| `finish()` | after run_conversation in run_sync | enqueue `_DONE` |
| `await wait_for(stream_task, …)` | finally block | wait/cancel consumer |
| `already_sent` suppress | `_run_agent` return + `_handle_message_with_agent` | skip final send |
| base empty response | `base.py` | debug, no send |

## Root cause (confirmed by source)

### Classification primary: **FINALIZATION_RACE** + **STREAM_CONSUMER_TRUNCATED**

1. Intermediate edits set `_already_sent = True` while still displaying **cursor** (`display_text += cursor` when not `got_done`).  
2. Clean finish only happens when `got_done` processes `_DONE` and performs a **cursor-free** final edit; then returns.  
3. Gateway waited only **5.0 seconds** for the consumer task (`wait_for(..., timeout=5.0)`). Long multi-message splits + Telegram flood sleeps easily exceed this.  
4. On timeout: `stream_task.cancel()` → consumer `CancelledError`.  
5. Cancel path previously did a weak best-effort edit; **did not** mark failure to the outer gate.  
6. Outer gate used **only** `already_sent` to set `response["already_sent"]=True`.  
7. `_handle_message_with_agent` then `return None` → **full `final_response` never sent**.  
8. User is left with last cursor draft (and any text still stuck in the undrained queue is dropped on cancel).

This matches Test 3: long report, multiple TG messages, stop mid-bullet with `▉`, and a second “continue” reply also ending with `▉`.

### Secondary contribution

Cancel drops remaining queue items never drained after cancel — any delta not yet accumulated is lost **unless** gateway re-sends `final_response` (which it suppressed).

## Not primary (with current evidence)

| Class | Why not primary |
|---|---|
| PROVIDER_OUTPUT_TRUNCATED | Possible for content length but does not explain stuck cursor; provider text wouldn't include `▉` |
| TELEGRAM_DELIVERY_FAILED alone | Would fail send/edit; cursor still shouldn't be *final* state after clean finish |
| EXPECTED_MODEL_TERMINATION | Cursor is Hermes-owned UI chrome |
| MESSAGE_SPLITTING_DEFECT alone | Splits omit cursor; leftover cursor needs incomplete finalization |

**Provider truncation may still coexist** as content incomplete, but cursor sticky ⇒ finalization failure is independently true.

## Minimal fix applied (C v1.3 corrective)

1. `GatewayStreamConsumer._stream_completed` — True only after `_DONE` cursor-free path.  
2. Cancel handler: best-effort cursor strip + **re-raise**; does **not** set `_stream_completed`.  
3. Gateway already_sent gate requires `stream_completed` (default True for older objects).  
4. Stream wait timeout 5s → **30s**; log warning on timeout/cancel.

Files: `gateway/stream_consumer.py`, `gateway/run.py`.

## Still residual after fix

- After incomplete stream, full `final_response` is sent (non-streamed), so user may see **partial stream + full final** (possible duplicate head). Prefer complete over silent truncate.  
- 30s may still timeout extreme floods; gate still recovers via final_response.  
- Live remote log confirmation deferred.
