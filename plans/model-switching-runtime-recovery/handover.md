# Handover Document

## Summary of Work

This work fixes a defect in the Hermes Agent gateway where a session explicitly switched to a different provider (e.g., NVIDIA or Gemini via `/model`) can remain blocked by authentication failures from the unrelated default provider (e.g., Codex).

## Root Cause

In `gateway/run.py`, the `run_sync()` method authenticates the default provider via `_resolve_runtime_agent_kwargs()` BEFORE applying the session model override via `_apply_session_model_override()`. When the default provider's credentials are invalid, the function returns an error immediately and the session override is never applied.

## Files to Modify

**Production code:**
- `gateway/run.py` — Two changes:
  1. `run_sync()` (lines ~7653-7668): Replace `_resolve_gateway_model()` + `_resolve_runtime_agent_kwargs()` + `_apply_session_model_override()` with `_resolve_session_agent_runtime()`
  2. `_resolve_session_agent_runtime()` (lines ~829-853): Fix fall-through path to resolve override's provider directly when no `api_key` in override
  3. `_handle_model_command()` (lines ~4156-4174): Evict cached agent on cross-provider switch instead of in-place `switch_model()`

**Test code:**
- `tests/gateway/test_model_switch_runtime_recovery.py` — New regression tests (T01, T02, T03, T05, T06, T08, T09, T16, T17, T19, T25)

## Implementation Plan (Phases P1-P6)

See `implementation-plan.md` for detailed phase-by-phase plan.

## Acceptance Criteria

- [ ] NVIDIA override succeeds while default Codex authentication fails (T01)
- [ ] Gemini override succeeds while default Codex authentication fails (T02)
- [ ] Codex 429 → xAI 402 → switch NVIDIA succeeds (T03)
- [ ] Sessions without overrides retain existing behavior (T04)
- [ ] Override without credentials resolves against selected provider (T05)
- [ ] Override auth failure identifies correct provider (T06)
- [ ] Cross-provider switching uses compatible new runtime (T08)
- [ ] Cached agent old credentials not reused (T09)
- [ ] Session isolation maintained (T16)
- [ ] No mixed runtime state under concurrency (T17)
- [ ] Failed switch preserves previous valid state (T25)
- [ ] All existing tests pass (no regressions)

## Compatibility

All existing provider support preserved: Codex, NVIDIA, Gemini, xAI, Anthropic, OpenRouter, custom endpoints, local providers. No changes to `run_agent.py`, `hermes_cli/runtime_provider.py`, or `agent/credential_pool.py`.

## Next Steps (Pending Approval)

1. Implement P1.1 — Replace default-first resolution in `run_sync()`
2. Implement P1.2 — Harden incomplete session overrides
3. Implement P2.2 — Cached agent invalidation for cross-provider switches
4. Write new regression tests
5. Run full test suite
6. Complete P3-P6 documentation
7. GO/NO-GO recommendation

## Rollback Procedure

Since only `gateway/run.py` is modified, rollback is straightforward:
1. Revert `gateway/run.py` to the pre-change version
2. No database migrations or config changes required
3. No dependency changes

## Remaining Risks

- None identified at P0 stage. The fix is narrowly scoped to one file (`gateway/run.py`) and uses existing, tested functions (`_resolve_session_agent_runtime()`).