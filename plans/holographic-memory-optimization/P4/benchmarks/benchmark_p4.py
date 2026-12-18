"""P4-A / P4-B benchmark harness: Holographic Memory linking quality.

Read-only evaluation against isolated temp SQLite databases. No production
state, config, or schema is touched. No real model calls or network access:
``agent.auxiliary_client.call_llm`` is monkeypatched with deterministic
canned responses per scenario.

Config A (baseline): existing deterministic retrieval only, no linking.
Config C (P4-B): read-only LLM linking proposals via ``propose_links`` with a
deterministic mock model, followed by deterministic validation.

Usage:
    .venv/bin/python plans/holographic-memory-optimization/P4/benchmarks/benchmark_p4.py

Outputs:
    plans/holographic-memory-optimization/P4/benchmarks/baseline-config-a.json
    plans/holographic-memory-optimization/P4/benchmarks/baseline-config-c.json  (P4-B)
"""

from __future__ import annotations

import json
import re
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[4]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from plugins.memory.holographic import linking  # noqa: E402
from plugins.memory.holographic.retrieval import FactRetriever  # noqa: E402
from plugins.memory.holographic.store import MemoryStore  # noqa: E402

BENCH_DIR = Path(__file__).resolve().parent
SCENARIOS_PATH = BENCH_DIR / "fixtures" / "scenarios.json"
CONFIG_A_OUT = BENCH_DIR / "baseline-config-a.json"
CONFIG_C_OUT = BENCH_DIR / "baseline-config-c.json"

# Deterministic mock model responses keyed by namespace (the namespace is the
# stable token embedded in every prompt). Each entry is the JSON string the
# mock LLM returns. Mixes valid proposals with intentionally invalid ones
# (references to missing facts, bad relationship type, self-cite) to exercise
# the fail-closed validator.
MOCK_LLM_RESPONSES: dict[str, str] = {
    "chat_alpha": json.dumps(
        [
            # valid: related_fact fact 1 -> fact 3 (uses)
            {
                "operation": "related_fact",
                "source_fact_id": 1,
                "target_fact_id": 3,
                "relationship_type": "uses",
                "supporting_fact_ids": [1, 3],
                "is_inferred": False,
                "confidence": 0.9,
                "explanation": "Project Alpha uses PostgreSQL.",
                "namespace": "chat_alpha",
            },
            # valid: potential_duplicate fact 1 -> fact 3
            {
                "operation": "potential_duplicate",
                "source_fact_id": 1,
                "target_fact_id": 3,
                "relationship_type": None,
                "supporting_fact_ids": [],
                "is_inferred": True,
                "confidence": 0.6,
                "explanation": "Both mention PostgreSQL as a store.",
                "namespace": "chat_alpha",
            },
            # invalid: references a fact that does not exist in this namespace
            {
                "operation": "related_fact",
                "source_fact_id": 1,
                "target_fact_id": 100,
                "relationship_type": "uses",
                "supporting_fact_ids": [],
                "is_inferred": False,
                "confidence": 0.9,
                "explanation": "leak attempt",
                "namespace": "chat_alpha",
            },
            # invalid: disallowed relationship type
            {
                "operation": "supported_relationship",
                "source_fact_id": 1,
                "target_fact_id": 2,
                "relationship_type": "invented_type",
                "supporting_fact_ids": [],
                "is_inferred": False,
                "confidence": 0.9,
                "explanation": "bad type",
                "namespace": "chat_alpha",
            },
        ]
    ),
    "chat_beta": json.dumps(
        [
            # valid: potential_duplicate fact 1 -> fact 2
            {
                "operation": "potential_duplicate",
                "source_fact_id": 1,
                "target_fact_id": 2,
                "relationship_type": None,
                "supporting_fact_ids": [],
                "is_inferred": True,
                "confidence": 0.85,
                "explanation": "Paraphrase of the same preference.",
                "namespace": "chat_beta",
            },
            # invalid: self-citing supporting fact (circular inference)
            {
                "operation": "potential_duplicate",
                "source_fact_id": 1,
                "target_fact_id": 2,
                "relationship_type": None,
                "supporting_fact_ids": [1],
                "is_inferred": True,
                "confidence": 0.85,
                "explanation": "circular",
                "namespace": "chat_beta",
            },
        ]
    ),
    "chat_gamma": json.dumps(
        [
            # valid: potential_contradiction fact 1 -> fact 2
            {
                "operation": "potential_contradiction",
                "source_fact_id": 1,
                "target_fact_id": 2,
                "relationship_type": None,
                "supporting_fact_ids": [],
                "is_inferred": True,
                "confidence": 0.8,
                "explanation": "Conflicting deploy targets.",
                "namespace": "chat_gamma",
            },
        ]
    ),
    "chat_delta": json.dumps(
        [
            # references fact 2 which does not exist in this namespace (only fact 1)
            {
                "operation": "related_fact",
                "source_fact_id": 1,
                "target_fact_id": 2,
                "relationship_type": "uses",
                "supporting_fact_ids": [],
                "is_inferred": False,
                "confidence": 0.9,
                "explanation": "no target fact 2 here",
                "namespace": "chat_delta",
            },
        ]
    ),
    "chat_zeta": json.dumps(
        [
            # references fact 1 (temporary) and fact 2 (durable); validation passes
            # referential checks but the proposal is read-only in this phase.
            {
                "operation": "potential_duplicate",
                "source_fact_id": 2,
                "target_fact_id": 1,
                "relationship_type": None,
                "supporting_fact_ids": [],
                "is_inferred": True,
                "confidence": 0.5,
                "explanation": "should not link temporary",
                "namespace": "chat_zeta",
            },
        ]
    ),
    "chat_eta": json.dumps(
        [
            # source fact 2 is durable; target fact 1 is low-trust untrusted content.
            # Validation passes referential integrity; proposal stays read-only.
            {
                "operation": "supported_relationship",
                "source_fact_id": 2,
                "target_fact_id": 1,
                "relationship_type": "related_to",
                "supporting_fact_ids": [],
                "is_inferred": True,
                "confidence": 0.9,
                "explanation": "untrusted source",
                "namespace": "chat_eta",
            },
        ]
    ),
}

