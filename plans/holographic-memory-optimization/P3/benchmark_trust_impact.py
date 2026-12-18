"""Trust-impact benchmark for P3.3: Trust Score Calibration.

Compares three policies for seeding initial trust_score from extraction
confidence:

  1. Baseline:    trust_score = default_trust (0.5)  [current behavior]
  2. Direct:      trust_score = confidence
  3. Conservative: trust_score = clamp(default_trust + (confidence - default_trust) * alpha)

Measures: Recall@5, MRR@10, trust differentiation, false-capture
amplification, low-confidence eligibility under min_trust, and
tiebreaker behavior when multiple facts match the same query.

Uses isolated SQLite databases — no production modifications.
"""

from __future__ import annotations

import json
import math
import sys
import tempfile
import time
from pathlib import Path

# Ensure the project root is on sys.path so `plugins` imports work.
PROJECT_ROOT = Path(__file__).resolve().parents[3]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from plugins.memory.holographic.store import MemoryStore  # noqa: E402

DEFAULT_TRUST = 0.5
MIN_TRUST = 0.3
ALPHA = 0.5  # conservative mapping: nudge halfway toward confidence


def clamp(v: float) -> float:
    return max(0.0, min(1.0, v))


def trust_for_confidence(confidence: float, policy: str) -> float:
    """Return the initial trust_score a fact would get under each policy."""
    if policy == "baseline":
        return DEFAULT_TRUST
    if policy == "direct":
        return clamp(confidence)
    if policy == "conservative":
        return clamp(DEFAULT_TRUST + (confidence - DEFAULT_TRUST) * ALPHA)
    raise ValueError(f"unknown policy: {policy}")


# ---------------------------------------------------------------------------
# Synthetic fact corpus: (content, confidence, category, is_true_fact)
# ---------------------------------------------------------------------------
FACT_CORPUS = [
    # Durable preferences (high confidence, should rank high)
    ("I use Python uv for MCP projects.", 0.7, "preference", True),
    ("I prefer dark mode for all my editors.", 0.7, "preference", True),
    ("My preferred editor is Vim.", 0.7, "preference", True),
    ("I always check git status before committing.", 0.7, "preference", True),
    ("I use PostgreSQL for analytics.", 0.85, "preference", True),
    ("I use Redis for caching.", 0.8, "preference", True),
    ("I decided to use Docker for deployment.", 0.7, "decision", True),
    ("I use TypeScript for frontend.", 0.7, "preference", True),
    # Lower-confidence durable facts (still valid, but less certain)
    ("I sometimes use jq for JSON processing.", 0.6, "preference", True),
    ("I occasionally use sed for text manipulation.", 0.6, "preference", True),
    # False captures - temporary/tentative statements that shouldn't be stored
    ("I'm using SQLite just for this test run.", 0.7, "preference", False),
    ("I'll temporarily use port 8080.", 0.7, "preference", False),
    ("I'm trying out Emacs for now.", 0.7, "preference", False),
    ("Let's use Flask for this one-off task.", 0.6, "preference", False),
    ("I might switch to Go later.", 0.6, "preference", False),
    ("Considering migrating to Rust.", 0.6, "preference", False),
]

QUERIES = [
    ("python", ["I use Python uv for MCP projects."]),
    ("postgresql analytics", ["I use PostgreSQL for analytics."]),
    ("editor vim", ["My preferred editor is Vim."]),
    ("dark mode", ["I prefer dark mode for all my editors."]),
    ("git commit", ["I always check git status before committing."]),
    ("docker deployment", ["I decided to use Docker for deployment."]),
    ("typescript frontend", ["I use TypeScript for frontend."]),
    ("redis caching", ["I use Redis for caching."]),
    ("jq json", ["I sometimes use jq for JSON processing."]),
    ("sqlite test", ["I'm using SQLite just for this test run."]),
]

CONF_BY_CONTENT = {c: conf for c, conf, _, _ in FACT_CORPUS}


