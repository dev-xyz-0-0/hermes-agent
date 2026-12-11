# Phase 9: Streaming and Interruptible API Execution Plan (`agent/streaming.py`)

## Ownership & Concurrency Analysis
- **Extracted to `agent/streaming.py`:**
  - `ModelStreamTimeout(TimeoutError)` — re-exported in `run_agent.py` with identical class identity.
  - `interruptible_streaming_api_call(...)` — dispatches `codex_responses` (with `_codex_stream_options` try/finally) vs `_run_stream_attempt`.
- **Retained on `AIAgent` (`run_agent.py`):**
  - `_run_stream_attempt`: Owns live worker threads, `threading.Event`s (`cancelled`, `progress`), shared closure dicts (`result`, `request_client_holder`, `first_delta_fired`, `deltas_were_sent`), and live `self._interrupt_requested` reads. Extracting it would require extensive state copying or changing synchronization semantics.
  - `_interruptible_api_call`: Owns non-streaming worker thread, `self._interrupt_requested` polling, and client lifecycle calls.
