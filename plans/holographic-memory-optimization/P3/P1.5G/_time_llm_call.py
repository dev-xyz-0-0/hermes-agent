#!/usr/bin/env python3
"""Time a single call_llm invocation to NVIDIA Nemotron."""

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

os.environ["AUXILIARY_FACT_REVIEW_PROVIDER"] = "nvidia"
os.environ["AUXILIARY_FACT_REVIEW_MODEL"] = "nvidia/nemotron-3.5-super-vl-120b-a12b"

from agent.auxiliary_client import call_llm

msgs = [{"role": "user", "content": "Reply with exactly: OK"}]
t0 = time.monotonic()
r = call_llm(
    task="fact_review",
    provider="nvidia",
    model="nvidia/nemotron-3.5-super-vl-120b-a12b",
    messages=msgs,
    temperature=0.0,
    max_tokens=50,
    timeout=60.0,
)
dt = time.monotonic() - t0
print("elapsed=%.1fs" % dt)
try:
    print("content=", r.choices[0].message.content[:80])
    print("finish_reason=", r.choices[0].finish_reason)
except Exception as e:
    print("resp=", type(r).__name__, e)
