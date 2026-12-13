# Decision Log

## D0.1 — Use `_resolve_session_agent_runtime()` instead of creating new function ✅ IMPLEMENTED

**Decision:** Replace the default-first resolution in `run_sync()` with a call to the existing `_resolve_session_agent_runtime()` method.

**Rationale:** The method already exists with the correct logic (check session override first, fall through to default). No new abstraction needed.

**Risk:** Low — method is already unit-tested.

**Status:** Implemented in `gateway/run.py`. All 11 new tests pass.

## D0.2 — Harden `_resolve_session_agent_runtime()` for incomplete overrides ✅ IMPLEMENTED

**Decision:** When a session override exists but has no `api_key`, resolve credentials for the override's provider directly instead of falling through to `_resolve_runtime_agent_kwargs()` (which authenticates the default provider).

**Rationale:** Without this fix, an override without `api_key` would still trigger default provider authentication.

**Risk:** Low — falls back to existing behavior if override provider resolution also fails.

**Status:** Implemented in `gateway/run.py`. Tests T05, T06, T25 now pass.

## D0.3 — Evict cached agent on cross-provider switch (DEFERRED TO P2)

**Decision:** Defer cached agent eviction to P2.

**Rationale:** P1 scope is limited to `gateway/run.py` provider resolution order. Cached agent lifecycle is a separate concern.

**Risk:** Low — P1 does not introduce cross-provider cache reuse issues because `_resolve_session_agent_runtime()` returns fresh provider-consistent runtime kwargs each time.

## D0.4 — No changes to `run_agent.py`

**Decision:** Do not modify `run_agent.py` for this fix.

**Rationale:** The defect is entirely in the gateway's `run_sync()` resolution order. `run_agent.py`'s `AIAgent` class correctly handles whatever model/runtime it's given. Recent refactoring in `run_agent.py` should be preserved.

**Risk:** None — zero changes to `run_agent.py`.

## D0.5 — No new diagnostics subsystem

**Decision:** Enhance existing error messages rather than creating a new diagnostics subsystem.

**Rationale:** Project constraint: "Avoid introducing a new diagnostics subsystem for this task." Use existing logging infrastructure.

**Risk:** None.

## D0.6 — Implement interactive global scope selection (P3.2) ✅ IMPLEMENTED

**Decision:** Implement interactive global scope selection in the Telegram model picker.

**Changes:**
- _on_model_selected() accepts is_global parameter (default False)
- Telegram picker: mm: callback shows scope dialog instead of immediately switching
- New ms:session and ms:global callbacks execute the pending switch
- New _build_scope_keyboard() builds the scope selection UI

**Rationale:** Users need an explicit way to make a model the global default from the interactive picker.

**Risk:** Low — scope selection is additive; typed /model unchanged. Session-only remains the safe default.

## D3.1 — Use _load_gateway_config() instead of raw open() for persistence

**Decision:** Replace raw open(config_path) with _load_gateway_config() in the global persistence block.

**Rationale:** Consistency with the rest of the gateway, which uses _load_gateway_config() for reading config.yaml. Handles missing files and YAML errors gracefully.

**Risk:** None — functionally equivalent for valid config files.

## D3.2 — Persist api_mode in global model config

**Decision:** Add api_mode to the persisted model configuration alongside default, provider, base_url.

**Rationale:** api_mode is a critical provider-specific field (e.g., codex_responses, chat_completions, anthropic_messages). Without it, a global switch to a provider with a different api_mode could reuse the wrong mode after restart.

**Risk:** Low — api_mode is already returned by switch_model() and stored in session overrides; persisting it is consistent.

## D3.3 — Never persist API keys or OAuth tokens

**Decision:** api_key from ModelSwitchResult is excluded from persisted config.

**Rationale:** Security — API keys and OAuth tokens must never be written to config.yaml. They are resolved at runtime via resolve_runtime_provider() or stored in session overrides (in-memory only).

**Risk:** None — already excluded in the original code; now explicitly documented.

## D3.4 — Report save failure accurately

**Decision:** When save_config() fails, show failure message instead of success message.

**Rationale:** Users must know when global persistence failed. The session-only switch still succeeds.

**Risk:** None — improves user transparency without changing behavior.

## D4.1 — Re-resolve OAuth session overrides per message ✅ IMPLEMENTED

**Decision:** When a session override's provider is an OAuth provider
(`openai-codex`, `xai-oauth`), resolve credentials fresh via
`resolve_runtime_provider(requested=provider)` rather than returning the cached
`api_key` directly.

**Rationale:** A non-empty cached OAuth access token is not proof it is still
valid — it can expire between a `/model` switch and the next message. Re-running
`resolve_codex_runtime_credentials()` / `resolve_xai_oauth_runtime_credentials()`
invokes the established refresh lifecycle and makes auth failures identify the
correct provider.

**Risk:** Low — static API-key providers (NVIDIA, Gemini, ...) keep the cached
bundle because their key may live only in the session override and re-resolution
would lose it.

## D4.2 — No new diagnostics subsystem ✅ IMPLEMENTED

**Decision:** Enhance the existing `_run_agent` auth-failure path to log the
failing provider + auth code (no secrets) and format the user message through
`format_auth_error()`.

**Rationale:** Project constraint: "Avoid introducing a new diagnostics subsystem
for this task." Use existing logging infrastructure; never log API keys / OAuth
tokens / authorization headers.

**Risk:** None.

## D4.3 — Do not modify `run_agent.py` fallback/recovery ✅ IMPLEMENTED

**Decision:** Leave fallback state (`_fallback_activated`, `_primary_runtime`)
turn-scoped in `run_agent.py`; the gateway only passes provider-consistent
runtime to `AIAgent`.

**Rationale:** P4 scope is provider credential isolation at resolution time.
Fallback/recovery budgets remain bounded and unchanged.

**Risk:** None — zero changes to `run_agent.py`.
