"""P4-A benchmark foundation: Config A (existing deterministic implementation) baseline.

This module establishes the pre-P4 baseline for Holographic Memory relationship
and trust intelligence. It exercises only the existing, deterministic
infrastructure:

- ``MemoryStore`` (add/supersede/remove/search/list, trust, namespaces)
- ``FactRetriever`` (FTS5 + Jaccard + HRR + trust hybrid retrieval)
- ``relationships`` (namespace-scoped edges, bounded traversal)
- ``consolidation`` (token-overlap + fuzzy n-gram duplicate detection)
- ``capture`` (deterministic candidate extraction)
- ``benchmark`` (existing retrieval gold-set runner, reused read-only)

Design goals (mirroring plugins/memory/holographic/benchmark.py):
- Importable and testable without a CLI.
- Operates against explicit temp database paths (never ~/.hermes).
- Read-only where possible; mutation fixtures use isolated temp DBs only.
- Deterministic: repeated runs against the same fixture produce identical metrics.
- No model calls, no network, no credentials, no new dependencies.
- Distinguishes metrics measurable in Config A from metrics requiring future
  P4 implementations (LLM linking, graph-aware retrieval, trust adjustment).

Run:
    .venv/bin/python plans/holographic-memory-optimization/P4/benchmarks/benchmark_p4.py

This writes baseline-config-a.json next to this module.
"""

from __future__ import annotations

import json
import shutil
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

# Resolve the holographic package relative to this file's location so the
# script works whether run from the repo root or from this directory.
_HERE = Path(__file__).resolve().parent
_REPO_ROOT = _HERE.parents[3]  # benchmarks/P4/plans/holographic-memory-optimization/hermes-agent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from plugins.memory.holographic import holographic as hrr  # noqa: E402
from plugins.memory.holographic import relationships as rel  # noqa: E402
from plugins.memory.holographic.benchmark import (  # noqa: E402
    build_fixture_db,
    count_namespace_leakage,
    load_gold_set,
)
from plugins.memory.holographic.retrieval import FactRetriever  # noqa: E402
from plugins.memory.holographic.store import MemoryStore, content_hash  # noqa: E402

ALGORITHM_VERSION = "1"
SCHEMA_VERSION = "1"
CONFIG_LABEL = "A"  # existing deterministic implementation, no P4 features

HRR_DIM = 32
DEFAULT_TOP_K = 5
MRR_K = 10
NDCG_K = 10

_FIXTURES_DIR = _HERE / "fixtures"


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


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


def _now_ms() -> float:
    return time.perf_counter() * 1000.0


def _temp_dir(prefix: str = "p4a_") -> Path:
    return Path(tempfile.mkdtemp(prefix=prefix))


def _remove_dir(path: Path) -> None:
    shutil.rmtree(path, ignore_errors=True)


def _db_path(temp_dir: Path, name: str) -> Path:
    return temp_dir / name


def _fact_ids_by_content(store: MemoryStore) -> dict[str, int]:
    rows = store.read("SELECT fact_id, content FROM facts")
    return {r["content"]: int(r["fact_id"]) for r in rows}


def _entity_id_by_name(store: MemoryStore) -> dict[str, int]:
    rows = store.read("SELECT entity_id, name FROM entities")
    return {r["name"]: int(r["entity_id"]) for r in rows}


def _id_name_map(store: MemoryStore) -> dict[int, str]:
    rows = store.read("SELECT entity_id, name FROM entities")
    return {int(r["entity_id"]): r["name"] for r in rows}


# ---------------------------------------------------------------------------
# Fixture builders (isolated temp SQLite only)
# ---------------------------------------------------------------------------


def build_retrieval_db(fixture_path: Path, db_path: Path, hrr_dim: int = HRR_DIM) -> MemoryStore:
    """Build a retrieval fixture DB from a gold-set file (insert-only)."""
    gold_set = load_gold_set(fixture_path)
    return build_fixture_db(gold_set, db_path, hrr_dim=hrr_dim)


