#!/usr/bin/env python3
"""Stage 4.2 deletion performance benchmark for Holographic Memory.

Read-only with respect to production code — does not modify store.py.
Creates isolated temporary SQLite databases, never touches production data.

Measures:
- Per-fact delete latency (remove_fact() called N times)
- Set-based delete comparison (single transaction, IN-clause)
- Relationship invalidation overhead (current per-edge loop pattern)
- FTS5 index consistency after bulk delete
- PRAGMA integrity_check and foreign_key_check

Usage:
    .venv/bin/python plans/context-mode-holographic-update/stage4/deletion_benchmark.py
"""

from __future__ import annotations

import json
import os
import sqlite3
import sys
import tempfile
import time
from pathlib import Path

# Suppress HRR SNR warnings on stderr to keep output readable.
os.environ["HERMES_HRR_QUIET"] = "1"

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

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


def _counts(conn: sqlite3.Connection) -> dict[str, int]:
    return {
        "facts": conn.execute("SELECT COUNT(*) FROM facts").fetchone()[0],
        "fts5": conn.execute("SELECT COUNT(*) FROM facts_fts_docsize").fetchone()[0],
        "trigram": conn.execute("SELECT COUNT(*) FROM facts_fts_tri_docsize").fetchone()[0],
        "relationship_evidence": conn.execute("SELECT COUNT(*) FROM relationship_evidence").fetchone()[0],
        "entity_relationships": conn.execute("SELECT COUNT(*) FROM entity_relationships").fetchone()[0],
    }


def _integrity_ok(conn: sqlite3.Connection) -> bool:
    try:
        row = conn.execute("PRAGMA integrity_check").fetchone()
        return row is not None and row[0] == "ok"
    except sqlite3.DatabaseError:
        return False


def _fk_check_ok(conn: sqlite3.Connection) -> bool:
    try:
        violations = conn.execute("PRAGMA foreign_key_check").fetchall()
        return len(violations) == 0
    except sqlite3.DatabaseError:
        return False


def build_populated_db(
    db_path: Path,
    num_facts: int,
    num_relationships_per_fact: int = 3,
    hrr_dim: int = 64,
    namespaces: tuple[str, ...] = ("chat_alpha", "chat_beta"),
) -> tuple[MemoryStore, list[tuple[int, str]]]:
    """Build a DB with num_facts facts and relationship edges, distributed
    across namespaces. Returns (store, [(fact_id, namespace), ...])."""
    store = MemoryStore(db_path=db_path, hrr_dim=hrr_dim)
    fact_ns: list[tuple[int, str]] = []

    for i in range(num_facts):
        ns = namespaces[i % len(namespaces)]
        content = f"Fact {i} content with unique identifier id-{i:06d} in namespace {ns}"
        fact_id = store.add_fact(
            content,
            category="general",
            tags="",
            namespace=ns,
        )
        fact_ns.append((fact_id, ns))
        # Add relationship evidence for this fact
        for j in range(num_relationships_per_fact):
            src_entity_id = store._resolve_entity(f"entity_{i}_src_{j}")
            tgt_entity_id = store._resolve_entity(f"entity_{i}_tgt_{j}")
            store._conn.execute(
                """
                INSERT OR IGNORE INTO entity_relationships
                    (source_entity_id, target_entity_id, relationship_type,
                     namespace, strength, confidence, status)
                VALUES (?, ?, 'relates_to', ?, 0.5, 1.0, 'active')
                """,
                (src_entity_id, tgt_entity_id, ns),
            )
            rel_row = store._conn.execute(
                "SELECT relationship_id FROM entity_relationships WHERE source_entity_id = ? AND target_entity_id = ? AND namespace = ?",
                (src_entity_id, tgt_entity_id, ns),
            ).fetchone()
            rel_id = rel_row["relationship_id"]
            store._conn.execute(
                """
                INSERT OR IGNORE INTO relationship_evidence
                    (relationship_id, fact_id, role, namespace, confidence)
                VALUES (?, ?, 'source', ?, 1.0)
                """,
                (rel_id, fact_id, ns),
            )
        store._maybe_commit()

    return store, fact_ns


