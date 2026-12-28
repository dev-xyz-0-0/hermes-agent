#!/usr/bin/env python3
"""Diagnose which phase is slow in P1.5G run_scenario."""

import os
import sys
import time
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[4]
sys.path.insert(0, str(PROJECT_ROOT))

try:
    from dotenv import load_dotenv

    load_dotenv(dotenv_path=str(Path.home() / ".hermes" / ".env"), override=False, encoding="utf-8")
    load_dotenv(dotenv_path=str(PROJECT_ROOT / ".env"), override=False, encoding="utf-8")
except ImportError:
    pass

import importlib.util
import json

from plugins.memory.holographic.lint import lint_memory
from plugins.memory.holographic.review import (
    DEFAULT_MAX_TOKENS,
    DEFAULT_TEMPERATURE,
    MAX_CANDIDATE_FACTS,
    ReviewResult,
    generate_review_proposals,
    validate_review_proposals,
)
from plugins.memory.holographic.store import MemoryStore

_bench_path = PROJECT_ROOT / "plans/holographic-memory-optimization/P3/P1.5G/benchmark_p1_5g.py"
_spec = importlib.util.spec_from_file_location("p1_5g_bench", _bench_path)
_bench_mod = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_bench_mod)
build_store = _bench_mod.build_store

os.environ["AUXILIARY_FACT_REVIEW_PROVIDER"] = "nvidia"
os.environ["AUXILIARY_FACT_REVIEW_MODEL"] = "nvidia/nemotron-3.5-super-vl-120b-a12b"

corpus = json.load(open(PROJECT_ROOT / "plans/holographic-memory-optimization/P3/P1.5G/evaluation_corpus.json"))
entry = corpus["scenarios"][0]  # S01
ns = entry["namespace"]
facts = entry["facts"]
relationships = entry.get("relationships", [])
tmp_db = Path("/tmp/_diag_test.db")
for p in [tmp_db, Path(str(tmp_db) + "-wal"), Path(str(tmp_db) + "-shm")]:
    if p.exists():
        p.unlink()

t0 = time.monotonic()
store, fact_ids = build_store(tmp_db, ns, facts, relationships)
t1 = time.monotonic()
print(f"build_store: {t1 - t0:.2f}s fact_ids={fact_ids}")

t0 = time.monotonic()
lint_result1 = lint_memory(store, namespace=ns, use_llm=False)
t1 = time.monotonic()
print(f"lint_memory#1: {t1 - t0:.2f}s findings={len(lint_result1.findings)}")

t0 = time.monotonic()
lint_result2 = lint_memory(store, namespace=ns, use_llm=False)
t1 = time.monotonic()
print(f"lint_memory#2: {t1 - t0:.2f}s findings={len(lint_result2.findings)}")

# Build candidate facts directly (as in _run_llm_review)
fact_rows = store.read(
    "SELECT fact_id, content, category, trust_score, usefulness_score, importance_score, created_at, updated_at "
    "FROM facts WHERE namespace = ? AND status = 'active' ORDER BY fact_id",
    (ns,),
)
candidate_facts = []
for row in fact_rows:
    fid = int(row["fact_id"])
    candidate_facts.append(
        {
            "fact_id": fid,
            "content": row["content"],
            "category": row["category"] if row["category"] is not None else "",
            "trust_score": float(row["trust_score"]) if row["trust_score"] is not None else 0.0,
            "usefulness_score": float(row["usefulness_score"]) if row["usefulness_score"] is not None else 0.5,
            "importance_score": float(row["importance_score"]) if row["importance_score"] is not None else 0.5,
            "score": float(row["trust_score"]) if row["trust_score"] is not None else 0.0,
            "revision": row["updated_at"] if row["updated_at"] is not None else row["created_at"],
            "created_at": row["created_at"] if row["created_at"] is not None else "",
            "updated_at": row["updated_at"] if row["updated_at"] is not None else "",
            "entities": [],
        }
    )
candidate_facts = candidate_facts[:MAX_CANDIDATE_FACTS]
allowed_fact_ids = frozenset(int(f["fact_id"]) for f in candidate_facts)
t0 = time.monotonic()
raw_proposals, llm_calls, llm_tokens = generate_review_proposals(
    store=store,
    query="memory review evaluation",
    candidate_facts=candidate_facts,
    namespace=ns,
    max_tokens=DEFAULT_MAX_TOKENS,
    temperature=DEFAULT_TEMPERATURE,
    provider="nvidia",
    model="nvidia/nemotron-3.5-super-vl-120b-a12b",
    timeout=60.0,
)
t1 = time.monotonic()
print(f"generate_review_proposals: {t1 - t0:.2f}s llm_calls={llm_calls} raw={len(raw_proposals)}")

t0 = time.monotonic()
valid, rejected = validate_review_proposals(
    store, raw_proposals, namespace=ns, allowed_fact_ids=allowed_fact_ids, allowed_entity_ids=frozenset()
)
t1 = time.monotonic()
print(f"validate_review_proposals: {t1 - t0:.2f}s valid={len(valid)} rejected={len(rejected)}")

store.close()
for p in [tmp_db, Path(str(tmp_db) + "-wal"), Path(str(tmp_db) + "-shm")]:
    try:
        p.unlink()
    except FileNotFoundError:
        pass
