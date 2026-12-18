# P4-B.1A NVIDIA Integration — Nemotron 3.5 Super Provider Integration

## Overview

NVIDIA Nemotron 3.5 Super (`nvidia/nemotron-3.5-super-vl-120b-a12b`) is integrated into Hermes' existing LLM abstraction for the P4-B read-only relationship proposal engine. No new adapter code was needed — NVIDIA is already supported by Hermes' API-key provider infrastructure.

## Provider Configuration

**Target model:** `nvidia/nemotron-3.5-super-vl-120b-a12b`
**API endpoint:** `https://integrate.api.nvidia.com/v1`
**Credential:** `NVIDIA_API_KEY` (environment variable)
**Provider ID:** `nvidia` (NVIDIA NIM)

## Integration Path

```
propose_links() → generate_llm_proposals() → call_llm(task="fact_linking")
  → _resolve_task_provider_model() → resolve_provider_client()
  → _resolve_api_key_provider() → PROVIDER_REGISTRY["nvidia"]
  → OpenAI(api_key=NVIDIA_API_KEY, base_url=https://integrate.api.nvidia.com/v1)
  → model: nvidia/nemotron-3.5-super-vl-120b-a12b
```

## Changes Made

### `agent/auxiliary_client.py`

Added `"nvidia": "nvidia/nemotron-3.5-super-vl-120b-a12b"` to `_API_KEY_PROVIDER_AUX_MODELS` dict (line 236). This tells the auxiliary client to use Nemotron 3.5 Super as the default model when the `nvidia` provider is selected for auxiliary tasks.

No changes to:
- `PROVIDER_REGISTRY` (already had NVIDIA entry in `hermes_cli/auth.py`)
- `resolve_provider_client()` (already handles API-key providers generically)
- `_resolve_api_key_provider()` (already resolves NVIDIA credentials via `resolve_api_key_provider_credentials("nvidia")`)
- Default conversational model (unchanged)

### `plugins/memory/holographic/linking.py`

- Added `provider` and `model` parameters to `generate_llm_proposals()` and `propose_links()`
- Added `timeout` parameter (default 120s for Nemotron's slow reasoning)
- `DEFAULT_MAX_TOKENS` raised from 2000 → 3000 (Nemotron burns ~2400 tokens on reasoning before content)

## Provider Verification (Smoke Test)

Before running the benchmark, a minimal live request verified:
- ✅ Authentication (NVIDIA_API_KEY accepted)
- ✅ Model availability (Nemotron 3.5 Super reachable)
- ✅ Response structure (choices[0].message.content)
- ✅ JSON parsing (model returns valid JSON array)
- ✅ Completion termination (finish_reason not length)
- ✅ Token usage availability
- ✅ Timeout handling (120s sufficient for Nemotron reasoning)

## Runtime Parameters

| Parameter | Value | Rationale |
|---|---|---|
| `temperature` | 0.0 | Deterministic proposals |
| `max_tokens` | 3000 | Nemotron needs room for reasoning + JSON |
| `timeout` | 120s | Nemotron reasoning calls take 20–40s |
| `stream` | false | Non-streaming for simpler parsing |
| `tools` | none | No tool execution |

## Constraints Preserved

- No hardcoded API keys (uses `NVIDIA_API_KEY` env var)
- No credentials copied into repository
- No new model SDK or provider framework
- No changes to global Hermes defaults
- `call_llm(task="fact_linking")` preserved
- Other provider routes unaffected
- Default conversational model unchanged
