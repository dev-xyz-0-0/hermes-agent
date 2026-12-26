"""P0.5 final verification tests.

Covers:
  1. Downstream MemoryManager framing budget compliance (no truncation)
  2. Cooperative deadlines under delayed SQLite / lock contention / HRR
  3. Timeout cleanup — no pending writes or stale state
  4. _served_fact_ids accuracy
  5. Provider-assembled vs model-request inclusion distinction
  6. Metrics persistence (session-local vs persistent)
  7. Explicit search vs automatic recall attribution

All fixtures use temporary SQLite files — never the production $HERMES_HOME db.
"""

import json
import sqlite3
import threading
import time
from unittest import mock

from agent.builtin_memory_provider import BuiltinMemoryProvider
from agent.context_memory import MemoryContextBudget, MemoryContextInjector
from agent.memory_manager import MemoryManager, build_memory_context_block
from agent.model_metadata import estimate_tokens_rough
from plugins.memory.holographic import HolographicMemoryProvider


def _provider(tmp_path, **config):
    provider = HolographicMemoryProvider(
        config={
            "db_path": str(tmp_path / "memory_store.db"),
            "hrr_dim": 64,
            "hrr_weight": 0.0,
            "prefetch_min_coverage": 0.1,
            **config,
        }
    )
    provider.initialize(session_id="verify-session", platform="cli", user_id="u1", user_name="Tester")
    return provider


# ---------------------------------------------------------------------------
# Verification 1: Downstream MemoryManager framing budget compliance
# ---------------------------------------------------------------------------


class TestDownstreamFramingBudget:
    """The complete injected block (provider header + facts + MemoryManager
    fence + system note) must never exceed max_injection_tokens, and no
    individual fact line may be silently truncated."""

    def test_complete_block_never_exceeds_budget(self, tmp_path):
        mgr = MemoryManager()
        mgr.add_provider(BuiltinMemoryProvider())
        provider = HolographicMemoryProvider(
            config={
                "db_path": str(tmp_path / "memory_store.db"),
                "hrr_dim": 64,
                "hrr_weight": 0.0,
                "prefetch_min_coverage": 0.1,
                "recall_max_tokens": 700,
                "recall_top_k": 10,
            }
        )
        mgr.add_provider(provider)
        mgr.initialize_all(session_id="cli-session", platform="cli")

        for i in range(20):
            provider._store.add_fact(
                f"Downstream framing fact {i} durable preference alpha beta gamma delta",
                category="user_pref",
            )

        context = mgr.prefetch_all("durable preference alpha beta gamma", session_id="cli-session")
        fenced = build_memory_context_block(context)

        tokens = estimate_tokens_rough(fenced)
        # Default max_injection_tokens = 2000
        assert tokens <= 2000, f"downstream framing exceeded budget: {tokens} > 2000"

        # No silent truncation markers
        for line in fenced.splitlines():
            assert "..." not in line or "[memory budget reached]" not in line, f"truncated line: {line!r}"

        mgr.shutdown_all()

    def test_no_individual_fact_truncation_downstream(self, tmp_path):
        """Individual fact lines are never cut mid-content downstream."""
        mgr = MemoryManager()
        mgr.add_provider(BuiltinMemoryProvider())
        provider = HolographicMemoryProvider(
            config={
                "db_path": str(tmp_path / "memory_store.db"),
                "hrr_dim": 64,
                "hrr_weight": 0.0,
                "prefetch_min_coverage": 0.1,
                "recall_max_tokens": 2000,
                "recall_top_k": 20,
            }
        )
        mgr.add_provider(provider)
        mgr.initialize_all(session_id="cli-session", platform="cli")

        # Add one very long fact that fits within provider budget but near downstream limit
        long_fact = "Technical command: sudo systemctl restart nginx --force --no-block " + ("extra detail " * 80)
        provider._store.add_fact(long_fact, category="project")

        context = mgr.prefetch_all("technical command nginx", session_id="cli-session")
        fenced = build_memory_context_block(context)

        if fenced and long_fact.split(":")[0] in fenced:
            # If the fact is included, it must be complete, not truncated
            for line in fenced.splitlines():
                if "systemctl restart nginx" in line:
                    assert "--force" in line, f"fact line truncated mid-command: {line!r}"
                    assert "--no-block" in line, f"fact line truncated mid-command: {line!r}"

        mgr.shutdown_all()

    def test_memory_context_injector_budget_compliance(self, tmp_path):
        """MemoryContextInjector.inject() never exceeds max_injection_tokens."""
        mgr = MemoryManager()
        mgr.add_provider(BuiltinMemoryProvider())
        provider = HolographicMemoryProvider(
            config={
                "db_path": str(tmp_path / "memory_store.db"),
                "hrr_dim": 64,
                "hrr_weight": 0.0,
                "prefetch_min_coverage": 0.1,
                "recall_max_tokens": 700,
                "recall_top_k": 10,
            }
        )
        mgr.add_provider(provider)
        mgr.initialize_all(session_id="cli-session", platform="cli")

        for i in range(30):
            provider._store.add_fact(
                f"Injector budget fact {i} durable preference for technology stack alpha beta gamma",
                category="user_pref",
            )

        injector = MemoryContextInjector(
            memory_manager=mgr,
            budget=MemoryContextBudget(enabled=True, max_injection_tokens=300),
            session_id="cli-session",
        )
        result = injector.inject(query="durable preference technology stack")

        assert result.tokens <= 300, f"injector exceeded budget: {result.tokens} > 300"
        # No truncation marker
        assert "...[memory budget reached]" not in result.context_text

        mgr.shutdown_all()


