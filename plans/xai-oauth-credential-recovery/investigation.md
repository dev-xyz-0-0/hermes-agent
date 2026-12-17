# xAI OAuth Credential Invalidation — P0 Root Cause Investigation

**Status:** P0 Complete — Awaiting Approval
**Error:** `xAI OAuth state is missing access_token` (code: `xai_auth_missing_access_token`, `relogin=True`)
**Location raised:** `hermes_cli/auth_xai.py:136` in `_read_xai_oauth_tokens()`
**Investigation scope:** P0 — root cause only, no production code changes, mocked credentials/responses only

---

## 1. Executive Summary

The recurring production error `xAI OAuth state is missing access_token` is raised when `_read_xai_oauth_tokens()` finds an xai-oauth provider state in `auth.json` but the `tokens` dict lacks an `access_token`. The `access_token` is removed from `auth.json` by the terminal-error clearing block in `agent/credential_pool.py` (lines 1004-1026), which fires when a credential-pool refresh fails with a terminal xAI OAuth error and the stored refresh token matches the in-memory entry's refresh token (i.e., no other process rotated the token in the meantime).

This is by-design behavior when a refresh token is genuinely dead (revoked, invalid_grant, etc.). The "recurring" nature of the production error points to contributing defects that make premature or repeated invalidation more likely:

1. `_save_xai_oauth_tokens()` `set_active=False` is a no-op (admitted in code comments at L176-181) — `_save_provider_state()` always promotes the provider to `active_provider`, so refresh/status-side save operations can clobber the active provider selection.
2. `_save_provider_state()` (auth.py:696-702) does not accept a `set_active` parameter, yet `credential_pool.py` calls it with `set_active=False` at lines 807, 821, 835 — those calls raise `TypeError` (silently caught by the try/except at L840-842), meaning pool-entry sync-back to the auth store is broken for xai-oauth (and nous/codex).
3. No consistent locking boundary between the pool's `threading.Lock()` (`self._lock`) and the cross-process `_auth_store_lock()` (fcntl file lock). `resolve_xai_oauth_runtime_credentials()` holds the auth store lock during the HTTP refresh call (auth_xai.py:371-394), while the pool's `_refresh_entry()` acquires the pool lock then the auth store lock — lock ordering is inconsistent across gateway/CLI/cron.
4. HTTP 400/401 from the xAI token endpoint is classified as terminal (`xai_refresh_failed`, `relogin=True`) at `refresh_xai_oauth_pure()` (auth_xai.py:330-337) and confirmed terminal by `_is_terminal_xai_oauth_refresh_error()` (auth.py:3044-3061). A single transient 400/401 triggers token clearing and pool entry removal.
5. Zero existing test coverage for xAI OAuth (`grep` for "xai" in `tests/` returned no matches).
6. P4 per-request OAuth runtime resolution (`resolve_xai_oauth_runtime_credentials()` called on every gateway message via `runtime_provider.py:724-740`) multiplies refresh contention under load.

---

## 2. Evidence (Redacted Metadata Only)

### 2.1 Error Raising Site

**File:** `hermes_cli/auth_xai.py:132-138`

```python
access = _clean(tokens.get("access_token"))
refresh = _clean(tokens.get("refresh_token"))
if not access:
    raise _xai_err("xAI OAuth state is missing access_token.", "xai_auth_missing_access_token", relogin=True)
if not refresh:
    raise _xai_err("xAI OAuth state is missing refresh_token.", "xai_auth_missing_refresh_token", relogin=True)
```

Preconditions for this error:
- `auth.json` contains a `providers["xai-oauth"]` entry (state is a dict)
- `state["tokens"]` exists and is a dict
- `state["tokens"]["access_token"]` is missing, empty, or None

### 2.2 Token Clearing Path (Root Cause)

**File:** `agent/credential_pool.py:977-1038`

When a pool refresh fails with a terminal xAI OAuth error:
1. Re-sync from `auth.json` via `_sync_xai_oauth_entry_from_auth_store()` (L978)
2. If the re-synced refresh token differs from the entry's → adopt the fresher tokens (recovery path, L979-994)
3. If the refresh tokens match AND `_is_terminal_xai_oauth_refresh_error(exc)` is true (L1000):
   - Under `_auth_store_lock()`, load `auth.json`, pop `access_token` and `refresh_token` from `tokens` (L1014-1015)
   - Write `last_auth_error` with `"reason": "credential_pool_refresh_failure"` (L1017-1024)
   - Remove all `loopback_pkce` entries from the in-memory pool (L1031-1034)
   - If the cleared entry was current, set `_current_id = None` (L1035-1036)

