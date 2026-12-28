#!/usr/bin/env python3
"""Run remaining P1.5G scenarios (S16-S18) and merge into live results."""
import json
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[4]
sys.path.insert(0, str(PROJECT_ROOT))

try:
    from dotenv import load_dotenv
    load_dotenv(dotenv_path=str(Path.home() / ".hermes" / ".env"), override=False, encoding="utf-8")
    load_dotenv(dotenv_path=str(PROJECT_ROOT / ".env"), override=False, encoding="utf-8")
except ImportError:
    pass

import os
os.environ["AUXILIARY_FACT_REVIEW_PROVIDER"] = "nvidia"
os.environ["AUXILIARY_FACT_REVIEW_MODEL"] = "nvidia/nemotron-3.5-super-vl-120b-a12b"

from plans.holographic-memory-optimization.P3.P1.5G.benchmark_p1_5g import load_corpus, run_scenario, RESULTS_DIR

# Use importlib to avoid hyphenated module path issues
import importlib.util
_bench_path = PROJECT_ROOT / "plans/holographic-memory-optimization/P3/P1.5G/benchmark_p1_5g.py"
_spec = importlib.util.spec_from_file_location("p1_5g_bench", _bench_path)
_bench_mod = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_bench_mod)
run_scenario = _bench_mod.run_scenario
RESULTS_DIR = _bench_mod.RESULTS_DIR

corpus = load_corpus()
out_path = RESULTS_DIR / "benchmark_p1_5g_results_live.json"

# Load existing partial results.
existing = json.load(open(out_path))
existing_ids = {s["scenario_id"] for s in existing.get("scenarios", [])}

remaining = [e for e in corpus["scenarios"] if e["scenario_id"] not in existing_ids]
print("Remaining scenarios:", [e["scenario_id"] for e in remaining])

results = list(existing.get("scenarios", []))
for entry in remaining:
    print(f"Running {entry['scenario_id']}...")
    results.append(run_scenario(entry, use_llm=True, provider="nvidia", model="nvidia/nemotron-3.5-super-vl-120b-a12b", timeout=60.0))
    # Incremental write
    with open(out_path, "w") as f:
        json.dump({"scenarios": results, "partial": True, "count": len(results)}, f, indent=2)
    print(f"  -> {entry['scenario_id']} complete")

print("Done. Total scenarios in file:", len(results))