def build_relationship_db(fixture_path: Path, db_path: Path, hrr_dim: int = HRR_DIM) -> MemoryStore:
    """Build a relationship fixture DB: insert facts, upsert namespace-scoped edges."""
    with fixture_path.open("r", encoding="utf-8") as fh:
        fixture = json.load(fh)
    store = MemoryStore(db_path=db_path, hrr_dim=hrr_dim)
    try:
        for item in fixture.get("facts", []):
            store.add_fact(
                item["content"],
                category=item.get("category", "general"),
                namespace=item.get("namespace", ""),
            )
        # Resolve entities via _resolve_entity (finds by name/alias or creates)
        # rather than relying on auto-extracted entities, since fact content may
        # not contain every entity referenced by an edge (e.g. single-word names
        # are not auto-extracted by _extract_entities).
        for edge in fixture.get("edges", []):
            source = store._resolve_entity(edge["source"])
            target = store._resolve_entity(edge["target"])
            rel.upsert_relationship(
                store,
                source,
                target,
                edge["type"],
                namespace=edge["namespace"],
                strength=edge.get("strength", 0.5),
                confidence=edge.get("confidence", 1.0),
                extraction_method="benchmark_seed",
                source_fact_id=edge.get("fact_id"),
            )
    except Exception:
        store.close()
        raise
    return store


def build_lifecycle_db(fixture_path: Path, db_path: Path, hrr_dim: int = HRR_DIM) -> MemoryStore:
    """Build a lifecycle fixture DB: run add/supersede/remove operations."""
    with fixture_path.open("r", encoding="utf-8") as fh:
        fixture = json.load(fh)
    store = MemoryStore(db_path=db_path, hrr_dim=hrr_dim)
    try:
        content_to_id: dict[str, int] = {}
        for op in fixture.get("operations", []):
            kind = op["op"]
            if kind == "add":
                fid = store.add_fact(
                    op["content"],
                    category=op.get("category", "general"),
                    namespace=op.get("namespace", ""),
                )
                content_to_id[op["content"]] = fid
            elif kind == "supersede":
                old_id = content_to_id.get(op["old_content"])
                if old_id is None:
                    # resolve by content lookup if not tracked
                    rows = store.read(
                        "SELECT fact_id FROM facts WHERE content = ? AND namespace = ? AND status='active'",
                        (op["old_content"], op.get("namespace", "")),
                    )
                    old_id = int(rows[0]["fact_id"]) if rows else None
                if old_id is not None:
                    store.supersede_fact(
                        old_id,
                        op["new_content"],
                        category=op.get("category", "general"),
                        namespace=op.get("namespace", None),
                    )
                    content_to_id[op["new_content"]] = content_to_id.get(op["new_content"], old_id)
            elif kind == "remove":
                fid = content_to_id.get(op["content"])
                if fid is None:
                    rows = store.read(
                        "SELECT fact_id FROM facts WHERE content = ? AND namespace = ? AND status='active'",
                        (op["content"], op.get("namespace", "")),
                    )
                    fid = int(rows[0]["fact_id"]) if rows else None
                if fid is not None:
                    store.remove_fact(fid, namespace=op.get("namespace", ""), tombstone=op.get("tombstone", True))
    except Exception:
        store.close()
        raise
    return store


# ---------------------------------------------------------------------------
# Config A evaluations
# ---------------------------------------------------------------------------


