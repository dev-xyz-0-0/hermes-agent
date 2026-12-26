"""P0.5 benchmark: recall budget compliance and latency across fact counts.

Usage:
    .venv/bin/python research/holographic_v2/recall/benchmark_p05.py

Produces:
    research/holographic_v2/recall/p05-benchmark-results.json
"""

import json
import statistics
import tempfile
import time
from pathlib import Path

from agent.model_metadata import estimate_tokens_rough
from plugins.memory.holographic import HolographicMemoryProvider


def _make_provider(tmp_path, **config):
    provider = HolographicMemoryProvider(
        config={
            "db_path": str(tmp_path / "memory_store.db"),
            "hrr_dim": 64,
            "hrr_weight": 0.0,
            "prefetch_min_coverage": 0.1,
            **config,
        }
    )
    provider.initialize(session_id="bench-session", platform="cli", user_id="u1", user_name="Tester")
    return provider


def _block_tokens(result: str) -> int:
    return estimate_tokens_rough(result)


def _budget_sweep(tmp_path):
    """Verify 100% budget compliance across budgets 50/100/300/700/2000."""
    results = {}
    for budget in (50, 100, 300, 700, 2000):
        provider = _make_provider(tmp_path, recall_max_tokens=budget, recall_top_k=20)
        for i in range(30):
            provider._store.add_fact(
                f"Budget sweep fact {i} durable preference for technology stack alpha beta gamma",
                category="user_pref",
            )
        result = provider.prefetch("durable preference technology stack", session_id="s1")
        tokens = _block_tokens(result) if result else 0
        compliant = tokens <= budget or result == ""
        results[budget] = {
            "budget": budget,
            "estimated_tokens": tokens,
            "compliant": compliant,
            "facts_injected": result.count("\n- #") if result else 0,
        }
    return results


def _oversized_test(tmp_path):
    """Verify oversized facts are omitted, never truncated."""
    provider = _make_provider(tmp_path, recall_max_tokens=40, recall_top_k=5)
    long_content = "Oversized test content " + ("alpha beta gamma delta epsilon " * 100)
    fact_id = provider._store.add_fact(long_content, category="project")
    result = provider.prefetch("oversized test", session_id="s1")
    fetched = provider._store.get_fact(fact_id, namespace="", scope=None)
    return {
        "budget": 40,
        "content_length": len(long_content),
        "result_empty": result == "",
        "full_content_retrievable": fetched is not None and fetched["content"].strip() == long_content.strip(),
        "no_truncation_marker": "..." not in result,
    }


def _latency_benchmark(tmp_path, fact_count, samples=50):
    """Measure prefetch latency p50/p95/p99."""
    provider = _make_provider(tmp_path, recall_timeout_ms=300, recall_top_k=5)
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
        "p95_under_300ms": latencies[int(len(latencies) * 0.95) - 1] < 300,
    }


def main():
    with tempfile.TemporaryDirectory() as td:
        tmp_path = Path(td)

        budget_results = _budget_sweep(tmp_path)
        oversized = _oversized_test(tmp_path)
        latency_100 = _latency_benchmark(tmp_path, 100)
        latency_1k = _latency_benchmark(tmp_path, 1000)
        latency_5k = _latency_benchmark(tmp_path, 5000)

        results = {
            "schema": "p05-recall-benchmark-v1",
            "budget_compliance": budget_results,
            "oversized_fact_handling": oversized,
            "latency": {
                "100_facts": latency_100,
                "1000_facts": latency_1k,
                "5000_facts": latency_5k,
            },
            "acceptance": {
                "100_percent_budget_compliance": all(r["compliant"] for r in budget_results.values()),
                "zero_silent_truncation": oversized["no_truncation_marker"],
                "oversized_omitted": oversized["result_empty"],
                "full_content_retrievable": oversized["full_content_retrievable"],
                "prefetch_p95_under_300ms_1k": latency_1k["p95_under_300ms"],
            },
        }

    out = Path("research/holographic_v2/recall/p05-benchmark-results.json")
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(results, indent=2))
    print(json.dumps(results, indent=2))


if __name__ == "__main__":
    main()