This is the direct mechanism that removes `access_token` from `auth.json`, causing the next `_read_xai_oauth_tokens()` call to raise `xai_auth_missing_access_token`.

### 2.3 `last_auth_error.reason` = `credential_pool_refresh_failure`

**File:** `agent/credential_pool.py:1021`

```python
state["last_auth_error"] = {
    "provider": "xai-oauth",
    "code": getattr(exc, "code", "unknown"),
    "message": str(exc),
    "reason": "credential_pool_refresh_failure",
    "relogin_required": True,
    "at": datetime.now(timezone.utc).isoformat(),
}
```

**Finding:** Yes — `last_auth_error.reason` is set to `"credential_pool_refresh_failure"` exactly as suspected. This is written inside the terminal-clear block at L1017-1024. This field can be inspected (redacted) to confirm whether a given invalidation event followed this path.

### 2.4 `_save_xai_oauth_tokens` `set_active=False` Is Broken

**File:** `hermes_cli/auth_xai.py:148-182`

`_save_provider_state()` (auth.py:696-702) unconditionally sets `auth_store["active_provider"] = provider_id`. It has no `set_active` parameter.

In `_save_xai_oauth_tokens()`:
```python
_save_provider_state(store, "xai-oauth", previous)   # always promotes xai-oauth to active
if not set_active:
    old_active = store.get("active_provider")          # already overwritten — too late
    # comment at L177-181 admits this is impossible to fix here
```

The comment at L177-181 acknowledges `set_active=False` cannot work because `_save_provider_state` already mutated `active_provider`. Callers that need non-activation (e.g., refresh/status-side saves) are directed to "direct store mutation below," which is what `_save_xai_oauth_tokens_preserve_active()` does (L185-205) — it bypasses `_save_provider_state` entirely and directly manipulates `providers["xai-oauth"]`, leaving `active_provider` untouched.

**Impact:** When `_save_xai_oauth_tokens(set_active=False)` is used (intended to preserve the active provider), the active provider is still clobbered to `xai-oauth`. This can cause `resolve_provider()` (auth.py:885-892) to see `xai-oauth` as active and attempt OAuth resolution on every auto-detection, even when the user intended a different provider.

### 2.5 Pool Sync-Back to Auth Store Is Broken (TypeError Swallowed)

**File:** `agent/credential_pool.py:823-835` (inside `_sync_pool_entry_back_to_auth_store`)

```python
elif self.provider == "xai-oauth":
    ...
    _save_provider_state(auth_store, "xai-oauth", state, set_active=False)  # TypeError!
```

`_save_provider_state()` accepts exactly 3 positional args (`auth_store`, `provider_id`, `state`). Passing `set_active=False` raises `TypeError`, caught by the try/except at L840-842. The pool entry is never written back to `auth.json` for xai-oauth. Same defect affects nous (L807) and openai-codex (L821).

### 2.6 Locking Boundaries — Inconsistent

| Code Path | Locks Acquired | Order |
|-----------|---------------|-------|
| `resolve_xai_oauth_runtime_credentials()` (auth_xai.py:371-394) | `_auth_store_lock()` → HTTP POST (outside lock after re-read) | Auth store lock held during refresh decision; HTTP call is inside the `with` block at L371-394 |
| `_refresh_entry()` → `_sync_xai_oauth_entry_from_auth_store()` (credential_pool.py:643-644) | Pool `self._lock` (held from caller) → `_auth_store_lock()` | Pool lock → auth store lock |
| `write_credential_pool()` (auth.py:719) | `_auth_store_lock()` only | Auth store lock |
| `_sync_pool_entry_back_to_auth_store()` (credential_pool.py:784) | Pool `self._lock` (held from caller) → `_auth_store_lock()` | Pool lock → auth store lock |

**Finding:** No consistent lock ordering. `resolve_xai_oauth_runtime_credentials()` acquires the auth store lock without the pool lock; the pool path acquires the pool lock then the auth store lock. Cross-process coordination relies solely on the fcntl file lock in `_auth_store_lock()`. The reentrant per-thread depth counter only protects within a single thread.

