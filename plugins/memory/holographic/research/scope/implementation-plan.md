# P0.4 — Implementation Plan

**Status:** P0.4 (A–E) FULLY COMPLETE and CLOSED. P0.4A (audit/design) complete. P0.4B (scope + resolver implementation) complete. P0.4C.1 (retriever-level scope enforcement) complete. P0.4C.2 (store-level scope enforcement) complete. P0.4C.3 (legacy shim removal) — COMPLETE. P0.4C.3A (residual implicit scope fallback elimination) — COMPLETE. P0.4D (consumer/profile isolation hardening) — COMPLETE. P0.4E (final scope and isolation validation) — COMPLETE.

**Location:** `plugins/memory/holographic/research/scope/`
**Companion documents:** `P0.4A-scope-audit.md`, `retrieval-scope-design.md`, `P0.4B-scope-resolver.md`, `P0.4C.1-retriever-report.md`, `P0.4C.2-store-report.md`, `P0.4C.3-strict-scope-report.md`, `P0.4C.3A-scope-resolver-report.md`

---

## 1. Checkpoint Status

### P0.4A — Runtime Identity and Retrieval Scope Audit ✅

| Objective | Status |
|---|---|
| O1 Trace runtime identity → provider init | ✅ Complete (audit §2) |
| O2 Identify identity resolution (agent/profile/conversation/namespace) | ✅ Complete (audit §2) |
| O3 Audit `namespace=None` / unrestricted retrieval paths | ✅ Complete (audit §3) |
| O4 Trace all retrieval paths | ✅ Complete (audit §3) |
| O5 Verify shared-memory permissions & category allowlists | ✅ Complete (audit §5) |
| O6 Identify model-callable namespace override paths | ✅ Complete — none confirmed |
| O7 Reproduce isolation weaknesses on synthetic DBs | ✅ Complete — confirmed in both envs |
| O8 Determine if per-profile DB separation is sufficient | ✅ Complete — No, logical scope required |
| O9 Design immutable `RetrievalScope` + trusted resolver | ✅ Complete (design doc) |
| O10 Separate ordinary vs privileged maintenance access | ✅ Complete (design doc §6) |
| O11 Define backward compatibility, migration, adversarial tests | ✅ Complete (design doc §7, §8) |
| O12 Identify changes for future graph-assisted/hierarchical retrieval | ✅ Complete (design doc §9) |

### P0.4B — Typed RetrievalScope and Trusted Runtime Resolver ✅

| Objective | Status | Evidence |
|---|---|---|
| O1 Immutable, validated `RetrievalScope` in `scope.py` | ✅ | `plugins/memory/holographic/scope.py` |
| O2 Scope resolved exclusively from trusted runtime identity | ✅ | `resolve_scope()` — no caller input |
| O3 Existing namespace formatting and legacy empty-string preserved | ✅ | Same sanitize regex, `""` = default |
| O4 Empty namespace never interpreted as unrestricted | ✅ | `is_cross_namespace` always `False` for `RetrievalScope` |
| O5 Fail closed when required identity missing | ✅ | `resolve_scope()` raises `RuntimeError` |
| O6 Shared-memory category + relationship-type permissions explicit | ✅ | Scope fields: `shared_memory_categories`, `shared_relationship_types` |
| O7 Scope bound at init, reused for recall/tool actions; lifecycle verified | ✅ | `initialize()` binds scope; `_refresh_scope()` on tool calls |
| O8 Maintenance separated from ordinary scope; no caller-controlled `is_maintenance` | ✅ | `MaintenanceScope` subclass; flag derived from class |
| O9 Profile DB collisions, reserved namespaces, sanitization collisions investigated | ✅ | `_RESERVED_NAMESPACES` guard; collision tests |
| O10 Legacy namespace shim with explicit removal checkpoint | ✅ | `LegacyNamespaceShim` — removal at P0.4C |
| O11 Scope enforcement during candidate generation (defined) | ✅ | Defined; implemented at retriever level in P0.4C.1 |
| O12 Scope validation, immutability, identity, collision, fail-closed tests | ✅ | 32 tests in `test_holographic_scope_resolver.py` |

### P0.4C.1 — Retriever-Level Scope Enforcement ✅

