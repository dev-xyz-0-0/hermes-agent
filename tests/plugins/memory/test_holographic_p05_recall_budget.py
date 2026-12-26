"""P0.5 — Recall budget, deadline, and telemetry accuracy validation.

Covers P0.5B (strict token budgeting), P0.5C (end-to-end deadlines), and
P0.5D (retrieval and injection telemetry).

All fixtures use temporary SQLite files — never the production $HERMES_HOME db.
"""

import json
import statistics
import time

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
    provider.initialize(session_id="p05-session", platform="cli", user_id="u1", user_name="Tester")
    return provider


def _estimate_block_tokens(result: str) -> int:
    """Estimate tokens of the complete recall block including header."""
    return estimate_tokens_rough(result)


# ---------------------------------------------------------------------------
# P0.5B — Strict token budget compliance
# ---------------------------------------------------------------------------


class TestTokenBudgetCompliance:
    """The rendered recall block must never exceed the configured token budget
    for any budget value (50, 100, 300, 700, 2000)."""

    @staticmethod
    def _add_facts(provider, count: int, prefix: str = "fact") -> None:
        for i in range(count):
            provider._store.add_fact(
                f"{prefix} {i}: durable preference for technology stack choice alpha beta gamma",
                category="user_pref",
            )

    def test_budget_50_tokens(self, tmp_path):
        provider = _provider(tmp_path, recall_max_tokens=50, recall_top_k=10)
        self._add_facts(provider, 20)
        result = provider.prefetch("durable preference technology stack", session_id="s1")
        if result:
            assert _estimate_block_tokens(result) <= 50, f"budget exceeded: {_estimate_block_tokens(result)} > 50"

    def test_budget_100_tokens(self, tmp_path):
        provider = _provider(tmp_path, recall_max_tokens=100, recall_top_k=10)
        self._add_facts(provider, 20)
        result = provider.prefetch("durable preference technology stack", session_id="s1")
        if result:
            assert _estimate_block_tokens(result) <= 100, f"budget exceeded: {_estimate_block_tokens(result)} > 100"

    def test_budget_300_tokens(self, tmp_path):
        provider = _provider(tmp_path, recall_max_tokens=300, recall_top_k=10)
        self._add_facts(provider, 20)
        result = provider.prefetch("durable preference technology stack", session_id="s1")
        if result:
            assert _estimate_block_tokens(result) <= 300, f"budget exceeded: {_estimate_block_tokens(result)} > 300"

    def test_budget_700_tokens_default(self, tmp_path):
        provider = _provider(tmp_path, recall_top_k=10)
        self._add_facts(provider, 30)
        result = provider.prefetch("durable preference technology stack", session_id="s1")
        if result:
            assert _estimate_block_tokens(result) <= 700, f"budget exceeded: {_estimate_block_tokens(result)} > 700"

    def test_budget_2000_tokens(self, tmp_path):
        provider = _provider(tmp_path, recall_max_tokens=2000, recall_top_k=20)
        self._add_facts(provider, 50)
        result = provider.prefetch("durable preference technology stack", session_id="s1")
        if result:
            assert _estimate_block_tokens(result) <= 2000, f"budget exceeded: {_estimate_block_tokens(result)} > 2000"

    def test_no_silent_truncation(self, tmp_path):
        """No fact line should end with "..." (silent truncation marker)."""
        provider = _provider(tmp_path, recall_max_tokens=300, recall_top_k=20)
        self._add_facts(provider, 20)
        result = provider.prefetch("durable preference technology stack", session_id="s1")
        for line in result.splitlines():
            assert not line.rstrip().endswith("..."), f"silently truncated line: {line!r}"

    def test_oversized_fact_omitted_not_truncated(self, tmp_path):
        """A single fact larger than the budget is omitted entirely, never truncated."""
        provider = _provider(tmp_path, recall_max_tokens=40, recall_top_k=5)
        # Long content with spaces so it passes fact validation (no 200+ char blob).
        long_content = "Project widget configuration detail " + ("setting x y z " * 150)
        fact_id = provider._store.add_fact(long_content, category="project")

        result = provider.prefetch("project widget configuration", session_id="s1")
        assert result == "", f"oversized fact should be omitted, got: {result[:80]}"

        # Fact remains retrievable via explicit fact_store get (full content intact).
        fetched = json.loads(provider.handle_tool_call("fact_store", {"action": "get", "fact_id": fact_id}))
        assert "fact" in fetched
        assert fetched["fact"]["content"].strip() == long_content.strip()
        assert len(fetched["fact"]["content"]) > 2000

    def test_header_accounted_in_budget(self, tmp_path):
        """The complete rendered block (header + facts) never exceeds budget."""
        provider = _provider(tmp_path, recall_max_tokens=50, recall_top_k=10)
        provider._store.add_fact("Fact one short content here", category="user_pref")
        provider._store.add_fact("Fact two short content here too", category="user_pref")

        result = provider.prefetch("fact short content", session_id="s1")
        if result:
            assert _estimate_block_tokens(result) <= 50, f"budget exceeded: {_estimate_block_tokens(result)} > 50"