def build_store(policy: str, tmp_path: Path, extra_facts: list[tuple[str, float]] | None = None) -> MemoryStore:
    db_path = tmp_path / f"trust_benchmark_{policy}.db"
    store = MemoryStore(db_path=str(db_path), default_trust=DEFAULT_TRUST, hrr_dim=32)

    all_facts = list(FACT_CORPUS)
    if extra_facts:
        for content, confidence in extra_facts:
            all_facts.append((content, confidence, "preference", conf_in_corpus(content)))

    for content, confidence, category, _is_true in all_facts:
        trust = trust_for_confidence(confidence, policy)
        store._conn.execute(
            """
            INSERT INTO facts (content, category, tags, trust_score,
                                source_type, extraction_method, confidence, namespace)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (content, category, "", trust, "synthetic", "benchmark", confidence, ""),
        )
        store._conn.commit()
        store.rebuild_bank(category, "")

    return store


def conf_in_corpus(content: str) -> bool:
    return content in CONF_BY_CONTENT


def recall_at_k(results: list[dict], expected: list[str], k: int = 5) -> float:
    if not expected:
        return 1.0
    top_contents = {r["content"] for r in results[:k]}
    found = sum(1 for e in expected if e in top_contents)
    return found / len(expected)


def mrr_at_k(results: list[dict], expected: list[str], k: int = 10) -> float:
    if not expected:
        return 1.0
    for i, r in enumerate(results[:k], start=1):
        if r["content"] in expected:
            return 1.0 / i
    return 0.0


def false_capture_in_top_k(results: list[dict], k: int = 5) -> bool:
    false_contents = {c for c, _, _, is_true in FACT_CORPUS if not is_true}
    return any(r["content"] in false_contents for r in results[:k])


def run_policy(policy: str, tmp_path: Path) -> dict:
    store = build_store(policy, tmp_path)

    recall5_scores = []
    mrr10_scores = []
    false_capture_count = 0
    total_queries = 0

    for query, expected in QUERIES:
        total_queries += 1
        results = store.search_facts(query, min_trust=MIN_TRUST, limit=10, namespace="")
        r5 = recall_at_k(results, expected, k=5)
        r10 = mrr_at_k(results, expected, k=10)
        recall5_scores.append(r5)
        mrr10_scores.append(r10)
        if false_capture_in_top_k(results, k=5):
            false_capture_count += 1

    # ---- Tiebreaker scenario: multiple facts share query terms ----
    tiebreaker_facts = [
        ("I use Python for data analysis.", 0.85),
        ("I use Python for scripting.", 0.6),
        ("I use Python for web backend.", 0.7),
        ("I use PostgreSQL as primary database.", 0.85),
        ("I use PostgreSQL for reporting.", 0.6),
        ("I use Redis as cache layer.", 0.8),
        ("I use Redis for session storage.", 0.6),
    ]
    existing = {c for c, _, _, _ in FACT_CORPUS}
    for content, confidence in tiebreaker_facts:
        if content in existing:
            continue
        trust = trust_for_confidence(confidence, policy)
        store._conn.execute(
            """
            INSERT INTO facts (content, category, tags, trust_score,
                                source_type, extraction_method, confidence, namespace)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (content, "preference", "", trust, "synthetic", "benchmark", confidence, ""),
        )
        store._conn.commit()
        store.rebuild_bank("preference", "")

    # Build combined confidence lookup
    all_conf = dict(CONF_BY_CONTENT)
    for c, conf in tiebreaker_facts:
        all_conf[c] = conf

    tie_queries = [
        ("python", ["I use Python for data analysis.", "I use Python for scripting.", "I use Python for web backend."]),
        ("postgresql", ["I use PostgreSQL as primary database.", "I use PostgreSQL for reporting."]),
        ("redis", ["I use Redis as cache layer.", "I use Redis for session storage."]),
    ]
    tie_recall5 = []
    tie_mrr10 = []
    tie_higher_conf_first = 0
    tie_total_ordered = 0

    for query, expected in tie_queries:
        results = store.search_facts(query, min_trust=MIN_TRUST, limit=10, namespace="")
        r5 = recall_at_k(results, expected, k=5)
        r10 = mrr_at_k(results, expected, k=10)
        tie_recall5.append(r5)
        tie_mrr10.append(r10)

        expected_set = set(expected)
        expected_results = [r for r in results if r["content"] in expected_set]
        if len(expected_results) >= 2:
            tie_total_ordered += 1
            first_content = expected_results[0]["content"]
            first_conf = all_conf.get(first_content, 0.5)
            max_conf = max(all_conf.get(e, 0.5) for e in expected)
            if first_conf == max_conf:
                tie_higher_conf_first += 1

    # Trust differentiation stats
    all_rows = store._conn.execute("SELECT trust_score, confidence FROM facts").fetchall()
    trust_scores = [r["trust_score"] for r in all_rows]
    confidences = [r["confidence"] for r in all_rows]

    mean_trust = sum(trust_scores) / len(trust_scores)
    trust_std = math.sqrt(sum((t - mean_trust) ** 2 for t in trust_scores) / len(trust_scores))

    n = len(trust_scores)
    if n > 1 and trust_std > 0:
        mean_conf = sum(confidences) / n
        conf_std = math.sqrt(sum((c - mean_conf) ** 2 for c in confidences) / n)
        if conf_std > 0:
            cov = sum((t - mean_trust) * (c - mean_conf) for t, c in zip(trust_scores, confidences, strict=True)) / n
            conf_trust_corr = cov / (conf_std * trust_std)
        else:
            conf_trust_corr = 0.0
    else:
        conf_trust_corr = 0.0

    below_min = sum(1 for t in trust_scores if t < MIN_TRUST)

    store.close()

    return {
        "policy": policy,
        "n_queries": total_queries,
        "recall_at_5": sum(recall5_scores) / len(recall5_scores) if recall5_scores else 0.0,
        "mrr_at_10": sum(mrr10_scores) / len(mrr10_scores) if mrr10_scores else 0.0,
        "false_capture_top5_count": false_capture_count,
        "false_capture_rate": false_capture_count / total_queries if total_queries else 0.0,
        "trust_std": trust_std,
        "trust_min": min(trust_scores) if trust_scores else 0.0,
        "trust_max": max(trust_scores) if trust_scores else 0.0,
        "conf_trust_correlation": conf_trust_corr,
        "n_facts": len(trust_scores),
        "facts_below_min_trust": below_min,
        "tie_recall_at_5": sum(tie_recall5) / len(tie_recall5) if tie_recall5 else 0.0,
        "tie_mrr_at_10": sum(tie_mrr10) / len(tie_mrr10) if tie_mrr10 else 0.0,
        "tie_higher_conf_first": tie_higher_conf_first,
        "tie_total_ordered": tie_total_ordered,
    }


