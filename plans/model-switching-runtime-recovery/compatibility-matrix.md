# Compatibility Matrix

## Provider Coverage

| Provider | Auth Type | Credential Pool | Session Override Support | Global Persist (fields) | Cross-Provider Switch |
|----------|-----------|-----------------|-------------------------|------------------------|----------------------|
| OpenAI Codex | OAuth (refresh) | Yes (codex pool) | Yes | default, provider, base_url, api_mode | Yes (evict + reconstruct) |
| OpenAI-compatible | API key | Yes | Yes | default, provider, base_url, api_mode | Yes |
| NVIDIA | API key | Yes | Yes | default, provider, base_url, api_mode | Yes |
| Gemini | OAuth/API key | Yes | Yes | default, provider, base_url, api_mode | Yes |
| xAI | OAuth/API key | Yes | Yes | default, provider, base_url, api_mode | Yes |
| Anthropic | OAuth/API key | Yes | Yes | default, provider, base_url, api_mode | Yes |
| OpenRouter | API key | Yes (primary) | Yes | default, provider, base_url, api_mode | Yes |
| Custom endpoints | API key | Yes | Yes | default, provider, base_url, api_mode | Yes |
| Local providers | None/API key | Variable | Yes | default, provider, base_url, api_mode | Yes |
| Copilot-ACP | External process | No | Yes | default, provider, base_url, api_mode | Yes |
| Nous | OAuth | No | Yes | default, provider, base_url, api_mode | Yes |

## Test Coverage by Provider

| Scenario | Codex | NVIDIA | Gemini | xAI | Anthropic | OpenRouter | Custom | Local |
|----------|-------|--------|--------|-----|-----------|------------|--------|-------|
| T01 (default 401, override) | ✅ mocked | ✅ mocked | — | — | — | — | — | — |
| T02 (default 401, Gemini) | ✅ mocked | — | ✅ mocked | — | — | — | — | — |
| T03 (429→402→switch) | ✅ mocked | ✅ mocked | — | ✅ mocked | — | — | — | — |
| T04 (no override, default) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| T05 (override, no creds) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| T06 (override auth fails) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| T07 (same-provider switch) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| T08 (cross-provider switch) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| T09 (cached agent old creds) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| P3.1 (global persists api_mode) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| P3.1 (no API key persisted) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| P3.1 (save failure reported) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| P3.3 (/new clears override) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| P3.3 (session-only no save) | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| P4.1 (NVIDIA override no Codex fields) | — | ✅ mocked | — | — | — | — | — | — |
| P4.2 (Codex OAuth expired token refreshed) | ✅ mocked | — | — | — | — | — | — | — |
| P4.2 (xAI OAuth override independent) | — | — | — | ✅ mocked | — | — | — | — |
| P4.2 (OAuth refresh failure identifies provider) | ✅ mocked | — | — | — | — | — | — | — |
| P4.3 (Codex 429→xAI 402→NVIDIA switch) | ✅ mocked | ✅ mocked | — | ✅ mocked | — | — | — | — |

All provider tests use mocked implementations — no real credentials or network.

P3 tests (test_p3_regression.py) verify persistence behavior for all providers via mocked switch_model results.

P4 tests (test_p4_credential_isolation.py) verify OAuth refresh, credential isolation, provider identification, and fallback isolation via mocked provider resolution.

## Existing Test Compatibility

| Existing Test Suite | Affected by Change? | Action |
|---------------------|---------------------|--------|
| test_model_switch_persistence.py | No | Run to verify no regression |
| test_session_model_reset.py | No | Run to verify no regression |
| test_agent_cache.py | No | Run to verify no regression |
| test_empty_model_recovery.py | No | `_resolve_session_agent_runtime` already tested |
| test_empty_model_fallback.py | No | Tests `_resolve_session_agent_runtime` directly |
| test_runtime_provider_resolution.py | No | Tests `resolve_runtime_provider` directly |
| test_auth_codex_provider.py | No | Tests Codex auth directly |
| Full run_agent suite | No | No changes to run_agent.py |
