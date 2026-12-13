# Implementation Plan

## Phase P0 — Baseline and Investigation (READ-ONLY) ✅ COMPLETE

- [x] P0.1 Git baseline recorded
- [x] P0.2 Execution paths traced via CodeGraph and source inspection
- [x] P0.3 Reproduction strategy defined (deterministic mocked tests)
- [x] P0.4 Architecture and implementation plan documented

**Confirmed root cause:** `gateway/run.py` `run_sync()` calls `_resolve_runtime_agent_kwargs()` (which authenticates the default provider) BEFORE `_apply_session_model_override()`. Default provider AuthError blocks session overrides.

**Files to modify:** `gateway/run.py` only (production code).

## Phase P1 — Session-Aware Runtime Resolution (CRITICAL)

### P1.1 — Replace default-first resolution with session-aware resolution

**File:** `gateway/run.py`, method `run_sync()` inside `_run_agent()`, lines ~7653-7668

**Change:** Replace:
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

With:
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

**Rationale:** `_resolve_session_agent_runtime()` already checks session overrides first. If an override exists with an `api_key`, it returns immediately without touching the default provider.

### P1.2 — Harden incomplete session overrides

**File:** `gateway/run.py`, method `_resolve_session_agent_runtime()`, lines ~829-853

**Current behavior:** If override exists but has no `api_key`, falls through to `_resolve_runtime_agent_kwargs()` which authenticates the DEFAULT provider. Then `_apply_session_model_override()` applies model/provider from override but keeps the default provider's credentials.

**Fixed behavior:** If override specifies a provider but lacks credentials, resolve credentials for the override's provider directly:
```python
# Override exists but has no api_key — resolve the override's provider directly
# instead of falling through to default provider authentication.
if override and override.get("provider"):
    try:
        from hermes_cli.runtime_provider import resolve_runtime_provider
        override_runtime = resolve_runtime_provider(
            requested=override.get("provider"),
            explicit_api_key=override.get("api_key") or None,
            explicit_base_url=override.get("base_url") or None,
        )
        return override.get("model", model), override_runtime
    except Exception:
        # If the override provider can't authenticate, fall through to
        # default resolution so the error identifies the correct provider.
        pass
```

Then fall through to existing `_resolve_runtime_agent_kwargs()` + `_apply_session_model_override()`.

### P1.3 — Preserve default behavior

No changes needed — sessions without overrides follow the same code path as before (fall through to `_resolve_runtime_agent_kwargs()` + `_apply_session_model_override()`).

## Phase P2 — Session Switching and Cached Agent Lifecycle (HIGH)

### P2.1 — Unify switching behavior

No changes needed — both interactive picker (`_on_model_selected`) and typed `/model` (`_handle_model_command`) already call `_switch_model()` and store the same override structure in `_session_model_overrides`.

### P2.2 — Cached agent invalidation

**File:** `gateway/run.py`, `_handle_model_command()` lines ~4156-4174 and `_on_model_selected()` lines ~4048-4065

**Current behavior:** Calls `cached_entry[0].switch_model(...)` to update the agent in-place. This may not fully reset provider-specific state for cross-provider switches.

**Fixed behavior:** For cross-provider switches, evict the cached agent entirely and let a new one be constructed on the next message. For same-provider switches, in-place `switch_model()` is sufficient.

```python
provider_changed = result.target_provider != current_provider
if provider_changed:
    # Evict cached agent — cross-provider switch needs fresh construction
    self._evict_cached_agent(session_key)
else:
    # Same provider — in-place switch is safe
    if cached_entry and cached_entry[0] is not None:
        try:
            cached_entry[0].switch_model(...)
        except Exception as exc:
            logger.warning(...)
```

**Rationale:** `switch_model()` updates core fields but may not reset all provider-specific adapters, tokenizer assumptions, or context window settings. Safe eviction + reconstruction prevents cross-provider contamination.

### P2.3 — Atomic switching

No changes needed — `_session_model_overrides` is updated after successful `_switch_model()` result. Failed switches don't modify the override dict.

### P2.4 — Accurate user feedback

No changes needed — confirmation messages already distinguish session-only vs global.

## Phase P3 — Global Model Persistence and Session Lifecycle (HIGH)

### P3.1 — Verify existing global command

Already works — `_handle_model_command()` persists to `config.yaml` when `--global` flag is passed (lines 4198-4213).

### P3.2 — Persistence failure handling

Already handled — exceptions are caught and logged, and the user sees the switch confirmation without the "Saved to config.yaml" line (line 4212-4213 catches, line 4254-4257 conditionally shows save notice).

### P3.3 — Interactive global switching

New feature — add scope selection to interactive model picker. Deferred to a future PR; not required for the core fix.

### P3.4 — Session reset semantics

Already works — `/new` clears `_session_model_overrides[session_key]` (verified in `tests/gateway/test_session_model_reset.py`).

## Phase P4 — Provider Credential Isolation and Recovery (HIGH)

### P4.1 — Provider runtime isolation

No changes needed — `switch_model()` in `hermes_cli/model_switch.py` already calls `resolve_runtime_provider(requested=target_provider)` which returns provider-specific credentials. The session override dict stores provider-specific fields.

### P4.2 — OAuth refresh handling

No changes needed — existing `AuthError` classifications in `agent/credential_pool.py` already differentiate terminal vs transient failures.

### P4.3 — Fallback isolation

No changes needed — fallback is handled inside `run_agent.py` and is turn-scoped.

### P4.4 — Diagnostics

Enhance error messages in `run_sync()` to include resolution source:
```python
except Exception as exc:
    provider_hint = runtime_kwargs.get("provider", "unknown") if 'runtime_kwargs' in locals() else "unknown"
    return {
        "final_response": f"⚠️ Provider authentication failed ({provider_hint}): {exc}",
        ...
    }
```

## Phase P5 — Regression and Compatibility Validation

Test scenarios T01-T25 as defined in the task requirements.

## Phase P6 — Release Readiness

Final review, smoke test documentation, GO/NO-GO recommendation.

## Acceptance Criteria Summary

| ID | Criterion |
|----|-----------|
| P1.1 | NVIDIA override succeeds while default Codex auth fails |
| P1.2 | Gemini override succeeds while default Codex auth fails |
| P1.3 | Default provider auth never invoked for session-overridden requests |
| P1.4 | Sessions without overrides retain existing behavior |
| P2.1 | Interactive and typed switching behave consistently |
| P2.2 | Cross-provider switching cannot reuse incompatible cached client |
| P2.3 | Conversation history preserved across provider switches |
| P2.4 | Failed switching preserves previous valid state |
| P3.1 | Global switching persists correctly |
| P3.2 | `/new` after global switch uses new default |
| P4.1 | No cross-provider credential contamination |
| P4.2 | Selected-provider auth failures identify correct provider |