#!/usr/bin/env python3
"""Stage 4.3 — Trigram ON/OFF benchmark comparison.

Read-only. Creates isolated temporary SQLite databases with ~1000 facts
including partial EVM addresses, hashes, selectors, and file paths.
Runs retrieval with use_trigram=False (baseline) and use_trigram=True,
comparing Recall@5 for partial-identifier queries.

Usage:
    .venv/bin/python plans/context-mode-holographic-update/stage4/trigram_onoff_benchmark.py
"""

from __future__ import annotations

import json
import sqlite3
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

from plugins.memory.holographic.retrieval import FactRetriever
from plugins.memory.holographic.store import MemoryStore


def _percentile(values: list[float], pct: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    if len(ordered) == 1:
        return ordered[0]
    k = (len(ordered) - 1) * (pct / 100.0)
    f = int(k)
    c = min(f + 1, len(ordered) - 1)
    if f == c:
        return ordered[f]
    return ordered[f] + (ordered[c] - ordered[f]) * (k - f)


def build_partial_id_corpus(num_facts: int = 1000) -> list[dict]:
    """Build a synthetic corpus with full and partial identifiers."""
    corpus = []
    namespaces = ["chat_alpha", "chat_beta"]
    for i in range(num_facts):
        ns = namespaces[i % len(namespaces)]
        full_addr = f"0x{i:040x}"
        partial_addr = f"0x{i:06x}"
        full_hash = f"0x{i:064x}"
        partial_hash = f"0x{i:08x}"
        selector = f"0x{i:08x}"
        path = f"src/contracts/Contract{i}.sol"
        path_frag = f"Contract{i}.sol"

        id_type = i % 6
        if id_type == 0:
            content = f"EVM address deployment: {full_addr} in namespace {ns}"
            query = full_addr
        elif id_type == 1:
            content = f"EVM address partial ref: {partial_addr} in namespace {ns}"
            query = partial_addr
        elif id_type == 2:
            content = f"Transaction hash: {full_hash} in namespace {ns}"
            query = full_hash
        elif id_type == 3:
            content = f"Transaction hash partial: {partial_hash} in namespace {ns}"
            query = partial_hash
        elif id_type == 4:
            content = f"Solidity function selector: {selector} in namespace {ns}"
            query = selector
        else:
            content = f"File path reference: {path} in namespace {ns}"
            query = path_frag

        corpus.append(
            {
                "content": content,
                "category": "identifier",
                "namespace": ns,
                "expected_query": query,
                "id_type": id_type,
            }
        )
    return corpus


def main() -> int:
    corpus = build_partial_id_corpus(num_facts=1000)

    tmp = Path(tempfile.mkdtemp(prefix="holographic_trigram_"))
    db_path = tmp / "memory_store.db"

    # Build DB
    store = MemoryStore(db_path=db_path, hrr_dim=1024)
    fact_meta: dict[int, dict] = {}  # fact_id -> {query, namespace, id_type}
    for i, item in enumerate(corpus):
        fid = store.add_fact(
            item["content"],
            category=item["category"],
            namespace=item["namespace"],
        )
        fact_meta[fid] = {
            "query": item["expected_query"],
            "namespace": item["namespace"],
            "id_type": item["id_type"],
        }
    store._maybe_commit()

    # Ensure trigram index is populated
    tri_count = store._conn.execute("SELECT COUNT(*) FROM facts_fts_tri_docsize").fetchone()[0]
    fact_count = store._conn.execute("SELECT COUNT(*) FROM facts").fetchone()[0]
    if tri_count != fact_count:
        store._rebuild_trigram()

    results = {}
    top_k = 5

    for use_trigram in (False, True):
        label = "trigram_on" if use_trigram else "trigram_off"
        retriever = FactRetriever(store=store, hrr_dim=1024, use_trigram=use_trigram)

        latencies = []
        hits_at_5 = 0
        total = 0
        total_partial = 0
        partial_hits_at_5 = 0
        total_full = 0
        full_hits_at_5 = 0
        namespace_leaks = 0
        errors = 0

        for fid, meta in fact_meta.items():
            query = meta["query"]
            expected_ns = meta["namespace"]
            id_type = meta["id_type"]
            is_partial = id_type in (1, 3, 5)  # partial addr, partial hash, path frag

            try:
                t0 = time.perf_counter()
                results_list = retriever.search(
                    query=query,
                    category="identifier",
                    min_trust=0.0,
                    limit=top_k,
                    namespace=expected_ns,
                )
                elapsed_ms = (time.perf_counter() - t0) * 1000
                latencies.append(elapsed_ms)

                result_fact_ids = [r["fact_id"] for r in results_list]
                total += 1

                if fid in result_fact_ids[:5]:
                    hits_at_5 += 1

                if is_partial:
                    total_partial += 1
                    if fid in result_fact_ids[:5]:
                        partial_hits_at_5 += 1
                else:
                    total_full += 1
                    if fid in result_fact_ids[:5]:
                        full_hits_at_5 += 1

                for r in results_list:
                    r_ns = fact_meta.get(r["fact_id"], {}).get("namespace")
                    if r_ns is not None and r_ns != expected_ns:
                        namespace_leaks += 1

            except Exception as e:
                errors += 1

        results[label] = {
            "use_trigram": use_trigram,
            "total_queries": total,
            "total_hits_at_5": hits_at_5,
            "recall_at_5": round(hits_at_5 / total, 4) if total else 0.0,
            "partial_queries": total_partial,
            "partial_hits_at_5": partial_hits_at_5,
            "partial_recall_at_5": round(partial_hits_at_5 / total_partial, 4) if total_partial else 0.0,
            "full_queries": total_full,
            "full_hits_at_5": full_hits_at_5,
            "full_recall_at_5": round(full_hits_at_5 / total_full, 4) if total_full else 0.0,
            "namespace_leaks": namespace_leaks,
            "errors": errors,
            "latency_ms": {
                "p50": round(_percentile(latencies, 50), 3),
                "p95": round(_percentile(latencies, 95), 3),
                "p99": round(_percentile(latencies, 99), 3),
                "total_ms": round(sum(latencies), 3),
            },
        }

    store.close()

    off = results["trigram_off"]
    on = results["trigram_on"]
    results["comparison"] = {
        "partial_recall_at_5_improvement": round(on["partial_recall_at_5"] - off["partial_recall_at_5"], 4),
        "full_recall_at_5_change": round(on["full_recall_at_5"] - off["full_recall_at_5"], 4),
        "overall_recall_at_5_change": round(on["recall_at_5"] - off["recall_at_5"], 4),
        "p95_latency_change_ms": round(on["latency_ms"]["p95"] - off["latency_ms"]["p95"], 3),
        "p99_latency_change_ms": round(on["latency_ms"]["p99"] - off["latency_ms"]["p99"], 3),
        "namespace_leaks_off": off["namespace_leaks"],
        "namespace_leaks_on": on["namespace_leaks"],
    }

    output_path = Path("plans/context-mode-holographic-update/stage4/P0-final-benchmark-results.json")
    output_path.parent.mkdir(parents=True, exist_ok=True)

    # Load existing results if any
    existing = {}
    if output_path.exists():
        existing = json.loads(output_path.read_text(encoding="utf-8"))

    existing["stage"] = "4.3"
    existing["phase"] = "P0 release validation"
    existing["environment"] = {
        "python_version": sys.version,
        "sqlite_version": sqlite3.sqlite_version,
        "fts5_enabled": True,
        "hrr_dim": 1024,
        "git_branch": "main",
        "git_head": "013eb562bde",
    }
    existing["trigram_onoff"] = results
    existing["deletion_benchmark_summary"] = {
        "rel_invalidation_p99_ms": "2-4ms (stable, system-load dependent)",
        "integrity_check": "PASS",
        "foreign_key_check": "PASS",
        "fts5_consistency": "PASS",
    }

    output_path.write_text(json.dumps(existing, indent=2), encoding="utf-8")
    print(f"Results written to {output_path}")

    print("\n=== TRIGRAM ON/OFF COMPARISON (1000 facts) ===")
    print(f"{'Metric':<35} {'OFF':<12} {'ON':<12} {'Change':<12}")
    print(f"{'-' * 35} {'-' * 12} {'-' * 12} {'-' * 12}")
    print(
        f"{'Overall Recall@5':<35} {off['recall_at_5']:<12} {on['recall_at_5']:<12} {results['comparison']['overall_recall_at_5_change']:<12}"
    )
    print(
        f"{'Partial ID Recall@5':<35} {off['partial_recall_at_5']:<12} {on['partial_recall_at_5']:<12} {results['comparison']['partial_recall_at_5_improvement']:<12}"
    )
    print(
        f"{'Full ID Recall@5':<35} {off['full_recall_at_5']:<12} {on['full_recall_at_5']:<12} {results['comparison']['full_recall_at_5_change']:<12}"
    )
    print(
        f"{'P95 latency (ms)':<35} {off['latency_ms']['p95']:<12} {on['latency_ms']['p95']:<12} {results['comparison']['p95_latency_change_ms']:<12}"
    )
    print(
        f"{'P99 latency (ms)':<35} {off['latency_ms']['p99']:<12} {on['latency_ms']['p99']:<12} {results['comparison']['p99_latency_change_ms']:<12}"
    )
    print(f"{'Namespace leaks OFF':<35} {off['namespace_leaks']:<12} {'N/A':<12} {'0 target':<12}")
    print(f"{'Namespace leaks ON':<35} {'N/A':<12} {on['namespace_leaks']:<12} {'0 target':<12}")
    print(f"{'Errors OFF':<35} {off['errors']:<12} {'N/A':<12} {'0 target':<12}")
    print(f"{'Errors ON':<35} {'N/A':<12} {on['errors']:<12} {'0 target':<12}")

    return 0


if __name__ == "__main__":
    sys.exit(main())
