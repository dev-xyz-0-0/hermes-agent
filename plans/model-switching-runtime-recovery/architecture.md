# Architecture Document

## Current Execution Flow (Defective)

```
Incoming message (gateway)
    │
    ▼
_handle_message_with_agent()
    │
    ▼
_run_agent() → run_sync()   [thread pool]
    │
    ├─► model = _resolve_gateway_model(user_config)
    │       └─ reads "openai-codex/gpt-5.6-sol" from config.yaml
    │
    ├─► runtime_kwargs = _resolve_runtime_agent_kwargs()
    │       └─ resolve_runtime_provider(requested=env var)
    │           └─ resolve_provider("openai-codex")
    │               └─ resolve_codex_runtime_credentials()  ← AUTHENTICATES CODEX
    │                   └─ raises AuthError (401: token refresh failed)
    │
    ├─► EXCEPT → return "Provider authentication failed: ..."  ← EARLY RETURN
    │       SESSION OVERRIDE (NVIDIA) NEVER APPLIED
    │
    ▼ (never reached)
    _apply_session_model_override(session_key, model, runtime_kwargs)
        └─ would set model=NVIDIA, provider=nvidia, api_key=nvidia-key
```

## Expected Execution Flow (Fixed)

```
Incoming message (gateway)
    │
    ▼
_handle_message_with_agent()
    │
    ▼
_run_agent() → run_sync()   [thread pool]
    │
    ├─► model, runtime_kwargs = _resolve_session_agent_runtime(
    │       source=source, session_key=session_key, user_config=user_config
    │   )
    │       │
    │       ├─► Check session override for session_key
    │       │   ├─ Override exists AND has api_key → return override directly
    │       │   │   (NVIDIA credentials, no Codex auth attempted)
    │       │   │
    │       │   ├─ Override exists but NO api_key → resolve override provider
    │       │   │   directly (NOT default provider)
    │       │   │
    │       │   └─ No override → resolve default provider (existing behavior)
    │       │
    │       └─► Return (model, runtime_kwargs) for effective provider
    │
    ├─► Build AIAgent with effective model/runtime
    ├─► Run inference via NVIDIA
    │
    ▼
Response from NVIDIA
```

## Component Changes Required

### 1. `gateway/run.py` — `run_sync()` (lines 7653-7668)

**Before:**
```python
model = _resolve_gateway_model(user_config)

try:
    runtime_kwargs = _resolve_runtime_agent_kwargs()
except Exception as exc:
    return {
        "final_response": f"⚠️ Provider authentication failed: {exc}",
        "messages": [],
        "api_calls": 0,
        "tools": [],
    }

model, runtime_kwargs = self._apply_session_model_override(
    session_key, model, runtime_kwargs
)
```

**After:**
```python
try:
    model, runtime_kwargs = self._resolve_session_agent_runtime(
        source=source,
        session_key=session_key,
        user_config=user_config,
    )
except Exception as exc:
    return {
        "final_response": f"⚠️ Provider authentication failed: {exc}",
        "messages": [],
        "api_calls": 0,
        "tools": [],
    }
```

### 2. `gateway/run.py` — `_resolve_session_agent_runtime()` (lines 799-897)

**Current behavior:** If override has no `api_key`, falls through to `_resolve_runtime_agent_kwargs()` which authenticates the DEFAULT provider. This is wrong for P1.2.

**Fixed behavior:** If override specifies a provider but has no `api_key`, resolve credentials for the override's provider directly (not the default).

### 3. `gateway/run.py` — `_handle_model_command` (lines 4156-4174)

The in-place `switch_model()` call on cached agent should be supplemented with cache eviction for cross-provider switches, since `switch_model()` may not fully reset all provider-specific state (base URL, API mode, client type, etc.).

## Compatibility Considerations

- Sessions without overrides: `_resolve_session_agent_runtime()` falls through to `_resolve_runtime_agent_kwargs()` + `_apply_session_model_override()` — identical to current behavior.
- `_last_resolved_model` caching: preserved for empty-model recovery.
- Credential pools: unchanged; pool selection happens inside `resolve_runtime_provider()`.
- Fallback/recovery: unchanged; handled inside `run_agent.py` after agent construction.
- Context compression: unchanged; uses the agent's own compressor.
- `_apply_session_model_override()`: still used as fallback path in `_resolve_session_agent_runtime()`.