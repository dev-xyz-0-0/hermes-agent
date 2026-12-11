# Phase 9 & 11B — Streaming Extraction Plan

## Completed in Phase 9
- `ModelStreamTimeout` moved to `agent/streaming.py` and re-exported in `run_agent.py`.
- `interruptible_streaming_api_call` extracted to `agent/streaming.py`.

## Completed in Phase 11B
- `StreamingRuntime` Protocol defined in `agent/streaming.py` (narrow structural typing interface, non-runtime-checkable, per-call lifetime).
- `run_stream_attempt` extracted to `agent/streaming.py` (full implementation of `_run_stream_attempt`, preserving worker threads, `threading.Event`, shared closure dicts, live `runtime._interrupt_requested` reads, `time_mod` and `logger_obj` runtime injection, and `ModelStreamTimeout` identity).
- `AIAgent._run_stream_attempt` retained as a thin compatibility delegate.

## Retained on AIAgent (Documented Incompatibility)
- `AIAgent._interruptible_api_call` (58 lines) is retained on `AIAgent` because existing tests (`TestAnthropicInterruptHandler.test_interruptible_has_anthropic_branch` and `test_interruptible_rebuilds_anthropic_client` in `tests/run_agent/test_run_agent.py`) use `inspect.getsource(AIAgent._interruptible_api_call)` to assert `"anthropic_messages" in source` and `"build_anthropic_client" in source`.