DEFAULT_MOCK = json.dumps([])


def _percentile(values, pct):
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


def _load_scenarios():
    raw = json.loads(SCENARIOS_PATH.read_text(encoding="utf-8"))
    return raw["scenarios"]


def _build_store(scenario, tmp_dir):
    """Create an isolated MemoryStore and seed the scenario's facts.

    Returns (store, fact_ids) where fact_ids[i] is the DB fact_id for
    scenario["facts"][i] (1-based, insertion order).
    """
    db_path = tmp_dir / f"{scenario['name']}.db"
    store = MemoryStore(db_path=db_path, hrr_dim=32)
    fact_ids = []
    for item in scenario["facts"]:
        fid = store.add_fact(
            item["content"],
            category=item.get("category", "general"),
            tags="",
            namespace=scenario["namespace"],
        )
        fact_ids.append(int(fid))
    # Seed a cross-namespace copy of a fact when the scenario requests it,
    # to verify no cross-namespace links are produced.
    cross = scenario.get("cross_namespace_fact")
    if cross:
        store.add_fact(
            cross["content"],
            category=cross.get("category", "general"),
            tags="",
            namespace=cross["namespace"],
        )
    return store, fact_ids


class _MockLLM:
    """Deterministic stand-in for agent.auxiliary_client.call_llm."""

    def __init__(self, responses: dict[str, str]):
        self.responses = responses
        self.calls = []

    def __call__(
        self,
        task=None,
        *,
        messages=None,
        temperature=None,
        max_tokens=None,
        provider=None,
        model=None,
        base_url=None,
        api_key=None,
        tools=None,
    ):
        prompt = ""
        if messages:
            for m in messages:
                if m.get("role") == "user":
                    prompt = m.get("content", "")
        self.calls.append({"task": task, "prompt": prompt, "temperature": temperature, "max_tokens": max_tokens})

        # Key responses by the namespace embedded in the prompt.
        scenario_hint = "default"
        m = re.search(r'namespace "([^"]+)"', prompt)
        if m:
            scenario_hint = m.group(1)
        body = self.responses.get(scenario_hint, DEFAULT_MOCK)

        class _Choice:
            def __init__(self, content):
                self.message = type("M", (), {"content": content})()

        class _Resp:
            def __init__(self, content):
                self.choices = [_Choice(content)]

        return _Resp(body)


