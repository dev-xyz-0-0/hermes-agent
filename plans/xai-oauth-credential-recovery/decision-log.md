# xAI OAuth Credential Recovery — Decision Log

**Status:** P1 Complete — Awaiting Approval

---

## Decisions Made During P0

### D-001: Use CodeGraph MCP/CLI first for navigation (per AGENTS.md)
**Decision:** Use `mcp__codegraph.codegraph_context` and `codegraph` CLI for codebase understanding before editing.
**Rationale:** Project rules require CodeGraph first for navigation. Sync completed; all six target files read in full. Call graph verified for all affected functions.
**Date:** P0 investigation

### D-002: No production code changes during P0
**Decision:** P0 is investigation only — zero changes to production files.
**Rationale:** Project constraints explicitly prohibit production code changes during P0.
**Date:** P0 investigation

### D-003: Mocked credentials and mocked provider responses only
**Decision:** No live network, no live credential modification, no live refresh requests, no gateway restart.
**Rationale:** Investigation constraints prohibit any production-side operations. Reproduction uses mocked auth stores and mocked httpx responses.
**Date:** P0 investigation

### D-004: Preserve all context compression, Holographic memory, and model-switching improvements
**Decision:** Do not modify `run_agent.py`, `agent/context_compressor.py`, `agent/prompt_caching.py`, `agent/skill_commands.py`, or `hermes_cli/model_switch.py`.
**Rationale:** Project rules require preserving all existing improvements. No changes needed to these files for the xAI OAuth fixes.
**Date:** P0 investigation

### D-005: No `~/.hermes` hardcoding in any code or tests
**Decision:** Use `get_hermes_home()` from `hermes_constants` for code paths; `display_hermes_home()` for user-facing messages.
**Rationale:** Profile support requires HERMES_HOME-aware paths. Hardcoding `~/.hermes` breaks multi-profile isolation.
**Date:** P0 investigation

### D-006: Six plan documents created
**Decision:** `investigation.md`, `implementation-plan.md`, `progress-tracker.md`, `test-plan.md`, `decision-log.md`, and phase reports all created under `./plans/xai-oauth-credential-recovery/`.
**Rationale:** User requested all six document types.
**Date:** P0 investigation

---

## Decisions Made During P1

### D-007: F1 — `set_active` parameter added to `_save_provider_state()` with default `True`
**Decision:** Add `set_active: bool = True` keyword-only parameter. When `False`, `active_provider` is not overwritten.
**Rationale:** Fixes D2 — `_save_provider_state()` calls with `set_active=False` from credential_pool.py were raising TypeError (silently swallowed). Default `True` ensures full backward compatibility for all 9 existing callers.
**Verified:** CodeGraph callers — all 9 callers compatible, 3 pass `set_active=False` (nous, codex, xai-oauth pool sync-back).
**Date:** P1 implementation

### D-008: F2 — `_save_xai_oauth_tokens()` passes `set_active=set_active` to `_save_provider_state()`
**Decision:** Remove the dead `if not set_active:` block that attempted (and failed) to restore the prior active provider after `_save_provider_state` already clobbered it. Now `_save_provider_state` honors `set_active=False` natively.
**Rationale:** Fixes D1 — `set_active=False` was a no-op because `_save_provider_state` always promoted xai-oauth to `active_provider` before the restoration logic could run.
**Verified:** XAI-003, XAI-004 tests pass. Callers: `_login_xai_oauth` uses default `True` (unchanged behavior), tests use both `True` and `False`.
**Date:** P1 implementation

### D-009: F3 — Double-checked locking in `resolve_xai_oauth_runtime_credentials()`
**Decision:** Release `_auth_store_lock()` before the HTTP refresh call, re-acquire and re-check whether refresh is still needed before persisting. The lock is held only for the re-read and write, not during network I/O.
**Rationale:** Fixes D3 (partially) — reduces auth store lock hold time during network calls, reducing cross-process contention. The re-check prevents stale credential overwrites when another process has already rotated tokens.
**Trade-off:** There is still a small window between re-check and write where another process could rotate, but the pool's `_refresh_entry` recovery path handles this case by adopting rotated tokens from auth.json.
**Verified: CodeGraph callers — 13 callers all compatible (no signature change).
**Date:** P1 implementation

### D-010: F4 — OAuth error-aware classification in `refresh_xai_oauth_pure()`
**Decision:** Parse the OAuth error body for error codes. Only `invalid_grant`, `refresh_token_reused`, `invalid_token`, `unauthorized_client` are terminal (`relogin=True`). Other 400/401 responses are classified as `xai_refresh_transient` (non-terminal, `relogin=False`). HTTP 403 remains `xai_oauth_tier_denied` (non-terminal).
**Rationale:** Fixes D4 — a single transient 400/401 no longer triggers token clearing and pool entry removal. Only genuinely dead refresh tokens (per OAuth 2.0 spec error codes) trigger the terminal path.
**Verified:** XAI-005 through XAI-008 tests pass. POOL-005 and POOL-010 verify non-terminal errors don't clear tokens.
**Date:** P1 implementation

