# Grok Adapter Streaming Reliability — Implementation Plan

For the current xAI timeout policy, recovery rules and test results, see [P0.5 progress](progress.md). The original plan follows.

## Goal

Fix streaming reliability in the Grok (xAI) adapter so it:
- Doesn't prematurely terminate during long reasoning ("Model stalled (stream idle deadline)", "Didn't receive a response.completed event")
- Recovers safely from interrupted streams without duplicate tool execution
- Preserves partial output and prevents duplicate tool calls

## Root Causes (confirmed in ROOT_CAUSE.md)

| ID | Root Cause | Impact |
|----|-----------|--------|
| RC-1 | SDK `responses.stream()` + `get_final_response()` crashes on xAI `response.output=None` (TypeError) and missing `response.completed` (RuntimeError) | Fragile stream, forced fallback |
| RC-2 | Reasoning deltas without `.delta` attr don't count as `meaningful` progress → idle deadline trips | Long reasoning killed prematurely |
| RC-3 | No distinction completed/incomplete/failed/disconnected; missing terminal event falsely reported as completed | Wrong success/failure classification |
| RC-4 | `response.id` never captured → no reconciliation via `GET /v1/responses/{id}` | No safe recovery after disconnect |
| RC-5 | No provider-specific reasoning timeout policy | Global idle timeout kills long xAI reasoning |

## Files to Change

### 1. `agent/codex_adapter.py` — Rewrite `run_codex_stream`

**Replace** `active_client.responses.stream()` + `stream.get_final_response()` with `active_client.responses.create(stream=True)` + manual event assembler.

Event processing:
- `response.created` — capture `response.id`
- `response.output_text.delta` — accumulate text, fire `on_text`/`fire_stream_delta_fn`, fire `on_first_delta`
- `response.reasoning.delta` — fire `fire_reasoning_delta_fn`, **always counts as meaningful progress** (even with empty delta — fixes RC-2)
- `response.function_call.delta` / `response.output_item.done` (function_call items) — track tool calls, counts as progress
- `response.completed` — terminal, return completed response
- `response.incomplete` — terminal, return incomplete response (continuation logic handles it)
- `response.failed` — terminal, return failed response
- Stream end without terminal event — return `status="disconnected"` response with partial output + `response.id` (fixes RC-3, RC-4)

Return value: response object with `status`, `id`, `output`, `output_text`, `incomplete_details`, `error` fields so `normalize_codex_response` and validation work correctly.

Remove retry/fallback logic from `run_codex_stream` (transport errors propagate to caller's existing recovery flow). Keep `run_codex_create_stream_fallback` as-is for backward compat.

### 2. `agent/streaming.py` — Provider-specific idle timeout

In `run_stream_attempt`, add provider-specific override:
- If `runtime.api_mode == "codex_responses"` and `runtime.provider in {"xai", "xai-oauth"}`, check `HERMES_XAI_STREAM_STALE_TIMEOUT` env var
  (both `xai` and `xai-oauth` route to the xAI Responses API at `api.x.ai/v1`)
- If set, use it as `idle_timeout` instead of `HERMES_STREAM_STALE_TIMEOUT` (fixes RC-5)
- Global default unchanged; opt-in per provider

Reasoning/text/tool deltas already refresh progress via `_progress()`. Heartbeats (non-delta events) do not — correct, liveness-only.

### 3. `run_agent.py` — Response ID capture + reconciliation

In `run_conversation` response processing (after API call succeeds):
- If `api_mode == "codex_responses"` and `getattr(response, "status", None) == "disconnected"`:
  1. Capture `response.id` (set by `run_codex_stream`)
  2. Attempt reconciliation: `client.responses.retrieve(response_id)` via the codex client
  3. If retrieved `status == "completed"`: use retrieved response (finalize only validated completed)
  4. If retrieved status != "completed": proceed to recovery (bounded retry via existing checkpoint flow)
  5. Preserve partial output and completed tool results
  6. Prevent duplicate tool execution via `completed_tool_ids` in recovery checkpoint (already collected)

`store` remains `False` (no silent server-side storage — fixes "Do not silently enable server-side response storage").

## Constraints

- No global timeout increases — provider-specific override only (`HERMES_XAI_STREAM_STALE_TIMEOUT`)
- `store` must remain `False`
- Minimal targeted changes; reuse existing abstractions; preserve non-Grok provider behavior
- Context compression and holographic memory unchanged
- No unbounded retries/deadlines; no commits/pushes/live API probes/production restarts
- Tests must not write to `~/.hermes/` (`_isolate_hermes_home` fixture)
- Profile-safe: use `get_hermes_home()`/`display_hermes_home()` from `hermes_constants`

## Test Plan

Add deterministic regression tests in `tests/run_agent/test_grok_adapter_reliability.py`:

1. Long-running Grok reasoning (reasoning deltas refresh progress, no premature timeout)
2. Reasoning pauses vs genuine stalls (pause within XAI timeout OK, genuine stall trips deadline)
3. Missing terminal events (stream ends without response.completed → disconnected, not completed)
4. Interrupted streams and partial responses (disconnected response preserves partial output + ID)
5. Response reconciliation (retrieve returns completed → finalize; retrieve returns incomplete → recovery)
6. Bounded retries (recovery attempt budget respected)
7. Cancellation and duplicate tool-call prevention (completed_tool_ids)
8. Cross-provider compatibility (non-xai codex_responses uses global timeout)

Run: `tests/run_agent/test_streaming.py`, `tests/run_agent/test_codex_adapter_characterization.py`, `tests/run_agent/test_grok_adapter_reliability.py`, then full suite.