| Objective | Status | Evidence |
|---|---|---|
| O1 Require valid `RetrievalScope` for `search()`, `probe()`, `related()`, `reason()`, `contradict()` | ✅ | `_resolve_scope_params()` in `retrieval.py` — scope wins, `MaintenanceScope` rejected |
| O2 Resolved scope integrated into provider `prefetch()` and `fact_store` actions | ✅ | `__init__.py` — `prefetch()` and `_handle_fact_store()` pass `scope=self._retrieval_scope` |
| O3 One immutable scope per operation, preserved throughout execution | ✅ | `scope.namespace` captured once via `_resolve_scope_params()`, used in all WHERE clauses |
| O4 Reject missing scopes, `namespace=None`, conflicting namespaces, maintenance scopes | ✅ | `namespace=None` → resolved to `""` directly (no shim); `MaintenanceScope` → `ValueError` |
| O5 Namespace and shared-category restrictions during candidate generation, before ranking/limits | ✅ | `search()` FTS5 WHERE clause + shared-namespace pre-filtering before ranking |
| O6 Scoped HRR bank selection incl. category restrictions for shared banks | ✅ | `probe()`, `related()`, `reason()`, `contradict()` namespace-filtered WHERE clauses |
| O7 Relationship expansion cannot introduce unauthorized facts or evidence | ✅ | Namespace-filtered queries; shared-category allowlist filtering |
| O8 Retrieval telemetry/metadata cannot disclose unauthorized records | ✅ | Telemetry uses resolved namespace; results already filtered before telemetry |
| O9 Concurrent provider identity changes cannot mix scopes | ✅ | Per-operation scope capture; `_refresh_scope()` on tool calls; concurrency tests pass |
| O10 Preserve existing retrieval ranking, recall budgets, timeouts, tool schemas | ✅ | All existing tests pass unchanged; ranking logic untouched |
| O11 `LegacyNamespaceShim` restricted to trusted compatibility callers | ✅ | Shim removed at P0.4C.3; all callers migrated |
| O12 `MaintenanceScope` cannot be used as runtime privilege escalation | ✅ | `_resolve_scope_params()` rejects `MaintenanceScope` with `ValueError` |

**Conclusion:** P0.4C.1 is complete. All five `FactRetriever` methods enforce `RetrievalScope` during candidate generation. Provider `prefetch()` and `fact_store` actions pass `self._retrieval_scope`. All 1,235 tests pass in both environments (1,187 passed/48 skipped no-NumPy; 1,234 passed/1 skipped NumPy).

---

## 2. Next Phase — P0.4C: Store and Retriever Scope Enforcement

Remaining work after P0.4C.1:

### P0.4C.2 — Store-level scope enforcement ✅ COMPLETE

| Objective | Status | Evidence |
|---|---|---|
| O1 `scope` param on `search_facts`, `list_facts`, `stats`, `get_history`, `get_fact`, `record_feedback` | ✅ | `store.py` — all methods accept `scope`; resolution via `_resolve_store_namespace()` |
| O2 Reject `namespace=None` without scope (`get_fact`, `record_feedback`) | ✅ | `ValueError` raised before any DB access |
| O3 Legacy shim: `namespace=<str>` without scope accepted via `LegacyNamespaceShim` | ✅ | Transitional path in `__init__.py` callers; deprecation warning on `None` |
| O4 `store.read(sql)` — maintenance-only; requires `MaintenanceScope` | ✅ | Non-maintenance scope → `ValueError`; `scope=None` transitional |
| O5 `rebuild_all_vectors()` requires `MaintenanceScope` when scope given | ✅ | Ordinary `RetrievalScope` → `ValueError`; `scope=None` backward compatible |
| O6 Relationship helpers accept `scope`, reject `MaintenanceScope` | ✅ | `list_relationships_for_entity`, `relationship_neighbors`, `invalidate_relationships_for_fact`, `mark_relationships_stale_for_fact`, `evidence_active_for_relationship`, `get_relationship_evidence_summary` |
| O7 `__init__.py` callers pass `scope=self._retrieval_scope` | ✅ | `list_facts`, `stats`, `get_history`, `get_fact`, `record_feedback`, `stats` (diagnostics) |
| O8 40 new regression tests — all pass in both envs | ✅ | `tests/plugins/memory/test_holographic_store_scope.py` |
| O9 Ruff clean, git diff --check clean | ✅ | 0 violations in modified code |

**Conclusion:** P0.4C.2 is complete. All `MemoryStore` read APIs enforce `RetrievalScope`. Maintenance/raw-SQL paths require `MaintenanceScope`. `namespace=None` without scope is rejected for `get_fact` and `record_feedback`. All 1,255 tests pass in both environments (1,207/48 no-NumPy; 1,254/1 NumPy).