### 2.7 HTTP 400/401 Terminal Classification

**File:** `hermes_cli/auth_xai.py:330-337`

```python
if response.status_code != 200:
    relogin = response.status_code in {400, 401}
    code = "xai_oauth_tier_denied" if response.status_code == 403 else "xai_refresh_failed"
    raise _xai_err(f"xAI token refresh failed (HTTP {response.status_code}).", code, relogin=relogin)
```

**File:** `hermes_cli/auth.py:3044-3061`

```python
def _is_terminal_xai_oauth_refresh_error(exc):
    return (
        isinstance(exc, AuthError)
        and exc.provider == "xai-oauth"
        and exc.code in {"xai_refresh_failed", "xai_auth_missing_refresh_token"}
        and bool(exc.relogin_required)
    )
```

**Finding:** HTTP 400 and 401 both produce `xai_refresh_failed` with `relogin=True`, classified as terminal. HTTP 403 produces `xai_oauth_tier_denied` with `relogin=False` (not terminal). A single 400/401 triggers the full token-clearing cascade. Transient 400s (e.g., malformed request, temporary gateway issue) are indistinguishable from dead refresh tokens.

### 2.8 Concurrent Refresh: Gateway / CLI / Cron

- **Gateway:** `gateway/run.py` `_run_agent()` (L7948-7952) calls `_resolve_session_agent_runtime()` → `resolve_runtime_provider()` → for xai-oauth, `resolve_xai_oauth_runtime_credentials()` (runtime_provider.py:724-740). Runs in a thread pool. Cron ticker runs in the same process (`_start_cron_ticker`, L8853).
- **CLI:** `run_agent.py` `AIAgent.run_conversation()` resolves runtime provider per conversation. CLI and gateway are separate processes sharing `auth.json` via fcntl locks.
- **Cron:** `cron/` scheduler runs in the gateway process (same process, different thread) or as a standalone `hermes cron daemon` process (separate process).

**Concurrency hazard:** Two processes (e.g., gateway + CLI, or gateway + cron daemon) can both read the same refresh token, both attempt refresh, one succeeds and rotates the token, the other gets 400 (`refresh_token_reused`). The failure path re-syncs and adopts (L978-994), which handles this case. However, if both fail simultaneously (e.g., both get 400 because the token was consumed by a third process), both may enter the terminal-clear block. The check at L1013 (`store_refresh == entry_refresh`) prevents clearing if another process already rotated, but there is a window between the re-sync read and the clear write where another process could rotate.

### 2.9 `/model` Failure with Invalid Credentials

**File:** `hermes_cli/model_switch.py:596-620`

```python
if provider_changed or explicit_provider:
    try:
        runtime = resolve_runtime_provider(requested=target_provider)
        ...
    except Exception as e:
        return ModelSwitchResult(success=False, ..., error_message=f"Could not resolve credentials for provider '{provider_label}': {e}")
else:
    try:
        runtime = resolve_runtime_provider(requested=current_provider)
        ...
    except Exception:
        pass   # silently ignores failure
```

**Finding:** When switching providers (`provider_changed=True`), a credentials resolution failure returns a hard error — `/model` fails. When staying on the same provider, the failure is silently ignored and stale credentials are used. For xai-oauth specifically, `resolve_runtime_provider()` → `resolve_xai_oauth_runtime_credentials()` can raise `AuthError` when tokens are missing/invalid, causing `/model` to fail with the exact error message under investigation.

**File:** `gateway/run.py:7948-7971`

In the gateway, runtime resolution failure returns:
```python
{"final_response": f"⚠️ Provider authentication failed: {format_auth_error(exc)}", ...}
```
The session goes silent until the user re-authenticates or switches provider.

### 2.10 P4 Per-Request OAuth Runtime Resolution

**File:** `hermes_cli/runtime_provider.py:724-740`

```python
if provider == "xai-oauth":
    try:
        creds = resolve_xai_oauth_runtime_credentials()
        ...
    except AuthError:
        if requested_provider != "auto":
            raise
        logger.info("Auto-detected xAI OAuth provider but credentials failed; falling through.")
```

**Finding:** `resolve_xai_oauth_runtime_credentials()` is called on every gateway message for xai-oauth (not just on token expiry — it checks expiry internally and only refreshes if needed, but the function entry and read happen every time). This means every message under xai-oauth hits the auth store. Under concurrent gateway sessions, this multiplies refresh contention and increases the probability of the single-use refresh token race.

