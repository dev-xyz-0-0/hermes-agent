#!/usr/bin/env python3
"""P1.5G smoke test: verify NVIDIA Nemotron 3.5 Super via auxiliary_client.call_llm(task='fact_review').

No credentials printed. No production DB access. Isolated test only.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[4]
sys.path.insert(0, str(PROJECT_ROOT))

# Load .env so NVIDIA_API_KEY is visible to os.getenv (Hermes entry points do
# this automatically; a standalone script must do it explicitly).
try:
    from dotenv import load_dotenv

    _env_path = Path.home() / ".hermes" / ".env"
    if _env_path.exists():
        load_dotenv(dotenv_path=str(_env_path), override=False, encoding="utf-8")
    _project_env = PROJECT_ROOT / ".env"
    if _project_env.exists():
        load_dotenv(dotenv_path=str(_project_env), override=False, encoding="utf-8")
except ImportError:
    pass

# Route fact_review task to NVIDIA Nemotron via existing provider resolution.
os.environ["AUXILIARY_FACT_REVIEW_PROVIDER"] = "nvidia"
os.environ["AUXILIARY_FACT_REVIEW_MODEL"] = "nvidia/nemotron-3.5-super-vl-120b-a12b"
# NVIDIA_API_KEY is read from ~/.hermes/.env or project .env (already set by user).
# Do NOT set AUXILIARY_FACT_REVIEW_API_KEY here — reuse existing secret mgmt.

from agent.auxiliary_client import call_llm, extract_content_or_reasoning  # noqa: E402

messages = [
    {"role": "system", "content": "You output only valid JSON arrays. No markdown fences, no extra text."},
    {
        "role": "user",
        "content": '[{"fact_id":1,"operation":"trust_proposal","revision":"2026-01-01T00:00:00+00:00","confidence":0.9,"namespace":"test_ns","rationale":"smoke test"}]',
    },
]

result = {}
try:
    response = call_llm(
        task="fact_review",
        provider="nvidia",
        model="nvidia/nemotron-3.5-super-vl-120b-a12b",
        messages=messages,
        temperature=0.0,
        max_tokens=1500,
        timeout=60.0,
    )
    content = ""
    try:
        content = extract_content_or_reasoning(response)
    except Exception:
        try:
            content = response.choices[0].message.content or ""
        except (AttributeError, IndexError, TypeError):
            content = str(response) if response else ""

    result["smoke_test"] = "passed"
    result["provider"] = "nvidia"
    result["model"] = "nvidia/nemotron-3.5-super-vl-120b-a12b"
    result["response_type"] = type(response).__name__
    result["has_choices"] = bool(getattr(response, "choices", None))
    result["content_length"] = len(content)
    result["content_preview"] = content[:300]
    result["json_parseable"] = False
    try:
        parsed = json.loads(content)
        result["json_parseable"] = True
        result["parsed_type"] = type(parsed).__name__
        if isinstance(parsed, list):
            result["parsed_length"] = len(parsed)
    except Exception:
        pass
    result["usage"] = None
    try:
        usage = response.usage
        if usage:
            result["usage"] = {
                "prompt_tokens": getattr(usage, "prompt_tokens", None),
                "completion_tokens": getattr(usage, "completion_tokens", None),
                "total_tokens": getattr(usage, "total_tokens", None),
            }
    except Exception:
        pass
    try:
        result["finish_reason"] = response.choices[0].finish_reason
    except Exception:
        pass

except Exception as exc:
    result["smoke_test"] = "failed"
    result["provider"] = "nvidia"
    result["model"] = "nvidia/nemotron-3.5-super-vl-120b-a12b"
    result["error_type"] = type(exc).__name__
    result["error_message"] = str(exc)[:500]

out_path = PROJECT_ROOT / "plans/holographic-memory-optimization/P3/P1.5G/smoke_test_results.json"
with open(out_path, "w") as f:
    json.dump(result, f, indent=2)

print(json.dumps(result, indent=2))