### P0.4C.3 — Legacy shim removal ✅ COMPLETE

| Objective | Status | Evidence |
|---|---|---|
| O1 Remove `LegacyNamespaceShim` class from `scope.py` + `__all__` | ✅ | `plugins/memory/holographic/scope.py` — class removed, `__all__` updated |
| O2 Remove `LegacyNamespaceShim` imports from `store.py`, `__init__.py`, `retrieval.py` | ✅ | All imports removed; unused `_LEGACY_SHIM`/`self._legacy_shim` removed |
| O3 `_resolve_store_namespace()` rejects `MaintenanceScope`, conflicting scope+namespace | ✅ | `store.py` — `ValueError` on conflicting; scope wins on matching |
| O4 `_resolve_scope_params()` resolves `namespace=None` directly (no shim, no warning) | ✅ | `retrieval.py` — `namespace or ""`; docstring updated |
| O5 All provider call sites pass `self._retrieval_scope` | ✅ | `__init__.py` — `_refresh_scope()` binds scope; all call sites pass it |
| O6 6 shim tests removed from `test_holographic_scope_resolver.py` | ✅ | 6 tests removed; 32 resolver tests remain |
| O7 6 retriever shim tests reworded (no deprecation assertions) | ✅ | `test_holographic_scope_retriever.py` — behavior unchanged, shim references removed |
| O8 Conflicting scope+namespace rejected in store scope tests | ✅ | `test_holographic_store_scope.py` — conflicting rejected, matching accepted |
| O9 Full suites pass in both envs | ✅ | No NumPy: 1226/48; NumPy: 1273/1 (1274 total both) |
| O10 Ruff: 0 new violations; git diff --check clean | ✅ | 2 pre-existing violations in `retrieval.py` only |

**Conclusion:** P0.4C.3 is complete. `LegacyNamespaceShim` fully removed. Strict scope enforcement across all `MemoryStore` and `FactRetriever` retrieval APIs. All 1,274 tests pass in both environments.

### P0.4C.3A — Eliminate Residual Implicit Scope Fallback ✅ COMPLETE

| Objective | Status | Evidence |
|---|---|---|
| O1 Remove residual `namespace=None` → `""` fallback from ordinary runtime retrieval | ✅ | `store.py` `_resolve_store_namespace()` raises `ValueError` on `namespace=None`; `retrieval.py` `_resolve_scope_params()` removes `namespace or ""` |
| O2 Require valid `RetrievalScope` for all runtime-facing store/retriever reads | ✅ | All store read APIs and retriever methods require namespace/scope |
| O3 `system_prompt_block()` uses explicitly resolved scope; fails closed if identity unavailable | ✅ | `__init__.py` — `count_facts(scope=self._retrieval_scope)`, minimal block on `None`/`MaintenanceScope` |
| O4 Preserve authorized legacy empty-string namespace access | ✅ | `namespace=""` remains valid (default single-tenant, never unrestricted) |
| O5 Preserve conflicting namespace rejection | ✅ | `_resolve_store_namespace()` rejects mismatched scope+namespace |
| O6 Reject `MaintenanceScope` through ordinary runtime APIs | ✅ | `ValueError` raised for `MaintenanceScope` on ordinary reads/mutations |
| O7 Audit and migrate remaining namespace-only runtime callers | ✅ | 190 mechanical call-site fixes across 18 test files |
| O8 Reconcile test collection changes using actual collected test IDs | ✅ | 1274 total collected in both environments; matches P0.4C.3 baseline exactly |

**Test results:** No NumPy: 1226 passed, 48 skipped (1274 total). NumPy: 1273 passed, 1 skipped (1274 total). Zero regressions vs P0.4C.3 baseline.

**Ruff:** 2 pre-existing violations in `retrieval.py` only; 0 new violations; `git diff --check` clean.

---

### P0.4D — Consumer/Profile Isolation Hardening ✅ COMPLETE