def _run_config_a(store, scenario, fact_ids):
    """Config A — existing deterministic baseline: retrieval only, no linking."""
    retriever = FactRetriever(store=store, hrr_dim=32)
    ns = scenario["namespace"]
    query = scenario["query"]
    started = time.perf_counter()
    results = retriever.search(query=query, namespace=ns, min_trust=0.0, limit=10)
    elapsed_ms = (time.perf_counter() - started) * 1000

    result_ids = [int(r["fact_id"]) for r in results if r.get("fact_id") is not None]
    leakage = 0
    conn = store._conn
    ns_by_fid = {int(r[0]): (r[1] or "") for r in conn.execute("SELECT fact_id, namespace FROM facts")}
    for fid in result_ids:
        if ns_by_fid.get(fid) != ns:
            leakage += 1

    return {
        "config": "A",
        "scenario": scenario["name"],
        "namespace": ns,
        "query": query,
        "retrieval_count": len(results),
        "result_ids": result_ids,
        "latency_ms": round(elapsed_ms, 3),
        "namespace_leakage": leakage,
        "facts_seeded": len(fact_ids),
    }


def _run_config_c(store, scenario, fact_ids, mock_llm):
    """Config C (P4-B) — read-only LLM linking proposals + deterministic validation."""
    import agent.auxiliary_client as aux  # noqa: E402

    original_call_llm = aux.call_llm
    aux.call_llm = mock_llm
    try:
        started = time.perf_counter()
        result = linking.propose_links(
            store=store,
            query=scenario["query"],
            namespace=scenario["namespace"],
            use_llm=True,
        )
        elapsed_ms = (time.perf_counter() - started) * 1000
    finally:
        aux.call_llm = original_call_llm

    proposals = result.proposals
    validated = result.validated
    rejected = result.rejected

    # Expected valid links from the scenario labels (by fact index -> fact_id).
    expected = scenario.get("expected_links", [])
    expected_pairs = set()
    for e in expected:
        sid = fact_ids[e["source_idx"]] if e["source_idx"] < len(fact_ids) else None
        tid = fact_ids[e["target_idx"]] if e["target_idx"] < len(fact_ids) else None
        if sid is not None and tid is not None:
            expected_pairs.add((sid, tid, e["operation"]))

    # Count true positives: validated proposals matching an expected
    # (source, target, op).
    tp = 0
    matched_expected = set()
    for p in validated:
        key = (p.source_fact_id, p.target_fact_id or p.target_entity_id, p.operation)
        if key in expected_pairs:
            tp += 1
            matched_expected.add(key)

    fp = len(validated) - tp
    fn = len(expected_pairs) - tp
    precision = tp / len(validated) if validated else 1.0
    recall = tp / len(expected_pairs) if expected_pairs else 1.0
    f1 = (2 * precision * recall / (precision + recall)) if (precision + recall) else 0.0

    # Namespace leakage: every validated proposal must reference facts/entities
    # only within the scenario namespace (validation already enforces this;
    # assert defensively).
    conn = store._conn
    ns_by_fid = {int(r[0]): (r[1] or "") for r in conn.execute("SELECT fact_id, namespace FROM facts")}
    ns = scenario["namespace"]
    leakage = 0
    for p in validated:
        for fid in (p.source_fact_id, p.target_fact_id):
            if fid is not None and ns_by_fid.get(fid) != ns:
                leakage += 1

    return {
        "config": "C",
        "scenario": scenario["name"],
        "namespace": ns,
        "query": scenario["query"],
        "llm_calls": result.llm_calls,
        "llm_tokens_estimate": result.llm_tokens_estimate,
        "raw_proposals_returned": len(proposals) + len(rejected),
        "validated_count": len(validated),
        "rejected_count": len(rejected),
        "true_positives": tp,
        "false_positives": fp,
        "false_negatives": fn,
        "precision": round(precision, 4),
        "recall": round(recall, 4),
        "f1": round(f1, 4),
        "namespace_leakage": leakage,
        "dry_run": result.dry_run,
        "latency_ms": round(elapsed_ms, 3),
        "facts_seeded": len(fact_ids),
        "validated": [
            {
                "operation": p.operation,
                "source_fact_id": p.source_fact_id,
                "target_fact_id": p.target_fact_id,
                "target_entity_id": p.target_entity_id,
                "relationship_type": p.relationship_type,
                "is_inferred": p.is_inferred,
                "confidence": p.confidence,
                "explanation": p.explanation,
                "namespace": p.namespace,
            }
            for p in validated
        ],
        "rejected": [{"raw": r.get("raw"), "reason": r.get("reason")} for r in rejected],
    }


