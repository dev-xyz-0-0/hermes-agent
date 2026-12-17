# xAI OAuth Credential Recovery — Test Plan

**Status:** Complete (P1 + P2 implementation finished, all tests passing)
**Coverage baseline:** Zero — no existing xAI tests (`grep` for "xai" in `tests/` returned no matches)

All P1 (28 tests) and P2 (19 tests) test suites pass with zero regressions.

---

## 1. Test Environment Constraints

- All tests use mocked credentials and mocked provider responses only
- No live network, no live credentials, no live refresh requests
- Tests use `tmp_path` for `HERMES_HOME` (per `tests/conftest.py` `_isolate_hermes_home` fixture)
- No two test terminals in parallel (per AGENTS.md)
- No `~/.hermes/` hardcoding in tests

---

## 2. New Test Files

### 2.1 `tests/auth/test_xai_oauth_refresh.py`

Unit tests for `hermes_cli/auth_xai.py` xAI OAuth functions.

| Test ID | Test Name | What It Verifies | Mocked Dependencies |
|---------|-----------|-----------------|---------------------|
| XAI-001 | `_read_xai_oauth_tokens` raises `xai_auth_missing_access_token` when access_token is missing | Error raised with code `xai_auth_missing_access_token`, `relogin=True` | Mocked auth store with tokens dict lacking access_token |
| XAI-002 | `_read_xai_oauth_tokens` raises `xai_auth_missing_refresh_token` when refresh_token is missing | Error raised with code `xai_auth_missing_refresh_token`, `relogin=True` | Mocked auth store with tokens dict lacking refresh_token |
| XAI-003 | `_save_xai_oauth_tokens(set_active=False)` does NOT change `active_provider` | `active_provider` remains unchanged after save with `set_active=False` | Mocked auth store, pre-set active_provider different from xai-oauth |
| XAI-004 | `_save_xai_oauth_tokens(set_active=True)` sets `active_provider` to xai-oauth | `active_provider` == "xai-oauth" after save | Mocked auth store |
| XAI-005 | `refresh_xai_oauth_pure` raises `xai_refresh_failed` on HTTP 400 | Code `xai_refresh_failed`, `relogin=True` | `httpx.Client.post` returns 400 |
| XAI-006 | `refresh_xai_oauth_pure` raises `xai_refresh_failed` on HTTP 401 | Code `xai_refresh_failed`, `relogin=True` | `httpx.Client.post` returns 401 |
| XAI-007 | `refresh_xai_oauth_pure` raises `xai_oauth_tier_denied` on HTTP 403, `relogin=False` | Code `xai_oauth_tier_denied`, `relogin=False` | `httpx.Client.post` returns 403 |
| XAI-008 | `refresh_xai_oauth_pure` returns new tokens on HTTP 200 | Returns dict with access_token, refresh_token, last_refresh | `httpx.Client.post` returns 200 with valid JSON payload |
| XAI-009 | `resolve_xai_oauth_runtime_credentials` refreshes when token is expiring | Calls refresh, saves tokens, returns api_key | Mocked `_read_xai_oauth_tokens` with expiring token, mocked `refresh_xai_oauth_pure` |
| XAI-010 | `resolve_xai_oauth_runtime_credentials` skips refresh when token not expiring | Does not call refresh | Mocked `_read_xai_oauth_tokens` with valid non-expiring token |
| XAI-011 | `_is_terminal_xai_oauth_refresh_error` returns True for `xai_refresh_failed` | Terminal classification | `AuthError` with code `xai_refresh_failed`, `relogin=True` |
| XAI-012 | `_is_terminal_xai_oauth_refresh_error` returns True for `xai_auth_missing_refresh_token` | Terminal classification | `AuthError` with code `xai_auth_missing_refresh_token`, `relogin=True` |
| XAI-013 | `_is_terminal_xai_oauth_refresh_error` returns False for `xai_oauth_tier_denied` | Non-terminal classification | `AuthError` with code `xai_oauth_tier_denied`, `relogin=False` |
| XAI-014 | `_is_terminal_xai_oauth_refresh_error` returns False for non-xai-oauth provider | Provider check | `AuthError` with code `xai_refresh_failed`, provider != "xai-oauth" |

### 2.2 `tests/agent/test_credential_pool_xai.py`

Pool-level tests for xAI OAuth credential refresh and invalidation.