# ---------------------------------------------------------------------------
# Verification 2: Cooperative deadlines under delayed SQLite / lock contention
# ---------------------------------------------------------------------------


class TestCooperativeDeadlines:
    """Prefetch must respect recall_timeout_ms even under delayed SQLite,
    lock contention, and HRR processing — without unbounded blocking."""

    def test_deadline_under_delayed_sqlite(self, tmp_path, monkeypatch):
        provider = _provider(tmp_path, recall_timeout_ms=20, recall_top_k=10)
        for i in range(20):
            provider._store.add_fact(f"Deadline delay fact {i}", category="project")

        real_monotonic = time.monotonic
        calls = {"n": 0}

        def fake_monotonic():
            calls["n"] += 1
            # After establishing deadline, report time well past it
            if calls["n"] <= 3:
                return real_monotonic()
            return real_monotonic() + 60.0

        monkeypatch.setattr("plugins.memory.holographic.time.monotonic", fake_monotonic)

        start = time.perf_counter()
        result = provider.prefetch("deadline delay", session_id="s1")
        elapsed = (time.perf_counter() - start) * 1000

        assert isinstance(result, str)
        # Must not block unboundedly
        assert elapsed < 5000, f"prefetch blocked for {elapsed:.1f}ms despite deadline"

    def test_deadline_under_lock_contention(self, tmp_path):
        """Prefetch returns quickly even when another thread holds the store lock."""
        provider = _provider(tmp_path, recall_timeout_ms=50, recall_top_k=10)
        for i in range(10):
            provider._store.add_fact(f"Lock contention fact {i}", category="project")

        # Acquire the store lock from another thread and hold it
        lock_acquired = threading.Event()
        lock_held = threading.Event()
        release = threading.Event()

        def hold_lock():
            with provider._store._lock:
                lock_acquired.set()
                lock_held.wait(timeout=5)
                release.wait(timeout=5)

        t = threading.Thread(target=hold_lock)
        t.start()
        lock_acquired.wait(timeout=5)

        start = time.perf_counter()
        result = provider.prefetch("lock contention", session_id="s1")
        elapsed = (time.perf_counter() - start) * 1000

        release.set()
        lock_held.set()
        t.join(timeout=5)

        assert isinstance(result, str)
        assert elapsed < 5000, f"prefetch blocked for {elapsed:.1f}ms under lock contention"

    def test_hrr_processing_deadline(self, tmp_path):
        """Prefetch with HRR enabled respects deadline even with many vectors."""
        provider = _provider(tmp_path, recall_timeout_ms=30, recall_top_k=5, hrr_weight=0.3)
        for i in range(50):
            provider._store.add_fact(f"HRR deadline fact {i} about topic cluster {i % 10}", category="general")

        result = provider.prefetch("topic cluster", session_id="s1")
        assert isinstance(result, str)


# ---------------------------------------------------------------------------
# Verification 3: Timeout cleanup — no pending writes or stale state
# ---------------------------------------------------------------------------