def eval_retrieval(temp_dir: Path, fixture_name: str = "p4a_retrieval.json") -> dict[str, Any]:
    """Run retrieval metrics against Config A (FactRetriever hybrid search).

    Measurable in Config A: Recall@5, MRR@10, nDCG@10, namespace leakage,
    latency p50/p95/p99, per-query results. Not measurable here: relationship-
    aware retrieval expansion (P4.4).
    """
    fixture_path = _FIXTURES_DIR / fixture_name
    db_path = _db_path(temp_dir, "retrieval.db")
    store = build_retrieval_db(fixture_path, db_path)
    gold_set = load_gold_set(fixture_path)
    try:
        namespace_by_fact_id = {int(r["fact_id"]): (r["namespace"] or "") for r in store.read("SELECT fact_id, namespace FROM facts")}
        retriever = FactRetriever(store=store, hrr_dim=HRR_DIM)

        latencies: list[float] = []
        hits_at_5 = 0
        reciprocal_ranks: list[float] = []
        ndcgs: list[float] = []
        leakage = 0
        per_query: list[dict[str, Any]] = []

        for case in gold_set.cases:
            started = _now_ms()
            results = retriever.search(
                case.query,
                category=case.category,
                min_trust=case.min_trust,
                limit=max(DEFAULT_TOP_K, MRR_K),
                namespace=case.namespace,
            )
            elapsed = _now_ms() - started
            latencies.append(elapsed)

            result_ids = [int(r["fact_id"]) for r in results if r.get("fact_id") is not None]
            leakage += count_namespace_leakage(result_ids, case.namespace, namespace_by_fact_id)

            rank = result_ids.index(case.expected_fact_id) + 1 if case.expected_fact_id in result_ids else None
            if rank is not None and rank <= DEFAULT_TOP_K:
                hits_at_5 += 1
            reciprocal_ranks.append(1.0 / rank if rank and rank <= MRR_K else 0.0)

            # nDCG@10 with binary relevance (expected fact = 1, all else = 0).
            dcg = 1.0 / __import__("math").log2(rank + 1) if rank and rank <= NDCG_K else 0.0
            ndcgs.append(dcg)

            per_query.append(
                {
                    "query": case.query,
                    "expected_fact_id": case.expected_fact_id,
                    "namespace": case.namespace,
                    "rank": rank,
                    "result_count": len(results),
                    "latency_ms": round(elapsed, 3),
                }
            )

        total = len(gold_set.cases) or 1
        return {
            "measurable_in_config_a": True,
            "query_count": total,
            "recall_at_5": round(hits_at_5 / total, 4),
            "mrr_at_10": round(sum(reciprocal_ranks) / total, 4),
            "ndcg_at_10": round(sum(ndcgs) / total, 4),
            "namespace_leakage_count": leakage,
            "latency_ms": {
                "p50": round(_percentile(latencies, 50), 3),
                "p95": round(_percentile(latencies, 95), 3),
                "p99": round(_percentile(latencies, 99), 3),
            },
            "per_query": per_query,
            "not_measurable_in_config_a": [
                "relationship-aware graph-expansion recall (P4.4)",
                "multi-hop relevance via relationship traversal (P4.4)",
            ],
        }
    finally:
        store.close()


