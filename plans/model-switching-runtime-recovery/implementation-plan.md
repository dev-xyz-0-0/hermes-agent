# Implementation Plan

## Phase P0 — Baseline and Investigation (READ-ONLY) ✅ COMPLETE

- [x] P0.1 Git baseline recorded
- [x] P0.2 Execution paths traced via CodeGraph and source inspection
- [x] P0.3 Reproduction strategy defined (deterministic mocked tests)
- [x] P0.4 Architecture and implementation plan documented

**Confirmed root cause:** `gateway/run.py` `run_sync()` calls `_resolve_runtime_agent_kwargs()` (which authenticates the default provider) BEFORE `_apply_session_model_override()`. Default provider AuthError blocks session overrides.

**Files to modify:** `gateway/run.py` only (production code).

## Phase P1 — Session-Aware Runtime Resolution (CRITICAL) ✅ COMPLETE

### P1.1 — Replace default-first resolution with session-aware resolution

**File:** `gateway/run.py`, method `run_sync()` inside `_run_agent()`.

**Change:** `run_sync()` now calls `self._resolve_session_agent_runtime(source=..., session_key=..., user_config=...)` first, before any provider authentication. On exception, returns the auth-failure response.

**Rationale:** `_resolve_session_agent_runtime()` already checks session overrides first. If an override exists with an `api_key`, it returns immediately without touching the default provider.

### P1.2 — Harden incomplete session overrides ✅ COMPLETE

**File:** `gateway/run.py`, method `_resolve_session_agent_runtime()`.

**Fixed behavior:** If override specifies a provider but lacks credentials, resolve credentials for the override's provider directly via `resolve_runtime_provider(requested=override.get("provider"))` instead of falling through to `_resolve_runtime_agent_kwargs()` (which authenticates the DEFAULT provider).

### P1.3 — Preserve default behavior ✅ COMPLETE

Sessions without overrides follow the same code path as before (fall through to `_resolve_runtime_agent_kwargs()` + `_apply_session_model_override()`).

## Phase P2 — Session Switching and Cached Agent Lifecycle (HIGH) ✅ COMPLETE

### P2.1 — Unify switching behavior ✅ COMPLETE

Both interactive picker (`_on_model_selected`) and typed `/model` (`_handle_model_command`) call `_switch_model()` and store the same override structure in `_session_model_overrides`.

### P2.2 — Cached agent invalidation ✅ COMPLETE

For cross-provider switches, the cached agent is evicted so a new one is constructed with provider-consistent runtime from `_resolve_session_agent_runtime()`. For same-provider switches, in-place `switch_model()` is retained.

### P2.3 — Atomic switching ✅ COMPLETE

`_session_model_overrides` is updated only after a successful `_switch_model()` result. Failed switches don't modify the override dict; previous valid selection is preserved.

### P2.4 — Accurate user feedback ✅ COMPLETE

Confirmation messages distinguish session-only vs global; success is not reported when applying the switch failed.

## Phase P3 — Global Model Persistence and Session Lifecycle (HIGH) ✅ COMPLETE

### P3.1 — Harden global model persistence ✅ COMPLETE

**File:** `gateway/run.py`, `_handle_model_command()` persistence block.

**Changes:**
- Persist `api_mode` alongside `default`, `provider`, `base_url` (was missing)
- Use `_load_gateway_config()` instead of raw `open()` for consistency
- Track save success/failure with `_global_save_ok` flag
- Report failure accurately in confirmation message
- Never persist API keys or OAuth tokens

### P3.2 — Interactive global scope selection ✅ IMPLEMENTED

**Files:** `gateway/run.py`, `gateway/platforms/telegram.py`

**Changes:**
- `_on_model_selected()` now accepts `is_global` parameter (default `False`)
- Telegram picker: after model selection (`mm:`), shows scope dialog
- New `ms:session` and `ms:global` callbacks execute the pending switch
- New `_build_scope_keyboard()` method builds scope selection UI
- Cancel (`mx`) leaves everything unchanged

### P3.3 — Session lifecycle verification ✅ VERIFIED

- `/new` clears `_session_model_overrides[session_key]` (existing, verified)
- Session-only switch → `/new` restores global default (tested)
- Session-only switch does not call `save_config` (tested)
- Global persistence failure reported accurately (tested)
- API keys never persisted (tested)