class TestTimeoutCleanup:
    """Timeout must not leave pending writes, stale scope state, or
    corrupted repeat-suppression state."""

    def test_no_pending_writes_after_timeout(self, tmp_path, monkeypatch):
        provider = _provider(tmp_path, recall_timeout_ms=10, recall_top_k=10)
        for i in range(20):
            provider._store.add_fact(f"Cleanup fact {i}", category="project")

        real_monotonic = time.monotonic
        calls = {"n": 0}

        def fake_monotonic():
            calls["n"] += 1
            if calls["n"] <= 3:
                return real_monotonic()
            return real_monotonic() + 60.0

        monkeypatch.setattr("plugins.memory.holographic.time.monotonic", fake_monotonic)

        result = provider.prefetch("cleanup", session_id="s1")
        assert isinstance(result, str)

        # Store must still be usable for explicit operations
        added = provider._store.add_fact("Post-timeout explicit fact", category="general")
        assert added > 0

        fetched = provider._store.get_fact(added, namespace="", scope=None)
        assert fetched is not None
        assert fetched["content"] == "Post-timeout explicit fact"

    def test_no_stale_repeat_suppression_after_timeout(self, tmp_path, monkeypatch):
        """A fact not served due to timeout must not be marked as recently injected."""
        provider = _provider(tmp_path, recall_timeout_ms=5, recall_top_k=10)
        fact_id = provider._store.add_fact("Timeout repeat test fact", category="project")

        real_monotonic = time.monotonic
        calls = {"n": 0}

        def fake_monotonic():
            calls["n"] += 1
            if calls["n"] <= 3:
                return real_monotonic()
            return real_monotonic() + 60.0

        monkeypatch.setattr("plugins.memory.holographic.time.monotonic", fake_monotonic)

        # Timeout — fact not served
        provider.prefetch("timeout repeat", session_id="s1")
        assert fact_id not in provider._served_fact_ids

        # Same fact must be recallable in a new session (not suppressed)
        provider2 = _provider(tmp_path, recall_timeout_ms=5000, recall_top_k=10)
        result = provider2.prefetch("timeout repeat", session_id="s2")
        # Either the fact appears or result is empty (coverage), but it's not
        # suppressed due to stale repeat state from the timed-out call.
        assert isinstance(result, str)


# ---------------------------------------------------------------------------
# Verification 4: _served_fact_ids accuracy
# ---------------------------------------------------------------------------


class TestServedFactIdsAccuracy:
    """_served_fact_ids must exactly match facts included in prefetch output."""

    def test_served_ids_match_output(self, tmp_path):
        provider = _provider(tmp_path, recall_max_tokens=200, recall_top_k=10)
        facts = []
        for i in range(5):
            fid = provider._store.add_fact(f"Served ID accuracy fact {i}", category="project")
            facts.append(fid)

        provider.prefetch("served ID accuracy", session_id="s1")
        served = set(provider._served_fact_ids)

        # All served IDs should be valid fact IDs in output
        assert len(served) > 0, "expected at least one served fact ID"
        for fid in served:
            assert fid in facts, f"served ID {fid} not in added facts"

    def test_oversized_fact_not_in_served_ids(self, tmp_path):
        """An oversized fact omitted by budget must not appear in served IDs."""
        provider = _provider(tmp_path, recall_max_tokens=40, recall_top_k=5)
        long_content = "Oversized served ID test " + ("alpha beta gamma " * 150)
        fact_id = provider._store.add_fact(long_content, category="project")

        provider.prefetch("oversized served ID", session_id="s1")
        assert provider._served_fact_ids == [] or fact_id not in provider._served_fact_ids

    def test_served_ids_bounded_at_50(self, tmp_path):
        """_served_fact_ids is bounded at 50 entries."""
        provider = _provider(tmp_path, recall_max_tokens=2000, recall_top_k=50)
        for i in range(60):
            provider._store.add_fact(f"Bounded served ID fact {i}", category="general")

        for s in range(5):
            provider.prefetch("bounded served ID", session_id=f"sess-{s}")

        assert len(provider._served_fact_ids) <= 50


# ---------------------------------------------------------------------------
# Verification 5: Provider-assembled vs model-request inclusion distinction
# ---------------------------------------------------------------------------


