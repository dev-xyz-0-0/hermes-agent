# P4 Benchmarks — Relationship & Trust Intelligence

Reproducible, read-only benchmarks for the P4 Holographic Memory linking work.

**No production access.** All databases are isolated temp SQLite files. No
network, no credentials, no real model calls unless `--real-model` is used
(then the configured NVIDIA Nemotron model is called directly).

## Directory layout

```
benchmarks/
├── fixtures/
│   ├── scenarios.json        # 6 labeled synthetic scenarios (ground truth)
│   └── eval_corpus.json      # 30-scenario labeled corpus (built, not yet wired)
├── eval_corpus_builder.py    # Builds isolated temp SQLite DBs from eval_corpus.json
├── benchmark_p4.py           # Benchmark entry point (Config A + Config C + Config D)
├── baseline-config-a.json    # Config A (deterministic baseline) results
├── baseline-config-c.json    # Config C (P4-B linking, mock model) results
├── baseline-config-d.json    # Config D (live NVIDIA Nemotron) results
└── README.md                 # this file
```

## Configurations

| Config | Description |
|--------|-------------|
| **A**  | Existing deterministic baseline — retrieval only, no linking. |
| **C**  | P4-B read-only LLM linking proposals + deterministic validation (deterministic mock model). |
| **D**  | P4-B.1A read-only LLM linking proposals + deterministic validation (live NVIDIA Nemotron 3.5 Super). Requires `NVIDIA_API_KEY`. |

## Reproduction

### Configs A and C (deterministic, no network)

```bash
# From the hermes-agent repo root:
.venv/bin/python plans/holographic-memory-optimization/P4/benchmarks/benchmark_p4.py
```

Writes `baseline-config-a.json` and `baseline-config-c.json` and prints an
aggregate summary. Deterministic: repeated runs produce identical numbers
(monkeypatched mock model, fixed scenario order).

### Config D (live NVIDIA Nemotron 3.5 Super)

Requires `NVIDIA_API_KEY` in the environment. The `.env` file is **not**
auto-loaded by Python — export it manually:

```bash
# From the hermes-agent repo root:
export NVIDIA_API_KEY=$(grep '^NVIDIA_API_KEY=' .env | cut -d= -f2-)
.venv/bin/python plans/holographic-memory-optimization/P4/benchmarks/benchmark_p4.py --real-model
```

Writes `baseline-config-d.json` with per-scenario and aggregate results,
including decision gates (precision ≥95%, zero namespace leakage, zero false
entity merges, zero unsupported relationships, evidence-support accuracy ≥95%).

Each scenario calls the live Nemotron model (~16–20s per scenario). Total
runtime for 6 scenarios is approximately 2–3 minutes.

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
- Per-scenario latency

**Config D (live model):**
- All Config C metrics plus:
  - LLM call success/failure count
  - LLM latency per scenario
  - Decision gates (all must pass for GO toward P4-C)

## Constraints honored

- Python `sqlite3` only, via existing Holographic `MemoryStore`/`FactRetriever`
- No SQLAlchemy, Alembic, new vector DB, or new dependencies
- No production database/config/schema changes
- No gateway restarts, commits, pushes, or deployments
- Namespace isolation in every operation
- LLM output treated as untrusted; validation fails closed
- Config D is read-only: no relationship/fact/entity writes (`dry_run=True`)

## Future Work

- Wire `fixtures/eval_corpus.json` (30 labeled scenarios including adversarial
  cases: prompt injection, hallucinated IDs, circular references) into
  `benchmark_p4.py` for broader evaluation before P4-C.
- Address Nemotron recall gap on `durable_preference_entity_linking`
  (softer abstention guidance or ground-truth review).
