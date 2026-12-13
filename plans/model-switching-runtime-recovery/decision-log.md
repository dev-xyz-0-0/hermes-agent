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

## D0.6 — Defer interactive global switching (P3.3)

**Decision:** The interactive global scope selection feature is deferred to a future PR.

**Rationale:** It's a new feature, not required for the core fix. The existing `--global` flag on `/model` already supports global persistence.

**Risk:** None — doesn't block the fix.