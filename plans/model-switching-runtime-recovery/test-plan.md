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
| T23 | Interactive global confirmation | Explicit action required | N/A (deferred feature) |
| T24 | Unauthorized or stale callback | Rejected safely | N/A (deferred feature) |
| T25 | Switch failure | Previous valid state preserved | test_model_switch_runtime_recovery.py |

## New Test File

`tests/gateway/test_model_switch_runtime_recovery.py` — New tests for the core defect:
- Session override succeeds when default provider auth fails
- Cross-provider switching with cached agent eviction
- Session isolation
- Concurrent switching safety
- Failed switch state preservation

## Execution Commands

```bash
# New regression tests
.venv/bin/python -m pytest tests/gateway/test_model_switch_runtime_recovery.py -v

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