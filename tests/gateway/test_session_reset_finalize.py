"""P9: _finalize_and_evict_cached_agent must never block /new on memory shutdown.

A hung or failing memory provider shutdown must be bounded by
HERMES_MEMORY_FINALIZE_TIMEOUT, and the cached agent must always be evicted
so the next /new (or reset) gets a fresh agent. Memory finalization failure
is non-fatal and must not propagate.
"""

import threading
import time
from unittest.mock import MagicMock

from gateway.run import GatewayRunner


def _make_runner():
    runner = object.__new__(GatewayRunner)
    runner._agent_cache = {}
    runner._agent_cache_lock = threading.Lock()
    runner._background_tasks = set()
    return runner


class TestFinalizeAndEvictCachedAgent:
    async def test_evicts_agent_even_when_finalization_times_out(self, monkeypatch):
        """Simulates a hung memory provider: /new (reset) must still evict the
        agent within the bounded finalization timeout rather than hang until
        manual restart."""
        runner = _make_runner()
        release = threading.Event()
        agent = MagicMock()
        agent.shutdown_memory_provider = MagicMock(side_effect=lambda *a, **k: release.wait(30))

        with runner._agent_cache_lock:
            runner._agent_cache["sess-1"] = (agent, "sig")

        monkeypatch.setenv("HERMES_MEMORY_FINALIZE_TIMEOUT", "1")
        start = time.monotonic()
        await runner._finalize_and_evict_cached_agent("sess-1", [{"role": "user", "content": "hi"}])
        elapsed = time.monotonic() - start
        release.set()  # release the blocked finalization thread

        with runner._agent_cache_lock:
            assert "sess-1" not in runner._agent_cache
        assert elapsed < 3, f"finalization should be bounded by the timeout, took {elapsed:.2f}s"

    async def test_finalization_exception_does_not_propagate(self):
        """Memory provider failure is non-fatal: /new still evicts the agent
        and never raises to the caller."""
        runner = _make_runner()
        agent = MagicMock()
        agent.shutdown_memory_provider = MagicMock(side_effect=RuntimeError("memory backend gone"))

        with runner._agent_cache_lock:
            runner._agent_cache["sess-1"] = (agent, "sig")

        await runner._finalize_and_evict_cached_agent("sess-1", [])

        with runner._agent_cache_lock:
            assert "sess-1" not in runner._agent_cache

    async def test_no_cached_agent_evicts_nothing_without_error(self):
        runner = _make_runner()
        await runner._finalize_and_evict_cached_agent("unknown", [])
        with runner._agent_cache_lock:
            assert "unknown" not in runner._agent_cache

    async def test_agent_without_shutdown_memory_provider_is_still_evicted(self):
        runner = _make_runner()
        agent = MagicMock()
        # No shutdown_memory_provider attribute -> nothing to finalize, but
        # the agent must still be evicted from the cache.
        del agent.shutdown_memory_provider
        with runner._agent_cache_lock:
            runner._agent_cache["sess-1"] = (agent, "sig")

        await runner._finalize_and_evict_cached_agent("sess-1", [])

        with runner._agent_cache_lock:
            assert "sess-1" not in runner._agent_cache

    async def test_finalization_runs_outside_cache_lock(self, monkeypatch):
        """Regression guard: provider code must never run while
        _agent_cache_lock is held (would deadlock the watcher/reset path)."""
        runner = _make_runner()
        lock_acquired_during_finalize = {"n": 0}
        agent = MagicMock()

        def assert_lock_not_held(*a, **k):
            acquired = runner._agent_cache_lock.acquire(blocking=False)
            if acquired:
                lock_acquired_during_finalize["n"] += 1
                runner._agent_cache_lock.release()
            else:
                raise AssertionError("shutdown_memory_provider() ran while _agent_cache_lock was held")

        agent.shutdown_memory_provider.side_effect = assert_lock_not_held
        with runner._agent_cache_lock:
            runner._agent_cache["sess-1"] = (agent, "sig")

        await runner._finalize_and_evict_cached_agent("sess-1", [])

        # shutdown_memory_provider() runs OUTSIDE _agent_cache_lock (correct),
        # so the lock is free and acquirable during finalization -> n == 1.
        # If the implementation held the lock during finalization, acquire()
        # would fail, n would stay 0, and the watcher/reset path would deadlock.
        assert lock_acquired_during_finalize["n"] == 1
        with runner._agent_cache_lock:
            assert "sess-1" not in runner._agent_cache