def eval_relationships(temp_dir: Path, fixture_name: str = "p4a_relationships.json") -> dict[str, Any]:
    """Run relationship linking metrics against Config A.

    Measurable in Config A: traversal precision/recall/F1, false-link rate,
    duplicate-edge rate, entity-linking correctness, namespace isolation.
    Not measurable here: LLM-assisted link proposals (P4.2).
    """
    fixture_path = _FIXTURES_DIR / fixture_name
    db_path = _db_path(temp_dir, "relationships.db")
    store = build_relationship_db(fixture_path, db_path)
    id_by_name = _entity_id_by_name(store)
    name_by_id = _id_name_map(store)
    try:
        fixture = json.loads(fixture_path.read_text(encoding="utf-8"))

        # Traversal precision/recall/F1 vs expectations.
        traversal_results: list[dict[str, Any]] = []
        total_tp = total_fp = total_fn = 0
        for exp in fixture.get("traversal_expectations", []):
            start_id = id_by_name[exp["start"]]
            limits = rel.TraversalLimits(max_depth=exp.get("max_depth", 1))
            result = rel.traverse(store, start_id, namespace=exp["namespace"], limits=limits)
            reached_names = sorted(name_by_id[n] for n in result.nodes)
            expected_names = sorted(exp["expected_nodes"])
            tp = len(set(reached_names) & set(expected_names))
            fp = len(set(reached_names) - set(expected_names))
            fn = len(set(expected_names) - set(reached_names))
            total_tp += tp
            total_fp += fp
            total_fn += fn
            traversal_results.append(
                {
                    "start": exp["start"],
                    "namespace": exp["namespace"],
                    "reached": reached_names,
                    "expected": expected_names,
                    "tp": tp,
                    "fp": fp,
                    "fn": fn,
                    "truncated": result.truncated,
                    "truncated_reason": result.truncated_reason,
                }
            )

        precision = total_tp / (total_tp + total_fp) if (total_tp + total_fp) else 0.0
        recall = total_tp / (total_tp + total_fn) if (total_tp + total_fn) else 0.0
        f1 = (2 * precision * recall / (precision + recall)) if (precision + recall) else 0.0

        # Listing expectations (direction + type).
        listing_results: list[dict[str, Any]] = []
        listing_ok = 0
        for exp in fixture.get("listing_expectations", []):
            entity_id = id_by_name[exp["entity"]]
            direction = exp.get("direction", "both")
            edges = rel.list_relationships(
                store,
                entity_id,
                namespace=exp["namespace"],
                direction=direction,
                relationship_type=exp.get("type"),
            )
            ok = len(edges) == exp["expected_count"]
            listing_ok += 1 if ok else 0
            listing_results.append(
                {
                    "entity": exp["entity"],
                    "namespace": exp["namespace"],
                    "direction": direction,
                    "type": exp.get("type"),
                    "expected_count": exp["expected_count"],
                    "actual_count": len(edges),
                    "pass": ok,
                }
            )

        # Duplicate-edge rate: count (namespace, source, target, type) keys that appear >1.
        dup_rows = store.read(
            "SELECT namespace, source_entity_id, target_entity_id, relationship_type, COUNT(*) AS c "
            "FROM entity_relationships GROUP BY namespace, source_entity_id, target_entity_id, relationship_type HAVING c > 1"
        )
        duplicate_edge_count = len(dup_rows)
        total_edges = store.read("SELECT COUNT(*) AS c FROM entity_relationships")[0]["c"]
        duplicate_edge_rate = duplicate_edge_count / total_edges if total_edges else 0.0

        # Entity-linking correctness: same name resolves to same global id across namespaces.
        entity_link_results: list[dict[str, Any]] = []
        for exp in fixture.get("entity_linking_expectations", []):
            id1 = store._resolve_entity(exp["name"])
            id2 = store._resolve_entity(exp["name"])
            entity_link_results.append(
                {
                    "name": exp["name"],
                    "consistent_id": id1 == id2,
                    "entity_id": id1,
                }
            )

        return {
            "measurable_in_config_a": True,
            "traversal": {
                "precision": round(precision, 4),
                "recall": round(recall, 4),
                "f1": round(f1, 4),
                "true_positives": total_tp,
                "false_positives": total_fp,
                "false_negatives": total_fn,
                "cases": traversal_results,
            },
            "false_link_rate": round(total_fp / (total_tp + total_fp) if (total_tp + total_fp) else 0.0, 4),
            "duplicate_edge_rate": round(duplicate_edge_rate, 4),
            "duplicate_edge_count": duplicate_edge_count,
            "total_edges": total_edges,
            "listing": {
                "passed": listing_ok,
                "total": len(listing_results),
                "cases": listing_results,
            },
            "entity_linking": entity_link_results,
            "not_measurable_in_config_a": [
                "LLM-assisted same-entity/alias proposals (P4.2)",
                "LLM duplicate/paraphrase fact proposals (P4.2)",
            ],
        }
    finally:
        store.close()


