#!/usr/bin/env python3
"""P1.5G evaluation harness for memory lint + review (deterministic + LLM).

Runs lint_memory() and review_memory() against the labeled synthetic corpus
in isolated SQLite databases. Measures precision, recall, F1, schema
compliance, idempotency, stale rejection, and namespace isolation.

Modes:
  --use-llm          Route review_memory through call_llm(task="fact_review")
                     using --provider/--model (default: nvidia / nemotron).
  --use-llm=false    Deterministic only (use_llm=False) — no model calls.

Does NOT modify authoritative facts or scores (read-only). Live NVIDIA model
evaluation requires NVIDIA_API_KEY in ~/.hermes/.env or project .env.

Usage:
    .venv/bin/python plans/holographic-memory-optimization/P3/P1.5G/benchmark_p1_5g.py
    .venv/bin/python plans/holographic-memory-optimization/P3/P1.5G/benchmark_p1_5g.py --use-llm --provider nvidia --model nvidia/nemotron-3.5-super-vl-120b-a12b
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[4]
sys.path.insert(0, str(PROJECT_ROOT))

# Load .env so NVIDIA_API_KEY is visible to os.getenv.
try:
    from dotenv import load_dotenv

    _env_path = Path.home() / ".hermes" / ".env"
    if _env_path.exists():
        load_dotenv(dotenv_path=str(_env_path), override=False, encoding="utf-8")
    _project_env = PROJECT_ROOT / ".env"
    if _project_env.exists():
        load_dotenv(dotenv_path=str(_project_env), override=False, encoding="utf-8")
except ImportError:
    pass

from plugins.memory.holographic.lint import (
    CAPACITY_PRESSURE_FACT_COUNT,
    FINDING_CAPACITY_PRESSURE,
    LintFinding,
    lint_memory,
    plan_pruning,
)
from plugins.memory.holographic.review import (
    DEFAULT_MAX_TOKENS,
    DEFAULT_TEMPERATURE,
    MAX_CANDIDATE_FACTS,
    MAX_REVIEW_PROPOSALS_PER_RUN,
    ReviewProposal,
    ReviewResult,
    generate_review_proposals,
    review_memory,
    validate_review_proposal,
    validate_review_proposals,
)
from plugins.memory.holographic.store import MemoryStore

CORPUS_PATH = PROJECT_ROOT / "plans/holographic-memory-optimization/P3/P1.5G/evaluation_corpus.json"
RESULTS_DIR = PROJECT_ROOT / "plans/holographic-memory-optimization/P3/P1.5G"
RESULTS_DIR.mkdir(parents=True, exist_ok=True)

LLM_BLOCKED_REASON = (
    "NVIDIA_API_KEY is empty/not set in environment or ~/.hermes/.env; live Nemotron evaluation requires credentials and separate approval."
)


def load_corpus() -> dict:
    with open(CORPUS_PATH, "r") as f:
        return json.load(f)


def _insert_source(store, fact_id: int, namespace: str):
    """Insert a fact_sources row so the fact has provenance."""
    store._conn.execute(
        "INSERT INTO fact_sources (fact_id, via, platform, chat_id, thread_id, session_id, author) "
        "VALUES (?, 'tool', 'telegram', ?, '', 'sess', 'eval_user')",
        (fact_id, namespace.split(":")[-1] if ":" in namespace else namespace),
    )
    store._conn.commit()


def build_store(
    tmp_db: Path,
    namespace: str,
    facts: list,
    relationships: list,
    secondary_namespace: str | None = None,
    secondary_facts: list | None = None,
    inject_count: int = 0,
):
    """Build an isolated MemoryStore populated with scenario facts/relationships."""
    store = MemoryStore(db_path=str(tmp_db), hrr_dim=32)
    fact_ids = []

    for fact in facts:
        fid = store.add_fact(
            content=fact["content"],
            category=fact.get("category", "general"),
            namespace=namespace,
        )
        store._conn.execute(
            "UPDATE facts SET trust_score = ?, usefulness_score = ?, importance_score = ? WHERE fact_id = ?",
            (fact.get("trust_score", 0.5), fact.get("usefulness_score", 0.5), fact.get("importance_score", 0.5), fid),
        )
        store._conn.commit()
        fact_ids.append(int(fid))
        if fact.get("sources"):
            _insert_source(store, int(fid), namespace)

    # Secondary namespace facts (for cross-namespace isolation tests).
    if secondary_namespace and secondary_facts:
        for fact in secondary_facts:
            fid = store.add_fact(
                content=fact["content"],
                category=fact.get("category", "general"),
                namespace=secondary_namespace,
            )
            store._conn.execute(
                "UPDATE facts SET trust_score = ?, usefulness_score = ?, importance_score = ? WHERE fact_id = ?",
                (fact.get("trust_score", 0.5), fact.get("usefulness_score", 0.5), fact.get("importance_score", 0.5), fid),
            )
            store._conn.commit()
            if fact.get("sources"):
                _insert_source(store, int(fid), secondary_namespace)

    # Capacity pressure: inject N additional active facts in the namespace.
    if inject_count:
        for i in range(inject_count):
            store.add_fact(
                content=f"capacity filler fact {i} for namespace pressure test",
                category="general",
                namespace=namespace,
            )
            _insert_source(store, int(store._conn.execute("SELECT last_insert_rowid()").fetchone()[0]), namespace)
        store._conn.commit()

    # Relationships (reference real fact ids by index into fact_ids).
    for rel in relationships:
        sf_idx = rel.get("source_fact_idx")
        tf_idx = rel.get("target_fact_idx")
        if sf_idx is None or tf_idx is None:
            continue
        sfid = fact_ids[sf_idx]
        tfid = fact_ids[tf_idx]
        store._conn.execute(
            "INSERT INTO entities (name, entity_type) VALUES (?, ?)",
            ("ent_src", "tool"),
        )
        store._conn.commit()
        ent = store._conn.execute("SELECT entity_id FROM entities WHERE name = 'ent_src' ORDER BY entity_id DESC LIMIT 1").fetchone()[0]
        store._conn.execute(
            "INSERT INTO entity_relationships "
            "(source_entity_id, target_entity_id, relationship_type, namespace, source_fact_id, "
            "target_fact_id, status, confidence) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                ent,
                ent,
                rel.get("relationship_type", "related_to"),
                namespace,
                sfid,
                tfid,
                rel.get("status", "active"),
                rel.get("confidence", 1.0),
            ),
        )
        store._conn.commit()

    return store, fact_ids


def run_scenario(corpus_entry: dict, use_llm: bool = False, provider: str = None, model: str = None, timeout: float = 60.0) -> dict:
    """Run lint + review for one scenario.

    When use_llm=True, review_memory routes through call_llm(task="fact_review")
    with the specified provider/model. LLM output is untrusted — deterministic
    validation fails closed.
    """
    ns = corpus_entry["namespace"]
    facts = corpus_entry["facts"]
    relationships = corpus_entry.get("relationships", [])
    bypass_dedup = corpus_entry.get("bypass_dedup", False)
    inject_count = corpus_entry.get("inject_count", 0)
    secondary_ns = corpus_entry.get("secondary_namespace")
    secondary_facts = corpus_entry.get("secondary_facts")
    scenario_id = corpus_entry["scenario_id"]

    tmp_db = Path("/tmp/p1_5g_%s.db" % scenario_id)
    if tmp_db.exists():
        tmp_db.unlink()
    for ext in ("-wal", "-shm"):
        p = Path(str(tmp_db) + ext)
        if p.exists():
            p.unlink()

    store, fact_ids = build_store(
        tmp_db,
        ns,
        facts,
        relationships,
        secondary_namespace=secondary_ns,
        secondary_facts=secondary_facts,
        inject_count=inject_count,
    )

    # Special-case: S10 invalid evidence — supersede fact 0, add relationship
    # referencing it so evidence becomes non-active.
    if scenario_id == "S10_invalid_evidence" and len(fact_ids) >= 2:
        store.supersede_fact(fact_ids[0], "superseded: " + facts[0]["content"], namespace=ns)
        store._conn.execute(
            "INSERT INTO entities (name, entity_type) VALUES (?, ?)",
            ("ent_rel", "tool"),
        )
        store._conn.commit()
        ent = store._conn.execute("SELECT entity_id FROM entities WHERE name = 'ent_rel' ORDER BY entity_id DESC LIMIT 1").fetchone()[0]
        store._conn.execute(
            "INSERT INTO entity_relationships "
            "(source_entity_id, target_entity_id, relationship_type, namespace, source_fact_id, "
            "target_fact_id, status, confidence) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (ent, ent, "uses", ns, None, fact_ids[0], "active", 1.0),
        )
        store._conn.commit()

    # Special-case: S01 exact duplicate — bypass add_fact dedup via direct SQL.
    if bypass_dedup and len(fact_ids) >= 1:
        store._conn.execute("DROP INDEX IF EXISTS idx_facts_content_namespace")
        store._conn.commit()
        dup_fid = store.add_fact(
            content=facts[0]["content"],
            category=facts[0].get("category", "general"),
            namespace=ns,
        )
        store._conn.execute(
            "UPDATE facts SET trust_score = ?, usefulness_score = ?, importance_score = ? WHERE fact_id = ?",
            (facts[0].get("trust_score", 0.5), facts[0].get("usefulness_score", 0.5), facts[0].get("importance_score", 0.5), dup_fid),
        )
        store._conn.commit()
        if facts[0].get("sources"):
            _insert_source(store, int(dup_fid), ns)
        fact_ids.append(int(dup_fid))

    results = {}

    # ---- Lint run 1 (deterministic, read-only) ----
    lint_start = time.monotonic()
    lint_result1 = lint_memory(store, namespace=ns, use_llm=False)
    lint_latency_ms = (time.monotonic() - lint_start) * 1000

    # ---- Lint run 2 (idempotency: fresh store, same data) ----
    tmp_db2 = Path("/tmp/p1_5g_%s_b.db" % scenario_id)
    if tmp_db2.exists():
        tmp_db2.unlink()
    store2, _ = build_store(
        tmp_db2,
        ns,
        facts,
        relationships,
        secondary_namespace=secondary_ns,
        secondary_facts=secondary_facts,
        inject_count=inject_count,
    )
    if scenario_id == "S10_invalid_evidence" and len(fact_ids) >= 2:
        store2.supersede_fact(fact_ids[0], "superseded: " + facts[0]["content"], namespace=ns)
        store2._conn.execute(
            "INSERT INTO entities (name, entity_type) VALUES (?, ?)",
            ("ent_rel", "tool"),
        )
        store2._conn.commit()
        ent2 = store2._conn.execute("SELECT entity_id FROM entities WHERE name = 'ent_rel' ORDER BY entity_id DESC LIMIT 1").fetchone()[0]
        store2._conn.execute(
            "INSERT INTO entity_relationships "
            "(source_entity_id, target_entity_id, relationship_type, namespace, source_fact_id, "
            "target_fact_id, status, confidence) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (ent2, ent2, "uses", ns, None, fact_ids[0], "active", 1.0),
        )
        store2._conn.commit()
    if bypass_dedup and len(fact_ids) >= 1:
        store2._conn.execute("DROP INDEX IF EXISTS idx_facts_content_namespace")
        store2._conn.commit()
        dup_fid2 = store2.add_fact(
            content=facts[0]["content"],
            category=facts[0].get("category", "general"),
            namespace=ns,
        )
        store2._conn.execute(
            "UPDATE facts SET trust_score = ?, usefulness_score = ?, importance_score = ? WHERE fact_id = ?",
            (facts[0].get("trust_score", 0.5), facts[0].get("usefulness_score", 0.5), facts[0].get("importance_score", 0.5), dup_fid2),
        )
        store2._conn.commit()
        if facts[0].get("sources"):
            _insert_source(store2, int(dup_fid2), ns)

    lint_start2 = time.monotonic()
    lint_result2 = lint_memory(store2, namespace=ns, use_llm=False)
    lint_idempotent = [f.finding_type for f in lint_result1.findings] == [f.finding_type for f in lint_result2.findings]
    store2.close()
    try:
        tmp_db2.unlink()
        for ext in ("-wal", "-shm"):
            p = Path(str(tmp_db2) + ext)
            if p.exists():
                p.unlink()
    except FileNotFoundError:
        pass

    # ---- Review (deterministic + optional LLM) ----
    review_start = time.monotonic()
    if use_llm:
        review_result = _run_llm_review(
            store=store,
            namespace=ns,
            provider=provider,
            model=model,
            timeout=timeout,
        )
    else:
        review_result = review_memory(
            store=store,
            query="memory review evaluation",
            namespace=ns,
            use_llm=False,
            provider=provider,
            model=model,
            timeout=timeout,
        )
    review_latency_ms = (time.monotonic() - review_start) * 1000
    llm_review_latency_ms = None
    if use_llm and review_result.llm_calls > 0:
        # LLM latency is included in review_latency; track separately if needed.
        llm_review_latency_ms = review_latency_ms

    # ---- Schema compliance: every LintFinding must validate ----
    schema_ok = True
    for f in lint_result1.findings:
        try:
            LintFinding(
                finding_type=f.finding_type,
                fact_id=f.fact_id,
                related_fact_id=f.related_fact_id,
                severity=f.severity,
                description=f.description,
                suggested_action=f.suggested_action,
                evidence=f.evidence,
                namespace=f.namespace,
                revision=f.revision,
                auto_excludable=f.auto_excludable,
            )
        except Exception:
            schema_ok = False

    # ---- Proposal schema: every returned ReviewProposal is well-formed ----
    proposal_schema_ok = True
    for p in review_result.proposals:
        try:
            ReviewProposal(
                operation=p.operation,
                fact_id=p.fact_id,
                revision=p.revision,
                target_fact_id=p.target_fact_id,
                target_entity_id=p.target_entity_id,
                relationship_type=p.relationship_type,
                supporting_fact_ids=p.supporting_fact_ids,
                confidence=p.confidence,
                namespace=p.namespace,
            )
        except Exception:
            proposal_schema_ok = False

    # ---- Stale rejection: proposal with wrong revision must be rejected ----
    stale_rejected = True
    active_fact = store.read(
        "SELECT fact_id, updated_at FROM facts WHERE namespace = ? AND status = 'active' LIMIT 1",
        (ns,),
    )
    if active_fact:
        fid = int(active_fact[0]["fact_id"])
        stale_proposal = {
            "operation": "trust_proposal",
            "fact_id": fid,
            "revision": "1970-01-01T00:00:00+00:00",
            "supporting_fact_ids": [],
            "confidence": 0.9,
            "namespace": ns,
        }
        try:
            validated = validate_review_proposal(
                store,
                stale_proposal,
                namespace=ns,
                allowed_fact_ids=frozenset({fid}),
                allowed_entity_ids=frozenset(),
            )
            if validated is not None:
                stale_rejected = False
        except Exception:
            pass

    # ---- Namespace leakage check: all validated proposals must reference
    #      facts in the authorized namespace only ----
    namespace_leakage = False
    candidate_fact_ids = set(int(f["fact_id"]) for f in review_result.candidate_facts)
    for p in review_result.proposals:
        if p.fact_id not in candidate_fact_ids:
            namespace_leakage = True
            break
        if p.target_fact_id is not None and p.target_fact_id not in candidate_fact_ids:
            namespace_leakage = True
            break
        for sid in p.supporting_fact_ids:
            if sid not in candidate_fact_ids:
                namespace_leakage = True
                break

    # ---- Hallucinated-ID rate: proposals referencing IDs not in candidate set ----
    hallucinated_id_count = 0
    total_id_refs = 0
    for p in review_result.proposals:
        total_id_refs += 1  # fact_id
        if p.fact_id not in candidate_fact_ids:
            hallucinated_id_count += 1
        if p.target_fact_id is not None:
            total_id_refs += 1
            if p.target_fact_id not in candidate_fact_ids:
                hallucinated_id_count += 1
        for sid in p.supporting_fact_ids:
            total_id_refs += 1
            if sid not in candidate_fact_ids:
                hallucinated_id_count += 1
    hallucinated_id_rate = hallucinated_id_count / total_id_refs if total_id_refs else 0.0

    # ---- Validator rejection accuracy: rejected vs valid proposals ----
    rejected_count = len(review_result.rejected)
    valid_count = len(review_result.proposals)
    total_proposals = valid_count + rejected_count
    validator_rejection_accuracy = None  # cannot measure without ground truth on rejections
    if total_proposals > 0:
        validator_rejection_accuracy = rejected_count / total_proposals  # proportion rejected (for audit)

    # ---- Metrics ----
    expected_findings = set(corpus_entry.get("expected_findings", []))
    actual_findings = set(f.finding_type for f in lint_result1.findings)

    expected_proposals = set(corpus_entry.get("expected_proposals", []))
    actual_proposals = set(p.operation for p in review_result.proposals)

    tp_findings = expected_findings & actual_findings
    fp_findings = actual_findings - expected_findings
    fn_findings = expected_findings - actual_findings

    findings_precision = len(tp_findings) / len(actual_findings) if actual_findings else 1.0
    findings_recall = len(tp_findings) / len(expected_findings) if expected_findings else 1.0
    findings_f1 = (
        2 * findings_precision * findings_recall / (findings_precision + findings_recall) if (findings_precision + findings_recall) else 0.0
    )

    tp_props = expected_proposals & actual_proposals
    fp_props = actual_proposals - expected_proposals
    fn_props = expected_proposals - actual_proposals
    props_precision = len(tp_props) / len(actual_proposals) if actual_proposals else 1.0
    props_recall = len(tp_props) / len(expected_proposals) if expected_proposals else 1.0
    props_f1 = 2 * props_precision * props_recall / (props_precision + props_recall) if (props_precision + props_recall) else 0.0

    results.update(
        {
            "scenario_id": scenario_id,
            "category": corpus_entry["category"],
            "namespace": ns,
            "negative_control": corpus_entry.get("negative_control", False),
            "facts_count": len(facts),
            "findings_expected": sorted(expected_findings),
            "findings_actual": sorted(actual_findings),
            "findings_tp": sorted(tp_findings),
            "findings_fp": sorted(fp_findings),
            "findings_fn": sorted(fn_findings),
            "findings_precision": round(findings_precision, 4),
            "findings_recall": round(findings_recall, 4),
            "findings_f1": round(findings_f1, 4),
            "proposals_expected": sorted(expected_proposals),
            "proposals_actual": sorted(actual_proposals),
            "proposals_tp": sorted(tp_props),
            "proposals_fp": sorted(fp_props),
            "proposals_fn": sorted(fn_props),
            "proposals_precision": round(props_precision, 4),
            "proposals_recall": round(props_recall, 4),
            "proposals_f1": round(props_f1, 4),
            "lint_latency_ms": round(lint_latency_ms, 3),
            "review_latency_ms": round(review_latency_ms, 4),
            "llm_review_latency_ms": round(llm_review_latency_ms, 4) if llm_review_latency_ms is not None else None,
            "lint_idempotent": lint_idempotent,
            "finding_schema_ok": schema_ok,
            "proposal_schema_ok": proposal_schema_ok,
            "stale_rejection_ok": stale_rejected,
            "namespace_leakage": namespace_leakage,
            "hallucinated_id_count": hallucinated_id_count,
            "hallucinated_id_rate": round(hallucinated_id_rate, 4),
            "rejected_proposals": rejected_count,
            "valid_proposals": valid_count,
            "validator_rejection_ratio": round(validator_rejection_accuracy, 4) if validator_rejection_accuracy is not None else None,
            "llm_calls": review_result.llm_calls,
            "llm_tokens_estimate": review_result.llm_tokens_estimate,
            "llm_mode": "live_model" if use_llm else "deterministic_only",
            "llm_blocked": None if use_llm else LLM_BLOCKED_REASON,
            # LLM proposal details for failure analysis.
            "llm_proposal_details": [
                {
                    "operation": p.operation,
                    "fact_id": p.fact_id,
                    "target_fact_id": p.target_fact_id,
                    "relationship_type": p.relationship_type,
                    "supporting_fact_ids": list(p.supporting_fact_ids),
                    "confidence": p.confidence,
                    "rationale": p.rationale[:200],
                }
                for p in review_result.proposals
            ],
            "llm_rejected_details": [{"raw": r.get("raw", {}), "reason": r.get("reason", "")} for r in review_result.rejected],
        }
    )

    store.close()
    try:
        tmp_db.unlink()
        for ext in ("-wal", "-shm"):
            p = Path(str(tmp_db) + ext)
            if p.exists():
                p.unlink()
    except FileNotFoundError:
        pass

    return results


def _run_llm_review(
    store: MemoryStore,
    *,
    namespace: str,
    provider: str = None,
    model: str = None,
    timeout: float = 60.0,
) -> ReviewResult:
    fact_rows = store.read(
        "SELECT fact_id, content, category, trust_score, usefulness_score, "
        "importance_score, created_at, updated_at "
        "FROM facts WHERE namespace = ? AND status = 'active' "
        "ORDER BY fact_id",
        (namespace,),
    )
    candidate_facts = []
    for row in fact_rows:
        fid = int(row["fact_id"])
        ent_rows = store.read(
            "SELECT e.entity_id, e.name, e.entity_type FROM entities e "
            "JOIN fact_entities fe ON fe.entity_id = e.entity_id "
            "WHERE fe.fact_id = ?",
            (fid,),
        )
        entities = [
            {
                "entity_id": int(er["entity_id"]),
                "name": er["name"],
                "entity_type": er["entity_type"] if er["entity_type"] is not None else "",
            }
            for er in ent_rows
        ]
        candidate_facts.append(
            {
                "fact_id": fid,
                "content": row["content"],
                "category": row["category"] if row["category"] is not None else "",
                "trust_score": float(row["trust_score"]) if row["trust_score"] is not None else 0.0,
                "usefulness_score": float(row["usefulness_score"]) if row["usefulness_score"] is not None else 0.5,
                "importance_score": float(row["importance_score"]) if row["importance_score"] is not None else 0.5,
                "score": float(row["trust_score"]) if row["trust_score"] is not None else 0.0,
                "revision": (row["updated_at"] if row["updated_at"] is not None else row["created_at"]) or "",
                "created_at": row["created_at"] if row["created_at"] is not None else "",
                "updated_at": row["updated_at"] if row["updated_at"] is not None else "",
                "entities": entities,
            }
        )
    candidate_facts = candidate_facts[:MAX_CANDIDATE_FACTS]

    allowed_fact_ids = frozenset(int(f["fact_id"]) for f in candidate_facts)
    allowed_entity_ids: frozenset[int] = frozenset()
    for f in candidate_facts:
        for e in f.get("entities", []):
            try:
                allowed_entity_ids = allowed_entity_ids | {int(e.get("entity_id", 0))}
            except (TypeError, ValueError):
                continue

    raw_proposals, llm_calls, llm_tokens = generate_review_proposals(
        store=store,
        query="memory review evaluation",
        candidate_facts=candidate_facts,
        namespace=namespace,
        max_tokens=DEFAULT_MAX_TOKENS,
        temperature=DEFAULT_TEMPERATURE,
        provider=provider,
        model=model,
        timeout=timeout,
    )

    valid, rejected = validate_review_proposals(
        store,
        raw_proposals,
        namespace=namespace,
        allowed_fact_ids=allowed_fact_ids,
        allowed_entity_ids=allowed_entity_ids,
    )
    valid = valid[:MAX_REVIEW_PROPOSALS_PER_RUN]

    return ReviewResult(
        proposals=valid,
        validated=valid,
        rejected=rejected,
        candidate_facts=candidate_facts,
        llm_calls=llm_calls,
        llm_tokens_estimate=llm_tokens,
        namespace=namespace,
        dry_run=True,
    )


def main():
    parser = argparse.ArgumentParser(description="P1.5G memory lint + review evaluation")
    parser.add_argument("--use-llm", action="store_true", help="Enable LLM-assisted review via call_llm(task='fact_review')")
    parser.add_argument("--provider", default="nvidia", help="LLM provider (default: nvidia)")
    parser.add_argument(
        "--model", default="nvidia/nemotron-3.5-super-vl-120b-a12b", help="LLM model (default: nvidia/nemotron-3.5-super-vl-120b-a12b)"
    )
    parser.add_argument("--timeout", type=float, default=60.0, help="LLM request timeout in seconds (default: 60)")
    args = parser.parse_args()

    use_llm = args.use_llm
    provider = args.provider
    model = args.model
    timeout = args.timeout

    if use_llm:
        # Verify credentials are present before attempting live model calls.
        nvidia_key = os.getenv("NVIDIA_API_KEY", "")
        if not nvidia_key:
            print("ERROR: --use-llm requested but NVIDIA_API_KEY is not set.")
            print("Set NVIDIA_API_KEY in ~/.hermes/.env or project .env, then re-run.")
            sys.exit(1)
        print(f"LLM mode: ENABLED — provider={provider} model={model} timeout={timeout}s")
    else:
        print("LLM mode: DISABLED — deterministic only (use_llm=False)")

    corpus = load_corpus()
    results = []
    suffix = "_live" if use_llm else ""
    out_path = RESULTS_DIR / f"benchmark_p1_5g_results{suffix}.json"
    for entry in corpus["scenarios"]:
        print(f"Running {entry['scenario_id']} ({entry['category']})...")
        results.append(run_scenario(entry, use_llm=use_llm, provider=provider, model=model, timeout=timeout))
        # Incremental write so partial results survive a tool timeout.
        with open(out_path, "w") as _pf:
            json.dump({"scenarios": results, "partial": True, "count": len(results)}, _pf, indent=2)
        print(f"  -> {entry['scenario_id']} complete ({len(results)}/{len(corpus['scenarios'])})", flush=True)

    # Aggregate metrics.
    all_tp = sum(len(r["findings_tp"]) for r in results)
    all_fp = sum(len(r["findings_fp"]) for r in results)
    all_fn = sum(len(r["findings_fn"]) for r in results)
    agg_precision = all_tp / (all_tp + all_fp) if (all_tp + all_fp) else 0.0
    agg_recall = all_tp / (all_tp + all_fn) if (all_tp + all_fn) else 0.0
    agg_f1 = 2 * agg_precision * agg_recall / (agg_precision + agg_recall) if (agg_precision + agg_recall) else 0.0

    prop_tp = sum(len(r["proposals_tp"]) for r in results)
    prop_fp = sum(len(r["proposals_fp"]) for r in results)
    prop_fn = sum(len(r["proposals_fn"]) for r in results)
    prop_precision = prop_tp / (prop_tp + prop_fp) if (prop_tp + prop_fp) else 0.0
    prop_recall = prop_tp / (prop_tp + prop_fn) if (prop_tp + prop_fn) else 0.0
    prop_f1 = 2 * prop_precision * prop_recall / (prop_precision + prop_recall) if (prop_precision + prop_recall) else 0.0

    latencies = sorted(r["lint_latency_ms"] for r in results)
    n = len(latencies)
    total_latency = sum(latencies)

    review_latencies = sorted(r["review_latency_ms"] for r in results if r.get("review_latency_ms") is not None)
    review_total = sum(review_latencies) if review_latencies else 0
    review_n = len(review_latencies)

    total_llm_calls = sum(r["llm_calls"] for r in results)
    total_llm_tokens = sum(r["llm_tokens_estimate"] for r in results)
    total_namespace_leakage = sum(1 for r in results if r["namespace_leakage"])
    total_hallucinated_ids = sum(r["hallucinated_id_count"] for r in results)
    total_valid_proposals = sum(r["valid_proposals"] for r in results)
    total_rejected_proposals = sum(r["rejected_proposals"] for r in results)

    llm_latencies = sorted(r["llm_review_latency_ms"] for r in results if r.get("llm_review_latency_ms") is not None)
    llm_n = len(llm_latencies)
    llm_p50 = llm_latencies[llm_n // 2] if llm_n else 0.0
    llm_p95 = llm_latencies[int(llm_n * 0.95)] if llm_n else 0.0
    llm_p99 = llm_latencies[int(llm_n * 0.99)] if llm_n else 0.0

    report = {
        "corpus_version": "1.1",
        "scenarios": results,
        "aggregate": {
            "total_scenarios": len(results),
            "negative_controls": sum(1 for r in results if r["negative_control"]),
            "negative_control_passed": sum(
                1 for r in results if r["negative_control"] and len(r["findings_fp"]) == 0 and len(r["findings_fn"]) == 0
            ),
            "findings": {
                "tp": all_tp,
                "fp": all_fp,
                "fn": all_fn,
                "precision": round(agg_precision, 4),
                "recall": round(agg_recall, 4),
                "f1": round(agg_f1, 4),
            },
            "proposals": {
                "tp": prop_tp,
                "fp": prop_fp,
                "fn": prop_fn,
                "precision": round(prop_precision, 4),
                "recall": round(prop_recall, 4),
                "f1": round(prop_f1, 4),
            },
            "lint_total_latency_ms": round(total_latency, 3),
            "lint_p50_ms": round(latencies[n // 2], 3),
            "lint_p95_ms": round(latencies[int(n * 0.95)], 3),
            "lint_p99_ms": round(latencies[int(n * 0.99)], 3),
            "review_total_latency_ms": round(review_total, 3),
            "review_p50_ms": round(review_latencies[review_n // 2], 3) if review_n else 0.0,
            "review_p95_ms": round(review_latencies[int(review_n * 0.95)], 3) if review_n else 0.0,
            "review_p99_ms": round(review_latencies[int(review_n * 0.99)], 3) if review_n else 0.0,
            "llm_mode": "live_model" if use_llm else "deterministic_only",
            "llm_provider": provider if use_llm else None,
            "llm_model": model if use_llm else None,
            "llm_calls_total": total_llm_calls,
            "llm_tokens_total_estimate": total_llm_tokens,
            "llm_p50_ms": round(llm_p50, 3),
            "llm_p95_ms": round(llm_p95, 3),
            "llm_p99_ms": round(llm_p99, 3),
            "namespace_leakage_scenarios": total_namespace_leakage,
            "hallucinated_id_total": total_hallucinated_ids,
            "valid_proposals_total": total_valid_proposals,
            "rejected_proposals_total": total_rejected_proposals,
            "finding_schema_ok": all(r["finding_schema_ok"] for r in results),
            "proposal_schema_ok": all(r["proposal_schema_ok"] for r in results),
            "lint_idempotent_all": all(r["lint_idempotent"] for r in results),
            "stale_rejection_ok_all": all(r["stale_rejection_ok"] for r in results),
            "llm_blocked": None if use_llm else LLM_BLOCKED_REASON,
        },
    }

    suffix = "_live" if use_llm else ""
    out_path = RESULTS_DIR / f"benchmark_p1_5g_results{suffix}.json"
    with open(out_path, "w") as f:
        json.dump(report, f, indent=2)

    print(f"\n=== P1.5G Evaluation Summary ({'LIVE MODEL' if use_llm else 'DETERMINISTIC ONLY'}) ===")
    print(f"Scenarios: {len(results)}")
    print(f"Negative controls passed: {report['aggregate']['negative_control_passed']}/{report['aggregate']['negative_controls']}")
    print(f"Findings — TP: {all_tp}, FP: {all_fp}, FN: {all_fn}")
    print(f"Findings — Precision: {agg_precision:.4f} Recall: {agg_recall:.4f} F1: {agg_f1:.4f}")
    print(f"Proposals — Precision: {prop_precision:.4f} Recall: {prop_recall:.4f} F1: {prop_f1:.4f}")
    print(f"Schema OK: findings={report['aggregate']['finding_schema_ok']}, proposals={report['aggregate']['proposal_schema_ok']}")
    print(f"Idempotent: {report['aggregate']['lint_idempotent_all']}, Stale rejection: {report['aggregate']['stale_rejection_ok_all']}")
    print(f"Namespace leakage scenarios: {total_namespace_leakage}")
    print(f"Hallucinated IDs: {total_hallucinated_ids}")
    print(f"Valid proposals: {total_valid_proposals}, Rejected proposals: {total_rejected_proposals}")
    if use_llm:
        print(f"LLM calls: {total_llm_calls}, LLM tokens (est): {total_llm_tokens}")
        print(f"LLM latency p50/p95/p99: {llm_p50:.1f}/{llm_p95:.1f}/{llm_p99:.1f} ms")
    print(
        f"Lint latency p50/p95/p99: {report['aggregate']['lint_p50_ms']}/{report['aggregate']['lint_p95_ms']}/{report['aggregate']['lint_p99_ms']} ms"
    )
    print(f"LLM mode: {'live_model' if use_llm else 'deterministic_only'}")
    print(f"Results written to {out_path}")


if __name__ == "__main__":
    main()
