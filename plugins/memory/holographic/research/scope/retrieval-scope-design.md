# Retrieval Scope Design — P0.4A Design Checkpoint

**Status:** Design only. No code changes, no migrations, no production changes.
**Scope:** `plugins/memory/holographic/retrieval.py`, `plugins/memory/holographic/store.py`, `plugins/memory/holographic/__init__.py`
**Constraint:** Audit/design checkpoint — do not implement schema migrations, namespace rekeying, pruning, new retrieval algorithms, or hierarchical context compilation.

---

## 1. Problem Statement

The holographic store (`MemoryStore`) and retriever (`FactRetriever`) are **namespace-aware but not namespace-enforcing**. Every public retrieval method accepts `namespace: str | None = None`, where `None` means "no namespace filter" — a read across ALL namespaces.

The provider (`HolographicMemoryProvider`) is currently the only trust boundary: `_handle_fact_store` binds `ns = self._namespace` once and threads it through every model-callable action. Confirmed weaknesses:

| # | Weakness | Vector |
|---|----------|--------|
| 1 | `FactRetriever.search(..., namespace=None)` leaks cross-namespace facts | retriever direct call |
| 2 | `store.read(sql)` unrestricted raw SQL | raw SQL escape hatch |
| 3 | `store.list_facts(namespace=None)` lists all namespaces | store direct call |
| 4 | `store.stats(namespace=None)` aggregates all namespaces | store direct call |
| 5 | `store.search_facts(..., namespace=None)` leaks cross-namespace | store direct call |
| 6 | `store.rebuild_all_vectors(namespace=None)` rebuilds all banks | maintenance path |

Per-profile `HERMES_HOME` gives file-level isolation; the `namespace` column gives logical isolation **only when every caller passes its namespace explicitly**. That guarantee does not hold today for direct store/retriever callers.

---

## 2. Design Goals

1. **No caller-supplied override.** Ordinary runtime retrieval must carry a resolved, immutable scope; `namespace=None` must be rejected for ordinary retrieval.
2. **Privileged maintenance carve-out.** Maintenance/backup/restore/diagnostics may opt into cross-namespace access explicitly and audited.
3. **Immutable, trusted scope.** `RetrievalScope` is resolved at runtime by the provider (not derived from caller input) and cannot be forged by a model/tool caller.
4. **Backward compatible.** Existing provider-mediated paths (the only supported runtime path) continue to work unchanged. Direct store/retriever callers with `namespace=None` get a controlled migration path.
5. **Preserve P0.2/P0.3 guarantees.** Transactions, tombstones, authorization (`FactUnavailableError`), relationship evidence, FTS5/HRR bank invariants all unchanged.
6. **No new dependencies.** Python stdlib dataclasses only; sqlite3 only.

---

## 3. Core Abstraction: `RetrievalScope`

Place in `plugins/memory/holographic/retrieval.py` (or a new `scope.py` module in the same package — decision deferred to implementation plan).

```python
from dataclasses import dataclass


@dataclass(frozen=True)
class RetrievalScope:
    """Immutable, trusted retrieval scope resolved at runtime.

    Never constructed from caller input. Resolved once per provider
    initialization and re-resolved per tool call when identity may have
    changed (e.g. gateway chat switch).
    """

    namespace: str
    """Active namespace filter. ``""`` means the default/shared namespace
    for single-tenant platforms; never ``None``."""

    is_maintenance: bool = False
    """When True, the caller is privileged maintenance/backup/restore and
    may opt into cross-namespace operations explicitly. Ordinary runtime
    retrieval must have ``is_maintenance=False``."""

    source: str = "provider"
    """Trusted origin of the scope: ``"provider"`` (resolved from session
    identity), ``"maintenance"`` (explicit maintenance opt-in), or
    ``"legacy"`` (backward-compat shim, deprecated)."""

    def __post_init__(self) -> None:
        if self.namespace is None:
            raise TypeError("RetrievalScope.namespace must be a str, not None")
        object.__setattr__(self, "namespace", self.namespace or "")

    @property
    def is_cross_namespace(self) -> bool:
        """True only for explicit maintenance cross-namespace access."""
        return self.is_maintenance and self.namespace == ""

    def for_namespace(self, namespace: str) -> "RetrievalScope":
        """Return a copy scoped to a different namespace (maintenance only).

        Ordinary retrieval scopes are immutable and cannot be retargeted;
        this is intentionally available only to maintenance code paths.
        """
        if not self.is_maintenance:
            raise PermissionError(
                "RetrievalScope retargeting is restricted to maintenance scopes"
            )
        return RetrievalScope(
            namespace=namespace,
            is_maintenance=True,
            source=self.source,
        )
```