### P3.4 — Regression tests ✅ COMPLETE

New test file: `tests/gateway/test_p3_regression.py` (5 tests)
- `test_global_persists_api_mode` — api_mode included in persisted config
- `test_global_does_not_persist_api_key` — API keys excluded from config
- `test_global_persistence_failure_reported` — failure message on save error
- `test_new_clears_session_override_restores_global` — /new clears override
- `test_session_only_switch_does_not_mutate_global` — session-only doesn't call save_config

## Phase P4 — Provider Credential Isolation and Recovery (HIGH) ✅ COMPLETE

### P4.1 — Provider runtime isolation ✅ IMPLEMENTED

**File:** `gateway/run.py`

**Change:** Added module-level `_OAUTH_PROVIDERS = frozenset({"openai-codex", "xai-oauth"})`.
In `_resolve_session_agent_runtime()`, the override branch now:
- Static API-key provider (NVIDIA, Gemini, ...) with cached `api_key` → returns the
  cached provider-consistent bundle directly (key may live only in the session
  override; re-resolution would lose it).
- OAuth provider or no cached key → resolves credentials fresh via
  `resolve_runtime_provider(requested=override_provider)`, guaranteeing
  `provider/api_key/base_url/api_mode` all originate from the override's provider
  (no cross-provider contamination such as `provider=nvidia, api_key=<Codex token>`).

### P4.2 — OAuth refresh handling ✅ IMPLEMENTED

**File:** `gateway/run.py`

**Change:** OAuth session overrides (`openai-codex`, `xai-oauth`) are re-resolved per
message through `resolve_runtime_provider()`, which invokes the established
`resolve_codex_runtime_credentials()` / `resolve_xai_oauth_runtime_credentials()`
refresh lifecycle. A non-empty but expired cached access token is NOT treated as
valid. Existing `AuthError` classifications (401/402/429, refresh_token_reused,
relogin_required) are preserved; no new refresh mechanism introduced.

### P4.3 — Fallback isolation ✅ VERIFIED

No changes needed — fallback is handled inside `run_agent.py` and is turn-scoped.
The gateway passes provider-consistent runtime to `AIAgent`; a temporary fallback
never overwrites the session override or global config. Verified by
`TestFailedFallbackNoContamination`.

### P4.4 — Diagnostics ✅ IMPLEMENTED

**File:** `gateway/run.py`, `run_sync()` auth-failure path.

**Change:** Logs the failing provider + auth code at debug level (no API keys / OAuth
tokens / authorization headers logged) and formats the user-facing message through
`format_auth_error()` so errors identify the correct provider.

## Phase P5 — Regression and Compatibility Validation ✅ COMPLETE

Test scenarios T01-T25 as defined in the task requirements, plus P4 scenarios
(OAuth refresh, credential isolation, provider identification, fallback isolation).

Full repository suite: 6511 passed, 11 skipped, 0 failed. Ruff: no new errors.

## Phase P6 — Release Readiness ✅ COMPLETE

Final review, smoke test documentation, GO/NO-GO recommendation recorded in
reports/P6-release-readiness.md. Overall assessment: GO.

## Acceptance Criteria Summary

| ID | Criterion |
|----|-----------|
| P1.1 | NVIDIA override succeeds while default Codex auth fails |
| P1.2 | Gemini override succeeds while default Codex auth fails |
| P1.3 | Default provider auth never invoked for session-overridden requests |
| P1.4 | Sessions without overrides retain existing behavior |
| P2.1 | Interactive and typed switching behave consistently |
| P2.2 | Cross-provider switching cannot reuse incompatible cached client |
| P2.3 | Conversation history preserved across provider switches |
| P2.4 | Failed switching preserves previous valid state |
| P3.1 | Global switching persists api_mode; no API keys; accurate failure reporting |
| P3.2 | `/new` after global switch uses new default; session-only doesn't mutate global |
| P4.1 | No cross-provider credential contamination |
| P4.2 | Selected-provider auth failures identify correct provider |
| P4.3 | Expired non-empty OAuth token uses refresh lifecycle |
| P4.4 | Fallback state doesn't overwrite session/global |
| P4.5 | Diagnostics identify provider without leaking secrets |
