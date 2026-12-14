# C v1.2H — Release Readiness

## Decision: **CONDITIONAL GO** (Telegram-scoped)

Stronger than C v1.1 for multi-platform safety due to **Telegram isolation**.  
Still conditional on operator **live smoke** (checklist prepared, not executed).

---

## Final report summary

### Git baseline
- `main` @ `8b9815f801eeabe1e94ba62c7df2b3a96f0c6294`
- Uncommitted: `gateway/run.py`, `tests/gateway/test_run_progress_topics.py`, plans dir

### CodeGraph
- Used for status/sync and prior path inspection; platform gate uses existing `Platform.TELEGRAM`.

### Production changes reviewed
1. C v1 agentic progress (completed / tool_gen / live reasoning)  
2. C v1.1 flush / buffer cap / dual gating  
3. **C v1.2 `_agentic_progress` Telegram isolation**

### Defects
| Phase | Defects |
|---|---|
| C v1.1 | D1 flush, D2 cap, D3 dual-gate — fixed |
| C v1.2 | Cross-platform leak of enhanced surfaces — fixed via isolation |

### Config compatibility
Documented in C-v1.2E; recommended validation config prepared **not applied**.

### Provider compatibility
Unchanged parsers; live unverified. Codex weak tool_gen; reasoning provider-dependent.

### Security
No new critical issues; heuristic is_error and untrusted model text residuals documented.

### Telegram performance
Offline design bounds: 1.5s progress edit throttle, 0.3s stream, 4000 reasoning buffer. Live metrics via smoke checklist.

### Regression
| Suite | Result |
|---|---|
| Progress+isolation | 25 passed |
| Targeted | 270 passed |
| Gateway full | **2387 passed, 4 skipped** |
| Agent+ACP | **1216 passed, 6 skipped** |
| Ruff | pre-existing only |

### Remaining limitations
- Live smoke not run  
- Heuristic tool failure  
- Live+post-hoc reasoning duplication  
- Full `tests/` monolith optional single follow-up run  

### Recommended deployment config
See C-v1.2E; defaults work with TG completed lines; enable streaming/show_reasoning only for validation if desired.

### Rollback
Revert `gateway/run.py` (+tests), restart gateway; restore config backup only if operator changed it.

---

## Acceptance vs C v1.2 objective

| Goal | Status |
|---|---|
| Telegram isolation | **Done** |
| Final regression | **Done** (sequential) |
| Release prep docs | **Done** |
| Controlled live smoke | **Checklist only** — not executed |

---

## Stop

Awaiting explicit approval for: commit, push, gateway restart, config apply, live smoke execution.
