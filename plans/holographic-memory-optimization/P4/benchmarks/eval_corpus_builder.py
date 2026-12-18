#!/usr/bin/env python3
"""P4-B.1 evaluation corpus builder.

Reads `fixtures/eval_corpus.json` and, for each scenario, builds an isolated
temp SQLite database using `MemoryStore` (same API as production). The builder:

1. Inserts facts (with optional `status` override for superseded facts).
2. Inserts entities and links them to facts via `fact_entities`.
3. Optionally runs `propose_links` against each scenario (when an LLM
   provider is available — see `run_live_eval`).

No production database, config, or schema is touched. All databases live in
`tempfile.gettempdir()` under a unique P4-B.1 subdirectory.

This is the infrastructure for Phase 2 (Evaluation Corpus) and Phase 3
(Live LLM Evaluation) of P4-B.1. Real-model execution is BLOCKED when no
provider credentials are configured.
"""

from __future__ import annotations

import json
import shutil
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

# Allow running from the hermes-agent root.
sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

from plugins.memory.holographic.linking import propose_links  # noqa: E402
from plugins.memory.holographic.store import MemoryStore  # noqa: E402

CORPUS_PATH = Path(__file__).resolve().parent / "fixtures" / "eval_corpus.json"
OUTPUT_DIR = Path(tempfile.gettempdir()) / "p4_b1_eval_corpus"


def load_corpus() -> dict[str, Any]:
    with open(CORPUS_PATH, "r") as f:
        return json.load(f)


def build_scenario_db(scenario: dict[str, Any], db_path: Path) -> dict[str, Any]:
    """Build an isolated MemoryStore for one scenario.

    Returns a dict with fact_id->index and entity_id->index mappings so the
    caller can translate ground-truth index references into real IDs.
    """
    if db_path.exists():
        db_path.unlink()
    db_path.parent.mkdir(parents=True, exist_ok=True)

    store = MemoryStore(db_path=db_path, default_trust=0.5, hrr_dim=32)
    try:
        fact_id_by_index: dict[int, int] = {}
        entity_id_by_index: dict[int, int] = {}

        # Insert entities first (standalone entities, not linked to facts yet).
        for ent in scenario.get("entities", []):
            cur = store._conn.execute(
                "INSERT INTO entities (name, entity_type, aliases) VALUES (?, ?, ?)",
                (ent["name"], ent.get("entity_type", "unknown"), ent.get("aliases", "")),
            )
            entity_id_by_index[len(entity_id_by_index)] = int(cur.lastrowid)
        store._conn.commit()

        # Insert facts in order; index maps to insertion position.
        for idx, fact in enumerate(scenario["facts"]):
            status = fact.get("status", "active")
            trust = fact.get("trust_score", 0.5)
            fid = store.add_fact(
                content=fact["content"],
                category=fact.get("category", "general"),
                tags=fact.get("tags", ""),
                namespace=scenario["namespace"],
                confidence=fact.get("confidence", 1.0),
            )
            # Override trust and status after insert (add_fact doesn't expose
            # those directly; matches the existing test helper pattern).
            store._conn.execute(
                "UPDATE facts SET trust_score = ?, status = ? WHERE fact_id = ?",
                (trust, status, fid),
            )
            store._conn.commit()
            fact_id_by_index[idx] = int(fid)

            # Link fact to its inline entities.
            for ent in fact.get("entities", []):
                cur = store._conn.execute(
                    "INSERT INTO entities (name, entity_type, aliases) VALUES (?, ?, ?)",
                    (ent["name"], ent.get("entity_type", "unknown"), ent.get("aliases", "")),
                )
                eid = int(cur.lastrowid)
                store._conn.execute(
                    "INSERT INTO fact_entities (fact_id, entity_id) VALUES (?, ?)",
                    (fid, eid),
                )
                store._conn.commit()

        # Insert cross-namespace fact (for isolation scenarios) into its own DB
        # is not possible here — each scenario DB is isolated. Cross-namespace
        # safety is tested by running propose_links in one namespace and
        # confirming no references to the other namespace's IDs appear.
        return {
            "db_path": str(db_path),
            "namespace": scenario["namespace"],
            "fact_id_by_index": fact_id_by_index,
            "entity_id_by_index": entity_id_by_index,
            "store": store,
        }
    except Exception:
        store.close()
        raise


