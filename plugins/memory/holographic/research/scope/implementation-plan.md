# P0.4 — Implementation Plan

**Status:** P0.4A (audit/design) complete. P0.4B (scope + resolver implementation) complete. P0.4C (store/retriever enforcement) — next phase.

**Location:** `plugins/memory/holographic/research/scope/`
**Companion documents:** `P0.4A-scope-audit.md`, `retrieval-scope-design.md`, `P0.4B-scope-resolver-report.md`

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
| O11 Scope enforcement during candidate generation (defined) | ✅ | Defined; store/retriever refactoring reserved for P0.4C |
| O12 Scope validation, immutability, identity, collision, fail-closed tests | ✅ | 32 tests in `test_holographic_scope_resolver.py` |

**Conclusion:** P0.4A and P0.4B are complete. `RetrievalScope` is implemented, the trusted resolver is wired into provider initialization and tool calls, and all 1,210 tests pass in both environments.

---

## 2. Next Phase — P0.4C: Store and Retriever Scope Enforcement

Reserved per P0.4B constraint ("Do not perform broad store/retriever refactoring yet").

### P0.4C.1 — Store-level scope enforcement

1. Add `scope: RetrievalScope | None = None` parameter to `MemoryStore.search_facts`, `list_facts`, `stats`, `rebuild_all_vectors`, `get_fact`, `record_feedback`
2. Reject `namespace=None` without a scope (raise `ValueError`)
3. Legacy shim: `namespace=<str>` without scope accepted via `LegacyNamespaceShim` with deprecation warning
4. `store.read(sql)` — maintenance-only; require `MaintenanceScope` or deprecate
5. `namespace` parameter kept for backward compatibility during transition window

### P0.4C.2 — Retriever-level scope enforcement

6. Add `scope: RetrievalScope | None = None` parameter to `FactRetriever.search`, `probe`, `related`, `reason`, `contradict`
7. Scope applied during candidate generation (WHERE clause), before ranking and result limits
8. Reject `namespace=None` without a scope
9. Maintenance scopes (`MaintenanceScope`) may use `namespace=""` for cross-namespace
10. Ordinary scopes (`RetrievalScope`) always use concrete `namespace` filter

### P0.4C.3 — Legacy shim removal

11. Remove `LegacyNamespaceShim` and `namespace=None` defaults from all store/retriever methods
12. All callers pass `RetrievalScope` or concrete `namespace` string
13. Update `__init__.py` call sites to pass `self._retrieval_scope`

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
python3 -m ruff check plugins/memory/holographic/scope.py plugins/memory/holographic/__init__.py tests/plugins/memory/test_holographic_scope_resolver.py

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
| `plugins/memory/holographic/__init__.py` | ✅ Modified (P0.4B) |
| `tests/plugins/memory/test_holographic_scope_resolver.py` | ✅ Complete (P0.4B, 32 tests) |
| `plugins/memory/holographic/research/scope/P0.4B-scope-resolver-report.md` | ✅ Complete |
| `plugins/memory/holographic/research/scope/P0.4B-validation-results.json` | ✅ Complete |

---

## 6. Constraints Honored

- Python stdlib only for scope module; sqlite3 only elsewhere — no SQLAlchemy, no Alembic, no new dependencies
- No schema migrations, no namespace rekeying, no pruning, no new retrieval algorithms, no hierarchical context compilation
- No production database changes, no gateway restart, no commit, no push
- Synthetic databases only (`tmp_path`)
- P0.2 storage and P0.3 mutation-integrity guarantees preserved
- Profile-safe paths via `get_hermes_home()`/`display_hermes_home()` only
- No unrelated Ruff cleanup (5 pre-existing violations left untouched)