def benchmark_per_fact_delete(store: MemoryStore, fact_ids: list[int], fact_ns_map: dict[int, str]) -> dict:
    """Delete facts one at a time via remove_fact(). Each call is its own
    transaction (@_atomic_fact_mutation)."""
    latencies = []
    for fid in fact_ids:
        t0 = time.perf_counter()
        store.remove_fact(fid, namespace=fact_ns_map[fid])
        elapsed_ms = (time.perf_counter() - t0) * 1000
        latencies.append(elapsed_ms)

    return {
        "strategy": "per_fact_remove_fact",
        "count": len(fact_ids),
        "latency_ms": {
            "p50": round(_percentile(latencies, 50), 4),
            "p95": round(_percentile(latencies, 95), 4),
            "p99": round(_percentile(latencies, 99), 4),
            "total_ms": round(sum(latencies), 4),
        },
        "counts_after": _counts(store._conn),
    }


def benchmark_set_based_delete(store: MemoryStore, fact_ids: list[int], fact_ns_map: dict[int, str]) -> dict:
    """Delete facts in a single set-based transaction using IN-clause.
    This simulates what an optimized path would do (without modifying
    remove_fact() itself — we use raw SQL on the store connection)."""
    t0 = time.perf_counter()
    with store.transaction():
        placeholders = ",".join("?" * len(fact_ids))
        store._conn.execute(
            f"DELETE FROM fact_entities WHERE fact_id IN ({placeholders})",
            fact_ids,
        )
        store._conn.execute(
            f"DELETE FROM facts WHERE fact_id IN ({placeholders})",
            fact_ids,
        )
        store._maybe_commit()
    elapsed_ms = (time.perf_counter() - t0) * 1000

    return {
        "strategy": "set_based_in_clause",
        "count": len(fact_ids),
        "latency_ms": {
            "p50": round(elapsed_ms, 4),
            "p95": round(elapsed_ms, 4),
            "p99": round(elapsed_ms, 4),
            "total_ms": round(elapsed_ms, 4),
        },
        "counts_after": _counts(store._conn),
    }


