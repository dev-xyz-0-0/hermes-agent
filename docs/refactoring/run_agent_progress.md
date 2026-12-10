# `run_agent.py` Refactoring Progress

**Primary Target:** `run_agent.py` (10,652 lines at Phase 0 baseline)  
**Current Phase:** Phase 0 — Refactoring Baseline (**COMPLETE**)

---

## Phase Checklist

- [x] **P0.1 — Repository inspection**
  - Clean `main` branch (`main...origin/main`).
  - `codegraph sync` up to date (964 files, 31,755 nodes, 80,187 edges).
  - Recorded `run_agent.py` symbols (7 top-level classes, 9 top-level functions, 118 `AIAgent` methods/properties), 32 existing `agent/` modules, and circular dependency constraints.
- [x] **P0.2 — Compatibility inventory**
  - Documented all non-test and test imports from `run_agent`, 21 `run_agent.*` / `AIAgent.*` patch targets, 6 test subclasses, 10 `AIAgent.__new__` test files, non-test private method callers (`cli.py`, `batch_runner.py`, `acp_adapter/server.py`), and 60 private methods called in tests.
- [x] **P0.3 — Runtime state inventory**
  - Mapped all 150 `self.<attr>` attributes on `AIAgent` (132 in `__init__`, 18 outside `__init__`), locks (`RLock` / `Lock`), threads/executors, recovery checkpoints, and shared state.
- [x] **P0.4 — Baseline validation**
  - `HERMES_HOME=/tmp/hermes-test-home .venv/bin/python -m pytest tests/run_agent/ -q` → **756 passed, 6 skipped**.
  - `HERMES_HOME=/tmp/hermes-test-home .venv/bin/python -m pytest tests/agent/ -q` → **1245 passed** (15 failed / 6 errors solely from sandbox GPG-signing on `git commit` in `test_skill_draft_git.py` and `test_context_references.py`).
  - `ruff check run_agent.py` → 43 pre-existing lint issues documented.
- [x] **P0.5 — Compatibility tests**
  - Added `tests/run_agent/test_compatibility_surface.py` (12 passed, `ruff check` clean).

---

## Deliverables Created

- `docs/refactoring/run_agent_baseline.md`
- `docs/refactoring/run_agent_compatibility.md`
- `docs/refactoring/run_agent_progress.md`
- `tests/run_agent/test_compatibility_surface.py`

---

## Next Recommended Phase

Ready for **Phase 1** (incremental extraction without changing `run_agent.py` compatibility surface). No implementation extraction was performed in Phase 0.