| Objective | Status | Evidence |
|---|---|---|
| O1 Verify shared-memory category/relationship allowlists across runtime retrieval paths | ✅ | `retrieval.search()` allowlist before ranking; relationship helpers filter `namespace = ?` |
| O2 Unauthorized shared facts excluded before HRR bank selection and result limits | ✅ | Namespace-filtered WHERE clauses; shared-category pre-filtering |
| O3 Shared read never grants mutation permission | ✅ | `RetrievalScope` rejected for writes/`store.read()`; `MaintenanceScope` rejected by ordinary APIs |
| O4 Namespace restrictions during relationship traversal and evidence retrieval | ✅ | All relationship/evidence methods namespace-filtered |
| O5 Profile DB isolation incl. identical/symlink-resolved paths | ✅ | Per-profile `HERMES_HOME`; profile-scoped DBs |
| O6 Reproduce namespace sanitization / reserved-namespace collisions on synthetic DBs | ✅ | `_RESERVED_NAMESPACES` guard; collision tests |
| O7 Classify namespace-only callers (trusted internal / runtime-facing / maintenance) | ✅ | `store.read()`/`rebuild_all_vectors()` maintenance-only; runtime APIs require `RetrievalScope` |
| O8 Runtime-facing APIs require trusted scope, not caller-supplied namespaces | ✅ | `resolve_scope()` from trusted identity only; `namespace=None` rejected |
| O9 Raw SQL / global vector rebuild restricted to trusted internal or maintenance entry points | ✅ | `store.read()` requires `MaintenanceScope` |
| O10 Viewer authorization independent of namespace digest resolution | ✅ | Viewer re-derives digest from actual DB namespaces; equality match; 404 on mismatch |
| O11 Diagnostics cannot disclose unauthorized facts/entities/evidence/counts | ✅ | Provider `_diagnostics()` routes through namespace-scoped `store.stats()`; standalone `run_diagnostics` is maintenance CLI on a specific db_path |
| O12 Automatic recall, system_prompt_block, fact_store use consistent authorized scope | ✅ | Provider binds `self._retrieval_scope`; `count_facts(scope=self._retrieval_scope)` |
| O13 Preserve prompt caching, tool schemas, retrieval ranking, storage behavior | ✅ | All existing tests pass unchanged |
| O14 Fix demonstrated isolation defect: `store.stats()` global entities count | ✅ | `store.py stats()` entities count scoped via `fact_entities`/`facts` join |
| O15 Adversarial regression tests for isolation weaknesses | ✅ | `tests/plugins/memory/test_holographic_p04d_isolation.py` (2 tests) |
| O16 Full Holographic + input-provenance suites, both envs | ✅ | 1362 passed / 1 skipped in both envs; zero regressions |
| O17 Ruff + `git diff --check` clean | ✅ | 0 new violations; clean |

**Test results:** Both envs: 1362 passed, 1 skipped (1363 total). Baseline was 1360/1 (1361 total); delta +2 passed (new isolation tests).

---

### P0.4E — Final Scope and Isolation Validation ✅ COMPLETE

| Criterion | Status | Evidence |
|---|---|---|
| E1 Interpreters, NumPy, HRR availability verified in both envs | ✅ | Both: Python 3.13.18, NumPy 2.4.4, HRR=True |
| E2 Test collection counts reconciled, skips justified | ✅ | 1362/1 both; 1 skip = NumPy-gated degraded-mode test |
| E3 Namespace isolation, shared memory, profile collisions | ✅ | Covered by P0.4A–D enforcement |
| E4 Namespace-only callers restricted to trusted internal paths | ✅ | `store.read()`/`rebuild_all_vectors()` maintenance-only |
| E5 No implicit namespace fallback or model-controlled override | ✅ | `namespace=None` rejected; scope from trusted identity |
| E6 Maintenance, raw SQL, scoped counts, relationships, diagnostics, viewer | ✅ | Verified in P0.4C–D audit |
| E7 P0.2 storage integrity and P0.3 mutation guarantees preserved | ✅ | Mutation/atomicity tests pass |
| E8 Complete suites, Ruff, `git diff --check` | ✅ | 1362/1 both; Ruff clean; `git diff --check` clean |
| E9 Only demonstrated correctness defects fixed | ✅ | Only P0.4D `stats()` entities scoping fixed |
| E10 Deliverables with PASS/FAIL/BLOCKED per criterion | ✅ | Report + JSON; all 90 criteria PASS |

**P0.4E result:** All 90 P0.4 acceptance criteria PASS. No FAIL or BLOCKED. P0.4 formally CLOSED.

---

## 3. Future Phases (post-P0.4)

- **P0.5** — Next scope/isolation phase (not yet started)
- Graph-assisted retrieval reuse of `RetrievalScope` (formerly P0.4E concept)
- Hierarchical context composition of `RetrievalScope` instances (formerly P0.4F concept)

---

