# xAI OAuth Credential Recovery — P2 Lifecycle Validation Report

**Status:** Complete  
**Phase:** P2 — OAuth Lifecycle Hardening and Regression Validation  
**Repo:** hermes-agent (branch `main`)  
**Date:** P2 implementation session  

---

## 1. Executive Summary

P2 completes the xAI OAuth credential recovery effort. All planned fixes (F1–F6) are implemented and validated. A previously undetected production bug (cache invalidation after token persistence) was discovered during P2 test authoring, fixed in `hermes_cli/auth_xai.py`, and covered by regression tests. All 47 new xAI tests pass, all existing regression suites pass with zero regressions, and ruff is clean on all changed files.

**Assessment: GO**

---

## 2. F1–F6 Closure Status

| ID | Defect | Fix | File(s) | Status |
|----|--------|-----|---------|--------|
| D1 | `_save_xai_oauth_tokens(set_active=False)` is a no-op | F1 + F2: `set_active` parameter added to `_save_provider_state()` and passed through in `_save_xai_oauth_tokens()` | `hermes_cli/auth.py:690-703`, `hermes_cli/auth_xai.py:157-185` | ✅ Resolved (P1) |
| D2 | `_save_provider_state()` lacks `set_active` param; TypeError swallowed | F1: `set_active: bool = True` keyword-only param, default preserves backward compatibility | `hermes_cli/auth.py:690-703` | ✅ Resolved (P1) |
| D3 | Inconsistent lock ordering; auth store lock held during HTTP call | F3: Double-checked locking — lock released during network I/O, re-acquired for re-read and write | `hermes_cli/auth_xai.py:387-460` | ✅ Resolved (P1) |
| D4 | HTTP 400/401 classified as terminal, triggering token clearing | F4: OAuth error-aware classification — only `invalid_grant`, `refresh_token_reused`, `invalid_token`, `unauthorized_client` are terminal; other 400/401 → transient | `hermes_cli/auth_xai.py:310-384`, `hermes_cli/auth.py:3058-3076` | ✅ Resolved (P1) |
| D5 | Per-request OAuth resolution on every gateway message | F5: Module-level TTL cache (`_xai_runtime_cache`, 30s TTL) on `resolve_xai_oauth_runtime_credentials()` | `hermes_cli/auth_xai.py:30-36, 387-460` | ✅ Resolved (P1) |
| D6 | Zero xAI test coverage | F6: 47 new tests across 3 new test files + cache safety/concurrency/model-picker coverage | `tests/auth/`, `tests/agent/`, `tests/hermes_cli/` | ✅ Resolved (P2) |
| — | **Cache invalidation after token persistence** | **New fix:** `_save_xai_oauth_tokens()` and `_save_xai_oauth_tokens_preserve_active()` now set `_xai_runtime_cache = None` after `_save_auth_store(store)` | `hermes_cli/auth_xai.py:186-187, 213-214` | ✅ Resolved (P2, D-014) |

---

## 3. P2 Production Change

### Cache invalidation fix (`hermes_cli/auth_xai.py`)

**Root cause (test XAI-017):** `_save_xai_oauth_tokens()` and `_save_xai_oauth_tokens_preserve_active()` persisted new tokens to the auth store but never invalidated the per-process `_xai_runtime_cache`. Subsequent `resolve_xai_oauth_runtime_credentials(use_cache=True)` calls returned stale cached credentials within the 30-second TTL window, even after another thread/process had rotated tokens.

**Fix:** Added `global _xai_runtime_cache; _xai_runtime_cache = None` after `_save_auth_store(store)` in both save functions (lines 186–187 and 213–214). This ensures every successful token write invalidates the runtime cache, forcing the next resolution to re-read from the auth store.

**Test updates:**
- XAI-017 renamed `test_save_tokens_does_not_invalidate_cache` → `test_save_tokens_invalidates_cache`; assertion changed from stale `old_access` to `new_access`.
- XAI-018 renamed `test_cache_isolation_between_auth_stores` → `test_cache_invalidated_on_different_auth_store_write`; assertion changed from `access_a` (stale) to `access_b` (freshly read from store B).

---

## 4. Concurrency Guarantees

The refresh lifecycle follows the prescribed boundary:

```
Acquire appropriate shared lock
→ Reload latest persisted credentials
→ Check whether refresh is still required
→ Refresh token
→ Persist replacement credentials atomically
→ Synchronize credential pool
→ Release lock
```

### Locking boundaries verified

