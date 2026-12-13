# Investigation Results

## P0.1 — Git Baseline

| Field | Value |
|-------|-------|
| Branch | `main` |
| HEAD | `a9f61ab78cb` — udpate reamde.md |
| Working tree | Clean (no uncommitted changes) |
| CodeGraph | Indexed (986 files, 32,182 nodes, 80,985 edges) |
| CodeGraph status | Pending changes: 9 added, 8 modified; index built by earlier version (re-index recommended but not required) |
| Python env | `.venv` (Python 3.13.18, no NumPy) |

## P0.2 — CodeGraph Investigation

### Key Functions Located

| Symbol | File | Line |
|--------|------|------|
| `_resolve_gateway_model` | `gateway/run.py` | L420 |
| `_resolve_runtime_agent_kwargs` | `gateway/run.py` | L292 |
| `_resolve_session_agent_runtime` | `gateway/run.py` | L799 |
| `_apply_session_model_override` | `gateway/run.py` | L7053 |
| `_is_intentional_model_switch` | `gateway/run.py` | L7074 |
| `_evict_cached_agent` | `gateway/run.py` | L7079 |
| `_agent_config_signature` | `gateway/run.py` | L7013 |
| `_run_agent` (outer) | `gateway/run.py` | L7252 |
| `run_sync` (inner, inside `_run_agent`) | `gateway/run.py` | L7614 |
| `_handle_model_command` | `gateway/run.py` | L3951 |
| `_on_model_selected` (picker callback) | `gateway/run.py` | L4032 |
| `switch_model` | `hermes_cli/model_switch.py` | L377 |
| `resolve_runtime_provider` | `hermes_cli/runtime_provider.py` | L606 |
| `resolve_codex_runtime_credentials` | `hermes_cli/auth.py` | L1251 |
| `switch_model` (AIAgent method) | `run_agent.py` | L1410 |

### Callers of `_resolve_session_agent_runtime`

Only called in tests:
- `tests/gateway/test_empty_model_recovery.py` — 5 test functions
- `tests/test_empty_model_fallback.py` — `TestGatewayEmptyModelFallback` class

**NOT called in production code.** The production path in `run_sync()` uses the old pattern: `_resolve_gateway_model()` → `_resolve_runtime_agent_kwargs()` → `_apply_session_model_override()`.

### Callers of `_resolve_runtime_agent_kwargs`

1. `gateway/run.py` L7656 — inside `run_sync()` (THE DEFECTIVE PATH)
2. `gateway/run.py` L2760 — session hygiene provider/base_url resolution (non-fatal, caught)
3. `gateway/run.py` L2852 — session hygiene agent creation (caught)
4. `gateway/run.py` L3447 — `_format_session_info` (caught)
5. `gateway/run.py` L4991 — `_run_background_task` (checked for api_key)
6. `gateway/run.py` L5160 — `_run_btw_task` (checked for api_key)
7. `gateway/run.py` L5476 — `_handle_compress_command` (checked for api_key)
8. `gateway/platforms/api_server.py` — API server adapter agent creation

### Callers of `_apply_session_model_override`

1. `gateway/run.py` L7666 — inside `run_sync()` (AFTER `_resolve_runtime_agent_kwargs()` — TOO LATE)
2. `gateway/run.py` L851 — inside `_resolve_session_agent_runtime()` (fall-through path only)
3. Tests — `tests/gateway/test_model_switch_persistence.py`

### Credential Pool Resolution

`resolve_runtime_provider()` in `hermes_cli/runtime_provider.py`:
- For `openai-codex`: calls `resolve_codex_runtime_credentials()` which can raise `AuthError`
- For `xai-oauth`: calls `resolve_xai_oauth_runtime_credentials()` which can raise `AuthError`
- For `anthropic`: calls `resolve_anthropic_token()` which raises `AuthError` if no token
- For API-key providers: calls `resolve_api_key_provider_credentials()`
- Uses `CredentialPool` for providers with pooled credentials

### Session Model Override Storage

`_session_model_overrides` is a dict on `GatewayRunner`:
- Key: session_key (e.g., `telegram:12345`)
- Value: dict with `model`, `provider`, `api_key`, `base_url`, `api_mode`
- Set by `_handle_model_command` (L4189-4195) and `_on_model_selected` picker callback (L4077-4083)
- Cleared by `_handle_reset_command` (`/new`)

### Cached Agent Lifecycle

- `_agent_cache` dict on `GatewayRunner`, keyed by session_key
- Value: `(agent, signature)` tuple
- Signature computed by `_agent_config_signature(model, runtime, toolsets, ephemeral_prompt)`
- On model switch, `_handle_model_command` calls `cached_entry[0].switch_model(...)` to update in-place
- On config change (signature mismatch), old agent is evicted and new one created
- `release_memory_provider()` called on replaced agent (Class C release, not session end)

### P0.3 — Reproduction Strategy

The defect can be reproduced by:
1. Configuring default provider as `openai-codex` with expired credentials
2. Setting a session override to `nvidia/nemotron-3.5-super-vl-120b-a12b` via `_session_model_overrides`
3. Calling `_run_agent`'s `run_sync()` with the session
4. Observing that `_resolve_runtime_agent_kwargs()` raises AuthError from Codex before `_apply_session_model_override()` is reached

### P0.4 — Duplicated Resolution Logic

Multiple locations independently call `_resolve_runtime_agent_kwargs()` + `_resolve_gateway_model()`:
- `run_sync()` (line 7653-7668) — MAIN MESSAGE PATH — DEFECTIVE
- `_handle_compress_command` (line 5466-5476)
- `_run_background_task` (line 4991-5002)
- `_run_btw_task` (line 5160-5171)
- `_format_session_info` (line 3447-3453)
- Session hygiene (lines 2758-2765, 2850-2860)

None of these (except the non-fatal hygiene paths) check for session overrides before authenticating the default provider.

## Confirmed Root Cause

**File:** `gateway/run.py`, **Lines:** 7653-7668

The `run_sync()` inner function authenticates the default provider via `_resolve_runtime_agent_kwargs()` BEFORE applying the session model override via `_apply_session_model_override()`. When the default provider's credentials are invalid (e.g., Codex 401), the function returns an error immediately and the session override (e.g., NVIDIA) is never applied.

**Fix:** Replace the default-first resolution with `_resolve_session_agent_runtime()` which checks session overrides first, and harden `_resolve_session_agent_runtime()` to handle incomplete overrides (no api_key) by resolving credentials for the override's provider directly.