### Design notes

- **Frozen dataclass** — cannot be mutated after construction.
- **`namespace` never `None`** — empty string `""` is the canonical "default namespace" for single-tenant platforms. This removes the `None` = "all namespaces" ambiguity at the type level.
- **`is_maintenance` flag** — the only way to express cross-namespace intent. Ordinary provider scopes always have `is_maintenance=False` and a concrete namespace.
- **`source`** — audit trail: who resolved this scope and when. Prevents confused-deputy attacks where a caller fabricates a scope.

---

## 4. Trusted Runtime Scope Resolver

### 4.1 Resolver contract

A single function (method on `HolographicMemoryProvider`) resolves the scope for every retrieval entry point:

```python
def _resolve_retrieval_scope(
    self,
    *,
    platform: str,
    chat_id: str | None,
    thread_id: str | None,
    agent_identity: str,
    maintenance: bool = False,
) -> RetrievalScope:
    """Resolve the trusted RetrievalScope for this session.

    - Ordinary retrieval: concrete namespace, is_maintenance=False.
    - Maintenance: may be cross-namespace (namespace="") only when
      maintenance=True is passed explicitly by a trusted internal caller.
    - Never derived from caller input; always from session identity.
    """
```

### 4.2 Resolution rules (carried forward from P0.4A audit §2.2)

| Condition | `namespace` | `is_maintenance` | `source` |
|---|---|---|---|
| `profile_isolation` disabled | `""` | `False` | `"provider"` |
| Not a multi-tenant platform | `""` | `False` | `"provider"` |
| Multi-tenant, no `chat_id` | `""` | `False` | `"provider"` + isolation blocked (no-op) |
| Multi-tenant, with `chat_id` | `sanitize("platform:chat_id[:thread_id]")` | `False` | `"provider"` |
| Maintenance explicit opt-in | `""` (cross-ns) or concrete | `True` | `"maintenance"` |

### 4.3 Where the resolver is called

1. **Provider `initialize()`** — once at startup, stored as `self._retrieval_scope`.
2. **`_handle_fact_store()`** — per tool call, re-resolved from current identity (covers gateway chat/session switches within a long-lived provider).
3. **Maintenance entry points** (`backup`, `restore`, `maintenance`, `diagnostics`) — opt in with `maintenance=True` when cross-namespace access is required.

The provider never accepts a `RetrievalScope` from a caller. It always constructs one internally from session identity.

---

## 5. Retriever + Store Enforcement

### 5.1 `FactRetriever` changes (design only)

Every retrieval method gains a `scope: RetrievalScope` parameter (or accepts `namespace` only as a deprecated legacy shim):

```python
def search(
    self,
    query: str,
    *,
    scope: RetrievalScope | None = None,
    category: str | None = None,
    min_trust: float = 0.3,
    limit: int = 10,
    namespace: str | None = None,  # deprecated legacy shim
) -> list[dict]:
```

Enforcement rules:

- If `scope` is provided: use `scope.namespace` as the SQL filter. If `scope.is_cross_namespace`, allow no filter (maintenance only).
- If `scope` is `None` and `namespace` is `None`: raise `ValueError` ("RetrievalScope required — ordinary retrieval cannot be unscoped").
- If `scope` is `None` and `namespace` is given: legacy shim path, emits deprecation warning, uses `namespace` as-is (backward compat, migration window).
- `scope.is_maintenance=False` with `namespace=""` → treat as concrete default namespace (not cross-namespace).

Same treatment for `probe`, `related`, `reason`, `contradict`.

### 5.2 `MemoryStore` changes (design only)

Same pattern for `search_facts`, `list_facts`, `stats`, `read`, `rebuild_all_vectors`:

- `read(sql, params)` — raw SQL has no namespace concept. Design: add an optional `scope` parameter; when `scope` is ordinary (not maintenance), the caller must attest the SQL is namespace-safe (e.g. by passing `namespace=scope.namespace` separately). The `read` escape hatch remains for maintenance only; ordinary callers must use typed methods.
- `rebuild_all_vectors(namespace=None)` — maintenance-only when `None`; ordinary callers must pass a concrete namespace or a maintenance scope.

### 5.3 Relationship queries

`list_relationships` / `traverse` in `relationships.py` already accept `namespace`. Bring them under the same `RetrievalScope` discipline: ordinary calls require a scope; maintenance may opt into cross-namespace.

