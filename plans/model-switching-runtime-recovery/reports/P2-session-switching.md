# P2 Report — Session Switching and Cached Agent Lifecycle

## Summary

Phase P2 implemented cached-agent invalidation for cross-provider model switches in the Hermes Agent gateway. The core change ensures that when a user switches from one provider to another (e.g., Codex → NVIDIA → Gemini), the cached `AIAgent` is evicted rather than updated in-place, preventing stale provider-specific state from contaminating the new provider's requests.

## Root Cause

The P1 fix resolved the session-aware runtime resolution defect (default provider authenticated before session override applied). However, P1 did not address the cached agent lifecycle. After a `/model` cross-provider switch:

1. The typed `/model` path called `cached_entry[0].switch_model(...)` **in-place** on the cached `AIAgent`.
2. The interactive picker callback `_on_model_selected` did the same.
3. `switch_model()` in `run_agent.py` updates core fields (model, provider, base_url, api_mode, api_key) but may not fully reset all provider-specific adapters, credential pools, tokenizer assumptions, or context window settings.
4. Critically, `_agent_config_signature()` does **not** change when `switch_model()` is called in-place — it is only computed on fresh agent creation. So the next message would reuse the cached agent with the same signature, potentially retaining incompatible provider state.

## Changes Made

### `gateway/run.py`

Two locations modified in `_handle_model_command()`:

**1. Typed `/model` command path** (approx. line 4265):
- Before: Always called `cached_entry[0].switch_model(...)` in-place regardless of whether the provider changed.
- After: Checks `result.provider_changed`:
  - **True (cross-provider)**: Calls `self._evict_cached_agent(session_key)` to remove the cached agent. The next message will build a fresh `AIAgent` with provider-consistent runtime from `_resolve_session_agent_runtime()`.
  - **False (same-provider)**: Calls `cached_entry[0].switch_model(...)` in-place as before (safe — signature unchanged, cache hit preserved).

**2. Interactive picker callback `_on_model_selected`** (approx. line 4144):
- Same treatment as the typed path. Cross-provider picker selections evict the cache; same-provider selections update in-place.

### `tests/gateway/test_model_switch_runtime_recovery.py`

Added 6 new P2 regression tests:

| Test Class | Test | Scenario |
|------------|------|----------|
| `TestCrossProviderCacheEviction` | `test_cross_provider_evicts_cached_agent` | Cross-provider switch evicts cache, `switch_model()` not called |
| `TestCrossProviderCacheEviction` | `test_same_provider_switch_uses_in_place` | Same-provider switch calls `switch_model()`, cache retained |
| `TestCrossProviderCacheEviction` | `test_cross_provider_with_no_cached_agent` | Cross-provider with empty cache doesn't crash |
| `TestCrossProviderCacheEviction` | `test_switch_failure_preserves_previous_state` | Failed `_switch_model` preserves cache and overrides |
| `TestPickerCallbackCacheEviction` | `test_picker_cross_provider_evicts_cache` | Picker callback evicts cache for cross-provider |
| `TestPickerCallbackCacheEviction` | `test_picker_same_provider_uses_in_place` | Picker callback uses in-place for same-provider |

## Execution Flow

### Before P2 (defective)

```
/model nvidia --provider nvidia  (session currently on Codex)
    → _switch_model() returns provider_changed=True
    → cached_entry[0].switch_model(...)  [in-place, may retain Codex state]
    → _session_model_overrides[session] = {nvidia runtime}
    → Next message: _agent_config_signature() unchanged → cached agent reused
    → BUG: Agent may still have Codex credential pool, base URL, API mode
```

### After P2 (fixed)

```
/model nvidia --provider nvidia  (session currently on Codex)
    → _switch_model() returns provider_changed=True
    → self._evict_cached_agent(session)  [cache evicted]
    → _session_model_overrides[session] = {nvidia runtime}
    → Next message: cache miss → fresh AIAgent built with NVIDIA runtime
    → CORRECT: Agent has NVIDIA credential pool, base URL, API mode
```

### Same-provider switch (unchanged behavior)

```
/model opus  (session currently on anthropic/claude-sonnet-4)
    → _switch_model() returns provider_changed=False
    → cached_entry[0].switch_model(...)  [in-place, safe]
    → _session_model_overrides[session] = {anthropic/opus runtime}
    → Next message: _agent_config_signature() unchanged → cached agent reused
    → CORRECT: Same provider, in-place update is sufficient
```

## Test Results

| Suite | Passed | Failed | Skipped |
|-------|--------|--------|---------|
| test_model_switch_runtime_recovery.py (17 tests: 11 P1 + 6 P2) | 17 | 0 | 0 |
| test_agent_cache.py | 13 | 0 | 0 |
| test_model_switch_persistence.py | 9 | 0 | 0 |
| test_session_model_reset.py | 3 | 0 | 0 |
| test_empty_model_recovery.py | 9 | 0 | 0 |
| test_config_signature_release.py | 2 | 0 | 0 |
| test_next_message_expiration_fallback.py | 4 | 0 | 0 |
| test_fallback_eviction_release.py | 1 | 0 | 0 |
| **Total** | **58** | **0** | **0** |

Ruff check on `tests/gateway/test_model_switch_runtime_recovery.py`: No new issues (1 pre-existing unused import).

## Compatibility Assessment

- **P1 runtime resolution fixes preserved**: `_resolve_session_agent_runtime()` continues to resolve override provider directly without authenticating unrelated default providers.
- **Same-provider switching**: In-place `switch_model()` retained — no behavior change for same-provider switches.
- **Cross-provider switching**: Cache eviction ensures fresh `AIAgent` construction with provider-consistent runtime. No cross-provider credential contamination.
- **Conversation history**: Preserved — stored in session store, not in the agent object. Cache eviction only replaces the runtime object, not the conversation.
- **Session identity**: Preserved — `session_key` unchanged across cache eviction.
- **Memory behavior**: Unchanged — `release_memory_provider()` is called on the old agent before eviction (existing logic in `run_sync()` at line 7740-7776).
- **Context compression**: Unchanged — not modified in P2.
- **Fallback/recovery**: Unchanged — handled inside `run_agent.py`, turn-scoped.

## Remaining Risks

1. **Large diff in gateway/run.py**: The file shows ~1700 lines changed in `git diff`, but most are pre-existing formatting changes (quote style, import ordering, whitespace) not related to P2. My actual code changes are ~40 lines across two locations.

2. **Picker callback tested indirectly**: The picker callback cache eviction is tested by simulating the `_on_model_selected` logic directly rather than calling `_handle_model_command` end-to-end (which requires a full platform adapter mock). The typed path is tested end-to-end.

3. **Concurrent switching**: Not explicitly tested in P2. Existing session locking (`_agent_cache_lock`) is used for cache access, but concurrent switch + inference scenarios are deferred to future testing.

## P2 Dependencies for P3

- Global persistence (`--global`) — already works in `_handle_model_command()` lines 4212-4225
- Interactive global scope selection — new feature, deferred
- `/new` clearing session overrides — already works (verified in test_session_model_reset.py)
- `/reset` — not investigated in P2

## Recommendation

**GO** — P2 is complete. All acceptance criteria met. Ready for P3 (global persistence and interactive global switching).