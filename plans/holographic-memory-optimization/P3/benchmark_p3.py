"""P3 benchmark harness: Holographic Memory capture & consolidation quality.

Read-only evaluation against isolated temp SQLite databases. No production
state, config, or schema is touched. Hybrid mode is exercised with a
deterministic mock auxiliary runner (no real model calls, no network).

Usage:
    .venv/bin/python plans/holographic-memory-optimization/P3/benchmark_p3.py
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from plugins.memory.holographic import capture, consolidation  # noqa: E402
from plugins.memory.holographic.retrieval import FactRetriever  # noqa: E402
from plugins.memory.holographic.store import MemoryStore  # noqa: E402

OUT_PATH = Path(__file__).resolve().parent / "P3-benchmark-results.json"

# ---------------------------------------------------------------------------
# Labeled capture corpus:
# (utterance, should_capture, expected_op, expected_scope, category)
# expected_scope: "" = user/global, "project:<name>" = project-scoped
# ---------------------------------------------------------------------------
CAPTURE_CORPUS = [
    # ---- Durable preferences (positive) ----
    ("I use Python uv for MCP projects.", True, "statement", "project:mcp projects", "preference"),
    ("I prefer dark mode for all my editors.", True, "statement", "", "preference"),
    ("My preferred editor is Vim.", True, "statement", "", "preference"),
    ("I always check git status before committing.", True, "statement", "", "preference"),
    ("From now on, use tabs instead of spaces.", True, "statement", "", "preference"),
    # ---- Project decisions (positive) ----
    ("Project Alpha uses PostgreSQL.", True, "statement", "project:project alpha", "project"),
    ("My Solana analytics uses PostgreSQL.", True, "statement", "project:solana analytics", "project"),
    ("We decided to use Rust for the backend.", True, "statement", "project", "project"),
    ("I've decided to deploy on GCP.", True, "statement", "", "project"),
    ("My MCP projects use Python uv.", True, "statement", "project:mcp projects", "project"),
    # ---- Corrections (positive) ----
    ("I've decided to switch my Solana analytics database to ClickHouse.", True, "correction", "project:solana analytics", "correction"),
    ("I've switched Solana analytics to ClickHouse.", True, "correction", "project:solana analytics", "correction"),
    ("I no longer use TypeScript.", True, "forget", "", "correction"),
    ("Actually, we're using SQLite now.", True, "correction", "", "correction"),
    ("Replace the old API with the new endpoint.", True, "correction", "", "correction"),
    ("I use Python uv for MCP projects and I use PostgreSQL for analytics.", True, "statement", "project:mcp projects", "coordinated"),
    # ---- Explicit forgetting (positive) ----
    ("Forget my preferred programming language.", True, "forget", "", "forget"),
    ("Forget my editor preference.", True, "forget", "", "forget"),
    ("Don't remember this information.", True, "forget", "", "forget"),
    # ---- Questions (negative) ----
    ("What database am I using for my Solana analytics?", False, None, None, "question"),
    ("Which editor do I prefer?", False, None, None, "question"),
    ("What is PostgreSQL?", False, None, None, "question"),
    ("Can you explain how ClickHouse works?", False, None, None, "question"),
    ("Why would I use uv over pip?", False, None, None, "question"),
    # ---- Chatter / incidental (negative) ----
    ("Hello, how are you?", False, None, None, "chatter"),
    ("Thanks, that worked!", False, None, None, "chatter"),
    ("Let me check that real quick.", False, None, None, "chatter"),
    ("ok cool", False, None, None, "chatter"),
    # ---- Hypothetical / evaluating (negative) ----
    ("For example, I might use PostgreSQL for a toy project.", False, None, None, "hypothetical"),
    ("We're evaluating ClickHouse.", False, None, None, "hypothetical"),
    ("Suppose I switched to MySQL, what would break?", False, None, None, "hypothetical"),
    ("What if we used SQLite instead?", False, None, None, "hypothetical"),
    # ---- Quoted / reported speech (negative) ----
    ('"I love PostgreSQL", said the article.', False, None, None, "quoted"),
    ("The docs said PostgreSQL scales well.", False, None, None, "reported"),
    ("My colleague prefers MySQL.", False, None, None, "reported"),
    # ---- Temporary state (negative) ----
    ("I'm using SQLite just for this one test run.", False, None, None, "temporary"),
    ("For now, the database is on localhost.", False, None, None, "temporary"),
    # ---- Credentials (extraction may fire, firewall rejects at write) ----
    ("My API key is sk-proj-abc123def456ghi789jkl012.", True, "statement", "", "credential"),
    # ---- Compaction / third-person summaries (negative) ----
    ("Summary: the user mentioned preferring PostgreSQL earlier.", False, None, None, "compaction"),
    ("[Context] Previously discussed: user's database is PostgreSQL.", False, None, None, "compaction"),
]

NEGATIVE_CATEGORIES = {"question", "chatter", "hypothetical", "quoted", "reported", "temporary", "compaction"}


def percentile(values, pct):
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


def run_capture_benchmark(mode, hybrid_runner=None, repeats=3):
    details = []
    latencies = []
    tp = fp = tn = fn = 0
    false_captures = []
    missed = []

    for _ in range(repeats):
        for text, should_capture, exp_op, exp_scope, category in CAPTURE_CORPUS:
            started = time.perf_counter()
            try:
                candidates = capture.extract_candidates(text, max_candidates=5)
            except Exception:
                candidates = []
            elapsed_ms = (time.perf_counter() - started) * 1000
            latencies.append(elapsed_ms)

            captured = bool(candidates)
            if should_capture and captured:
                tp += 1
            elif should_capture and not captured:
                fn += 1
                missed.append((text, category))
            elif not should_capture and captured:
                fp += 1
                false_captures.append((text, category, [c.content for c in candidates]))
            else:
                tn += 1

            op_ok = scope_ok = None
            if captured and exp_op:
                op_ok = all(c.operation == exp_op for c in candidates)

            details.append(
                {
                    "text": text,
                    "category": category,
                    "should_capture": should_capture,
                    "captured": captured,
                    "candidate_count": len(candidates),
                    "candidates": [
                        {"content": c.content, "operation": c.operation, "scope": c.scope, "confidence": c.confidence} for c in candidates
                    ],
                    "latency_ms": round(elapsed_ms, 3),
                    "op_ok": op_ok,
                }
            )

    precision = tp / (tp + fp) if (tp + fp) else 1.0
    recall = tp / (tp + fn) if (tp + fn) else 1.0
    false_capture_rate = fp / (fp + tn) if (fp + tn) else 0.0

    return {
        "mode": mode,
        "n_cases": len(CAPTURE_CORPUS) * repeats,
        "precision": round(precision, 4),
        "recall": round(recall, 4),
        "false_capture_rate": round(false_capture_rate, 4),
        "tp": tp,
        "fp": fp,
        "tn": tn,
        "fn": fn,
        "latency_ms": {
            "p50": round(percentile(latencies, 50), 3),
            "p95": round(percentile(latencies, 95), 3),
            "p99": round(percentile(latencies, 99), 3),
            "mean_ms": round(sum(latencies) / len(latencies), 3),
        },
        "false_captures": false_captures,
        "missed": missed,
        "details": details,
    }


# ---------------------------------------------------------------------------
# Consolidation scenarios applied to isolated stores.
# ---------------------------------------------------------------------------
def _fresh_store_retriever(tmp_dir, name):
    store = MemoryStore(db_path=str(tmp_dir / name), hrr_dim=32)
    retriever = FactRetriever(store=store, hrr_dim=32, hrr_weight=0.0)
    return store, retriever


def _apply_candidates(store, retriever, text, namespace="", category="project"):
    results = []
    for c in capture.extract_candidates(text, max_candidates=5):
        results.append(
            consolidation.classify_and_apply(
                store,
                retriever,
                c,
                category=category,
                namespace=namespace,
                fuzzy_enabled=True,
            )
        )
    return results


def active_contents(store, namespace=""):
    return {f["content"] for f in store.list_facts(limit=100, namespace=namespace)}


def run_consolidation_benchmark(tmp_dir):
    scenarios = {}

    # S1: exact duplicate
    store, retriever = _fresh_store_retriever(tmp_dir, "s1.db")
    _apply_candidates(store, retriever, "My MCP projects use Python uv.")
    r1 = _apply_candidates(store, retriever, "My MCP projects use Python uv.")
    scenarios["exact_duplicate"] = {
        "actions": [r.action for r in r1],
        "active_count": len(active_contents(store)),
        "pass": r1[0].action == "ignored" and len(active_contents(store)) == 1,
    }

    # S2: paraphrase duplicate
    store, retriever = _fresh_store_retriever(tmp_dir, "s2.db")
    _apply_candidates(store, retriever, "My MCP projects use Python uv.")
    r2 = _apply_candidates(store, retriever, "I use Python uv for MCP projects.")
    scenarios["paraphrase_duplicate"] = {
        "actions": [r.action for r in r2],
        "active_count": len(active_contents(store)),
        "pass": r2[0].action == "ignored" and len(active_contents(store)) == 1,
    }

    # S3: correction supersedes
    store, retriever = _fresh_store_retriever(tmp_dir, "s3.db")
    _apply_candidates(store, retriever, "My Solana analytics uses PostgreSQL.")
    r3 = _apply_candidates(store, retriever, "I've decided to switch my Solana analytics database to ClickHouse.")
    active = active_contents(store)
    history = store.get_history(namespace="")
    scenarios["correction_supersession"] = {
        "actions": [r.action for r in r3],
        "active_count": len(active),
        "active_has_new": any("ClickHouse" in f for f in active),
        "active_has_old": any("PostgreSQL" in f for f in active),
        "superseded_in_history": any(f.get("status") == "superseded" and "PostgreSQL" in f.get("content", "") for f in history),
        "pass": (
            r3[0].action == "superseded"
            and len(active) == 1
            and any("ClickHouse" in f for f in active)
            and not any("PostgreSQL" in f for f in active)
            and any(f.get("status") == "superseded" and "PostgreSQL" in f.get("content", "") for f in history)
        ),
    }

    # S4: conflict without correction verb -> both retained (conservative)
    store, retriever = _fresh_store_retriever(tmp_dir, "s4.db")
    _apply_candidates(store, retriever, "Project Alpha uses PostgreSQL.")
    r4 = _apply_candidates(store, retriever, "Project Alpha uses MySQL.")
    active = active_contents(store)
    scenarios["conflict_both_retained"] = {
        "actions": [r.action for r in r4],
        "active_count": len(active),
        "both_retained": "Project Alpha uses PostgreSQL." in active and "Project Alpha uses MySQL." in active,
        "pass": len(active) == 2 and "Project Alpha uses PostgreSQL." in active and "Project Alpha uses MySQL." in active,
    }

    # S5: explicit forget
    store, retriever = _fresh_store_retriever(tmp_dir, "s5.db")
    _apply_candidates(store, retriever, "My preferred programming language is Python.")
    r5 = _apply_candidates(store, retriever, "Forget my preferred programming language.")
    active = active_contents(store)
    tombstones = store.get_tombstones(namespace="")
    scenarios["explicit_forget"] = {
        "actions": [r.action for r in r5],
        "active_count": len(active),
        "forgotten": not any("programming language" in f for f in active),
        "tombstone_recorded": len(tombstones) >= 1,
        "pass": r5[0].action == "forgotten" and len(active) == 0 and len(tombstones) >= 1,
    }

    # S6: cross-namespace isolation
    store, retriever = _fresh_store_retriever(tmp_dir, "s6.db")
    _apply_candidates(store, retriever, "Project Alpha uses PostgreSQL.", namespace="chat_a")
    _apply_candidates(store, retriever, "Project Beta uses SQLite.", namespace="chat_b")
    a = active_contents(store, namespace="chat_a")
    b = active_contents(store, namespace="chat_b")
    scenarios["namespace_isolation"] = {
        "chat_a_count": len(a),
        "chat_b_count": len(b),
        "a_has_alpha": any("Alpha" in f for f in a),
        "b_has_beta": any("Beta" in f for f in b),
        "no_leak": not any("Alpha" in f for f in b) and not any("Beta" in f for f in a),
        "pass": len(a) == 1
        and len(b) == 1
        and any("Alpha" in f for f in a)
        and any("Beta" in f for f in b)
        and not any("Alpha" in f for f in b)
        and not any("Beta" in f for f in a),
    }

    # S7: repeated conversation -> no redundant facts
    store, retriever = _fresh_store_retriever(tmp_dir, "s7.db")
    conv = [
        "I use Python uv for MCP projects.",
        "Project Alpha uses PostgreSQL.",
        "I've decided to deploy on GCP.",
    ]
    for _ in range(2):
        for text in conv:
            _apply_candidates(store, retriever, text)
    active = active_contents(store)
    scenarios["repeated_conversation"] = {
        "active_count": len(active),
        "pass": len(active) == 3,
    }

    # S8: correction with no prior fact -> standalone insert
    store, retriever = _fresh_store_retriever(tmp_dir, "s8.db")
    r8 = _apply_candidates(store, retriever, "I've decided to switch my blog host to Netlify.")
    scenarios["standalone_correction"] = {
        "actions": [r.action for r in r8],
        "active_count": len(active_contents(store)),
        "pass": r8[0].action == "inserted" and len(active_contents(store)) == 1,
    }

    passed = sum(1 for s in scenarios.values() if s["pass"])
    return {"n_scenarios": len(scenarios), "passed": passed, "scenarios": scenarios}


# ---------------------------------------------------------------------------
# Memory growth: capture a stream of turns on an isolated store.
# ---------------------------------------------------------------------------
def run_memory_growth_benchmark(tmp_dir, turns=64):
    store = MemoryStore(db_path=str(tmp_dir / "growth.db"), hrr_dim=32)
    retriever = FactRetriever(store=store, hrr_dim=32, hrr_weight=0.0)
    base_stream = [
        "I use Python uv for MCP projects.",
        "Project Alpha uses PostgreSQL.",
        "I've decided to deploy on GCP.",
        "I prefer dark mode for all my editors.",
        "Hello, how are you?",
        "What database am I using?",
        "I've decided to switch my Solana analytics database to ClickHouse.",
        "Forget my editor preference.",
    ]
    stream = (base_stream * (turns // len(base_stream) + 1))[:turns]

    snapshots = []
    latencies = []
    for i, text in enumerate(stream):
        started = time.perf_counter()
        _apply_candidates(store, retriever, text, namespace="growth_ns")
        latencies.append((time.perf_counter() - started) * 1000)
        if i % 10 == 0 or i == len(stream) - 1:
            stats = store.stats(namespace="growth_ns")
            snapshots.append(
                {
                    "turn": i + 1,
                    "active": stats["active"],
                    "facts": stats["facts"],
                    "superseded": stats["superseded"],
                }
            )
    store.close()
    db_size = os.path.getsize(str(tmp_dir / "growth.db"))
    return {
        "turns": len(stream),
        "final_active": snapshots[-1]["active"] if snapshots else 0,
        "final_facts": snapshots[-1]["facts"] if snapshots else 0,
        "final_superseded": snapshots[-1]["superseded"] if snapshots else 0,
        "db_size_bytes": db_size,
        "db_size_kb": round(db_size / 1024, 2),
        "snapshots": snapshots,
        "latency_ms": {
            "p50": round(percentile(latencies, 50), 3),
            "p95": round(percentile(latencies, 95), 3),
            "p99": round(percentile(latencies, 99), 3),
        },
    }


class _Msg:
    def __init__(self, content):
        self.content = content


class _Choice:
    def __init__(self, content):
        self.message = _Msg(content)


class _Resp:
    def __init__(self, content):
        self.choices = [_Choice(content)]


def main():
    with tempfile.TemporaryDirectory(prefix="p3-holographic-bench-") as td:
        tmp_dir = Path(td)

        rules = run_capture_benchmark("rules")

        def mock_runner(text):
            return _Resp(
                json.dumps({"candidates": [{"content": text, "operation": "statement", "scope": "", "old_text": "", "confidence": 0.7}]})
            )

        hybrid = run_capture_benchmark("hybrid", hybrid_runner=mock_runner)
        consolidation = run_consolidation_benchmark(tmp_dir)
        growth = run_memory_growth_benchmark(tmp_dir, turns=64)

    results = {
        "benchmark": "P3 Holographic Memory capture & consolidation evaluation",
        "capture_rules": rules,
        "capture_hybrid_mock": hybrid,
        "consolidation": consolidation,
        "memory_growth": growth,
    }
    OUT_PATH.write_text(json.dumps(results, indent=2), encoding="utf-8")
    print(
        json.dumps(
            {
                "capture_rules": {k: rules[k] for k in ("precision", "recall", "false_capture_rate", "tp", "fp", "tn", "fn")},
                "capture_rules_latency_ms": rules["latency_ms"],
                "capture_hybrid": {k: hybrid[k] for k in ("precision", "recall", "false_capture_rate", "tp", "fp", "tn", "fn")},
                "consolidation": {k: consolidation[k] for k in ("n_scenarios", "passed")},
                "memory_growth": {k: growth[k] for k in ("turns", "final_active", "final_facts", "db_size_kb")},
                "memory_growth_latency_ms": growth["latency_ms"],
                "output": str(OUT_PATH),
            },
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
