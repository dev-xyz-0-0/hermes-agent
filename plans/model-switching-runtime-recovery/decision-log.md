# Decision Log

## D0.1 — Use `_resolve_session_agent_runtime()` instead of creating new function

**Decision:** Replace the default-first resolution in `run_sync()` with a call to the existing `_resolve_session_agent_runtime()` method.

**Rationale:** The method already exists with the correct logic (check session override first, fall through to default). No new abstraction needed. Consistent with the project rule "Prefer existing functions and architecture over introducing new abstractions."

**Risk:** Low — method is already unit-tested in `test_empty_model_recovery.py` and `test_empty_model_fallback.py`.

## D0.2 — Harden `_resolve_session_agent_runtime()` for incomplete overrides

**Decision:** When a session override exists but has no `api_key`, resolve credentials for the override's provider directly instead of falling through to `_resolve_runtime_agent_kwargs()` (which authenticates the default provider).

**Rationale:** Without this fix, an override like `{model: "nvidia/...", provider: "nvidia"}` without an `api_key` would still trigger default provider authentication, defeating the purpose of the fix.

**Risk:** Low — falls back to existing behavior if override provider resolution also fails.

## D0.3 — Evict cached agent on cross-provider switch

**Decision:** For cross-provider model switches, evict the cached `AIAgent` entirely rather than calling `switch_model()` in-place.

**Rationale:** `switch_model()` updates core fields but may not fully reset provider-specific adapters, tokenizer assumptions, or context window settings. Safe eviction + reconstruction prevents cross-provider contamination. Conversation history is preserved (stored in session store, not agent).

**Risk:** Low — minor performance cost of reconstructing agent, but correctness is paramount.

## D0.4 — No changes to `run_agent.py`

**Decision:** Do not modify `run_agent.py` for this fix.

**Rationale:** The defect is entirely in the gateway's `run_sync()` resolution order. `run_agent.py`'s `AIAgent` class correctly handles whatever model/runtime it's given. Recent refactoring in `run_agent.py` should be preserved.

**Risk:** None — zero changes to `run_agent.py`.

## D0.5 — No new diagnostics subsystem

**Decision:** Enhance existing error messages rather than creating a new diagnostics subsystem.

**Rationale:** Project constraint: "Avoid introducing a new diagnostics subsystem for this task." Use existing logging infrastructure.

**Risk:** None.

## D0.6 — Defer interactive global switching (P3.3)

**Decision:** The interactive global scope selection feature is deferred to a future PR.

**Rationale:** It's a new feature, not required for the core fix. The existing `--global` flag on `/model` already supports global persistence.

**Risk:** None — doesn't block the fix.