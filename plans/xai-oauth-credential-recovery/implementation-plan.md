# xAI OAuth Credential Recovery — Implementation Plan

**Status:** Complete (P1 implementation finished, all fixes verified)

---

## 1. Implemented Fixes

### Fix F1 — `_save_provider_state()` accepts `set_active` parameter
**File:** `hermes_cli/auth.py:690-703`

Added `set_active: bool = True` keyword-only parameter. When `False`, `auth_store["active_provider"]` is not overwritten.

```python
def _save_provider_state(
    auth_store: Dict[str, Any],
    provider_id: str,
    state: Dict[str, Any],
    *,
    set_active: bool = True,
) -> None:
    providers = auth_store.setdefault("providers", {})
    if not isinstance(providers, dict):
        auth_store["providers"] = {}
        providers = auth_store["providers"]
    providers[provider_id] = state
    if set_active:
        auth_store["active_provider"] = provider_id
```

**Fixes:** D2. All existing callers backward compatible (default `True`). CodeGraph verified 9 callers.

### Fix F2 — `_save_xai_oauth_tokens()` honors `set_active=False`
**File:** `hermes_cli/auth_xai.py:157-185`

Passes `set_active=set_active` to `_save_provider_state()`. Removed the dead `if not set_active:` block that attempted (and failed) to restore `active_provider` after `_save_provider_state` already clobbered it.

**Fixes:** D1. Non-activation saves no longer clobber `active_provider`.

### Fix F3 — Double-checked locking in `resolve_xai_oauth_runtime_credentials()`
**File:** `hermes_cli/auth_xai.py:387-460`

1. Read tokens under lock (existing behavior)
2. Determine if refresh needed under lock (existing behavior)
3. If refresh needed, release lock, perform HTTP call outside lock
4. Re-acquire lock, re-read tokens, re-check if refresh still needed
5. Only persist if store still holds the same expiring tokens

**Fixes:** D3 (partially). Reduces auth store lock hold time during network I/O. Prevents stale credential overwrites via re-check.

### Fix F4 — OAuth error-aware classification in `refresh_xai_oauth_pure()`
**File:** `hermes_cli/auth_xai.py:310-384`

Only `invalid_grant`, `refresh_token_reused`, `invalid_token`, `unauthorized_client` are terminal (`relogin=True`). Other 400/401 → `xai_refresh_transient` (non-terminal). HTTP 403 → `xai_oauth_tier_denied` (non-terminal).

**Fixes:** D4. Transient 400/401 no longer triggers token clearing.

### Fix F5 — TTL cache for xAI OAuth runtime resolution
**File:** `hermes_cli/auth_xai.py:30-36, 387-460`

Module-level `_xai_runtime_cache` with `XAI_RUNTIME_CACHE_TTL_SECONDS = 30.0` and `use_cache` parameter.

**Fixes:** D5 (partially). Reduces auth store read traffic under concurrent gateway sessions.

### Pool sync-back fix
**File:** `agent/credential_pool.py:807, 821, 835`

Calls `_save_provider_state(..., set_active=False)` now work correctly (previously raised TypeError, silently swallowed).

**Fixes:** D2 (consequential). Pool-entry sync-back to auth store now works for nous, codex, xai-oauth.

---

## 2. Files Modified

| File | Changes |
|------|---------|
| `hermes_cli/auth.py` | F1: `set_active` parameter on `_save_provider_state()` |
| `hermes_cli/auth_xai.py` | F2: `set_active` passthrough; F3: double-checked locking; F4: OAuth error classification; F5: TTL cache |
| `agent/credential_pool.py` | No direct code change — existing `set_active=False` calls now work via F1 |
| `tests/conftest.py` | Added autouse fixture to clear `_xai_runtime_cache` between tests |

---

## 3. Files Created

| File | Tests | Status |
|------|-------|--------|
| `tests/auth/test_xai_oauth_refresh.py` | 14 (XAI-001–014) | ✅ All pass |
| `tests/agent/test_credential_pool_xai.py` | 10 (POOL-001–010) | ✅ All pass |
| `tests/hermes_cli/test_runtime_provider_xai.py` | 4 (RUNTIME-001–004) | ✅ All pass |

---

## 4. Files NOT Modified (Preserved)

- `run_agent.py` — context compression, trajectory, agent loop
- `agent/context_compressor.py` — context compression
- `agent/prompt_caching.py` — prompt caching (no mid-conversation changes)
- `agent/skill_commands.py` — skill slash commands
- `hermes_cli/model_switch.py` — model switching (P1.4 addressed by F1-F4)
- `gateway/run.py` — gateway runtime resolution (already handles AuthError fall-through)

---

## 5. Test Results

| Suite | Result |
|-------|--------|
| `tests/auth/test_xai_oauth_refresh.py` | 14/14 passed |
| `tests/agent/test_credential_pool_xai.py` | 10/10 passed |
| `tests/hermes_cli/test_runtime_provider_xai.py` | 4/4 passed |
| `tests/hermes_cli/test_xai_oauth.py` (regression) | 9/9 passed |
| `tests/agent/test_credential_pool.py` (regression) | 41/41 passed |
| `tests/run_agent/` + error_classifier | 1093 passed, 6 skipped |
| `tests/gateway/` | 2391 passed, 4 skipped |
| `tests/cron/` | 237 passed |
| Ruff check | Clean |

---

## 6. Rollback Plan

All changes are backward-compatible:
- F1: `set_active` defaults to `True` — existing callers unaffected
- F2: Only simplifies dead code; `set_active=True` behavior unchanged
- F3: Double-checked locking is strictly an optimization; original path preserved as fallback
- F4: Only reclassifies non-OAuth-spec 400/401 as non-terminal; terminal behavior unchanged for spec codes
- F5: Cache is additive; can be disabled by setting `use_cache=False`

If issues arise, all changes can be reverted by restoring original function bodies.