---

## 6. Ordinary vs Privileged Access

| Access type | Who | `is_maintenance` | Cross-namespace allowed? | Example |
|---|---|---|---|---|
| Ordinary runtime retrieval | Model/tool via provider | `False` | No | `search`, `probe`, `list`, `stats` |
| Shared-memory read | Provider, caller's own namespace | `False` | No (reads `__shared__` explicitly) | `prefetch`, `get` shared |
| Maintenance/backup/restore | Internal CLI/gateway ops | `True` | Yes, explicit | `restore` into staging, cross-ns integrity check |
| Diagnostics (read-only) | Internal | `True` (optional) | Yes, explicit | `run_diagnostics` across namespaces |
| Raw `store.read` | Maintenance only | `True` | Yes | Ad-hoc integrity queries |

**Key invariant:** a model-callable path can never produce `is_maintenance=True`. Only the provider's internal maintenance entry points can.

---

## 7. Backward Compatibility & Migration

### 7.1 What breaks

- Direct `FactRetriever`/`MemoryStore` calls with `namespace=None` (tests, scripts, internal maintenance code).
- `store.read(sql)` without namespace attestation.

### 7.2 Migration path (deprecated shim, not implemented in this checkpoint)

During a transition window:
- `namespace=None` + no `scope` → `ValueError` for new code; legacy callers pass `namespace=""` or a concrete string.
- `namespace=<concrete string>` without `scope` → accepted with deprecation warning.
- `namespace=None` + `scope` → scope wins.

After the window: remove `namespace=None` default entirely; all retrieval requires `RetrievalScope`.

### 7.3 Viewer

Viewer routes (`/api/*`) already resolve namespace server-side via `_resolve_required_namespace` (digest → raw namespace) and filter `WHERE namespace = ?`. Audit only — no changes required in this checkpoint, but viewer should eventually consume `RetrievalScope` for consistency.

---

## 8. Adversarial Regression Test Definitions (do not implement)

These tests validate the design; implementation deferred to P0.4 implementation phase.

| Test | Scenario | Expected |
|---|---|---|
| `test_namespace_none_rejected` | `retriever.search("q", namespace=None)` with no scope | `ValueError` |
| `test_cross_namespace_leak_blocked` | Provider A calls retriever directly with B's namespace | Only A's facts returned |
| *test_maintenance_opt_in_explicit* | Maintenance scope with `namespace=""` | Cross-namespace read allowed |
| *test_scope_immutable* | Mutate `RetrievalScope` field | `FrozenInstanceError` |
| *test_scope_none_forbidden* | Construct `RetrievalScope(namespace=None)` | `TypeError` |
| *test_model_cannot_forge_scope* | Model supplies fake namespace in `fact_store` args | Provider ignores it, uses `self._namespace` |
| *test_stale_scope_after_chat_switch* | Provider re-initialized with new chat_id | New scope reflects new namespace |
| *test_maintenance_cannot_be_forged_by_model* | `fact_store` action sets `maintenance=true` | Ignored; provider controls flag |
| `test_raw_read_without_scope` | `store.read(sql)` with no scope/namespace | Rejected or maintenance-only |

---

## 9. Forward-Looking: Graph-Assisted & Hierarchical Retrieval

Deferred pending separate approval (P0.4 non-goals here). When implemented:

- Graph-assisted retrieval (traverse relationship edges) reuses `RetrievalScope.namespace` as the edge-filter; cross-namespace traversal requires `is_maintenance=True`.
- Hierarchical context compilation (parent/child scopes) can compose `RetrievalScope` instances: child inherits parent's namespace unless explicitly retargeted (maintenance only).
- No schema migrations, no new retrieval algorithms in this checkpoint.

---

## 10. Constraints Honored

- Python stdlib dataclasses only; no SQLAlchemy/Alembic; no new dependencies.
- No schema migrations, no namespace rekeying, no pruning, no new retrieval algorithms.
- Synthetic databases only for any validation; no production changes.
- P0.2 storage and P0.3 mutation-integrity guarantees preserved (transactions, tombstones, authorization, relationship evidence, FTS5/HRR banks).

---

## Deliverables

- `plugins/memory/holographic/research/scope/P0.4A-scope-audit.md` (completed)
- `plugins/memory/holographic/research/scope/retrieval-scope-design.md` (this document)
- `plugins/memory/holographic/research/scope/implementation-plan.md` (next)
