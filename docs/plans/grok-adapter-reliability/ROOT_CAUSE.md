# Grok Adapter Streaming Reliability — Root Cause Findings

## Scope

Grok (xAI) is routed through the `codex_responses` (OpenAI-compatible Responses API) path:
- `run_agent.py`: `provider == "xai"` or `provider == "xai-oauth"` or base_url contains `api.x.ai` → `api_mode = "codex_responses"`; model defaults `grok-4.3`.
- `agent/auxiliary_client.py`: `resolve_provider_client("xai-oauth")` builds a raw `OpenAI` client to `https://api.x.ai/v1`.
- Streaming goes through `agent/codex_adapter.py:run_codex_stream()` → `active_client.responses.stream()` (OpenAI SDK stream context manager), with fallback `run_codex_create_stream_fallback()` → `responses.create(stream=True)`.

## Confirmed xAI capabilities (docs.x.ai)

- `POST /v1/responses` — create, supports `store` and `stream`.
- `GET /v1/responses/{response_id}` — retrieve a previous response (reconciliation IS supported).
- `DELETE /v1/responses/{response_id}` — delete.
- Response fields: `id` (UUID format), `status` (`completed`/`in_progress`/`incomplete`), `incomplete_details`, `error`.
- Reasoning is automatic; no `reasoning.effort` param. `include: ["reasoning.encrypted_content"]` returns encrypted reasoning items.
- Contract requires `store: False` (enforced by `preflight_codex_api_kwargs`).

## Root causes

### RC-1: SDK `responses.stream()` is fragile on xAI

`run_codex_stream()` uses `active_client.responses.stream()` with `stream.get_final_response()`. Two failure modes:

1. **`TypeError: 'NoneType' object is not iterable`** — xAI can return `response.output=None`. The OpenAI SDK parser crashes in `get_final_response()`. The code catches this and backfills from collected stream events, which works when text/tool deltas were streamed, but is fragile and depends on the SDK parser path.

2. **`RuntimeError: Responses stream did not emit response.completed`** — xAI may close the stream without emitting `response.completed`. The SDK raises, which `run_codex_stream` catches only as a generic `RuntimeError` matching the substring `"response.completed"`. When it fires, the stream is treated as an error and falls back to `create(stream=True)` — but by then partial output may already have been delivered to the consumer, and the fallback re-sends the whole request, risking duplicate tool execution.

### RC-2: Reasoning deltas may not refresh the progress watchdog

`run_codex_stream` computes `meaningful` as:

```python
(event_type.endswith(".delta") and getattr(event, "delta", None))
or "function_call" in event_type
or item.type == "function_call"
```

If xAI emits `response.reasoning.delta` events **without a `.delta` attribute** (or with empty delta), `meaningful` is `False`, so `progress()` is **not** called. The watchdog in `agent/streaming.py:run_stream_attempt` then sees no progress and trips the **stream idle deadline** → `Model stalled (stream idle deadline)`.

Heartbeats (keep-alive events) do not refresh progress — correct — but genuine reasoning pauses are indistinguishable from stalls because reasoning deltas don't reliably count as progress.

### RC-3: Missing `response.completed` falsely reported as success / incomplete handling

When the SDK stream ends without `response.completed`, the current code either:
- raises RuntimeError → fallback (duplicate work), or
- backfills a `status="completed"` response from partial deltas (falsely reports success).

There is no distinction between `completed`, `incomplete`, `failed`, and `disconnected`. A disconnected stream (no terminal event) must not be reported as `completed`.

### RC-4: Response ID not captured for reconciliation

`run_codex_stream` never records `response.id`. xAI response IDs are UUIDs and `GET /v1/responses/{id}` is supported, so reconciliation after a disconnect is possible — but the ID is discarded, so safe recovery (retrieve original response, finalize only if completed) cannot be implemented.

### RC-5: No provider-specific reasoning timeout policy

Idle/stale timeout is a single global value (`HERMES_STREAM_STALE_TIMEOUT`). xAI reasoning can pause for long periods; there is no provider-specific override, so long reasoning is killed by the global idle deadline ("Do not simply increase global timeout values" — a provider-specific opt-in is needed).

The `HERMES_XAI_STREAM_STALE_TIMEOUT` opt-in override applies to both `provider == "xai"` and `provider == "xai-oauth"` (both route to the xAI Responses API at `api.x.ai/v1`).

## Plan summary

1. **codex_adapter.py**: Replace `responses.stream()` with `responses.create(stream=True)` + manual event assembler. Process reasoning/text/function-call/error/terminal events. Capture `response.id`. Distinguish completed/incomplete/failed/disconnected. Handle missing `response.completed` without reporting success. Broaden "meaningful" to include all reasoning events (fixes RC-2).
2. **streaming.py**: Add provider-specific idle timeout override (`HERMES_XAI_STREAM_STALE_TIMEOUT`) threaded through `run_stream_attempt` for the `codex_responses` path. Reasoning/text/tool deltas refresh progress; heartbeats are liveness-only. Deadlines remain bounded.
3. **run_agent.py**: Record last codex `response.id` during streaming. On stream-disconnect recovery, reconcile via `GET /v1/responses/{id}` (`client.responses.retrieve`); finalize only validated `completed` responses; otherwise bounded retry via existing checkpoint flow. Preserve partial output; prevent duplicate tool execution via `completed_tool_ids` in the recovery checkpoint. `store` stays `False` (no silent server-side storage).
4. **Tests**: Deterministic regression tests for long reasoning, pauses vs stalls, missing terminal events, interrupted streams, reconciliation, bounded retries, cancellation, duplicate-tool prevention, cross-provider compat.
