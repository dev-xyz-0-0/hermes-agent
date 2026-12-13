# P0 Baseline Report

## Git Baseline

| Field | Value |
|-------|-------|
| Branch | `main` |
| HEAD | `a9f61ab78cb` — udpate reamde.md |
| Working tree | Clean |
| CodeGraph | Indexed (986 files, 32,182 nodes, 80,985 edges) |
| CodeGraph pending changes | 9 added, 8 modified (synced) |

## Confirmed Root Cause

**File:** `gateway/run.py`  
**Method:** `run_sync()` (inner function of `_run_agent()`)  
**Lines:** ~7653-7668

### Defective Execution Order

```python
# 1. Resolve default model from config
model = _resolve_gateway_model(user_config)  # e.g., "openai-codex/gpt-5.6-sol"

# 2. Authenticate DEFAULT provider — THIS FAILS with 401
try:
    runtime_kwargs = _resolve_runtime_agent_kwargs()  # resolve_runtime_provider() → resolve_codex_runtime_credentials() → AuthError
except Exception as exc:
    return {
        "final_response": f"⚠️ Provider authentication failed: {exc}",
        "messages": [],
        "api_calls": 0,
        "tools": [],
    }  # ← EARLY RETURN — SESSION OVERRIDE NEVER APPLIED

# 3. Apply session override — NEVER REACHED
model, runtime_kwargs = self._apply_session_model_override(
    session_key, model, runtime_kwargs  # Would set model=NVIDIA, provider=nvidia
)
```

### Why This Happens

`_resolve_runtime_agent_kwargs()` calls `resolve_runtime_provider()` which, for `openai-codex`, calls `resolve_codex_runtime_credentials()`. When the Codex refresh token is expired/invalid, this raises `AuthError`. The `except` block catches it and returns immediately. `_apply_session_model_override()` is never called, so the NVIDIA session override is ignored.

## Existing Solution (Not Used in Production)

`GatewayRunner._resolve_session_agent_runtime()` (lines 799-897) already implements session-aware resolution:
- Checks `_session_model_overrides` first
- If override has `api_key`, returns immediately (no default provider auth)
- If override lacks `api_key`, falls through to `_resolve_runtime_agent_kwargs()` (FLAWED — still authenticates default provider)

This method is **not called** in `run_sync()`. It's only tested in `test_empty_model_recovery.py` and `test_empty_model_fallback.py`.

## Required Changes (Production Code Only)

### 1. `gateway/run.py` — `run_sync()` (lines ~7653-7668)

Replace default-first pattern with `_resolve_session_agent_runtime()` call.

### 2. `gateway/run.py` — `_resolve_session_agent_runtime()` (lines ~829-853)

Fix fall-through path: when override has no `api_key`, resolve the override's provider directly instead of falling through to default provider authentication.

## No Changes Required

- `run_agent.py` — AIAgent correctly handles any model/runtime given to it
- `hermes_cli/model_switch.py` — `switch_model()` already resolves target provider credentials
- `hermes_cli/runtime_provider.py` — `resolve_runtime_provider()` already handles provider-specific auth
- `agent/credential_pool.py` — Existing AuthError classifications are sufficient
- Tests — Existing test patterns are sufficient; new tests go in `tests/gateway/`

## P0 GO / CONDITIONAL GO / NO-GO

**CONDITIONAL GO** — Investigation complete, root cause confirmed, implementation plan ready. Awaiting approval to proceed to P1 implementation.