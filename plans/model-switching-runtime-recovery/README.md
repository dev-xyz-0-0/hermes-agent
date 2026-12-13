# Model Switching and Provider Runtime Recovery — Planning

This directory is the authoritative record of work to fix the Hermes Agent `/model` command and provider runtime resolution.

## Incident Summary

When a user switches models via `/model` (e.g., from Codex to NVIDIA), the session override is stored correctly. However, on the next incoming message, the gateway's `run_sync()` method authenticates the **default provider first** (before applying the session override). If the default provider's credentials are expired (HTTP 401), the request fails with "Provider authentication failed" and the session override is never applied.

## Root Cause

In `gateway/run.py`, `run_sync()` (inside `_run_agent`, lines ~7653-7668):

1. `_resolve_gateway_model(user_config)` — reads default model from config
2. `_resolve_runtime_agent_kwargs()` — authenticates DEFAULT provider (e.g., Codex)
3. If step 2 raises AuthError → early return with error
4. `_apply_session_model_override()` — never reached

The session override is applied AFTER default provider authentication, so an unrelated default provider failure blocks all session-switched models.

## Directory Structure

```
plans/model-switching-runtime-recovery/
├── README.md                 # This file
├── investigation.md          # CodeGraph and source investigation results
├── architecture.md           # Current and proposed call graphs
├── implementation-plan.md    # Phase-by-phase implementation plan
├── progress-tracker.md       # Task tracking with status
├── compatibility-matrix.md   # Provider compatibility coverage
├── test-plan.md              # Test scenarios and execution results
├── decision-log.md           # Architectural decisions
├── handover.md               # Final handover document
└── reports/
    ├── P0-baseline.md        # P0 baseline and investigation results
    ├── P1-runtime-resolution.md
    ├── P2-session-switching.md
    ├── P3-global-persistence.md
    ├── P4-credential-isolation.md
    ├── P5-regression.md      # P5 full regression & compatibility validation
    └── P6-release-readiness.md  # P6 release readiness & GO/NO-GO

    ## Phase Completion Summary

    | Phase | Name | Status |
    |-------|------|--------|
    | P0 | Baseline and Investigation | ✅ COMPLETE |
    | P1 | Session-Aware Runtime Resolution | ✅ COMPLETE |
    | P2 | Session Switching and Cached Agent Lifecycle | ✅ COMPLETE |
    | P3 | Global Model Persistence and Interactive Scope Selection | ✅ COMPLETE |
    | P4 | Provider Credential Isolation and Recovery | ✅ COMPLETE |
    | P5 | Full Regression and Compatibility Validation | ✅ COMPLETE |
    | P6 | Release Readiness | ✅ COMPLETE |

    **Overall Assessment: GO** — All phases P0–P6 complete. Full repository suite:
    6511 passed, 11 skipped, 0 failed. Ruff: no new errors.

    **Ready for deployment pending user approval.**