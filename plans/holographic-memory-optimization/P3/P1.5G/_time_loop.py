#!/usr/bin/env python3
"""Time a loop of sequential call_llm invocations to NVIDIA Nemotron."""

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

msgs = [{"role": "user", "content": "Reply with exactly: PONG"}]
for i in range(18):
    t0 = time.monotonic()
    try:
        r = call_llm(
            task="fact_review",
            provider="nvidia",
            model="nvidia/nemotron-3.5-super-vl-120b-a12b",
            messages=msgs,
            temperature=0.0,
            max_tokens=50,
            timeout=30.0,
        )
        dt = time.monotonic() - t0
        content = r.choices[0].message.content[:40] if hasattr(r, "choices") else str(r)[:40]
        print(f"call {i + 1}: {dt:.2f}s content={content!r}")
    except Exception as e:
        dt = time.monotonic() - t0
        print(f"call {i + 1}: {dt:.2f}s ERROR {type(e).__name__}: {e}")
