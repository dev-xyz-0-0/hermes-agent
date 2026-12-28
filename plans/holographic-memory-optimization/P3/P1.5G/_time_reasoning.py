#!/usr/bin/env python3
"""Test Nemotron with extract_content_or_reasoning to see actual output."""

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

import json

from agent.auxiliary_client import call_llm, extract_content_or_reasoning

prompt = (
    "You are a careful memory-review assistant. Propose review actions as a JSON array.\n"
    "RULES: Return ONLY a JSON array. Empty array [] if unsure.\n"
    "Operations: trust_proposal, relationship_proposal, duplicate_proposal, contradiction_proposal, freshness_proposal, importance_proposal.\n"
    "CANDIDATE FACTS:\n  [1] rev=2026-01-01T00:00:00+00:00 I use PostgreSQL for analytics. (category=technical, trust=0.80, usefulness=0.80, importance=0.70, entities=[])\n\n"
    "QUERY: memory review evaluation\n\n"
    "Return ONLY the JSON array, no markdown fences, no extra text."
)

for mt in [300, 1500, 3000]:
    t0 = time.monotonic()
    try:
        r = call_llm(
            task="fact_review",
            provider="nvidia",
            model="nvidia/nemotron-3.5-super-vl-120b-a12b",
            messages=[
                {"role": "system", "content": "You output only valid JSON arrays of memory review proposals."},
                {"role": "user", "content": prompt},
            ],
            temperature=0.0,
            max_tokens=mt,
            timeout=60.0,
        )
        dt = time.monotonic() - t0
        content = extract_content_or_reasoning(r)
        raw_content = ""
        try:
            raw_content = r.choices[0].message.content or ""
        except Exception:
            pass
        print(f"max_tokens={mt}: {dt:.2f}s extract_len={len(content)} raw_len={len(raw_content)}")
        print(f"  extract_preview={content[:200]!r}")
        try:
            parsed = json.loads(content)
            print(f"  PARSED OK type={type(parsed).__name__} len={len(parsed) if isinstance(parsed, list) else 'n/a'}")
        except Exception as e:
            print(f"  PARSE FAIL: {e}")
    except Exception as e:
        dt = time.monotonic() - t0
        print(f"max_tokens={mt}: {dt:.2f}s ERROR {type(e).__name__}: {e}")
