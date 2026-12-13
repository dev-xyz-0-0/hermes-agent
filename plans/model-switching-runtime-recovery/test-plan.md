# Test Plan

## Mandatory Test Scenarios

| ID | Scenario | Expected Result | Test File |
|----|----------|-----------------|-----------|
| T01 | Codex default 401, NVIDIA override | NVIDIA succeeds | test_model_switch_runtime_recovery.py |
| T02 | Codex default 401, Gemini override | Gemini succeeds | test_model_switch_runtime_recovery.py |
| T03 | Codex 429, xAI fallback 402, switch NVIDIA | NVIDIA succeeds | test_model_switch_runtime_recovery.py |
| T04 | No session override | Default provider used | test_model_switch_runtime_recovery.py |
| T05 | Override missing credentials | Selected provider resolved | test_model_switch_runtime_recovery.py |
| T06 | Override authentication fails | Correct provider error | test_model_switch_runtime_recovery.py |
| T07 | Same-provider model switch | Compatible runtime | test_agent_cache.py (existing) |
| T08 | Cross-provider model switch | Compatible new runtime | test_model_switch_runtime_recovery.py |
| T09 | Cached agent contains old credentials | Old state not reused | test_model_switch_runtime_recovery.py |
| T10 | Session-only switch | Global config unchanged | test_model_switch_persistence.py (existing) |
| T11 | Global switch | Global config persisted | test_model_switch_persistence.py (existing) |
| T12 | Global persistence fails | Accurate failure reported | test_model_switch_persistence.py (existing) |
| T13 | /new after session-only switch | Global default restored | test_session_model_reset.py (existing) |
| T14 | /new after global switch | New default used | test_session_model_reset.py (existing) |
| T15 | Gateway restart after global switch | New default loaded | test_model_switch_persistence.py (existing) |
| T16 | Two independent sessions | Overrides isolated | test_model_switch_runtime_recovery.py |
| T17 | Concurrent switching and inference | No mixed runtime state | test_model_switch_runtime_recovery.py |
| T18 | Expired OAuth credential | Correct refresh behavior | test_auth_codex_provider.py (existing) |
| T19 | Failed fallback | No permanent state contamination | test_model_switch_runtime_recovery.py |
| T20 | Empty model configuration | Existing recovery preserved | test_empty_model_recovery.py (existing) |
| T21 | Cron execution | Existing runtime behavior preserved | tests/cron/ (existing) |
| T22 | Context compression | Existing behavior preserved | tests/run_agent/ (existing) |
| T23 | Interactive global confirmation | Explicit action required | test_p3_regression.py (scope dialog logic) |
| T24 | Unauthorized or stale callback | Rejected safely | test_p3_regression.py (state/pending checks) |
| T25 | Switch failure | Previous valid state preserved | test_model_switch_runtime_recovery.py |

## P4 Scenarios

| ID | Scenario | Expected Result | Test File |
|----|----------|-----------------|-----------|
| P4.1 | NVIDIA override contains no Codex fields | No cross-provider contamination | test_p4_credential_isolation.py |
| P4.2a | Codex OAuth expired token refreshed | Refresh lifecycle used; default auth skipped | test_p4_credential_isolation.py |
| P4.2b | xAI OAuth override independent of Codex | Resolved independently | test_p4_credential_isolation.py |
| P4.2c | OAuth refresh failure identifies provider | AuthError provider = openai-codex | test_p4_credential_isolation.py |
| P4.3 | Codex 429 → xAI 402 → NVIDIA switch | Switch after fallback succeeds | test_p4_credential_isolation.py |
| P4.4 | Diagnostics identify provider | Provider + code logged; no secrets | test_p4_credential_isolation.py |

## New Test Files

`tests/gateway/test_model_switch_runtime_recovery.py` — Core defect tests (P1/P2):
- Session override succeeds when default provider auth fails
- Cross-provider switching with cached agent eviction
- Session isolation
- Concurrent switching safety
- Failed switch state preservation

`tests/gateway/test_p3_regression.py` — P3 tests:
- `test_global_persists_api_mode` — api_mode included in persisted config
- `test_global_does_not_persist_api_key` — API keys excluded from config
- `test_global_persistence_failure_reported` — failure message on save error
- `test_new_clears_session_override_restores_global` — /new clears override
- `test_session_only_switch_does_not_mutate_global` — session-only doesn't call save_config

`tests/gateway/test_p4_credential_isolation.py` — P4 tests:
- `test_codex_override_expired_token_is_refreshed` — expired non-empty OAuth token uses refresh lifecycle; default auth not invoked
- `test_xai_oauth_override_independent_of_codex` — xAI OAuth override resolved independently of default Codex
- `test_codex_refresh_failure_reports_openai_codex` — refresh failure identifies correct provider (openai-codex)
- `test_nvidia_override_contains_no_codex_fields` — no cross-provider credential contamination
- `test_codex_429_xai_402_then_nvidia_switch` — switch after failed fallback succeeds

## Execution Commands

```bash
# New regression tests (P1/P2)
.venv/bin/python -m pytest tests/gateway/test_model_switch_runtime_recovery.py -v

# P3 regression tests
.venv/bin/python -m pytest tests/gateway/test_p3_regression.py -v

# P4 regression tests
.venv/bin/python -m pytest tests/gateway/test_p4_credential_isolation.py -v

# Combined model switch tests
.venv/bin/python -m pytest tests/gateway/test_model_switch_runtime_recovery.py tests/gateway/test_p3_regression.py tests/gateway/test_p4_credential_isolation.py tests/gateway/test_model_switch_persistence.py tests/gateway/test_agent_cache.py tests/gateway/test_session_model_reset.py tests/gateway/test_empty_model_recovery.py -q

# Existing model switch tests
.venv/bin/python -m pytest tests/gateway/test_model_switch_persistence.py -v
.venv/bin/python -m pytest tests/gateway/test_session_model_reset.py -v
.venv/bin/python -m pytest tests/gateway/test_agent_cache.py -v
.venv/bin/python -m pytest tests/gateway/test_empty_model_recovery.py -v
.venv/bin/python -m pytest tests/gateway/test_empty_model_fallback.py -v

# Runtime provider resolution tests
.venv/bin/python -m pytest tests/hermes_cli/test_runtime_provider_resolution.py -v

# Auth and credential pool tests
.venv/bin/python -m pytest tests/hermes_cli/test_auth_codex_provider.py -v
.venv/bin/python -m pytest tests/hermes_cli/test_api_key_providers.py -v

# Full regression
.venv/bin/python -m pytest tests/ -q
```

## Test Environment

- `.venv` — Python 3.13.18, no NumPy
- Run via `.venv/bin/python -m pytest` (avoids `source` which doesn't work in /bin/sh)
- Mocked providers — no real credentials, no network, no paid inference