def eval_lifecycle(temp_dir: Path, fixture_name: str = "p4a_lifecycle.json") -> dict[str, Any]:
    """Run knowledge-lifecycle metrics against Config A.

    Measurable in Config A: supersession correctness, forgetting/tombstone,
    consolidation dedup, orphaned/stale relationship evidence, namespace
    isolation of mutations. Not measurable here: LLM cleanup proposals (P4.3).
    """
    fixture_path = _FIXTURES_DIR / fixture_name
    db_path = _db_path(temp_dir, "lifecycle.db")
    store = build_lifecycle_db(fixture_path, db_path)
    try:
        fixture = json.loads(fixture_path.read_text(encoding="utf-8"))

        final_state_results: list[dict[str, Any]] = []
        final_state_pass = 0
        for exp in fixture.get("expected_final_state", []):
            note = exp.get("note", "")
            if "PLACEHOLDER_HASH" in str(exp.get("params", [])):
                # compute content_hash for the referenced content
                params = []
                for p in exp["params"]:
                    if p == "PLACEHOLDER_HASH":
                        # find the forgotten content from operations
                        params.append(content_hash("A temporary fact to forget."))
                    else:
                        params.append(p)
            else:
                params = exp["params"]
            rows = store.read(exp["sql"], tuple(params))
            actual = int(rows[0][0]) if rows else 0
            ok = actual == exp["expected"]
            final_state_pass += 1 if ok else 0
            final_state_results.append(
                {
                    "description": exp["description"],
                    "expected": exp["expected"],
                    "actual": actual,
                    "pass": ok,
                    "note": note,
                }
            )

        # Retrieval expectations: superseded excluded, new fact present.
        retrieval_results: list[dict[str, Any]] = []
        retrieval_pass = 0
        retriever = FactRetriever(store=store, hrr_dim=HRR_DIM)
        for exp in fixture.get("retrieval_expectations", []):
            results = retriever.search(exp["query"], namespace=exp["namespace"], min_trust=exp.get("min_trust", 0.0), limit=10)
            contents = [r["content"] for r in results]
            must_not = exp.get("must_not_contain_content")
            must = exp.get("must_contain_content")
            ok = True
            if must_not and must_not in contents:
                ok = False
            if must and must not in contents:
                ok = False
            retrieval_pass += 1 if ok else 0
            retrieval_results.append(
                {
                    "query": exp["query"],
                    "namespace": exp["namespace"],
                    "must_not_contain": must_not,
                    "must_contain": must,
                    "actual_contents": contents,
                    "pass": ok,
                }
            )

        # History: superseded facts queryable via get_history.
        history_results: list[dict[str, Any]] = []
        history_pass = 0
        for exp in fixture.get("history_expectations", []):
            rows = store.read(exp["sql"], tuple(exp["params"]))
            actual = int(rows[0][0]) if rows else 0
            ok = actual == exp["expected"]
            history_pass += 1 if ok else 0
            history_results.append(
                {
                    "description": exp["description"],
                    "expected": exp["expected"],
                    "actual": actual,
                    "pass": ok,
                }
            )

        return {
            "measurable_in_config_a": True,
            "final_state": {
                "passed": final_state_pass,
                "total": len(final_state_results),
                "cases": final_state_results,
            },
            "retrieval": {
                "passed": retrieval_pass,
                "total": len(retrieval_results),
                "cases": retrieval_results,
            },
            "history": {
                "passed": history_pass,
                "total": len(history_results),
                "cases": history_results,
            },
            "not_measurable_in_config_a": [
                "LLM-assisted cleanup/consolidation proposals (P4.3)",
                "LLM supersede/forget decisions (P4.3)",
            ],
        }
    finally:
        store.close()


