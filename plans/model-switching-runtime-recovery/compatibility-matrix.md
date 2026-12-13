# Compatibility Matrix

## Provider Coverage

| Provider | Auth Type | Credential Pool | Session Override Support | Global Persist | Cross-Provider Switch |
|----------|-----------|-----------------|-------------------------|----------------|----------------------|
| OpenAI Codex | OAuth (refresh) | Yes (codex pool) | Yes | Yes | Yes (evict + reconstruct) |
| OpenAI-compatible | API key | Yes | Yes | Yes | Yes |
| NVIDIA | API key | Yes | Yes | Yes | Yes |
| Gemini | OAuth/API key | Yes | Yes | Yes | Yes |
| xAI | OAuth/API key | Yes | Yes | Yes | Yes |
| Anthropic | OAuth/API key | Yes | Yes | Yes | Yes |
| OpenRouter | API key | Yes (primary) | Yes | Yes | Yes |
| Custom endpoints | API key | Yes | Yes | Yes | Yes |
| Local providers | None/API key | Variable | Yes | Yes | Yes |
| Copilot-ACP | External process | No | Yes | Yes | Yes |
| Nous | OAuth | No | Yes | Yes | Yes |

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

All provider tests use mocked implementations — no real credentials or network.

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