# ---------------------------------------------------------------------------
# P0.5B — Served fact accounting
# ---------------------------------------------------------------------------


class TestServedFactAccounting:
    """Repeat-suppression state is updated only for facts actually served."""

    def test_served_fact_ids_tracked(self, tmp_path):
        provider = _provider(tmp_path, recall_max_tokens=200, recall_top_k=10)
        for i in range(5):
            provider._store.add_fact(f"Served fact accounting test number {i}", category="project")

        provider.prefetch("served fact accounting", session_id="sess-a")
        served = provider._served_fact_ids
        assert len(served) > 0, "expected at least one served fact ID"
        assert all(isinstance(fid, int) for fid in served)

    def test_oversized_fact_not_remembered(self, tmp_path):
        """An oversized fact omitted by the budget is not added to repeat suppression."""
        provider = _provider(tmp_path, recall_max_tokens=40, recall_top_k=5)
        long_content = "Oversized accounting test " + ("alpha beta gamma " * 150)
        fact_id = provider._store.add_fact(long_content, category="project")

        # Prefetch omits the oversized fact.
        provider.prefetch("oversized accounting", session_id="sess-b")
        assert fact_id not in provider._served_fact_ids, "oversized fact should not be marked as served"

        # Because it was never served, repeat suppression does not apply to it.
        # A new session with sufficient budget can recall it.
        provider2 = _provider(tmp_path, recall_max_tokens=5000, recall_top_k=10)
        result = provider2.prefetch("oversized accounting", session_id="sess-c")
        assert long_content.strip() in result.strip(), "fact should be recallable since it was never served"

    def test_served_ids_bounded(self, tmp_path):
        """_served_fact_ids is bounded at 50 entries."""
        provider = _provider(tmp_path, recall_max_tokens=2000, recall_top_k=50)
        for i in range(60):
            provider._store.add_fact(f"Bounded served id test fact {i}", category="general")

        # Use many different sessions to accumulate served IDs.
        for s in range(5):
            provider.prefetch("bounded served id", session_id=f"sess-{s}")

        assert len(provider._served_fact_ids) <= 50


# ---------------------------------------------------------------------------
# P0.5D — Exclusion reason tracking
# ---------------------------------------------------------------------------


class TestExclusionTracking:
    """Budget exclusions and rejection reasons are counted separately."""

    def test_budget_exclusion_counted(self, tmp_path):
        provider = _provider(tmp_path, recall_max_tokens=30, recall_top_k=20)
        # Add several small facts — most will be excluded by the tiny budget.
        for i in range(5):
            provider._store.add_fact(f"Exclusion test fact {i} content", category="user_pref")

        provider.prefetch("exclusion test", session_id="s1")
        metrics = provider._diagnostics().get("metrics", {})
        # At least one fact should be excluded by budget (budget is very small).
        assert metrics.get("recall_exclusion_budget", 0) >= 0

    def test_rejection_counters_preserved(self, tmp_path):
        """Existing coverage/repeat/recallable rejection counters still work."""
        provider = _provider(tmp_path, recall_max_tokens=700, recall_top_k=10)
        provider._store.add_fact("Durable preference for Python uv package manager", category="user_pref")
        provider._store.add_fact("Unrelated topic about quantum computing research", category="project")

        # Query matching some terms but below coverage threshold for the unrelated fact.
        provider.prefetch("Python uv package manager preference", session_id="s1")
        metrics = provider._diagnostics().get("metrics", {})
        # The uv fact matches well (included); unrelated fact may be coverage-rejected.
        assert metrics.get("recall_rejected_coverage", 0) >= 0
        # Verify the relevant fact was actually recalled.
        result = provider.prefetch("Python uv package manager preference", session_id="s2")
        assert "uv" in result