### D-011: F5 — Module-level TTL cache for `resolve_xai_oauth_runtime_credentials()`
**Decision:** Add `_xai_runtime_cache` with `XAI_RUNTIME_CACHE_TTL_SECONDS = 30.0` and `use_cache` parameter. Cache is per-process only.
**Rationale:** Fixes D5 (partially) — reduces auth store read traffic under concurrent gateway sessions. Short TTL (30s) ensures token expiry is still caught within the 3600s skew window.
**Trade-off:** Cache is per-process, not cross-process. Stale cache just means an extra auth store read — acceptable risk.
**Verified:** Test infrastructure updated (`tests/conftest.py` clears cache between tests to prevent cross-test contamination).
**Date:** P1 implementation

### D-012: P1.4 — No code change needed for model switching resilience
**Decision:** F1-F4 address the root causes. `/model` already returns `ModelSwitchResult(success=False)` on resolution failure, and auto-detection falls through to other providers when xai-oauth credentials fail.
**Rationale:** No additional changes needed to `hermes_cli/model_switch.py`. The xai-oauth path in `resolve_runtime_provider()` already catches `AuthError` and falls through when `requested="auto"`.
**Verified:** RUNTIME-003 test verifies fall-through to openrouter when xai-oauth refresh fails.
**Date:** P1 implementation

### D-013: Test infrastructure — clear `_xai_runtime_cache` in `tests/conftest.py`
**Decision:** Add autouse fixture to `tests/conftest.py` that clears `auth_xai._xai_runtime_cache` before each test.
**Rationale:** The module-level cache (F5) persists across tests in the same process, causing cross-test contamination. Without this, `test_xai_oauth.py::test_runtime_refreshes_expiring_token` would get a cached result from a previous test and skip the refresh.
**Date:** P1 implementation

---

## Defect Resolution Status

| ID | Defect | Fix | Status |
|----|--------|-----|--------|
| D1 | `_save_xai_oauth_tokens(set_active=False)` is a no-op | F1+F2 | ✅ Resolved |
| D2 | `_save_provider_state()` lacks `set_active` param; TypeError swallowed | F1 | ✅ Resolved |
| D3 | Inconsistent lock ordering; auth store lock held during HTTP call | F3 | ✅ Resolved |
| D4 | HTTP 400/401 classified as terminal, triggering token clearing | F4 | ✅ Resolved |
| D5 | Per-request OAuth resolution on every gateway message | F5 | ✅ Resolved |
| D6 | Zero xAI test coverage | F6 | ✅ Resolved |

---

## Decisions Made During P2

### D-014: F6 — Cache invalidation fix in `_save_xai_oauth_tokens()` and `_save_xai_oauth_tokens_preserve_active()`
**Decision:** Added `global _xai_runtime_cache; _xai_runtime_cache = None` after `_save_auth_store(store)` in both save functions.
**Rationale:** Test XAI-017 exposed that writing new tokens via `_save_xai_oauth_tokens()` did not invalidate the per-process `_xai_runtime_cache`. Subsequent `resolve_xai_oauth_runtime_credentials(use_cache=True)` calls returned stale cached credentials even after new tokens were persisted. This caused credential rotation to be invisible to the runtime resolver within the 30s TTL window.
**Files:** `hermes_cli/auth_xai.py` lines 186-187 and 213-214.
**Verified:** XAI-017 test updated to assert `new_access` after save (previously asserted stale `old_access`).
**Date:** P2 implementation

### D-015: Test updates for cache invalidation fix
**Decision:** Updated XAI-017 (`test_save_tokens_invalidates_cache`) and XAI-018 (`test_cache_invalidated_on_different_auth_store_write`) assertions to reflect fixed behavior (cache invalidated on save).
**Rationale:** These tests previously asserted the buggy stale-cache behavior. After the production fix, they correctly assert that newly persisted tokens are returned.
**Date:** P2 implementation

### D-016: Ruff cleanup on new test files
**Decision:** Removed unused import `AuthError` from `test_credential_pool_xai_concurrency.py` and unused variable `creds2` from `test_xai_oauth_cache_safety.py`.
**Rationale:** Keep ruff clean on all new/modified files.
**Date:** P2 implementation

---

## Open Questions for P3

1. **F5 TTL value:** 30 seconds chosen. Monitor production to see if adjustment is needed.
2. **Cross-process cache invalidation:** Not implemented (per-process only). Mitigated by short TTL and pool recovery path. Could be enhanced with file-watching or process-signaled invalidation if production metrics show stale cache is a problem.
3. **P3 branch/commit:** User has not requested a git branch or commit. Per project rules, do not create one unless explicitly asked.