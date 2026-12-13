# Architecture Document

## Current Execution Flow (Defective — pre-P1)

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

## Expected Execution Flow (Fixed — P1 + P4)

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
    │       │   ├─ Override exists AND has api_key
    │       │   │   ├─ Static API-key provider (NVIDIA, Gemini, ...)
    │       │   │   │   → return cached override bundle directly
    │       │   │   │   (no Codex auth attempted)
    │       │   │   │
    │       │   │   ├─ OAuth provider (openai-codex, xai-oauth)   [P4]
    │       │   │   │   → resolve override provider directly via
    │       │   │   │      resolve_runtime_provider(requested=provider)
    │       │   │   │   → runs OAuth refresh lifecycle for expired/non-empty
    │       │   │   │      tokens; cached token is NOT treated as valid
    │       │   │   │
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

## Component Changes

### 1. `gateway/run.py` — `run_sync()` ✅ DONE (P1)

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
        "final_response": f"⚠️ Provider authentication failed: {format_auth_error(exc)}",
        "messages": [],
        "api_calls": 0,
        "tools": [],
    }
```

### 2. `gateway/run.py` — `_resolve_session_agent_runtime()` ✅ DONE (P1 + P4)

- P1.1: Session override checked before any provider authentication.
- P1.2: Override with no `api_key` resolves the override's provider directly via
  `resolve_runtime_provider(requested=override.get("provider"))` instead of
  falling through to `_resolve_runtime_agent_kwargs()` (which authenticates the
  DEFAULT provider).
- P4.1/P4.2: Override with a cached `api_key`:
  - Static API-key provider → cached bundle returned as-is (key may live only
    in the session override; re-resolution would lose it).
  - OAuth provider (`openai-codex`, `xai-oauth`) → credentials re-resolved via
    `resolve_runtime_provider(requested=provider)` so the OAuth refresh
    lifecycle runs for expired/non-empty tokens. Override `base_url`/`api_mode`
    are preserved when explicitly set.

### 3. `gateway/run.py` — `_handle_model_command` (P3)

**P3.1 — Global persistence hardening:**
- Persists `api_mode` alongside `default`, `provider`, `base_url`
- Uses `_load_gateway_config()` instead of raw `open()`
- Tracks save success/failure; reports accurate message
- Never persists API keys/OAuth tokens

**P3.2 — Interactive scope selection:**
- `_on_model_selected()` accepts `is_global` parameter (default `False`)
- Telegram picker shows scope dialog after model selection
- New `ms:session`/`ms:global` callbacks execute the switch with chosen scope

### 4. `gateway/run.py` — `_run_agent` auth-failure diagnostics ✅ DONE (P4.4)

Logs the failing provider + auth code at debug level (no API keys / OAuth tokens /
authorization headers) and routes the user-facing message through
`format_auth_error()` so errors identify the correct provider.

## Compatibility Considerations

- Sessions without overrides: `_resolve_session_agent_runtime()` falls through
  to `_resolve_runtime_agent_kwargs()` + `_apply_session_model_override()` —
  identical to current behavior.
- `_last_resolved_model` caching: preserved for empty-model recovery.
- Credential pools: unchanged; pool selection happens inside
  `resolve_runtime_provider()`.
- Fallback/recovery: unchanged; handled inside `run_agent.py` after agent
  construction (turn-scoped).
- Context compression: unchanged; uses the agent's own compressor.
- `_apply_session_model_override()`: still used as fallback path in
  `_resolve_session_agent_runtime()`.
- Global persistence: `api_mode` now persisted; API keys never persisted; save
  failures reported accurately.
- Interactive picker: scope selection added; session-only remains default;
  cancel leaves config unchanged.
- Session lifecycle: `/new` clears session overrides; global config survives
  restart.
- OAuth refresh: re-resolved per message for OAuth session overrides; the
  shared Hermes auth store mutation behavior of
  `resolve_codex_runtime_credentials()` is unchanged.
