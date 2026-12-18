# P4-A Benchmark Foundation — README

## Purpose

Reproducible benchmark foundation for **P4 Relationship & Trust Intelligence**, Config A:
the existing deterministic Holographic Memory implementation with no P4 features enabled.

This establishes the pre-P4 baseline against which LLM-assisted linking (P4.2), cleanup
(P4.3), graph-aware retrieval (P4.4), and trust adjustment (P4.5) will be compared.

## Contents

```
benchmarks/
├── benchmark_p4.py          # benchmark entry point (Config A only)
├── fixtures/
│   ├── p4a_retrieval.json   # retrieval gold set (12 facts, 10 cases)
│   ├── p4a_relationships.json  # relationship linking fixture (6 facts, 5 edges)
│   ├── p4a_lifecycle.json   # add/supersede/remove/tombstone lifecycle fixture
│   ├── p4a_trust.json       # trust distribution, feedback, ranking, min_trust
│   └── p4a_namespace.json   # cross-namespace isolation fixture
├── baseline-config-a.json   # machine-readable Config A results (generated)
├── baseline-analysis.md     # interpretation, measurable vs not-measurable metrics
└── README.md                # this file
```

## Run

From the repository root:

```bash
.venv/bin/python plans/holographic-memory-optimization/P4/benchmarks/benchmark_p4.py
```

Writes `baseline-config-a.json` next to this module. Exits 0 when all checks pass.

## Design constraints (honored)

- Python `sqlite3` only — no SQLAlchemy, Alembic, new vector DB, or new dependencies.
- No model calls, no network, no credentials, no external LLM.
- Isolated temporary SQLite databases only — never `~/.hermes` or a production DB.
- No changes to production capture, retrieval, trust, or consolidation (Config A unchanged).
- No schema changes to production databases.
- Explicit namespace isolation in every operation.
- Deterministic: repeated runs produce identical metric values and pass/fail results
  (wall-clock latency values vary between runs; see baseline-analysis.md).

## What is measured in Config A

| Category | Metrics | Measurable? |
|---|---|---|
| Retrieval | Recall@5, MRR@10, nDCG@10, namespace leakage, p50/p95/p99 latency | Yes |
| Relationships | Traversal precision/recall/F1, false-link rate, duplicate-edge rate, entity-linking correctness, namespace isolation | Yes |
| Lifecycle | Supersession correctness, forgetting/tombstone, retrieval exclusion, history | Yes |
| Trust | Default trust, feedback-driven adjustment, trust ranking, min_trust filtering | Yes |
| Namespace | Dedup by (content, namespace), search isolation, list isolation | Yes |
| Performance | p50/p95/p99 latency, DB size, fact count | Yes |

Not measurable in Config A (require future P4 implementations): LLM-assisted link
proposals, LLM duplicate/paraphrase proposals, LLM cleanup/consolidation, relationship-aware
graph-expansion recall, multi-hop relevance via traversal, evidence-based trust adjustments,
trust/confidence separation, LLM call latency/token cost, maintenance run latency.

## Determinism check

Run the harness twice and compare `baseline-config-a.json` (excluding `generated_at_utc`).
All metric values and pass/fail results are identical across runs; only wall-clock
latency fields vary.

## Regression suite

```bash
.venv/bin/python -m pytest tests/plugins/memory/ -q
```

Must remain green (1311 passed, 1 skipped at baseline). P4-A introduces no production
changes, so the regression suite is unaffected.