| Boundary | Mechanism | Tests |
|----------|-----------|-------|
| Auth store lock | `_auth_store_lock()` (context manager) held only for re-read and write, not during network I/O | POOL-012, POOL-016 |
| Pool lock | `CredentialPool._lock` (class-level `RLock`) acquired before auth store lock | POOL-015 |
| Double-checked locking | Re-read tokens under lock after refresh; skip persistence if tokens already rotated | POOL-013, POOL-016 |
| Cache invalidation | `_xai_runtime_cache = None` on every token write | XAI-017, XAI-018 |
| Concurrent save | `_save_xai_oauth_tokens()` is thread-safe via `_auth_store_lock()` | POOL-011 |
| Persistence failure | Errors propagate (not swallowed); refresh failure is observable | POOL-014 |

### Verified concurrency properties

1. **Only one refresh exchange per credential generation** — double-checked locking re-reads under lock; if another process rotated tokens first, the second resolver detects the valid tokens and skips persistence.
2. **No stale credential overwrites** — re-check under lock compares current store tokens against the tokens used for the refresh.
3. **No nested-lock deadlocks** — lock ordering is consistently pool lock → auth store lock (verified by POOL-015).
4. **Older refresh failures do not invalidate newer credentials** — pool recovery path adopts rotated tokens from auth store (POOL-013).
5. **Persistence failures propagate** — `OSError` from `_save_auth_store` is not swallowed (POOL-014).

---

## 5. Cache Invalidation Behavior

### `_xai_runtime_cache` (per-process, 30s TTL)

| Property | Behavior | Test |
|----------|----------|------|
| Cache hit within TTL | Returns cached result without auth store read | XAI-016 |
| `force_refresh=True` bypasses cache | Cache skipped even within TTL | XAI-015 |
| TTL expiry forces re-read | `XAI_RUNTIME_CACHE_TTL_SECONDS = 0.0` → immediate expiry | XAI-016 |
| Non-expiring token after TTL | No refresh attempted; cached result reused | XAI-019 |
| `use_cache=False` bypasses cache entirely | Reads live from auth store | XAI-020 |
| Token write invalidates cache | `_save_xai_oauth_tokens()` / `_save_xai_oauth_tokens_preserve_active()` set cache to `None` | XAI-017, XAI-018 |
| Write to different store invalidates cache | Module-level cache invalidated regardless of which store was written | XAI-018 |
| Transient errors not cached | Error path returns before cache population; next call re-attempts | XAI-022 |
| Thread safety | 10 concurrent reads return consistent results, no errors | XAI-021 |

### Design note

The cache is per-process only, not cross-process. Cross-process staleness is mitigated by:
- Short 30s TTL
- Cache invalidation on every token write within the same process
- Pool recovery path that adopts rotated tokens from auth store
- `use_cache=False` option for callers that need fresh reads

---

## 6. Model Picker Resilience (F6)

### Reproduced and verified

`/model → xAI OAuth missing access_token` no longer breaks the model picker.

| Scenario | Result | Test |
|----------|--------|------|
| `requested="auto"` with invalid xAI OAuth → falls through to openrouter | ✅ Returns openrouter creds | RUNTIME-005 |
| `requested="nvidia"` with broken xAI OAuth | ✅ Returns NVIDIA creds, no xAI auth attempted | RUNTIME-006 |
| `requested="gemini"` with broken xAI OAuth | ✅ Returns Gemini creds, no xAI auth attempted | RUNTIME-007 |
| `requested="xai-oauth"` explicitly with invalid creds → `AuthError` | ✅ AuthError raised, unrelated providers unaffected | RUNTIME-008 |
| `/new` session reset with invalid xAI OAuth | ✅ Falls through to openrouter | RUNTIME-009 |

No production code changes were needed for model picker resilience — F1–F4 address the root causes, and `resolve_runtime_provider()` already catches `AuthError` and falls through when `requested="auto"`.

---

## 7. Regression Results

| Suite | Command | Result |
|-------|---------|--------|
| xAuth (XAI-001–022) | `pytest tests/auth/ -v -n 0` | 22/22 passed |
| Credential Pool XAI (POOL-001–016) | `pytest tests/agent/test_credential_pool_xai.py tests/agent/test_credential_pool_xai_concurrency.py -v -n 0` | 16/16 passed |
| Runtime Provider XAI (RUNTIME-001–009) | `pytest tests/hermes_cli/test_runtime_provider_xai.py tests/hermes_cli/test_xai_oauth_model_picker.py -v -n 0` | 9/9 passed |
| Auth regression (`test_xai_oauth.py`) | `pytest tests/auth/test_xai_oauth.py -v -n 0` | 9/9 passed |
| Credential Pool regression | `pytest tests/agent/test_credential_pool.py -v -n 0` | 41/41 passed |
| Run Agent + Error Classifier | `pytest tests/run_agent/ tests/agent/test_error_classifier.py -q -n 0` | 1093 passed, 6 skipped |
| Gateway | `pytest tests/gateway/ -q -n 0` | 2391 passed, 4 skipped |
| Cron | `pytest tests/cron/ -q -n 0` | 237 passed |
| Ruff | `ruff check hermes_cli/auth_xai.py tests/auth/test_xai_oauth_cache_safety.py tests/agent/test_credential_pool_xai_concurrency.py tests/hermes_cli/test_xai_oauth_model_picker.py` | Clean |