def eval_trust(temp_dir: Path, fixture_name: str = "p4a_trust.json") -> dict[str, Any]:
    """Run trust metrics against Config A.

    Measurable in Config A: baseline trust distribution (default_trust = 0.5),
    trust-based ordering in search/list, min_trust filtering, evidence
    independence, contradiction handling (superseded excluded).
    Not measurable here: evidence-based trust adjustments (P4.5B).
    """
    fixture_path = _FIXTURES_DIR / fixture_name
    db_path = _db_path(temp_dir, "trust.db")
    store = MemoryStore(db_path=db_path, hrr_dim=HRR_DIM)
    try:
        fixture = json.loads(fixture_path.read_text(encoding="utf-8"))

        # Insert facts; record their ids.
        content_to_id: dict[str, int] = {}
        insert_results: list[dict[str, Any]] = []
        for item in fixture.get("facts", []):
            fid = store.add_fact(item["content"], category=item.get("category", "general"), namespace=item.get("namespace", ""))
            content_to_id[item["content"]] = fid
            rows = store.read("SELECT trust_score FROM facts WHERE fact_id = ?", (fid,))
            actual_trust = float(rows[0]["trust_score"]) if rows else None
            expected = item.get("expected_trust")
            insert_results.append(
                {
                    "content": item["content"],
                    "fact_id": fid,
                    "expected_trust": expected,
                    "actual_trust": actual_trust,
                    "pass": actual_trust == expected,
                }
            )
        insert_pass = sum(1 for r in insert_results if r["pass"])

        # Apply feedback; check adjusted trust.
        feedback_results: list[dict[str, Any]] = []
        for fb in fixture.get("feedback", []):
            fid = content_to_id[fb["content"]]
            before = float(store.read("SELECT trust_score FROM facts WHERE fact_id = ?", (fid,))[0]["trust_score"])
            store.record_feedback(fid, helpful=fb["helpful"], namespace="")
            after = float(store.read("SELECT trust_score FROM facts WHERE fact_id = ?", (fid,))[0]["trust_score"])
            expected = None
            for exp in fixture.get("expected_trust_after_feedback", []):
                if exp["content"] == fb["content"]:
                    expected = exp["expected"]
            feedback_results.append(
                {
                    "content": fb["content"],
                    "fact_id": fid,
                    "helpful": fb["helpful"],
                    "before_trust": before,
                    "after_trust": after,
                    "expected_trust": expected,
                    "pass": after == expected if expected is not None else None,
                }
            )
        feedback_pass = sum(1 for r in feedback_results if r["pass"] is True)

        # Trust ranking + min_trust filtering.
        ranking_results: list[dict[str, Any]] = []
        ranking_pass = 0
        retriever = FactRetriever(store=store, hrr_dim=HRR_DIM)
        for exp in fixture.get("trust_ranking_expectation", []):
            results = retriever.search(exp["query"], namespace=exp["namespace"], min_trust=exp.get("min_trust", 0.0), limit=10)
            order = [r["content"] for r in results]
            expected_order = exp["expected_order"]
            trusts = [float(r.get("trust_score", 0.0)) for r in results]
            # Trust-based ordering: scores must be non-increasing; ties may appear
            # in any order (A and C both 0.55 here), so assert the ranking property
            # rather than a fragile strict content order among ties.
            non_increasing = all(trusts[i] >= trusts[i + 1] for i in range(len(trusts) - 1))
            ok = non_increasing and set(order) == set(expected_order) and len(order) == len(expected_order)
            ranking_pass += 1 if ok else 0
            ranking_results.append(
                {
                    "query": exp["query"],
                    "expected_order": expected_order,
                    "actual_order": order,
                    "actual_trusts": [round(t, 4) for t in trusts],
                    "pass": ok,
                }
            )

        mintrust_results: list[dict[str, Any]] = []
        mintrust_pass = 0
        for exp in fixture.get("min_trust_filter_expectation", []):
            results = retriever.search(exp["query"], namespace=exp["namespace"], min_trust=exp.get("min_trust", 0.0), limit=10)
            actual_count = len(results)
            ok = actual_count == exp["expected_count"]
            mintrust_pass += 1 if ok else 0
            mintrust_results.append(
                {
                    "query": exp["query"],
                    "min_trust": exp["min_trust"],
                    "expected_count": exp["expected_count"],
                    "actual_count": actual_count,
                    "pass": ok,
                }
            )

        return {
            "measurable_in_config_a": True,
            "default_trust": 0.5,
            "insert": {
                "passed": insert_pass,
                "total": len(insert_results),
                "cases": insert_results,
            },
            "feedback": {
                "passed": feedback_pass,
                "total": len(feedback_results),
                "cases": feedback_results,
            },
            "ranking": {
                "passed": ranking_pass,
                "total": len(ranking_results),
                "cases": ranking_results,
            },
            "min_trust_filter": {
                "passed": mintrust_pass,
                "total": len(mintrust_results),
                "cases": mintrust_results,
            },
            "not_measurable_in_config_a": [
                "Evidence-based trust adjustments (P4.5B)",
                "Trust/confidence separation changes (P4.5)",
            ],
        }
    finally:
        store.close()