def main() -> int:
    results: dict[str, object] = {
        "stage": "4.2",
        "phase": "P0 deletion baseline",
        "purpose": "Baseline deletion performance before set-based optimization",
        "environment": {
            "python_version": sys.version,
            "sqlite_version": sqlite3.sqlite_version,
        },
        "benchmarks": [],
    }

    configs = [
        {"num_facts": 50, "num_relationships_per_fact": 3},
        {"num_facts": 200, "num_relationships_per_fact": 5},
        {"num_facts": 500, "num_relationships_per_fact": 5},
    ]

    for cfg in configs:
        num_facts = cfg["num_facts"]
        nrel = cfg["num_relationships_per_fact"]
        label = f"{num_facts} facts, {nrel} rels/fact"
        print(f"\n=== {label} ===")

        # --- Per-fact delete (fresh DB) ---
        tmp = Path(tempfile.mkdtemp(prefix="holographic_delete_"))
        db_path = tmp / "memory_store.db"
        store, fact_ns = build_populated_db(db_path, num_facts, nrel)
        counts_before = _counts(store._conn)
        fact_ids = [fid for fid, _ in fact_ns]
        fact_ns_map = dict(fact_ns)

        per_fact_result = benchmark_per_fact_delete(store, fact_ids, fact_ns_map)
        integrity_ok = _integrity_ok(store._conn)
        fk_ok = _fk_check_ok(store._conn)
        store.close()

        # --- Set-based delete (fresh DB) ---
        tmp2 = Path(tempfile.mkdtemp(prefix="holographic_delete_"))
        db_path2 = tmp2 / "memory_store.db"
        store2, fact_ns2 = build_populated_db(db_path2, num_facts, nrel)
        fact_ids2 = [fid for fid, _ in fact_ns2]
        fact_ns_map2 = dict(fact_ns2)

        set_based_result = benchmark_set_based_delete(store2, fact_ids2, fact_ns_map2)
        integrity_ok2 = _integrity_ok(store2._conn)
        fk_ok2 = _fk_check_ok(store2._conn)
        store2.close()

        # --- Relationship invalidation benchmark ---
        tmp3 = Path(tempfile.mkdtemp(prefix="holographic_delete_"))
        db_path3 = tmp3 / "memory_store.db"
        store3, fact_ns3 = build_populated_db(db_path3, num_facts, nrel)
        fact_ids3 = [fid for fid, _ in fact_ns3]
        fact_ns_map3 = dict(fact_ns3)
        rel_latencies = []
        for fid in fact_ids3:
            t0 = time.perf_counter()
            store3.invalidate_relationships_for_fact(fid, namespace=fact_ns_map3[fid])
            rel_latencies.append((time.perf_counter() - t0) * 1000)
        for fid in fact_ids3:
            store3.remove_fact(fid, namespace=fact_ns_map3[fid])
        integrity_ok3 = _integrity_ok(store3._conn)
        fk_ok3 = _fk_check_ok(store3._conn)
        store3.close()

        # FTS5 consistency: after deleting ALL facts, fts5 docsize should be 0
        fts5_consistent_pf = per_fact_result["counts_after"]["facts"] == 0 and per_fact_result["counts_after"]["fts5"] == 0
        fts5_consistent_sb = set_based_result["counts_after"]["facts"] == 0 and set_based_result["counts_after"]["fts5"] == 0

        benchmark_entry = {
            "label": label,
            "num_facts": num_facts,
            "num_relationships_per_fact": nrel,
            "counts_before": counts_before,
            "per_fact_delete": per_fact_result,
            "set_based_delete": set_based_result,
            "relationship_invalidation": {
                "strategy": "per_fact_invalidate_relationships_for_fact",
                "count": num_facts,
                "latency_ms": {
                    "p50": round(_percentile(rel_latencies, 50), 4),
                    "p95": round(_percentile(rel_latencies, 95), 4),
                    "p99": round(_percentile(rel_latencies, 99), 4),
                    "total_ms": round(sum(rel_latencies), 4),
                },
            },
            "integrity_check": {
                "per_fact": integrity_ok,
                "set_based": integrity_ok2,
                "relationship_invalidation": integrity_ok3,
            },
            "foreign_key_check": {
                "per_fact": fk_ok,
                "set_based": fk_ok2,
                "relationship_invalidation": fk_ok3,
            },
            "fts5_consistency": {
                "per_fact": fts5_consistent_pf,
                "set_based": fts5_consistent_sb,
            },
        }
        results["benchmarks"].append(benchmark_entry)

        print(
            f"  Per-fact delete:    total={per_fact_result['latency_ms']['total_ms']}ms "
            f"p50={per_fact_result['latency_ms']['p50']}ms p99={per_fact_result['latency_ms']['p99']}ms"
        )
        print(
            f"  Set-based delete:   total={set_based_result['latency_ms']['total_ms']}ms "
            f"p50={set_based_result['latency_ms']['p50']}ms p99={set_based_result['latency_ms']['p99']}ms"
        )
        print(
            f"  Rel invalidation:   total={benchmark_entry['relationship_invalidation']['latency_ms']['total_ms']}ms "
            f"p50={benchmark_entry['relationship_invalidation']['latency_ms']['p50']}ms p99={benchmark_entry['relationship_invalidation']['latency_ms']['p99']}ms"
        )
        print(f"  Integrity OK: per_fact={integrity_ok} set_based={integrity_ok2} rel_inv={integrity_ok3}")
        print(f"  FK check OK:      per_fact={fk_ok} set_based={fk_ok2} rel_inv={fk_ok3}")
        print(f"  FTS5 consistent:    per_fact={fts5_consistent_pf} set_based={fts5_consistent_sb}")
        speedup = per_fact_result["latency_ms"]["total_ms"] / set_based_result["latency_ms"]["total_ms"]
        print(f"  Speedup (set-based vs per-fact): {speedup:.1f}x")

    output_path = Path("plans/context-mode-holographic-update/stage4/P0-sqlite-optimization-results.json")
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(json.dumps(results, indent=2), encoding="utf-8")
    print(f"\nResults written to {output_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
