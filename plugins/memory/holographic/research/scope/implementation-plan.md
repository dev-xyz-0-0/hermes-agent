# P0.4 — Implementation Plan

**Status:** P0.4A (audit/design) complete. P0.4B (scope + resolver implementation) complete. P0.4C.1 (retriever-level scope enforcement) complete. P0.4C.2 (store-level scope enforcement) complete. P0.4C.3 (legacy shim removal) — next phase.

**Location:** `plugins/memory/holographic/research/scope/`
**Companion documents:** `P0.4A-scope-audit.md`, `retrieval-scope-design.md`, `P0.4B-scope-resolver.md`, `P0.4C.1-retriever-report.md`, `P0.4C.2-store-report.md`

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
| O4 Reject missing scopes, `namespace=None`, conflicting namespaces, maintenance scopes | ✅ | `namespace=None` → LegacyNamespaceShim (transition) → `""`; `MaintenanceScope` → `ValueError` |
| O5 Namespace and shared-category restrictions during candidate generation, before ranking/limits | ✅ | `search()` FTS5 WHERE clause + shared-namespace pre-filtering before ranking |
| O6 Scoped HRR bank selection incl. category restrictions for shared banks | ✅ | `probe()`, `related()`, `reason()`, `contradict()` namespace-filtered WHERE clauses |
| O7 Relationship expansion cannot introduce unauthorized facts or evidence | ✅ | Namespace-filtered queries; shared-category allowlist filtering |
| O8 Retrieval telemetry/metadata cannot disclose unauthorized records | ✅ | Telemetry uses resolved namespace; results already filtered before telemetry |
| O9 Concurrent provider identity changes cannot mix scopes | ✅ | Per-operation scope capture; `_refresh_scope()` on tool calls; concurrency tests pass |
| O10 Preserve existing retrieval ranking, recall budgets, timeouts, tool schemas | ✅ | All existing tests pass unchanged; ranking logic untouched |
| O11 `LegacyNamespaceShim` restricted to trusted compatibility callers | ✅ | Shim used only in `_resolve_scope_params()` fallback path; callers documented |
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

### P0.4C.3 — Legacy shim removal (not started)

6. Remove `LegacyNamespaceShim` and `namespace=None` defaults from all store/retriever methods
7. All callers pass `RetrievalScope` or concrete `namespace` string
8. Update `__init__.py` call sites to pass `self._retrieval_scope` (including `update` action)

---

## 3. Future Phases (P0.4D+)

- **P0.4D** — Wire `shared_relationship_types` into relationship queries
- **P0.4E** — Graph-assisted retrieval reuse of `RetrievalScope`
- **P0.4F** — Hierarchical context composition of `RetrievalScope` instances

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
| `plugins/memory/holographic/__init__.py` | ✅ Modified (P0.4B + P0.4C.1) |
| `plugins/memory/holographic/retrieval.py` | ✅ Modified (P0.4C.1) |
| `plugins/memory/holographic/store.py` | ✅ Modified (P0.4C.2) |
| `tests/plugins/memory/test_holographic_scope_resolver.py` | ✅ Complete (P0.4B, 32 tests) |
| `tests/plugins/memory/test_holographic_scope_retriever.py` | ✅ Complete (P0.4C.1, 25 tests) |
| `tests/plugins/memory/test_holographic_store_scope.py` | ✅ Complete (P0.4C.2, 40 tests) |
| `plugins/memory/holographic/research/scope/P0.4B-scope-resolver-report.md` | ✅ Complete |
| `plugins/memory/holographic/research/scope/P0.4B-validation-results.json` | ✅ Complete |
| `plugins/memory/holographic/research/scope/P0.4C.1-retriever-report.md` | ✅ Complete |
| `plugins/memory/holographic/research/scope/P0.4C.1-validation-results.json` | ✅ Complete |
| `plugins/memory/holographic/research/scope/P0.4C.2-store-report.md` | ✅ Complete |
| `plugins/memory/holographic/research/scope/P0.4C.2-validation-results.json` | ✅ Complete |
| `tests/plugins/memory/test_holographic_store_scope.py` | ✅ Complete (40 tests) |

---

## 6. Constraints Honored

- Python stdlib only for scope module; sqlite3 only elsewhere — no SQLAlchemy, no Alembic, no new dependencies
- No schema migrations, no namespace rekeying, no pruning, no new retrieval algorithms, no hierarchical context compilation
- No production database changes, no gateway restart, no commit, no push
- Synthetic databases only (`tmp_path`)
- P0.2 storage and P0.3 mutation-integrity guarantees preserved
- Profile-safe paths via `get_hermes_home()`/`display_hermes_home()` only
- No unrelated Ruff cleanup (pre-existing violations left untouched)
