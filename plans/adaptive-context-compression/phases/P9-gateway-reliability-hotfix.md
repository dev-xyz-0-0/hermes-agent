# P9 — Gateway Reliability and Session Lifecycle Hotfix

## Status: PASS (complete; all verification gates passed)

## Incident Summary
- Session summarization timed out 3 consecutive times (~90s per attempt; `attempt N/3 ... category=timeout, retryable=True`).
- Telegram `/new` became unresponsive while systemd reported gateway as running; manual restart required; systemd SIGKILLed MCP subprocesses.
- Holographic Memory "unavailable" error; various read_file/search_files/memory/skill_manage tool errors (secondary).

## Root-cause findings (confirmed)
1. `tools/session_search_tool.py:_summarize_session` — retry loop `max_retries=3`, no hard per-call deadline on `async_call_llm`; a hung socket could exceed the per-attempt budget. **FIXED**: added shared monotonic `total_timeout` deadline + per-call `summary_hard_timeout` via `asyncio.wait_for`, plus backoff sleeps clamped to remaining time.
2. `agent/auxiliary_client.py:async_call_llm` — `effective_timeout` passed to SDK kwargs but no `asyncio.wait_for` hard deadline on the SDK HTTP call. **FIXED**: wrapped `_async_call_with_parameter_recovery(...)` in `asyncio.wait_for(timeout=effective_timeout)`.
3. `gateway/run.py:_finalize_and_evict_cached_agent` — awaited `agent.shutdown_memory_provider` via `run_in_executor` with no deadline. A blocking memory provider shutdown blocked `/new`; compounded by `ThreadPoolExecutor` context-manager `__exit__` calling `shutdown(wait=True)`, which blocked indefinitely after the `wait_for` timeout (the hung thread could not be joined). **FIXED**: wrapped in `asyncio.wait_for(timeout=HERMES_MEMORY_FINALIZE_TIMEOUT, default 30s)`; replaced the `with` context manager with manual executor creation and `executor.shutdown(wait=False, cancel_futures=True)` in a `finally` block, so finalization is truly bounded and `/new` always evicts the agent. On timeout/failure logs a warning and still evicts; never propagates an exception that would break `/new`.
4. `run_agent.py:AIAgent.shutdown_memory_provider` — at-most-once finalization via `_memory_provider_finalization_lock` (pre-existing, unchanged). Memory "unavailable" errors are non-fatal by design.

## Regression caught during validation
- The initial `executor.shutdown(...)` call in a `finally` block broke existing tests that patch `gateway.run.ThreadPoolExecutor` with an `_InlineExecutor` test double lacking `shutdown` (`tests/gateway/test_session_boundary_hooks.py`). **Fix**: guarded shutdown with `getattr(executor, "shutdown", None)` so real executors are bounded while test doubles are tolerated. All 6 previously-failing boundary-hook tests now pass.
- `tests/gateway/test_session_reset_finalize.py::test_finalization_runs_outside_cache_lock` had an inverted assertion (`n == 0`); with the correct implementation the lock is free during finalization so `acquire(blocking=False)` succeeds (`n == 1`). Corrected the assertion to express the intended property: provider code runs OUTSIDE `_agent_cache_lock`.

## Source files modified (applied, verified via `git diff`)
- `tools/session_search_tool.py` — `_summarize_session` hard/total deadlines; added `_get_recovery_timeouts()`.
- `agent/auxiliary_client.py` — `async_call_llm` `asyncio.wait_for` hard deadline; added `import asyncio`.
- `gateway/run.py` — `_finalize_and_evict_cached_agent` bounded `wait_for` + TimeoutError handling + always-evict; non-blocking executor shutdown.
- `tests/tools/test_session_search.py` — `TestSummarizeSessionDeadlines` + `TestRecoveryTimeouts` (37 passed).
- `tests/gateway/test_session_reset_finalize.py` (new) — `TestFinalizeAndEvictCachedAgent` (5 passed).
- `tests/agent/test_auxiliary_client.py` — `TestAsyncCallLlmHardTimeout` (2 new tests).

## Source files NOT modified (by design)
- No automatic restart, no production config change, no service restart, no duplicate infrastructure, no second tool registry.

## Verification results
- Targeted: `pytest tests/tools/test_session_search.py tests/gateway/test_session_expiry_watcher.py tests/gateway/test_gateway_shutdown.py tests/agent/test_auxiliary_client.py tests/gateway/test_session_boundary_hooks.py tests/gateway/test_session_reset_finalize.py -q` → **188 passed**.
- Full suite: `pytest tests/ -q` → **12,417 passed, 31 skipped, 1 xfailed, 0 failures** (0 new failures; verified the 7 initial boundary-hook/approval failures were caused by the executor-shutdown `finally` block and are resolved).
- `ruff check` on modified files: no new errors introduced (22 pre-existing errors elsewhere, untouched).
- `git diff --check`: clean.

## Known limitations
- `/new` is bounded to `HERMES_MEMORY_FINALIZE_TIMEOUT` (default 30s) rather than fully fire-and-forget; control paths always evict the agent and never hang indefinitely.
- The blocked finalization thread lingers as a daemon until it returns (bounded by the timeout); no worker accumulation beyond concurrent finalizations.
- All P9 adaptive/recovery features remain opt-in and disabled by default; legacy behavior unchanged.