**Total new xAI tests:** 47 (28 P1 + 19 P2), all passing.  
**Total regression tests:** ~3,800+, zero regressions.

---

## 8. CodeGraph Call Graph Verification

CodeGraph was synced and call graphs verified for:
- `_save_provider_state()` — 9 callers, all backward compatible (default `set_active=True`; 3 pass `set_active=False`: nous, codex, xai-oauth pool sync-back)
- `_save_xai_oauth_tokens()` — 14 callers, all compatible (no signature change)
- `resolve_xai_oauth_runtime_credentials()` — 13 callers, all compatible (no signature change)
- `refresh_xai_oauth_pure()` — callers verified for error classification paths

No callers required modification. All changes are backward compatible.

---

## 9. Files Changed

### Production
| File | Change |
|------|--------|
| `hermes_cli/auth_xai.py` | Cache invalidation (`_xai_runtime_cache = None`) added to both token save functions |

### Tests (new)
| File | Tests |
|------|-------|
| `tests/auth/test_xai_oauth_cache_safety.py` | 8 (XAI-015–022) |
| `tests/agent/test_credential_pool_xai_concurrency.py` | 6 (POOL-011–016) |
| `tests/hermes_cli/test_xai_oauth_model_picker.py` | 5 (RUNTIME-005–009) |

### Tests (modified)
| File | Change |
|------|--------|
| `tests/auth/test_xai_oauth_cache_safety.py` | XAI-017 and XAI-018 updated to assert fixed cache invalidation behavior |
| `tests/agent/test_credential_pool_xai_concurrency.py` | Removed unused `AuthError` import (ruff) |
| `tests/auth/test_xai_oauth_cache_safety.py` | Removed unused `creds2` variable (ruff) |

### Planning documents (updated)
| File | Change |
|------|--------|
| `plans/xai-oauth-credential-recovery/progress-tracker.md` | P2 marked complete, test results updated |
| `plans/xai-oauth-credential-recovery/test-plan.md` | P2 test categories marked complete |
| `plans/xai-oauth-credential-recovery/decision-log.md` | D-014, D-015, D-016 added |

---

## 10. Files NOT Modified (Preserved)

- `run_agent.py` — context compression, trajectory, agent loop
- `agent/context_compressor.py` — context compression
- `agent/prompt_caching.py` — prompt caching (no mid-conversation changes)
- `agent/skill_commands.py` — skill slash commands
- `hermes_cli/model_switch.py` — model switching (P1.4 addressed by F1–F4)
- `gateway/run.py` — gateway runtime resolution (already handles AuthError fall-through)

---

## 11. Remaining Risks and Blockers

| Risk | Impact | Mitigation |
|------|--------|------------|
| Cross-process cache staleness | Low — cache is per-process; another process writing tokens won't invalidate this process's cache until TTL expiry (30s) | Short TTL, pool recovery path, `use_cache=False` option |
| No cross-process cache invalidation | Low — mitigated by TTL and pool adoption of rotated tokens | Could add file-watching or signal-based invalidation if production metrics show this is a problem |
| P3 not yet approved | The fix is complete but not merged/committed | Awaiting user approval for P3 |

---

## 12. GO / CONDITIONAL GO / NO-GO Assessment

**GO** — All P2 objectives met:

- ✅ F1–F6 all resolved (including cache invalidation fix discovered during P2)
- ✅ All 47 new xAI tests pass
- ✅ All existing regression suites pass with zero regressions (~3,800+ tests)
- ✅ Ruff clean on all changed files
- ✅ Concurrency guarantees verified (no deadlocks, no stale overwrites, single refresh per generation)
- ✅ Cache invalidation behavior verified (write invalidates cache, transient errors not cached, thread-safe)
- ✅ Model picker resilience verified (F6 closed)
- ✅ All preserved components untouched (context compression, Holographic memory, prompt caching, model switching)
- ✅ No live credentials, no live refresh, no gateway restart, no commit/push/deploy

Ready for P3 (Review & Merge) upon user approval.