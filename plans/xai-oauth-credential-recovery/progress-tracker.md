# xAI OAuth Credential Recovery — Progress Tracker

**Status:** P2 Complete — Awaiting Approval for P3

---

## Phase Summary

| Phase | Name | Status | Start | End | Deliverables |
|-------|------|--------|-------|-----|-------------|
| P0 | Root Cause Investigation | ✅ Complete | — | — | investigation.md |
| P1 | Implementation | ✅ Complete | — | — | Code fixes F1-F5, test files |
| P2 | Regression Tests & Validation | ✅ Complete | — | — | Test results, ruff clean, P2 report |
| P3 | Review & Merge | ⏳ Pending | — | — | Approved PR |

---

## P0 — Root Cause Investigation (Complete)

### Completed
- [x] Created `./plans/xai-oauth-credential-recovery/` directory
- [x] Read all six target files in full
- [x] Confirmed zero existing xAI tests
- [x] Confirmed `last_auth_error.reason == "credential_pool_refresh_failure"` at credential_pool.py:1021
- [x] Confirmed `_save_xai_oauth_tokens(set_active=False)` is a no-op
- [x] Confirmed `_save_provider_state()` lacks `set_active` parameter
- [x] Confirmed inconsistent locking boundaries
- [x] Confirmed HTTP 400/401 classified as terminal
- [x] Confirmed `/model` can fail when provider credentials invalid
- [x] Confirmed P4 per-request OAuth resolution
- [x] Wrote `investigation.md` with root cause report and supporting evidence

### P0 Deliverables
- `investigation.md` — root cause report, supporting evidence (redacted), correlated defects, reproduction approach

---

## P1 — Implementation (Complete)

### Subtask Status
- [x] P1.1 — Fix credential persistence (F1, F2) — COMPLETE
- [x] P1.2 — Fix concurrent OAuth refresh (F3) — COMPLETE
- [x] P1.3 — Harden OAuth error classification (F4) — COMPLETE
- [x] P1.4 — Model switching resilience — COMPLETE (addressed by F1-F4, no additional changes needed)
- [x] Regression testing (F6 — 28 tests) — COMPLETE
- [x] Documentation and closure (P1 report) — COMPLETE

### Fix Status
- [x] F1: Add `set_active` parameter to `_save_provider_state()` (auth.py:690-703)
- [x] F2: Fix `_save_xai_oauth_tokens(set_active=False)` no-op (auth_xai.py:157-185)
- [x] F3: Double-checked locking in `resolve_xai_oauth_runtime_credentials()` (auth_xai.py:387-460)
- [x] F4: Distinguish transient vs terminal 400/401 in `refresh_xai_oauth_pure()` (auth_xai.py:310-384)
- [x] F5: Add TTL cache for xAI OAuth runtime resolution (auth_xai.py:30-36, 387-460)
- [x] Pool sync-back: `credential_pool.py` calls with `set_active=False` now work (lines 807, 821, 835)

### Test Files Created
- `tests/auth/test_xai_oauth_refresh.py` — 14 tests (XAI-001–014), all passing
- `tests/agent/test_credential_pool_xai.py` — 10 tests (POOL-001–010), all passing
- `tests/hermes_cli/test_runtime_provider_xai.py` — 4 tests (RUNTIME-001–004), all passing
- `tests/auth/test_xai_oauth_cache_safety.py` — 8 tests (XAI-015–022), all passing
- `tests/agent/test_credential_pool_xai_concurrency.py` — 6 tests (POOL-011–016), all passing
- `tests/hermes_cli/test_xai_oauth_model_picker.py` — 5 tests (RUNTIME-005–009), all passing

### Test Infrastructure
- `tests/conftest.py` — added autouse fixture to clear `_xai_runtime_cache` between tests

### Blocked On
- User approval to proceed to P3

---

## P2 — Regression Tests & Validation (Complete)

### Test Results
| Suite | Result |
|-------|--------|
| `tests/auth/test_xai_oauth_refresh.py` (XAI-001–014) | 14/14 passed |
| `tests/agent/test_credential_pool_xai.py` (POOL-001–010) | 10/10 passed |
| `tests/hermes_cli/test_runtime_provider_xai.py` (RUNTIME-001–004) | 4/4 passed |
| `tests/auth/test_xai_oauth_cache_safety.py` (XAI-015–022) | 8/8 passed |
| `tests/agent/test_credential_pool_xai_concurrency.py` (POOL-011–016) | 6/6 passed |
| `tests/hermes_cli/test_xai_oauth_model_picker.py` (RUNTIME-005–009) | 5/5 passed |
| `tests/hermes_cli/test_xai_oauth.py` (regression) | 9/9 passed |
| `tests/agent/test_credential_pool.py` (regression) | 41/41 passed |
| `tests/run_agent/` + `tests/agent/test_error_classifier.py` | 1093 passed, 6 skipped |
| `tests/gateway/` | 2391 passed, 4 skipped |
| `tests/cron/` | 237 passed |
| Ruff check on all changed/new files | Clean |

---

## P3 — Review & Merge (Pending)

### Planned
- [ ] Code review of all changes
- [ ] User approval for merge
- [ ] No git branch or commit (per constraints — user must explicitly request)

### Blocked On
- User approval

---

## Constraints Observed

- [x] No live credential modification
- [x] No live refresh requests
- [x] No gateway restart
- [x] Mocked credentials and mocked provider responses only
- [x] Context compression, Holographic memory, and model-switching improvements preserved
- [x] No `~/.hermes` hardcoding
- [x] No `simple_term_menu`
- [x] No `\033[K` in display code
- [x] CodeGraph synced and call graph verified

---

## Next Action

Awaiting user approval for P3 (Review & Merge). P2 is complete with all tests passing and ruff clean.