---

## 3. Correlated Defects (Candidate Root Causes)

| # | Defect | File:Line | Effect |
|---|--------|-----------|--------|
| D1 | `_save_xai_oauth_tokens(set_active=False)` is a no-op | auth_xai.py:176-181 | Active provider clobbered to xai-oauth during non-activation saves |
| D2 | `_save_provider_state()` lacks `set_active` param; calls with it raise TypeError | auth.py:696-702; credential_pool.py:807,821,835 | Pool-entry sync-back to auth store silently fails for xai-oauth |
| D3 | Inconsistent lock ordering: pool lock → auth store lock vs auth store lock only | credential_pool.py:643, 784; auth_xai.py:371 | Potential cross-process refresh races, no consistent boundary |
| D4 | HTTP 400/401 classified as terminal, triggering token clearing | auth_xai.py:330-337; auth.py:3044-3061 | Transient errors cause premature token invalidation |
| D5 | Per-request OAuth resolution on every gateway message | runtime_provider.py:724-740 | Amplifies refresh contention under load |
| D6 | Zero xAI test coverage | tests/ (grep: no matches) | No regression safety net |

---

## 4. Reproduction Approach (Mocked Only)

No live network, no live credentials, no production code changes.

1. **Mock `auth.json` store** with redacted xai-oauth tokens (access_token = "redacted_access_...", refresh_token = "redacted_refresh_...").
2. **Mock `refresh_xai_oauth_pure()`** to return HTTP 400 from the token endpoint (simulating `refresh_token_reused` or invalid_grant).
3. **Call `_refresh_entry()`** on an xai-oauth pool entry and verify:
   - `last_auth_error.reason == "credential_pool_refresh_failure"` is set
   - `access_token` and `refresh_token` are popped from `auth.json`
   - `_read_xai_oauth_tokens()` subsequently raises `xai_auth_missing_access_token`
4. **Mock concurrent access** with two threads/processes sharing a temp auth store:
   - Both read the same refresh token
   - One succeeds (writes rotated tokens), the other gets 400
   - Verify the failure path adopts rotated tokens (recovery) vs. incorrectly clears
5. **Verify `_save_xai_oauth_tokens(set_active=False)`** still promotes xai-oauth to `active_provider`.

---

## 5. What Was Preserved

All existing improvements are untouched by this investigation:
- Context compression logic and trajectory saving
- Holographic memory plugins and mutation tracking
- Model-switching flow and `ModelSwitchResult`
- Prompt caching invariants (no mid-conversation toolset or context changes)

---

## 6. P1 Implementation Results (Complete)

All defects D1-D6 resolved via fixes F1-F5:

- **F1:** `_save_provider_state()` accepts `set_active` parameter (auth.py:690-703)
- **F2:** `_save_xai_oauth_tokens()` honors `set_active=False` (auth_xai.py:157-185)
- **F3:** Double-checked locking in `resolve_xai_oauth_runtime_credentials()` (auth_xai.py:387-460)
- **F4:** OAuth error-aware classification in `refresh_xai_oauth_pure()` (auth_xai.py:310-384)
- **F5:** TTL cache for xAI OAuth runtime resolution (auth_xai.py:30-36, 387-460)
- **Pool sync-back:** `credential_pool.py` calls with `set_active=False` now work (lines 807, 821, 835)

### Test Results (28/28 passing)
| Test File | Test IDs | Count |
|-----------|----------|-------|
| `tests/auth/test_xai_oauth_refresh.py` | XAI-001–014 | 14 |
| `tests/agent/test_credential_pool_xai.py` | POOL-001–010 | 10 |
| `tests/hermes_cli/test_runtime_provider_xai.py` | RUNTIME-001–004 | 4 |

### Regression Suites (no regressions)
| Suite | Result |
|-------|--------|
| `tests/auth/` | 24/24 passed |
| `tests/hermes_cli/test_xai_oauth.py` | 9/9 passed |
| `tests/agent/test_credential_pool.py` | 41/41 passed |
| `tests/run_agent/` + error_classifier | 1093 passed, 6 skipped |
| `tests/gateway/` | 2391 passed, 4 skipped |
| `tests/cron/` | 237 passed |
| Ruff check | Clean |

See `reports/P1-oauth-credential-recovery.md` for the full P1 closure report.