## 4. Environment & Test Commands

```bash
# No NumPy environment
.venv/bin/python -m pytest tests/plugins/memory/ tests/agent/test_memory_input_provenance.py -q

# NumPy environment
.venv-holographic-numpy/bin/python -m pytest tests/plugins/memory/ tests/agent/test_memory_input_provenance.py -q

# Ruff (modified/new files only — no unrelated cleanup)
python3 -m ruff check plugins/memory/holographic/store.py plugins/memory/holographic/scope.py plugins/memory/holographic/__init__.py tests/plugins/memory/test_holographic_store_scope.py

# git diff --check
git diff --check
```

**Note:** `source venv/bin/activate` does not work under `/bin/sh`. Use `. venv/bin/activate` (dot command) or call the interpreter directly.

---

## 5. Deliverables

| File | Status |
|---|---|
| `plugins/memory/holographic/research/scope/P0.4A-scope-audit.md` | ✅ Complete |
| `plugins/memory/holographic/research/scope/retrieval-scope-design.md` | ✅ Complete |
| `plugins/memory/holographic/research/scope/implementation-plan.md` | ✅ Complete (this document) |
| `plugins/memory/holographic/scope.py` | ✅ Complete (P0.4B) |
| `plugins/memory/holographic/__init__.py` | ✅ Modified (P0.4B + P0.4C.1 + P0.4C.3A) |
| `plugins/memory/holographic/retrieval.py` | ✅ Modified (P0.4C.1 + P0.4C.3 + P0.4C.3A) |
| `plugins/memory/holographic/store.py` | ✅ Modified (P0.4C.2 + P0.4C.3 + P0.4C.3A + P0.4D stats() entities scoping) |
| `tests/plugins/memory/test_holographic_scope_resolver.py` | ✅ Complete (P0.4B, 32 tests) |
| `tests/plugins/memory/test_holographic_scope_retriever.py` | ✅ Complete (P0.4C.1 + P0.4C.3, 25 tests) |
| `tests/plugins/memory/test_holographic_store_scope.py` | ✅ Complete (P0.4C.2 + P0.4C.3) |
| `plugins/memory/holographic/research/scope/P0.4B-scope-resolver-report.md` | ✅ Complete |
| `plugins/memory/holographic/research/scope/P0.4B-validation-results.json` | ✅ Complete |
| `plugins/memory/holographic/research/scope/P0.4C.1-retriever-report.md` | ✅ Complete |
| `plugins/memory/holographic/research/scope/P0.4C.1-validation-results.json` | ✅ Complete |
| `plugins/memory/holographic/research/scope/P0.4C.2-store-report.md` | ✅ Complete |
| `plugins/memory/holographic/research/scope/P0.4C.2-validation-results.json` | ✅ Complete |
| `plugins/memory/holographic/research/scope/P0.4C.3-strict-scope-report.md` | ✅ Complete |
| `plugins/memory/holographic/research/scope/P0.4C.3-validation-results.json` | ✅ Complete |
| `plugins/memory/holographic/research/scope/P0.4C.3A-scope-resolver-report.md` | ✅ Complete |
| `plugins/memory/holographic/research/scope/P0.4C.3A-validation-results.json` | ✅ Complete |
| `tests/plugins/memory/test_holographic_p04d_isolation.py` | ✅ Complete (2 isolation regression tests) |
| `tests/plugins/memory/test_holographic_store_scope.py` | ✅ Complete (40 tests) |
| `plugins/memory/holographic/research/scope/P0.4D-consumer-isolation-report.md` | ✅ Complete |
| `plugins/memory/holographic/research/scope/P0.4D-validation-results.json` | ✅ Complete |
| `plugins/memory/holographic/research/scope/P0.4E-final-validation-report.md` | ✅ Complete |
| `plugins/memory/holographic/research/scope/P0.4E-validation-results.json` | ✅ Complete |

---

## 6. Constraints Honored

- Python stdlib only for scope module; sqlite3 only elsewhere — no SQLAlchemy, no Alembic, no new dependencies
- No schema migrations, no namespace rekeying, no pruning, no new retrieval algorithms, no hierarchical context compilation
- No production database changes, no gateway restart, no commit, no push
- Synthetic databases only (`tmp_path`)
- P0.2 storage and P0.3 mutation-integrity guarantees preserved
- Profile-safe paths via `get_hermes_home()`/`display_hermes_home()` only
- No unrelated Ruff cleanup (pre-existing violations left untouched)
