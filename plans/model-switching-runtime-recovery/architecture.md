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

## Component Changes (COMPLETED — P1)

### 1. `gateway/run.py` — `run_sync()` ✅ DONE

Replaced default-first resolution with `_resolve_session_agent_runtime()`:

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

### 2. `gateway/run.py` — `_resolve_session_agent_runtime()` ✅ DONE

When override has no `api_key` but has a `provider`, resolve the override's provider
via `resolve_runtime_provider(requested=override.get("provider"))` instead of
falling through to `_resolve_runtime_agent_kwargs()` (which authenticates the
DEFAULT provider).

### 3. `gateway/run.py` — `_handle_model_command` (DEFERRED TO P2)

The in-place `switch_model()` call on cached agent should be supplemented with
cache eviction for cross-provider switches. Deferred to P2 per scope restrictions.

## Compatibility Considerations

- Sessions without overrides: `_resolve_session_agent_runtime()` falls through to `_resolve_runtime_agent_kwargs()` + `_apply_session_model_override()` — identical to current behavior.
- `_last_resolved_model` caching: preserved for empty-model recovery.
- Credential pools: unchanged; pool selection happens inside `resolve_runtime_provider()`.
- Fallback/recovery: unchanged; handled inside `run_agent.py` after agent construction.
- Context compression: unchanged; uses the agent's own compressor.
- `_apply_session_model_override()`: still used as fallback path in `_resolve_session_agent_runtime()`.