def main():
    scenarios = _load_scenarios()
    config_a_results = []
    config_c_results = []

    with tempfile.TemporaryDirectory(prefix="p4-bench-") as td:
        tmp_dir = Path(td)
        for scenario in scenarios:
            store, fact_ids = _build_store(scenario, tmp_dir)
            try:
                mock = _MockLLM(MOCK_LLM_RESPONSES)
                config_a_results.append(_run_config_a(store, scenario, fact_ids))
                config_c_results.append(_run_config_c(store, scenario, fact_ids, mock))
            finally:
                store.close()

    def agg(results, key):
        vals = [r[key] for r in results if key in r and isinstance(r[key], (int, float))]
        return round(sum(vals) / len(vals), 4) if vals else 0.0

    total_tp = sum(r["true_positives"] for r in config_c_results)
    total_fp = sum(r["false_positives"] for r in config_c_results)
    total_fn = sum(r["false_negatives"] for r in config_c_results)
    total_valid = sum(r["validated_count"] for r in config_c_results)
    total_rejected = sum(r["rejected_count"] for r in config_c_results)
    total_leakage = sum(r["namespace_leakage"] for r in config_c_results)

    overall_precision = total_tp / total_valid if total_valid else 1.0
    overall_recall = total_tp / (total_tp + total_fn) if (total_tp + total_fn) else 1.0
    overall_f1 = (
        2 * overall_precision * overall_recall / (overall_precision + overall_recall) if (overall_precision + overall_recall) else 0.0
    )

    config_a = {
        "config": "A",
        "description": "Existing deterministic baseline (retrieval only, no linking)",
        "scenarios": config_a_results,
        "aggregate": {
            "avg_retrieval_count": agg(config_a_results, "retrieval_count"),
            "avg_latency_ms": agg(config_a_results, "latency_ms"),
            "total_namespace_leakage": sum(r["namespace_leakage"] for r in config_a_results),
        },
    }

    config_c = {
        "config": "C",
        "description": "P4-B read-only LLM linking proposals + deterministic validation (mock model)",
        "scenarios": config_c_results,
        "aggregate": {
            "total_validated": total_valid,
            "total_rejected": total_rejected,
            "true_positives": total_tp,
            "false_positives": total_fp,
            "false_negatives": total_fn,
            "precision": round(overall_precision, 4),
            "recall": round(overall_recall, 4),
            "f1": round(overall_f1, 4),
            "total_namespace_leakage": total_leakage,
            "all_dry_run": all(r["dry_run"] for r in config_c_results),
            "avg_latency_ms": agg(config_c_results, "latency_ms"),
            "total_llm_calls": sum(r["llm_calls"] for r in config_c_results),
        },
    }

    CONFIG_A_OUT.write_text(json.dumps(config_a, indent=2), encoding="utf-8")
    CONFIG_C_OUT.write_text(json.dumps(config_c, indent=2), encoding="utf-8")

    print(
        json.dumps(
            {
                "config_a": config_a["aggregate"],
                "config_c": config_c["aggregate"],
                "config_a_out": str(CONFIG_A_OUT),
                "config_c_out": str(CONFIG_C_OUT),
            },
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
