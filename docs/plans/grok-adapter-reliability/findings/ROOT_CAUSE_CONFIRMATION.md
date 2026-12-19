# Grok Adapter Streaming Reliability — Root Cause Confirmation

## Confirmed Root Causes

All five root causes from ROOT_CAUSE.md are confirmed by code inspection:

| ID | Root Cause | Location | Impact |
|----|-----------|----------|--------|
| RC-1 | SDK `responses.stream()` + `get_final_response()` crashes on xAI `response.output=None` | `agent/codex_adapter.py:run_codex_stream()` L779-849 | Fragile stream, forced fallback |
| RC-2 | Reasoning deltas without `.delta` attr don't count as `meaningful` progress | `agent/codex_adapter.py:run_codex_stream()` L787-791 | Long reasoning killed by idle deadline |
| RC-3 | No distinction completed/incomplete/failed/disconnected | `agent/codex_adapter.py:run_codex_stream()` L832-844 | Missing terminal event falsely reported as success |
| RC-4 | `response.id` never captured | `agent/codex_adapter.py:run_codex_stream()` | No reconciliation via `GET /v1/responses/{id}` |
| RC-5 | No provider-specific reasoning timeout policy | `agent/streaming.py:run_stream_attempt()` L168 | Global idle timeout kills long xAI reasoning |

## xAI Capabilities Verified (docs.x.ai)

- `POST /v1/responses` — supports `store` and `stream`
- `GET /v1/responses/{response_id}` — retrieve supported (reconciliation possible)
- `DELETE /v1/responses/{response_id}` — delete supported
- Response fields: `id` (UUID), `status` (`completed`/`in_progress`/`incomplete`), `incomplete_details`, `error`
- Reasoning is automatic; `include: ["reasoning.encrypted_content"]` returns encrypted reasoning
- Contract requires `store: False` (enforced by `preflight_codex_api_kwargs`)

## Provider Routing

- `provider == "xai"` or `provider == "xai-oauth"` or base_url contains `api.x.ai` → `api_mode = "codex_responses"`
- Model defaults to `grok-4.3`
- Streaming goes through `codex_adapter.py:run_codex_stream()` → `responses.create(stream=True)` (manual event assembler; no `get_final_response()`)

## Current Behavior Summary

1. `run_codex_stream()` uses `active_client.responses.stream()` (SDK stream context manager)
2. On `get_final_response()`, xAI may crash with `TypeError` (output=None) or `RuntimeError` (no response.completed)
3. Errors are caught and retried once or fall back to `create(stream=True)`
4. Reasoning deltas without `.delta` content don't refresh the watchdog
5. Missing `response.completed` → backfilled as `status="completed"` (falsely reports success)
6. `response.id` is never recorded, so reconciliation is impossible
7. Single global idle timeout (`HERMES_STREAM_STALE_TIMEOUT`, default 90s)


## Fix Verification (implemented)

All five root causes are addressed by the implemented changes:

| ID | Root Cause | Fix | File |
|----|-----------|-----|------|
| RC-1 | SDK `responses.stream()` + `get_final_response()` crashes on xAI `output=None` / missing `response.completed` | Replaced with `responses.create(stream=True)` + manual event assembler; no `get_final_response()` call | `agent/codex_adapter.py:run_codex_stream()` |
| RC-2 | Reasoning deltas without `.delta` don't count as progress → idle deadline trips | `response.reasoning.delta` always counts as meaningful progress, even with empty `.delta` | `agent/codex_adapter.py:run_codex_stream()` |
| RC-3 | Missing terminal event falsely reported as completed | Distinct `completed`/`incomplete`/`failed`/`disconnected` statuses; stream end without terminal event → `disconnected` (never `completed`) | `agent/codex_adapter.py:run_codex_stream()` |
| RC-4 | `response.id` never captured → no reconciliation | `response.created` captures `response.id` for `GET /v1/responses/{id}` reconciliation | `agent/codex_adapter.py:run_codex_stream()` |
| RC-5 | No provider-specific reasoning timeout policy | `HERMES_XAI_STREAM_STALE_TIMEOUT` opt-in override for `codex_responses` + `provider in {"xai", "xai-oauth"}`; global default unchanged | `agent/streaming.py:run_stream_attempt()` |

### Safe recovery (run_agent.py)

When a stream ends `disconnected`, `run_conversation` reconciles via `client.responses.retrieve(response_id)` (xAI `GET /v1/responses/{id}`), finalizes **only** if the retrieved status is `completed`, otherwise leaves it `disconnected` for the normal bounded-retry path. `store` remains `False` (no silent server-side response storage). Partial output and the response ID are preserved on the disconnected response.

## Test Results

- `tests/run_agent/test_grok_adapter_reliability.py`: **29 passed** (long reasoning, pauses vs stalls, missing terminal events, interrupted streams/partial output, reconciliation, bounded retries, duplicate-tool prevention, cross-provider compat)
- `tests/run_agent/test_streaming.py`: **63 passed** (watchdog/progress/recovery classification incl. P0.2 checkpoint recovery)
- `tests/run_agent/test_run_agent_codex_responses.py`: **39 passed**
- `tests/run_agent/test_codex_adapter_characterization.py`: **passed**
- `tests/run_agent/test_run_agent.py`: **256 passed** (incl. rewritten `TestCodexStreamNullOutputRecovery` for the new `create(stream=True)` contract)
- Full `tests/run_agent/`: **1035 passed, 6 skipped**
- `tests/agent/`, `tests/test_model_tools.py`, `tests/gateway/`, `tests/tools/`: **6492 passed, 17 skipped** (2 gateway failures in `test_internal_event_bypass_pairing.py` are **pre-existing at HEAD** and unrelated to this change)
- Ruff: no new errors introduced by this change (all remaining errors pre-existing)

## Production Readiness

- Minimal, targeted changes; non-Grok provider behavior preserved.
- No global timeout increases (provider-specific opt-in only); bounded attempt/recovery deadlines retained.
- `store` stays `False`; no silent server-side response storage.
- No live API probes performed; validation is offline/mocked only.
- No commits or pushes made.

Remaining risk: reconciliation depends on xAI honoring `GET /v1/responses/{id}` returning a stable `status` field; if xAI omits `status` on a retrieved response, the code conservatively leaves the stream `disconnected` and falls through to bounded retry.