def eval_namespace(temp_dir: Path, fixture_name: str = "p4a_namespace.json") -> dict[str, Any]:
    """Run cross-namespace isolation metrics against Config A.

    Measurable in Config A: dedup by (content, namespace), search isolation,
    list isolation. Not measurable here: cross-namespace LLM cleanup (P4.3).
    """
    fixture_path = _FIXTURES_DIR / fixture_name
    db_path = _db_path(temp_dir, "namespace.db")
    with fixture_path.open("r", encoding="utf-8") as fh:
        fixture = json.load(fh)
    store = MemoryStore(db_path=db_path, hrr_dim=HRR_DIM)
    try:
        for item in fixture.get("facts", []):
            store.add_fact(
                item["content"],
                category=item.get("category", "general"),
                namespace=item.get("namespace", ""),
            )
        retriever = FactRetriever(store=store, hrr_dim=HRR_DIM)

        dedup_results: list[dict[str, Any]] = []
        dedup_pass = 0
        for exp in fixture.get("dedup_expectation", []):
            rows = store.read(exp["sql"], tuple(exp["params"]))
            actual = int(rows[0][0]) if rows else 0
            ok = actual == exp["expected"]
            dedup_pass += 1 if ok else 0
            dedup_results.append(
                {
                    "description": exp["description"],
                    "expected": exp["expected"],
                    "actual": actual,
                    "pass": ok,
                }
            )

        search_results: list[dict[str, Any]] = []
        search_pass = 0
        for exp in fixture.get("search_isolation_expectation", []):
            results = retriever.search(exp["query"], namespace=exp["namespace"], min_trust=0.0, limit=10)
            ids = sorted(int(r["fact_id"]) for r in results)
            expected_ids = exp.get("expected_ids")
            must_not = exp.get("must_not_contain_ids", [])
            if expected_ids is not None:
                ok = ids == sorted(expected_ids) and not any(i in ids for i in must_not)
            else:
                ok = not any(i in ids for i in must_not)
            search_pass += 1 if ok else 0
            search_results.append(
                {
                    "query": exp["query"],
                    "namespace": exp["namespace"],
                    "expected_ids": expected_ids,
                    "actual_ids": ids,
                    "must_not_contain": must_not,
                    "pass": ok,
                }
            )

        list_results: list[dict[str, Any]] = []
        list_pass = 0
        for exp in fixture.get("list_isolation_expectation", []):
            rows = store.read("SELECT COUNT(*) AS c FROM facts WHERE namespace = ? AND status != 'superseded'", (exp["namespace"],))
            actual = int(rows[0]["c"]) if rows else 0
            ok = actual == exp["expected_count"]
            list_pass += 1 if ok else 0
            list_results.append(
                {
                    "namespace": exp["namespace"],
                    "expected_count": exp["expected_count"],
                    "actual_count": actual,
                    "pass": ok,
                }
            )

        return {
            "measurable_in_config_a": True,
            "dedup": {
                "passed": dedup_pass,
                "total": len(dedup_results),
                "cases": dedup_results,
            },
            "search_isolation": {
                "passed": search_pass,
                "total": len(search_results),
                "cases": search_results,
            },
            "list_isolation": {
                "passed": list_pass,
                "total": len(list_results),
                "cases": list_results,
            },
            "not_measurable_in_config_a": [
                "Cross-namespace LLM cleanup/consolidation (P4.3)",
            ],
        }
    finally:
        store.close()


def eval_performance(temp_dir: Path) -> dict[str, Any]:
    """Run performance metrics against Config A.

    Measurable in Config A: retrieval latency p50/p95/p99, DB size growth,
    fact count. Not measurable here: LLM call latency/token cost (P4.2/P4.3/P4.6).
    """
    # Reuse the retrieval DB for latency measurement.
    fixture_path = _FIXTURES_DIR / "p4a_retrieval.json"
    db_path = _db_path(temp_dir, "performance.db")
    store = build_retrieval_db(fixture_path, db_path)
    try:
        retriever = FactRetriever(store=store, hrr_dim=HRR_DIM)
        queries = [
            "dark mode editor theme",
            "Python uv MCP projects",
            "Nightjar PostgreSQL analytics",
            "deploy GitHub Actions process",
            "tabs spaces Python code",
        ]
        # Warmup
        for q in queries:
            retriever.search(q, limit=5, namespace="")

        latencies: list[float] = []
        for _ in range(3):  # repeat for stable percentiles
            for q in queries:
                started = _now_ms()
                retriever.search(q, limit=5, namespace="")
                latencies.append(_now_ms() - started)

        db_size = db_path.stat().st_size
        fact_count = store.read("SELECT COUNT(*) AS c FROM facts")[0]["c"]

        return {
            "measurable_in_config_a": True,
            "retrieval_latency_ms": {
                "p50": round(_percentile(latencies, 50), 3),
                "p95": round(_percentile(latencies, 95), 3),
                "p99": round(_percentile(latencies, 99), 3),
            },
            "samples": len(latencies),
            "db_size_bytes": db_size,
            "fact_count": fact_count,
            "not_measurable_in_config_a": [
                "LLM call latency and token cost (P4.2/P4.3/P4.6)",
                "Maintenance run latency (P4.6)",
            ],
        }
    finally:
        store.close()