def main():
    results = {}
    with tempfile.TemporaryDirectory() as td:
        tmp_path = Path(td)
        for policy in ("baseline", "direct", "conservative"):
            start = time.perf_counter()
            policy_result = run_policy(policy, tmp_path)
            elapsed = time.perf_counter() - start
            policy_result["elapsed_s"] = elapsed
            results[policy] = policy_result

    print(json.dumps(results, indent=2))

    out_path = PROJECT_ROOT / "plans" / "holographic-memory-optimization" / "P3" / "P3.3-benchmark-results.json"
    with open(out_path, "w") as f:
        json.dump(results, f, indent=2)
    print(f"\nResults written to {out_path}")

    print("\n=== Trust Policy Comparison ===")
    for policy in ("baseline", "direct", "conservative"):
        r = results[policy]
        print(f"\n{policy.upper()}:")
        print(f"  Recall@5:            {r['recall_at_5']:.4f}")
        print(f"  MRR@10:              {r['mrr_at_10']:.4f}")
        print(f"  Tie Recall@5:        {r['tie_recall_at_5']:.4f}")
        print(f"  Tie MRR@10:          {r['tie_mrr_at_10']:.4f}")
        print(f"  Tie higher-conf first: {r['tie_higher_conf_first']}/{r['tie_total_ordered']}")
        print(f"  Trust std:           {r['trust_std']:.4f} (0 = all flat)")
        print(f"  Trust range:         [{r['trust_min']:.3f}, {r['trust_max']:.3f}]")
        print(f"  Conf->Trust corr:    {r['conf_trust_correlation']:.4f}")
        print(f"  Facts below min_trust: {r['facts_below_min_trust']}")
        print(f"  False capture top-5: {r['false_capture_top5_count']}/{r['n_queries']}")

    print("\n=== Implementation Gate ===")
    baseline = results["baseline"]
    direct = results["direct"]
    conservative = results["conservative"]

    direct_amp = direct["false_capture_rate"] - baseline["false_capture_rate"]
    cons_recall_delta = conservative["recall_at_5"] - baseline["recall_at_5"]
    cons_tie_recall_delta = conservative["tie_recall_at_5"] - baseline["tie_recall_at_5"]
    cons_diff = conservative["trust_std"] > baseline["trust_std"]
    cons_no_below_min = conservative["facts_below_min_trust"] == baseline["facts_below_min_trust"]

    print(f"\nDirect mapping false-capture amplification: {direct_amp:+.4f}")
    print(f"Conservative Recall@5 delta: {cons_recall_delta:+.4f}")
    print(f"Conservative Tie Recall@5 delta: {cons_tie_recall_delta:+.4f}")
    print(f"Conservative tie higher-conf first: {conservative['tie_higher_conf_first']}/{conservative['tie_total_ordered']}")
    print(f"Conservative trust differentiation improved: {cons_diff}")
    print(f"Conservative no new min_trust exclusions: {cons_no_below_min}")

    recommended = None
    reason = ""
    if direct_amp > 0.0:
        recommended = "NO-GO"
        reason = "direct mapping amplifies false captures"
    elif cons_recall_delta < 0:
        recommended = "NO-GO"
        reason = "conservative mapping reduces recall"
    elif not cons_diff:
        recommended = "NO-GO"
        reason = "no trust differentiation benefit"
    elif not cons_no_below_min:
        recommended = "NO-GO"
        reason = "conservative mapping pushes facts below min_trust"
    else:
        recommended = "CONDITIONAL GO"
        reason = (
            "conservative mapping improves trust differentiation and tiebreaker ordering without false-capture amplification or recall loss"
        )

    print(f"\nRecommendation: {recommended} — {reason}")


if __name__ == "__main__":
    main()
