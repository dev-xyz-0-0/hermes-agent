# Incident Closure — Hermes Memory Tool Availability

**Status:** CLOSED — Operationally Resolved

## 1. Incident Summary

Users observed `"Memory is not available."` errors when invoking the built-in
`memory` tool through the Hermes Gateway (notably during a Telegram session on
2026-12-15 at 12:41:54, chat 298776205). Holographic `fact_store` remained
fully operational (101 active facts, trigram search, auto-recall) throughout.

The built-in `memory` tool and Holographic `fact_store` are two separate
subsystems. The `memory` tool failure did not affect `fact_store`, and vice
versa.

## 2. Timeline

| Event | Detail |
|-------|--------|
| 2026-12-15 12:41:54 | `"WARNING: Tool memory returned error — "Memory is not available.""` observed in Telegram session |
| Phase 1 | Initial diagnosis report (`diagnosis-report.md`) — root cause hypothesized as silent `MemoryStore()` init failure, confirmed as CONDITIONAL GO |
| Phase 2 | Runtime root-cause report (`runtime-root-cause.md`) — read-only investigation confirmed mechanism |
| Phase 3 | Development validation (`phase3-development-validation.md`) — regression tests written, minimal logging fix applied, 4/4 tests pass, 1005 existing tests pass |
| Phase 4 | Production verification — deployed at commit `5e90ccd023` |
| Phase 5 | Extended runtime verification — 30/30 tool calls successful across 10 cycles, zero new warnings |
| Today | Incident formally closed |

## 3. Confirmed Findings vs. Initial Hypotheses

### Confirmed findings (verified against source code)

| Finding | Source | Verified |
|---------|--------|----------|
| `self._memory_store` initialized to `None`, then conditionally overwritten | `run_agent.py:1026–1047` | Yes |
| `MemoryStore()` construction + `load_from_disk()` wrapped in `try/except Exception: pass` (silent swallow) | `run_agent.py:1048–1049` (pre-fix) | Yes |
| Fix: exception handler now logs sanitized warning (`type(e).__name__` only) | `run_agent.py:1048–1052` (post-fix) | Yes |
| `memory` tool still advertised when `_memory_store` is `None` | `memory_tool.py:480–482` (`check_memory_requirements` returns `True`) | Yes |
| `memory_tool` returns `"Memory is not available."` when `store is None` | `memory_tool.py:451–452` | Yes |
| `skip_memory=True` agents skip `MemoryStore` construction by design | `run_agent.py:1033` (`if not skip_memory:`) | Yes |
| `memory.provider: holographic` does not affect built-in `MemoryStore` init | `run_agent.py:1040` (checks `memory_enabled`/`user_profile_enabled`, not provider) | Yes |
| `fact_store` served independently via `MemoryManager` + `HolographicMemoryProvider` | `run_agent.py:1054–1141` | Yes |

### Initial hypotheses — disposition

| Hypothesis | Disposition |
|------------|-------------|
| `memory.provider: holographic` disables built-in memory | **Rejected** — provider and built-in store are independent |
| File permissions or `HERMES_HOME` mismatch caused init failure | **Rejected** — both confirmed consistent and correct |
| Silent `except Exception: pass` swallowed the init failure | **Confirmed** — root cause mechanism |
| Exact historical exception at 12:41:54 identifiable | **Not confirmed** — exception was silently swallowed, not logged; cannot be recovered |
| Three historical warnings from `skip_memory=True` background agents | **Confirmed** — attributed to background agents, not init failures |

## 4. Diagnostic Fix

**File:** `hermes-agent/run_agent.py`, lines 1048–1052

**Before:**
```python
            except Exception:
                pass  # Memory is optional -- don't break agent init
```

**After:**
```python
            except Exception as e:
                logger.warning(
                    "Built-in MemoryStore initialization failed (%s); "
                    "memory disabled for this session",
                    type(e).__name__,
                )
```

**Behavior preserved:**
- Graceful degradation — `_memory_store` stays `None`, agent starts normally
- No memory contents, credentials, or sensitive paths exposed — only `type(e).__name__` is logged
- No memory configuration defaults changed
- No tool registration, dispatch, or response semantics changed
- Holographic `fact_store` independent — zero changes to `plugins/memory/holographic/`

## 5. Regression Test Results

**New test file:** `tests/run_agent/test_memory_init.py` (4 tests)

| # | Test | Result |
|---|------|--------|
| 1 | Constructor failure logged, `_memory_store` is `None`, init continues | PASS (was FAIL before fix — red-to-green confirmed) |
| 2 | `load_from_disk()` failure logged, init continues | PASS |
| 3 | `invoke_tool("memory")` with valid store succeeds | PASS |
| 4 | `invoke_tool("memory")` with `store=None` returns "not available" | PASS |

**Existing tests:**
- `tests/tools/test_memory_tool.py`: 33 passed (includes unchanged `test_no_store_returns_error`)
- `tests/run_agent/`: 1005 passed, 6 skipped

**Ruff:** All checks passed on new test file; no new warnings on `run_agent.py`.

## 6. Production Verification Evidence

| Metric | Result |
|--------|--------|
| Deployed commit | `5e90ccd023` |
| Main-agent `memory` | Operational |
| Holographic `fact_store` | Operational, `use_trigram=true` |
| Extended live testing | 30/30 tool calls successful across 10 cycles |
| New memory warnings | 0 |
| Initialization failure warnings | 0 |
| Gateway crashes / SQLite lock errors | 0 |
| Historical warnings explained | 3 attributed to `skip_memory=True` background agents |

**Not claimed:** The original historical initialization exception at 12:41:54 was never captured (it was silently swallowed before the fix). Its exact cause remains unknown. The fix ensures any future occurrence will be logged.

## 7. Residual Risks and Deferred Work

| Risk | Status | Mitigation |
|------|--------|------------|
| `memory` tool still advertised when `_memory_store` is `None` | By design (graceful degradation) | Clean error returned at invocation time; documented in README |
| Exact historical exception unrecoverable | Closed as accepted | Fix logs exception type for future occurrences |
| `skip_memory=True` agents can invoke `memory` and get "not available" | Known, non-critical limitation | Deferred improvement below |
| `load_from_disk()` failure leaves store set but unusable | Accepted | Warning logged; graceful degradation at invocation time |

### Deferred improvement (NOT implemented in this task)

```
fix(agent): hide built-in memory tool from skip_memory=True agents
```

This would filter the `memory` tool from the schema for agents created with
`skip_memory=True`, eliminating the tool-availability mismatch at registration
time rather than at invocation time. Out of scope for this incident closure.

## 8. Final Status

**CLOSED — Operationally Resolved.**

The diagnostic fix is deployed and verified. The `memory` tool failure is now
observable in logs rather than silently swallowed. `fact_store` was never
affected and remains fully operational. No production code changes remain
pending for this incident except the deferred tool-filtering improvement
listed above.