| Test ID | Test Name | What It Verifies | Mocked Dependencies |
|---------|-----------|-----------------|---------------------|
| POOL-001 | `_refresh_entry` terminal failure sets `last_auth_error.reason == "credential_pool_refresh_failure"` | Reason field correctly set | Mocked `refresh_xai_oauth_pure` raising terminal `AuthError`, mocked auth store |
| POOL-002 | `_refresh_entry` terminal failure pops `access_token` and `refresh_token` from auth store | Tokens removed from auth.json | Mocked auth store, terminal refresh error |
| POOL-003 | `_refresh_entry` terminal failure removes `loopback_pkce` entries from pool | Pool entries cleaned up | Mocked pool with loopback_pkce entries, terminal refresh error |
| POOL-004 | `_refresh_entry` recovery path adopts rotated tokens from auth store | When another process rotated tokens, entry is updated | Mocked `_sync_xai_oauth_entry_from_auth_store` returning entry with different refresh_token |
| POOL-005 | `_refresh_entry` non-terminal error does NOT clear tokens | Transient error leaves tokens intact | Mocked `refresh_xai_oauth_pure` raising non-terminal error |
| POOL-006 | Concurrent refresh race: two threads, one succeeds, one gets 400 | Failure path adopts rotated tokens (recovery) | Two threads sharing temp auth store, mocked refresh (one 200, one 400) |
| POOL-007 | Concurrent refresh race: both get 400, tokens match | Both enter terminal path, only one clears (second sees rotated or matching) | Two threads, both mocked to return 400 |
| POOL-008 | `_sync_xai_oauth_entry_from_auth_store` adopts fresher tokens from auth store | Entry updated when auth store tokens differ | Mocked auth store with different tokens than entry |
| POOL-009 | `_sync_xai_oauth_entry_from_auth_store` skips manual entries | `manual:xai_pkce` entries not synced | Entry with source `manual:xai_pkce` |
| POOL-010 | `last_auth_error` contains `relogin_required: True` after terminal failure | Relogin flag set | Mocked terminal refresh error |

### 2.3 `tests/hermes_cli/test_runtime_provider_xai.py`

Tests for `resolve_runtime_provider()` with xai-oauth.

| Test ID | Test Name | What It Verifies | Mocked Dependencies |
|---------|-----------|-----------------|---------------------|
| RUNTIME-001 | xai-oauth runtime resolution returns credentials on success | Returns dict with provider, api_key, base_url | Mocked `resolve_xai_oauth_runtime_credentials` returning valid creds |
| RUNTIME-002 | xai-oauth runtime resolution raises `AuthError` when credentials missing | `AuthError` propagated | `resolve_xai_oauth_runtime_credentials` raising `AuthError` |
| RUNTIME-003 | xai-oauth auto-detected but credentials fail → fall through (requested="auto") | No exception, falls through to next provider | `requested="auto"`, `resolve_xai_oauth_runtime_credentials` raising `AuthError` |
| RUNTIME-004 | xai-oauth explicitly requested but credentials fail → exception re-raised | `AuthError` re-raised | `requested="xai-oauth"`, `resolve_xai_oauth_runtime_credentials` raising `AuthError` |

---

## 3. Concurrency Test Gaps (Addressed in P2)

All concurrency scenarios are now covered:

| Gap | Description | Test File | Status |
|-----|-------------|-----------|--------|
| CG-1 | Two processes sharing auth.json, both refreshing xAI OAuth simultaneously | `tests/agent/test_credential_pool_xai.py` (POOL-006, POOL-007) | ✅ Covered |
| CG-2 | Gateway + CLI accessing auth.json concurrently during xAI refresh | `tests/agent/test_credential_pool_xai_concurrency.py` (POOL-011–016) | ✅ Covered |
| CG-3 | Pool lock + auth store lock ordering deadlock | `tests/agent/test_credential_pool_xai_concurrency.py` (POOL-015) | ✅ Covered |
| CG-4 | `_save_xai_oauth_tokens` called concurrently from multiple threads | `tests/agent/test_credential_pool_xai_concurrency.py` (POOL-011) | ✅ Covered |

---

## 4. Test Execution

```bash
# Run xAI-specific tests
.venv/bin/python -m pytest tests/auth/test_xai_oauth_refresh.py tests/agent/test_credential_pool_xai.py tests/hermes_cli/test_runtime_provider_xai.py -v

# Run full suite (before P1 changes, to establish baseline)
.venv/bin/python -m pytest tests/ -q

# Run streaming/recovery classification tests (per AGENTS.md P0.1/P0.2)
.venv/bin/python -m pytest tests/run_agent/test_streaming.py -v
.venv/bin/python -m pytest tests/run_agent/ tests/agent/test_error_classifier.py -q
.venv/bin/python -m ruff check run_agent.py tests/run_agent/test_streaming.py
```

---

## 5. Expected Results

| Test Category | Expected Count | Expected Result |
|--------------|---------------|-----------------|
| XAI-001 through XAI-014 | 14 | All pass |
| XAI-015 through XAI-022 (cache safety) | 8 | ✅ All pass |
| POOL-011 through POOL-016 (concurrency) | 6 | ✅ All pass |
| RUNTIME-001 through RUNTIME-004 | 4 | ✅ All pass |
| RUNTIME-005 through RUNTIME-009 (model picker) | 5 | ✅ All pass |
| Existing suite (~3000 tests) | ~3000 | All pass (no regressions from P1/P2 changes) |

---

## 6. Pass/Fail Criteria

- **P1 implementation is complete when:** All new xAI tests pass, existing suite passes with no regressions, ruff check clean. ✅ Met
- **P2 implementation is complete when:** All cache safety, concurrency, and model picker tests pass, existing suite passes with no regressions, ruff check clean. ✅ Met
- **P0 is complete when:** Investigation documents are written and user approves proceeding to P1. ✅ Met

---

## 7. What Is NOT in Scope for P0

- No test execution (no code changes made during P0)
- No production code changes
- No gateway restart
- No live credential or network operations

Stop after P0 — awaiting approval for P1.