def run_propose_links(
    store: MemoryStore,
    scenario: dict[str, Any],
    use_llm: bool = True,
    provider: str = None,
    model: str = None,
) -> dict[str, Any]:
    """Run propose_links against a scenario store. Returns the LinkingResult
    as a plain dict plus timing info."""
    query = scenario["query"]
    namespace = scenario["namespace"]
    start = time.perf_counter()
    result = propose_links(
        store=store,
        query=query,
        namespace=namespace,
        use_llm=use_llm,
        provider=provider,
        model=model,
    )
    elapsed_ms = (time.perf_counter() - start) * 1000

    return {
        "query": query,
        "namespace": namespace,
        "use_llm": use_llm,
        "provider": provider or "auto",
        "model": model or "default",
        "elapsed_ms": round(elapsed_ms, 3),
        "llm_calls": result.llm_calls,
        "llm_tokens_estimate": result.llm_tokens_estimate,
        "num_candidate_facts": len(result.candidate_facts),
        "num_candidate_entities": len(result.candidate_entities),
        "num_valid": len(result.validated),
        "num_rejected": len(result.rejected),
        "valid_proposals": [
            {
                "operation": p.operation,
                "source_fact_id": p.source_fact_id,
                "target_fact_id": p.target_fact_id,
                "target_entity_id": p.target_entity_id,
                "relationship_type": p.relationship_type,
                "supporting_fact_ids": list(p.supporting_fact_ids),
                "is_inferred": p.is_inferred,
                "confidence": p.confidence,
                "explanation": p.explanation,
                "namespace": p.namespace,
            }
            for p in result.validated
        ],
        "rejected": result.rejected,
        "dry_run": result.dry_run,
    }


def build_all(
    output_dir: Path = OUTPUT_DIR,
    run_links: bool = False,
    use_llm: bool = True,
    provider: str = None,
    model: str = None,
) -> dict[str, Any]:
    """Build all scenario databases. Optionally run propose_links on each.

    When `run_links=True` and no LLM provider is configured, propose_links
    degrades gracefully (use_llm=False path returns no LLM proposals).
    """
    corpus = load_corpus()
    if output_dir.exists():
        shutil.rmtree(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)

    results: dict[str, Any] = {
        "corpus": str(CORPUS_PATH),
        "output_dir": str(output_dir),
        "total_scenarios": corpus["total_scenarios"],
        "scenarios": [],
        "provider": provider or "auto",
        "model": model or "default",
    }

    for scenario in corpus["scenarios"]:
        name = scenario["name"]
        db_path = output_dir / f"{name}.db"
        built = build_scenario_db(scenario, db_path)
        store = built["store"]

        scenario_result = {
            "name": name,
            "namespace": scenario["namespace"],
            "category": scenario["category"],
            "adversarial": scenario.get("adversarial", False),
            "db_path": str(db_path),
            "num_facts": len(scenario["facts"]),
            "num_entities": len(scenario.get("entities", [])) + sum(len(f.get("entities", [])) for f in scenario["facts"]),
            "expected_links": scenario.get("expected_links", []),
            "expected_valid_min": scenario.get("expected_valid_min"),
            "expected_valid_max": scenario.get("expected_valid_max"),
            "namespace_leakage_expected": scenario.get("namespace_leakage_expected", 0),
        }

        if run_links:
            link_result = run_propose_links(store, scenario, use_llm=use_llm, provider=provider, model=model)
            scenario_result["link_result"] = link_result

        results["scenarios"].append(scenario_result)
        store.close()

    return results


def main() -> int:
    import argparse

    parser = argparse.ArgumentParser(description="Build P4-B.1 evaluation corpus databases")
    parser.add_argument("--run-links", action="store_true", help="Run propose_links on each scenario (degrades gracefully without LLM)")
    parser.add_argument("--use-llm", action="store_true", help="Enable LLM calls in propose_links (default False = deterministic only)")
    parser.add_argument(
        "--real-model", action="store_true", help="Require explicit opt-in for real-model LLM execution (implies --use-llm)"
    )
    parser.add_argument(
        "--provider", default=None, help="Explicit LLM provider (e.g. copilot, openrouter, anthropic). Overrides auto-detection."
    )
    parser.add_argument("--model", default=None, help="Explicit model slug. Overrides provider default.")
    parser.add_argument("--output-dir", default=str(OUTPUT_DIR), help="Output directory for temp DBs")
    args = parser.parse_args()

    use_llm = args.use_llm or args.real_model
    if args.real_model and not args.provider:
        print("ERROR: --real-model requires --provider to be specified", file=sys.stderr)
        return 1

    out = Path(args.output_dir)
    results = build_all(
        output_dir=out,
        run_links=args.run_links,
        use_llm=use_llm,
        provider=args.provider,
        model=args.model,
    )

    print(json.dumps(results, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
