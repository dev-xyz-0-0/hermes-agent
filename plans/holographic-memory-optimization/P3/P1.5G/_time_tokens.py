#!/usr/bin/env python3
"""Time call_llm with different max_tokens to find the slowness cause."""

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

prompt = 'You are a memory-review assistant. Reply with a JSON array: [{"fact_id":1,"operation":"trust_proposal","revision":"2026-01-01","confidence":0.9,"namespace":"ns","rationale":"test"}]'
for mt in [50, 300, 3000]:
    t0 = time.monotonic()
    try:
        r = call_llm(
            task="fact_review",
            provider="nvidia",
            model="nvidia/nemotron-3.5-super-vl-120b-a12b",
            messages=[{"role": "user", "content": prompt}],
            temperature=0.0,
            max_tokens=mt,
            timeout=60.0,
        )
        dt = time.monotonic() - t0
        content = ""
        try:
            content = r.choices[0].message.content or ""
        except Exception:
            content = str(r)[:80]
        print(f"max_tokens={mt}: {dt:.2f}s content_len={len(content)}")
    except Exception as e:
        dt = time.monotonic() - t0
        print(f"max_tokens={mt}: {dt:.2f}s ERROR {type(e).__name__}: {e}")
