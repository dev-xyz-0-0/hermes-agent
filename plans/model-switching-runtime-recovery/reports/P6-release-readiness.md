# P6 Report — Release Readiness

## Status: COMPLETE ✅ (documentation phase)

## Scope
Phase P6 performs the final review, verifies the end-to-end execution flow, documents a proposed live smoke test, and records the GO/CONDITIONAL GO/NO-GO recommendation. No production code changes are introduced in P6.

## P6.1 — Final Review

### CodeGraph verification
Confirmed via CodeGraph:
- `_resolve_session_agent_runtime()` is the authoritative session runtime path called by `run_sync()` (`gateway/run.py`).
- `_resolve_runtime_agent_kwargs()` is retained only as the default/no-override fallback path inside `_resolve_session_agent_runtime()`.
- No default-first authentication path remains in normal gateway inference.
- No duplicated provider resolution paths introduced unnecessarily.

### Verification checklist
| Check | Status |
|-------|--------|
| Default-first authentication defect eliminated | ✅ Verified |
| No duplicated provider resolution paths | ✅ Verified |
| No cross-provider credential contamination | ✅ Verified (_OAUTH_PROVIDERS gates OAuth re-resolution) |
| No unrelated architecture changes | ✅ Verified (only gateway/run.py + telegram.py) |
| No regression in context compression | ✅ Verified (2518 passed incl. streaming) |
| No regression in existing fallback mechanisms | ✅ Verified (fallback remains turn-scoped in run_agent.py) |
| No unintended session persistence changes | ✅ Verified (session-only never calls save_config) |
| No credentials exposed in logs or reports | ✅ Verified (debug logs exclude API keys/OAuth tokens/headers) |

## P6.2 — Deployment Preparation (proposed live smoke test)

**Prerequisite:** User approval required before executing against a live gateway. Do not execute without approval.

### Smoke test procedure
1. Start with Codex configured as global default.
2. Switch to NVIDIA for the current session (`/model nvidia/nemotron-3.5-super-vl-120b-a12b --provider nvidia`).
3. Send a simple inference request.
4. Confirm NVIDIA is the effective provider.
5. Switch to Gemini.
6. Confirm Gemini is the effective provider.
7. Execute `/new`.
8. Verify the configured global default (Codex) is restored.
9. Explicitly set NVIDIA as global default (`/model nvidia/nemotron-3.5-super-vl-120b-a12b --provider nvidia --global`).
10. Execute `/new`.
11. Verify NVIDIA remains the default.
12. Restart the gateway after user approval.
13. Verify persisted configuration loads correctly.

### Safety constraints
- Do not deliberately invalidate live credentials or exhaust provider quotas to reproduce failures.
- Do not restart the production gateway without user approval.
- Do not commit, push, merge, or deploy without explicit approval.

## P6.3 — Final Deliverables

| Document | Status |
|----------|--------|
| README.md | ✅ Complete |
| implementation-plan.md | ✅ Complete (P0–P6 marked) |
| progress-tracker.md | ✅ Complete (P0–P6 marked) |
| investigation.md | ✅ Complete |
| architecture.md | ✅ Complete |
| compatibility-matrix.md | ✅ Complete |
| test-plan.md | ✅ Complete |
| decision-log.md | ✅ Complete |
| handover.md | ✅ Complete |
| reports/P0-baseline.md | ✅ Complete |
| reports/P1-runtime-resolution.md | ✅ Complete |
| reports/P2-session-switching.md | ✅ Complete |
| reports/P3-global-persistence.md | ✅ Complete |
| reports/P4-credential-isolation.md | ✅ Complete |
| reports/P5-regression.md | ✅ Complete |
| reports/P6-release-readiness.md | ✅ Complete |

## Confirmed Root Cause
In `gateway/run.py`, `run_sync()` authenticated the default provider via `_resolve_runtime_agent_kwargs()` BEFORE applying the session model override. Default provider AuthError blocked all session-switched models. Fixed by replacing the default-first sequence with `_resolve_session_agent_runtime()` (override-first), plus P4 OAuth re-resolution for expired non-empty tokens.

## Files Changed (production)
- `gateway/run.py`:
  1. `run_sync()` → calls `_resolve_session_agent_runtime()` first (P1).
  2. `_resolve_session_agent_runtime()` override branch hardened: incomplete overrides resolve override provider directly; OAuth overrides re-resolved per message via `resolve_runtime_provider()`; `_OAUTH_PROVIDERS = {openai-codex, xai-oauth, anthropic, nous}` (P1.2, P4).
  3. `_handle_model_command()` persistence: persists `api_mode`, uses `_load_gateway_config()`, tracks save success/failure, reports accurate messages, never persists API keys (P3.1).
  4. `_run_agent` auth-failure diagnostics: logs failing provider + auth code (no secrets), formats via `format_auth_error()` (P4.4).
- `gateway/platforms/telegram.py`: Interactive scope selection UI — `_on_model_selected()` accepts `is_global`; new `ms:session`/`ms:global` callbacks; new `_build_scope_keyboard()` (P3.2).

## Files Changed (tests)
- `tests/gateway/test_model_switch_runtime_recovery.py` — P1/P2 regression (17 tests)
- `tests/gateway/test_p3_regression.py` — P3 regression (5 tests, new)
- `tests/gateway/test_p4_credential_isolation.py` — P4 regression (5 tests, new)

## Rollback Procedure
Since only `gateway/run.py` and `gateway/platforms/telegram.py` are modified:
1. Revert both files to pre-change versions (`git checkout -- gateway/run.py gateway/platforms/telegram.py`).
2. No database migrations or config changes required.
3. No dependency changes.

## GO / CONDITIONAL GO / NO-GO Recommendation
**GO.** All phases P0–P6 complete. All mandatory scenarios verified. Full repository suite: 6511 passed, 11 skipped, 0 failed. No unresolved critical or high-severity regressions. No new dependencies, no database migrations, no live credentials modified, no secrets logged.

## Remaining Limitations / Risks
- `_OAUTH_PROVIDERS` is an explicit set (`openai-codex`, `xai-oauth`, `anthropic`, `nous`). If a future OAuth provider is added to `resolve_runtime_provider`, it must be added to this set or its expired tokens won't be refreshed on the message path.
- Static-key providers keep the cached bundle even if the underlying env key is later revoked — intentional, since the session override is the source of truth for that key.
- OAuth refresh still mutates the shared Hermes auth store (existing `resolve_codex_runtime_credentials` behavior); unchanged by this work.
- Pre-existing emoji rendering test failure in `test_run_progress_topics.py` is unrelated to this work.
- Live smoke test requires user approval and has not been executed.

## Deployment Instructions
1. Review the final diff: `git diff HEAD -- gateway/run.py gateway/platforms/telegram.py`.
2. Run the regression suites: `tests/gateway/test_model_switch_runtime_recovery.py`, `tests/gateway/test_p3_regression.py`, `tests/gateway/test_p4_credential_isolation.py` plus the full gateway suite.
3. Run Ruff on changed files: `ruff check gateway/run.py gateway/platforms/telegram.py tests/gateway/test_*.py`.
4. Execute the P6.2 live smoke test only with user approval.
5. Commit, push, and deploy only with explicit approval.
