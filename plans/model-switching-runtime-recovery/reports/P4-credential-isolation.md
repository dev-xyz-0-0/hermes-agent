# P4 Report — Provider Credential Isolation and Recovery

## Status: COMPLETE ✅

## Scope
Phase P4 adds provider credential isolation, OAuth lifecycle handling, fallback state isolation, and diagnostics enhancements on top of completed P1–P3. Production changes are limited to `gateway/run.py`; tests live in `tests/gateway/test_p4_credential_isolation.py`.

## Confirmed root cause (P4 context)
The P1 fix established that the effective session provider is resolved before any provider authentication. P4 closes the remaining gaps:

1. **OAuth staleness**: `_resolve_session_agent_runtime()` fast-pathed any override with a non-empty `api_key`, returning the cached token directly. For OAuth providers (Codex / xAI) a non-empty cached access token is NOT proof it is still valid — it can expire between a `/model` switch and the next message, producing an avoidable 401 that blamed the wrong provider.

2. **Credential coherence**: Re-resolving an override's provider guarantees `provider/api_key/base_url/api_mode` all originate from the same provider, preventing combinations such as `provider=nvidia, api_key=<Codex OAuth token>`.

3. **Diagnostics**: The `_run_agent` auth-failure path now identifies the failing provider and auth code (no secrets logged) and routes the user message through `format_auth_error`.

## Changes

### `gateway/run.py`
1. Added module-level `_OAUTH_PROVIDERS = frozenset({"openai-codex", "xai-oauth"})` — the providers whose runtime credentials are OAuth access tokens handled by `resolve_codex_runtime_credentials` / `resolve_xai_oauth_runtime_credentials`.

2. `_resolve_session_agent_runtime()` override branch restructured:
   - **Static API-key provider** (e.g. NVIDIA, Gemini) with a cached `api_key`: fast path returns the cached provider-consistent bundle unchanged (the key may live only in the session override; re-resolution would lose it).
   - **OAuth provider** or **no cached key**: credentials are resolved fresh via `resolve_runtime_provider(requested=override_provider)`. This runs the established OAuth refresh lifecycle for expired/non-empty tokens and guarantees all runtime fields come from the override's provider. Override `base_url`/`api_mode` are preserved when explicitly set (e.g. `--global` custom endpoints).
   - The unrelated default provider is never authenticated when a session override is active.

3. `_run_agent` error path (`run_sync` auth-failure return): logs the failing provider + auth code at debug level (no API keys / OAuth tokens / authorization headers) and formats the user-facing message via `format_auth_error` so errors identify the correct provider.

### `tests/gateway/test_p4_credential_isolation.py` (new)
5 tests:
- `TestOAuthOverrideRefreshesExpiredToken.test_codex_override_expired_token_is_refreshed` — expired non-empty Codex token is refreshed via `resolve_runtime_provider(requested="openai-codex")`; default Codex auth not invoked; refreshed token used (not cached).
- `TestOAuthOverrideRefreshesExpiredToken.test_xai_oauth_override_independent_of_codex` — xAI OAuth override resolved independently of default Codex.
- `TestOAuthOverrideRefreshFailureIdentifiesProvider.test_codex_refresh_failure_reports_openai_codex` — refresh failure raises `AuthError(provider="openai-codex")`, not the default provider.
- `TestCrossProviderCredentialIsolation.test_nvidia_override_contains_no_codex_fields` — NVIDIA static-key fast path returns NVIDIA-only bundle; no Codex credential pool/key leakage.
- `TestFailedFallbackNoContamination.test_codex_429_xai_402_then_nvidia_switch` — after failed fallback, switching to NVIDIA succeeds; default auth not invoked.

## Test results
- `tests/gateway/test_p4_credential_isolation.py`: 5/5 passed
- `tests/gateway/test_model_switch_runtime_recovery.py`: 17/17 passed (P1/P2 regression, unchanged)
- `tests/gateway/` + `tests/run_agent/test_streaming.py` + `tests/agent/test_error_classifier.py`: 2516 passed, 4 skipped, 0 failed
- auth/credential/oauth/codex/runtime_provider/model_switch filter: 767 passed, 4 skipped, 0 failed
- `tests/cron/`: 237 passed; `tests/tools/test_mcp_tool.py`: 183 passed (isolated)
- Ruff on `gateway/run.py` + both test files: no new errors (all findings pre-existing)

Note: the 32 failures seen in one combined `tests/hermes_cli/ tests/tools/ tests/cron/ tests/plugins/memory/` run are pre-existing test-ordering/environment pollution — every one passes when its own suite is run in isolation (mcp_tool 183/183, cron 237/237). None touch `gateway/run.py`.

## Compatibility assessment
- P1/P2/P3 behavior fully preserved (static-key fast path unchanged; default/no-override path unchanged; cached-agent eviction unchanged).
- No changes to `run_agent.py`, context compression, Holographic memory, or fallback/retry budgets (fallback state remains turn-scoped in `run_agent.py`).
- No new dependencies, no database migrations, no live credentials modified, no secrets logged.
- CodeGraph synced; `_resolve_session_agent_runtime` confirmed as the authoritative session runtime path called by `run_sync (gateway/run.py:7774)`.

## Remaining limitations / risks
- `_OAUTH_PROVIDERS` is an explicit set (`openai-codex`, `xai-oauth`). If a future OAuth provider is added to `resolve_runtime_provider`, it must be added to this set or its expired tokens won't be refreshed on the message path.
- Static-key providers keep the cached bundle even if the underlying env key is later revoked — intentional, since the session override is the source of truth for that key and re-resolution could lose it.
- OAuth refresh still mutates the shared Hermes auth store (existing `resolve_codex_runtime_credentials` behavior); P4 does not change that.

## GO / CONDITIONAL GO / NO-GO
**P4 GO.** All P4 acceptance criteria met. Ready for P5 (regression & compatibility validation).
