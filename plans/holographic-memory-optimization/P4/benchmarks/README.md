# P4 Benchmarks — Relationship & Trust Intelligence

Reproducible, read-only benchmarks for the P4 Holographic Memory linking work.

**No production access.** All databases are isolated temp SQLite files. No
network, no credentials, no real model calls (the LLM is replaced with a
deterministic mock).

## Directory layout

```
benchmarks/
├── fixtures/
│   └── scenarios.json        # Labeled synthetic scenarios (ground truth)
├── benchmark_p4.py           # Benchmark entry point (Config A + Config C)
├── baseline-config-a.json    # Config A (deterministic baseline) results
├── baseline-config-c.json    # Config C (P4-B linking) results
└── README.md                 # this file
```

## Configurations

| Config | Description |
|--------|-------------|
| **A**  | Existing deterministic baseline — retrieval only, no linking. |
| **C**  | P4-B read-only LLM linking proposals + deterministic validation (mock model). |

## Reproduction

```bash
# From the hermes-agent repo root:
.venv/bin/python plans/holographic-memory-optimization/P4/benchmarks/benchmark_p4.py
```

Writes `baseline-config-a.json` and `baseline-config-c.json` and prints an
aggregate summary. The script is deterministic: repeated runs produce identical
numbers (monkeypatched mock model, fixed seed order, no wall-clock-dependent
decay).

## What is measured

**Config A (baseline):**
- Per-scenario retrieval count and latency
- Namespace leakage (must be 0)

**Config C (P4-B linking):**
- Linking precision / recall / F1 against labeled ground truth
- False positives, false negatives
- Validator rejection count (malformed / cross-namespace / self-cite / bad type)
- Namespace leakage (must be 0)
- `dry_run=True` on every run (nothing persisted)
- LLM calls and estimated tokens
- Latency p50/p95/p99 style per-scenario timing

## Constraints honored

- Python `sqlite3` only, via existing Holographic `MemoryStore`/`FactRetriever`
- No SQLAlchemy, Alembic, new vector DB, or new dependencies
- No production database/config/schema changes
- No gateway restarts, commits, pushes, or deployments
- Namespace isolation in every operation
- LLM output treated as untrusted; validation fails closed
