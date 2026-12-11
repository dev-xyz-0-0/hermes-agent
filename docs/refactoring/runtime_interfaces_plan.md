# Phase 11A — Runtime Interfaces Plan

## Architectural Strategy

The previous pure-function and callback-heavy extraction strategy has reached diminishing returns for stateful execution methods (`_run_stream_attempt`, `_interruptible_api_call`, `_execute_tool_calls_sequential`, `_execute_tool_calls_concurrent`).

Stateful execution components may accept an existing `AIAgent` instance through a narrowly scoped structural typing interface (`typing.Protocol`, non-runtime-checkable) when:
1. The required runtime interface is explicitly documented.
2. There is no reverse import into `run_agent.py`.
3. Existing state remains owned by `AIAgent`.
4. Existing mutations and synchronization semantics are preserved.
5. Existing monkeypatch targets remain effective.
6. Existing subclass dispatch remains effective.
7. No new persistent mutable state is introduced.
8. `AIAgent` is not required to inherit from the Protocol.

## P11A.1 — Dependency Inventory

### `_run_stream_attempt`
- **Direct `self` attribute reads:**
  - `self.api_mode`
  - `self.model`
  - `self.session_id` (via `getattr(self, "session_id", None)`)
  - `self.context_compressor` (via `getattr(self, "context_compressor", None)`)
  - `self._model_input_estimate` (via `getattr(self, "_model_input_estimate", None)`)
  - `self._interrupt_requested` (live read inside worker loop and controlling loop)
  - `self.stream_delta_callback`
  - `self._anthropic_client`
- **Direct `self` attribute writes:**
  - `self._model_wait`
  - `self._reasoning_deltas_fired`
- **Bound method calls (polymorphic dispatch preserved):**
  - `self._touch_activity(label)`
  - `self._api_timeout_seconds()`
  - `self._create_request_openai_client(reason=..., **client_options)`
  - `self._close_request_openai_client(client, reason=...)`
  - `self._replace_primary_openai_client(reason=...)`
  - `self._fire_reasoning_delta(text)`
  - `self._fire_tool_gen_started(name)`
  - `self._fire_stream_delta(text)`
  - `self._has_stream_consumers()`
  - `self._run_codex_stream(...)`
  - `self._try_refresh_anthropic_client_credentials()`
  - `self._emit_status(msg)`
  - `self._safe_print(msg)`
  - `self._interruptible_api_call(api_kwargs)`
- **Module-global / patchable dependencies:**
  - `time` (`run_agent.time` — `time.monotonic()`)
  - `threading` (`threading.Event`, `threading.Thread`)
  - `os` (`os.getenv`)
  - `uuid` (`uuid.uuid4`)
  - `logger` (`run_agent.logger`)
  - `ModelStreamTimeout` (defined in `agent/streaming.py`, re-exported in `run_agent.py`)
  - `SimpleNamespace`

### `_interruptible_api_call`
- **Direct `self` attribute reads:**
  - `self.api_mode`
  - `self._codex_stream_options` (via `getattr(self, "_codex_stream_options", {})`)
  - `self._interrupt_requested` (live read)
  - `self._anthropic_client`
  - `self._anthropic_api_key`
  - `self._anthropic_base_url` (via `getattr(self, "_anthropic_base_url", None)`)
- **Direct `self` attribute writes:**
  - `self._anthropic_client` (replaced on interrupt abort)
- **Bound method calls:**
  - `self._run_stream_attempt(api_kwargs, **...)`
  - `self._anthropic_messages_create(api_kwargs)`
  - `self._create_request_openai_client(reason=...)`
  - `self._close_request_openai_client(client, reason=...)`
- **Module-global / local imports:**
  - `threading.Thread`
  - `agent.anthropic_adapter.build_anthropic_client`

## P11A.2 — `StreamingRuntime` Protocol

`StreamingRuntime` is defined in `agent/streaming.py` as a non-runtime-checkable `typing.Protocol`.
- **Lifetime:** Per-call / per-attempt; `agent/streaming.py` does not store `StreamingRuntime` references persistently.
- **Ownership:** `AIAgent` retains exclusive ownership of `_model_wait`, `_reasoning_deltas_fired`, `_interrupt_requested`, `_anthropic_client`, and all callbacks.
- **Module-global compatibility:** `run_stream_attempt` accepts `time_mod` and `logger_obj` (or defaults to `time` / `logging.getLogger("run_agent")` when not injected) so `run_agent.time` and `run_agent.logger` monkeypatches remain effective.