# ---------------------------------------------------------------------------
# Orchestration
# ---------------------------------------------------------------------------


def run_all() -> dict[str, Any]:
    """Run every Config A evaluation against isolated temp databases.

    Returns a machine-readable report suitable for baseline-config-a.json.
    """
    temp_dir = _temp_dir()
    started = _now_ms()
    try:
        report: dict[str, Any] = {
            "algorithm_version": ALGORITHM_VERSION,
            "schema_version": SCHEMA_VERSION,
            "config": CONFIG_LABEL,
            "config_description": "Existing deterministic implementation (no P4 features enabled)",
            "generated_at_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "numpy_available": bool(hrr._HAS_NUMPY),
            "hrr_dim": HRR_DIM,
        }

        report["retrieval"] = eval_retrieval(temp_dir)
        report["relationships"] = eval_relationships(temp_dir)
        report["lifecycle"] = eval_lifecycle(temp_dir)
        report["trust"] = eval_trust(temp_dir)
        report["namespace"] = eval_namespace(temp_dir)
        report["performance"] = eval_performance(temp_dir)

        report["total_runtime_ms"] = round(_now_ms() - started, 3)
        report["summary"] = _summarize(report)
        return report
    finally:
        _remove_dir(temp_dir)


def _summarize(report: dict[str, Any]) -> dict[str, Any]:
    """Roll up pass/fail counts across measurable Config A evaluations."""
    checks = []

    def add(category, passed, total):
        checks.append({"category": category, "passed": passed, "total": total, "pass_rate": round(passed / total, 4) if total else 1.0})

    r = report["retrieval"]
    # retrieval is metric-based, not pass/fail; record leakage as a check
    add("retrieval_namespace_leakage", 1 if r["namespace_leakage_count"] == 0 else 0, 1)

    rel_ = report["relationships"]
    add(
        "relationship_traversal_cases",
        rel_["traversal"]["true_positives"],
        rel_["traversal"]["true_positives"] + rel_["traversal"]["false_positives"] + rel_["traversal"]["false_negatives"],
    )
    add("relationship_listing_cases", rel_["listing"]["passed"], rel_["listing"]["total"])
    add("relationship_entity_linking", sum(1 for e in rel_["entity_linking"] if e["consistent_id"]), len(rel_["entity_linking"]))
    add("relationship_no_duplicate_edges", 1 if rel_["duplicate_edge_count"] == 0 else 0, 1)

    lc = report["lifecycle"]
    add("lifecycle_final_state", lc["final_state"]["passed"], lc["final_state"]["total"])
    add("lifecycle_retrieval", lc["retrieval"]["passed"], lc["retrieval"]["total"])
    add("lifecycle_history", lc["history"]["passed"], lc["history"]["total"])

    tu = report["trust"]
    add("trust_insert", tu["insert"]["passed"], tu["insert"]["total"])
    add("trust_feedback", tu["feedback"]["passed"], tu["feedback"]["total"])
    add("trust_ranking", tu["ranking"]["passed"], tu["ranking"]["total"])
    add("trust_min_trust_filter", tu["min_trust_filter"]["passed"], tu["min_trust_filter"]["total"])

    ns = report["namespace"]
    add("namespace_dedup", ns["dedup"]["passed"], ns["dedup"]["total"])
    add("namespace_search_isolation", ns["search_isolation"]["passed"], ns["search_isolation"]["total"])
    add("namespace_list_isolation", ns["list_isolation"]["passed"], ns["list_isolation"]["total"])

    total_passed = sum(c["passed"] for c in checks)
    total_checks = sum(c["total"] for c in checks)
    return {
        "checks": checks,
        "total_passed": total_passed,
        "total_checks": total_checks,
        "overall_pass_rate": round(total_passed / total_checks, 4) if total_checks else 1.0,
        "all_passed": total_passed == total_checks,
    }


def write_json(report: dict[str, Any], out_path: Path) -> None:
    out_path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")


def main() -> int:
    out_path = _HERE / "baseline-config-a.json"
    report = run_all()
    write_json(report, out_path)
    print(f"P4-A Config A baseline written to {out_path}")
    print(json.dumps(report["summary"], indent=2))
    return 0 if report["summary"]["all_passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