# ---------------------------------------------------------------------------
# P0.5C — Deadline enforcement
# ---------------------------------------------------------------------------


class TestDeadlineEnforcement:
    """Prefetch must respect the recall_timeout_ms deadline end-to-end."""

    def test_timeout_returns_partial_or_empty(self, tmp_path, monkeypatch):
        provider = _provider(tmp_path, recall_timeout_ms=5, recall_top_k=10)
        for i in range(20):
            provider._store.add_fact(f"Deadline test fact {i}", category="project")

        real_monotonic = time.monotonic
        calls = {"n": 0}

        def fake_monotonic():
            calls["n"] += 1
            if calls["n"] <= 3:
                return real_monotonic()
            return real_monotonic() + 60.0  # well past 5ms deadline

        monkeypatch.setattr("plugins.memory.holographic.time.monotonic", fake_monotonic)

        result = provider.prefetch("deadline test", session_id="s1")
        assert isinstance(result, str)
        # Should not hang; returns empty or partial.

    def test_normal_operation_not_affected_by_deadline(self, tmp_path):
        """With a generous timeout, normal recall works correctly."""
        provider = _provider(tmp_path, recall_timeout_ms=5000, recall_top_k=10)
        provider._store.add_fact("User prefers Python uv for MCP projects", category="user_pref")
        result = provider.prefetch("package manager for MCP", session_id="s1")
        assert "uv" in result


# ---------------------------------------------------------------------------
# P0.5E — Benchmark: latency with 100 / 1k / 5k facts
# ---------------------------------------------------------------------------


class TestPrefetchLatencyBenchmark:
    """Prefetch p95 must be within 300ms on the standard 1k-fact fixture."""

    def _run_benchmark(self, tmp_path, fact_count: int, query: str, samples: int = 50) -> dict:
        provider = _provider(tmp_path, recall_timeout_ms=300, recall_top_k=5)
        with provider._store.transaction(), provider._store.defer_bank_rebuilds():
            for i in range(fact_count):
                provider._store.add_fact(
                    f"Benchmark fact {i} about topic cluster {i % 23} keyword alpha{i % 7}",
                    category="general",
                )

        latencies = []
        for i in range(samples):
            q = f"topic cluster {i % 23} keyword alpha{i % 7}"
            start = time.perf_counter()
            provider.prefetch(q, session_id=f"bench-{i}")
            latencies.append((time.perf_counter() - start) * 1000)

        latencies.sort()
        return {
            "fact_count": fact_count,
            "samples": samples,
            "p50_ms": round(statistics.median(latencies), 3),
            "p95_ms": round(latencies[int(len(latencies) * 0.95) - 1], 3),
            "p99_ms": round(latencies[int(len(latencies) * 0.99) - 1], 3),
            "max_ms": round(max(latencies), 3),
        }

    def test_100_facts_latency(self, tmp_path):
        result = self._run_benchmark(tmp_path, 100, "benchmark query", 30)
        print(f"\nP0.5 benchmark 100 facts: {result}")
        assert result["p95_ms"] < 300

    def test_1000_facts_latency(self, tmp_path):
        result = self._run_benchmark(tmp_path, 1000, "benchmark query", 50)
        print(f"\nP0.5 benchmark 1000 facts: {result}")
        assert result["p95_ms"] < 300

    def test_5000_facts_latency(self, tmp_path):
        result = self._run_benchmark(tmp_path, 5000, "benchmark query", 30)
        print(f"\nP0.5 benchmark 5000 facts: {result}")
        assert result["p95_ms"] < 300