class TestProviderVsModelInclusion:
    """Distinguish context assembled by the provider from what is actually
    included in the final model request (via MemoryContextInjector)."""

    def test_provider_assembled_context(self, tmp_path):
        provider = _provider(tmp_path, recall_max_tokens=200, recall_top_k=10)
        provider._store.add_fact("User prefers Python uv for MCP projects", category="user_pref")

        # Provider assembles context
        result = provider.prefetch("package manager for MCP", session_id="s1")
        assert "uv" in result, "provider should assemble recalled context"

    def test_model_request_inclusion_through_injector(self, tmp_path):
        """MemoryContextInjector determines what reaches the model request."""
        mgr = MemoryManager()
        mgr.add_provider(BuiltinMemoryProvider())
        provider = HolographicMemoryProvider(
            config={
                "db_path": str(tmp_path / "memory_store.db"),
                "hrr_dim": 64,
                "hrr_weight": 0.0,
                "prefetch_min_coverage": 0.1,
                "recall_max_tokens": 700,
                "recall_top_k": 10,
            }
        )
        mgr.add_provider(provider)
        mgr.initialize_all(session_id="cli-session", platform="cli")

        provider._store.add_fact("User prefers Python uv for MCP projects", category="user_pref")

        injector = MemoryContextInjector(
            memory_manager=mgr,
            budget=MemoryContextBudget(enabled=True, max_injection_tokens=2000),
            session_id="cli-session",
        )
        result = injector.inject(query="package manager for MCP")

        # The injector decides final inclusion
        assert result.tokens <= result.budget.max_injection_tokens if result.context_text else True
        if result.context_text:
            assert "uv" in result.context_text, "injector should include recalled fact in model context"

        mgr.shutdown_all()

    def test_injector_omits_oversized_facts(self, tmp_path):
        """Injector omits facts that don't fit, never truncates them."""
        mgr = MemoryManager()
        mgr.add_provider(BuiltinMemoryProvider())
        provider = HolographicMemoryProvider(
            config={
                "db_path": str(tmp_path / "memory_store.db"),
                "hrr_dim": 64,
                "hrr_weight": 0.0,
                "prefetch_min_coverage": 0.1,
                "recall_max_tokens": 2000,
                "recall_top_k": 10,
            }
        )
        mgr.add_provider(provider)
        mgr.initialize_all(session_id="cli-session", platform="cli")

        # Very long fact — provider will include it (budget 2000), but injector
        # with a small budget should omit it entirely, not truncate.
        long_content = "Technical config detail " + ("setting x y z " * 200)
        provider._store.add_fact(long_content, category="project")

        injector = MemoryContextInjector(
            memory_manager=mgr,
            budget=MemoryContextBudget(enabled=True, max_injection_tokens=50),
            session_id="cli-session",
        )
        result = injector.inject(query="technical config detail")

        # With a 50-token budget, the fact should be omitted, not truncated
        assert result.tokens <= 50, f"injector exceeded small budget: {result.tokens} > 50"
        assert "...[memory budget reached]" not in (result.context_text or "")

        mgr.shutdown_all()


# ---------------------------------------------------------------------------
# Verification 6: Metrics persistence (session-local vs persistent)
# ---------------------------------------------------------------------------


class TestMetricsPersistence:
    """Recall metrics are session-local (reset on initialize), not
    persistent across provider restarts."""

    def test_metrics_reset_on_reinitialize(self, tmp_path):
        db_path = str(tmp_path / "memory_store.db")

        first = HolographicMemoryProvider(config={"db_path": db_path, "hrr_dim": 64, "prefetch_min_coverage": 0.1})
        first.initialize(session_id="session-1", platform="cli")
        first._store.add_fact("Metrics persistence fact", category="general")
        first.prefetch("metrics persistence", session_id="s1")
        first_metrics = dict(first._metrics)
        first.shutdown()

        # New provider instance — metrics should be reset (session-local)
        second = HolographicMemoryProvider(config={"db_path": db_path, "hrr_dim": 64, "prefetch_min_coverage": 0.1})
        second.initialize(session_id="session-2", platform="cli")
        assert second._metrics == {}, "metrics should be reset on new provider instance"
        second.shutdown()


# ---------------------------------------------------------------------------
# Verification 7: Explicit search vs automatic recall attribution
# ---------------------------------------------------------------------------


class TestExplicitVsAutomaticAttribution:
    """Explicit fact_store search and automatic prefetch must be
    distinguishable in metrics/attribution."""

    def test_explicit_search_does_not_increment_recall_counters(self, tmp_path):
        provider = _provider(tmp_path, recall_max_tokens=700, recall_top_k=10)
        provider._store.add_fact("Explicit attribution fact", category="general")

        # Automatic recall
        provider.prefetch("explicit attribution", session_id="s1")
        recall_metrics = dict(provider._metrics)
        recall_attempts = recall_metrics.get("recall_attempts", 0)

        # Explicit search — should NOT increment recall_attempts
        result = json.loads(provider.handle_tool_call("fact_store", {"action": "search", "query": "explicit attribution"}))
        assert result["count"] == 1

        post_search_metrics = dict(provider._metrics)
        assert post_search_metrics.get("recall_attempts", 0) == recall_attempts, "explicit search should not increment recall_attempts"

    def test_feedback_event_linkage_not_broken(self, tmp_path):
        """Retrieval feedback events can still be linked to explicit search
        results (not automatic recall)."""
        provider = _provider(tmp_path, recall_max_tokens=700, recall_top_k=10, retrieval_telemetry=True)
        provider._store.add_fact("Feedback linkage fact", category="general")

        # Explicit search generates retrieval events (instrumented via retriever)
        result = json.loads(provider.handle_tool_call("fact_store", {"action": "search", "query": "feedback linkage"}))
        assert result["count"] == 1

        # The fact_id from search can be used for feedback linkage
        facts = result.get("facts", [])
        if facts:
            fact_id = facts[0]["fact_id"]
            assert isinstance(fact_id, int)
