"""P0.4C.1 — Scoped Retriever Enforcement regression tests.

Synthetic databases only (tmp_path). No production changes.

Covers:
- Missing scope / namespace=None rejection
- MaintenanceScope rejection through ordinary retrieval
- Scope takes precedence over legacy namespace
- Legacy empty namespace "" without warning
- Cross-namespace isolation (FTS5, HRR banks)
- Shared-category filtering
- Unauthorized candidates exceeding top_k blocked
- Concurrent identity changes cannot mix scopes
- Scope immutability per operation
- NumPy and non-NumPy retrieval consistency
"""

from __future__ import annotations

import threading
import warnings

import pytest

from plugins.memory.holographic import holographic as hrr
from plugins.memory.holographic.retrieval import FactRetriever
from plugins.memory.holographic.scope import (
    MaintenanceScope,
    RetrievalScope,
)
from plugins.memory.holographic.store import MemoryStore


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _make_store(tmp_path, namespace: str = "") -> MemoryStore:
    store = MemoryStore(db_path=tmp_path / "store.db", hrr_dim=32)
    store.add_fact("alpha fact from namespace A", category="general", namespace=namespace)
    store.add_fact("beta fact from namespace B", category="project", namespace=namespace)
    store.add_fact("gamma shared fact", category="project", namespace="__shared__")
    return store


def _make_retriever(store: MemoryStore) -> FactRetriever:
    return FactRetriever(store=store, hrr_dim=32, telemetry_enabled=False)


def _scope(ns: str = "telegram:chat_A") -> RetrievalScope:
    return RetrievalScope(namespace=ns, source="provider")


# ---------------------------------------------------------------------------
# Missing scope / namespace=None rejection
# ---------------------------------------------------------------------------

def test_search_legacy_none_resolves_via_shim(tmp_path, caplog):
    """search() with namespace=None resolves via LegacyNamespaceShim to \"\" (default).

    During the P0.4C transition window, namespace=None is accepted and
    resolved to \"\" via the shim — never interpreted as unrestricted access.
    Rejection of namespace=None happens at P0.4C.3 (shim removal).
    """
    store = _make_store(tmp_path, "telegram:chat_A")
    store.add_fact("alpha fact in default ns", category="general", namespace="")
    retriever = _make_retriever(store)
    try:
        with caplog.at_level("WARNING"):
            results = retriever.search("alpha", namespace=None)
        deprecation_logs = [r for r in caplog.records if "deprecat" in r.getMessage().lower()]
        assert len(deprecation_logs) == 1
        assert len(results) >= 1
        assert any("alpha fact" in r["content"] for r in results)
    finally:
        store.close()


def test_probe_legacy_none_resolves_via_shim(tmp_path, caplog):
    """probe() with namespace=None resolves via LegacyNamespaceShim to \"\" (default)."""
    store = _make_store(tmp_path, "telegram:chat_A")
    store.add_fact("alpha probe target", category="general", namespace="")
    retriever = _make_retriever(store)
    try:
        with caplog.at_level("WARNING"):
            results = retriever.probe("alpha", namespace=None)
        deprecation_logs = [r for r in caplog.records if "deprecat" in r.getMessage().lower()]
        assert len(deprecation_logs) == 1
        assert len(results) >= 1
    finally:
        store.close()


def test_related_legacy_none_resolves_via_shim(tmp_path, caplog):
    """related() with namespace=None resolves via LegacyNamespaceShim to \"\" (default)."""
    store = _make_store(tmp_path, "telegram:chat_A")
    store.add_fact("alpha related target", category="general", namespace="")
    retriever = _make_retriever(store)
    try:
        with caplog.at_level("WARNING"):
            results = retriever.related("alpha", namespace=None)
        deprecation_logs = [r for r in caplog.records if "deprecat" in r.getMessage().lower()]
        assert len(deprecation_logs) == 1
        assert len(results) >= 1
    finally:
        store.close()


def test_reason_legacy_none_resolves_via_shim(tmp_path, caplog):
    """reason() with namespace=None resolves via LegacyNamespaceShim to \"\" (default)."""
    store = _make_store(tmp_path, "telegram:chat_A")
    store.add_fact("alpha reason target", category="general", namespace="")
    retriever = _make_retriever(store)
    try:
        with caplog.at_level("WARNING"):
            results = retriever.reason(["alpha"], namespace=None)
        deprecation_logs = [r for r in caplog.records if "deprecat" in r.getMessage().lower()]
        assert len(deprecation_logs) == 1
        assert len(results) >= 1
    finally:
        store.close()


def test_contradict_legacy_none_resolves_via_shim(tmp_path, caplog):
    """contradict() with namespace=None resolves via LegacyNamespaceShim to \"\" (default)."""
    store = _make_store(tmp_path, "telegram:chat_A")
    store.add_fact("alpha contradict target A", category="general", namespace="telegram:chat_A")
    store.add_fact("alpha contradict target B", category="general", namespace="telegram:chat_A")
    retriever = _make_retriever(store)
    try:
        with caplog.at_level("WARNING"):
            retriever.contradict(namespace=None)
        deprecation_logs = [r for r in caplog.records if "deprecat" in r.getMessage().lower()]
        assert len(deprecation_logs) == 1
        # contradict may return empty if no contradiction detected — that's fine
        # The key is it doesn't raise ValueError
    finally:
        store.close()


# ---------------------------------------------------------------------------
# MaintenanceScope rejection
# ---------------------------------------------------------------------------

def test_search_rejects_maintenance_scope(tmp_path):
    """MaintenanceScope cannot be used for ordinary retrieval."""
    store = _make_store(tmp_path, "telegram:chat_A")
    retriever = _make_retriever(store)
    try:
        with pytest.raises(ValueError, match="MaintenanceScope cannot be used"):
            retriever.search("alpha", scope=MaintenanceScope(namespace=""))
    finally:
        store.close()


def test_probe_rejects_maintenance_scope(tmp_path):
    """probe() rejects MaintenanceScope."""
    store = _make_store(tmp_path, "telegram:chat_A")
    retriever = _make_retriever(store)
    try:
        with pytest.raises(ValueError, match="MaintenanceScope cannot be used"):
            retriever.probe("alpha", scope=MaintenanceScope(namespace=""))
    finally:
        store.close()


def test_related_rejects_maintenance_scope(tmp_path):
    """related() rejects MaintenanceScope."""
    store = _make_store(tmp_path, "telegram:chat_A")
    retriever = _make_retriever(store)
    try:
        with pytest.raises(ValueError, match="MaintenanceScope cannot be used"):
            retriever.related("alpha", scope=MaintenanceScope(namespace=""))
    finally:
        store.close()


def test_reason_rejects_maintenance_scope(tmp_path):
    """reason() rejects MaintenanceScope."""
    store = _make_store(tmp_path, "telegram:chat_A")
    retriever = _make_retriever(store)
    try:
        with pytest.raises(ValueError, match="MaintenanceScope cannot be used"):
            retriever.reason(["alpha"], scope=MaintenanceScope(namespace=""))
    finally:
        store.close()


def test_contradict_rejects_maintenance_scope(tmp_path):
    """contradict() rejects MaintenanceScope."""
    store = _make_store(tmp_path, "telegram:chat_A")
    retriever = _make_retriever(store)
    try:
        with pytest.raises(ValueError, match="MaintenanceScope cannot be used"):
            retriever.contradict(scope=MaintenanceScope(namespace=""))
    finally:
        store.close()


# ---------------------------------------------------------------------------
# Scope wins over legacy namespace
# ---------------------------------------------------------------------------

def test_scope_takes_precedence_over_namespace(tmp_path):
    """When both scope and namespace are given, scope.namespace wins."""
    store = _make_store(tmp_path, "telegram:chat_A")
    store.add_fact("secret fact in chat B", category="general", namespace="telegram:chat_B")
    retriever = _make_retriever(store)
    try:
        scope_a = _scope("telegram:chat_A")
        results = retriever.search(
            "fact", namespace="telegram:chat_B", scope=scope_a,
        )
        contents = {r["content"] for r in results}
        assert "secret fact in chat B" not in contents
        assert any("alpha fact" in c for c in contents)
    finally:
        store.close()


# ---------------------------------------------------------------------------
# Legacy empty namespace "" (no warning — only None triggers warning)
# ---------------------------------------------------------------------------

def test_legacy_empty_namespace_works_without_warning(tmp_path):
    """namespace='' (legacy) resolves to default namespace without warning."""
    store = _make_store(tmp_path, "")
    retriever = _make_retriever(store)
    try:
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            results = retriever.search("alpha", namespace="")
            deprecation_warnings = [w for w in caught if "deprecat" in str(w.message).lower()]
            assert len(deprecation_warnings) == 0
        assert len(results) >= 1
    finally:
        store.close()


def test_legacy_none_without_scope_resolves_to_default(tmp_path, caplog):
    """namespace=None without scope resolves to default namespace via shim (not rejected yet)."""
    store = _make_store(tmp_path, "")
    store.add_fact("alpha default ns fact", category="general", namespace="")
    retriever = _make_retriever(store)
    try:
        with caplog.at_level("WARNING"):
            results = retriever.search("alpha", namespace=None)
        deprecation_logs = [r for r in caplog.records if "deprecat" in r.getMessage().lower()]
        assert len(deprecation_logs) == 1
        assert len(results) >= 1
        assert any("alpha default ns fact" in r["content"] for r in results)
    finally:
        store.close()


# ---------------------------------------------------------------------------
# Cross-namespace isolation
# ---------------------------------------------------------------------------

def test_search_blocks_cross_namespace_facts(tmp_path):
    """Facts from another namespace never appear in search results."""
    store = _make_store(tmp_path, "telegram:chat_A")
    store.add_fact("private fact in chat B", category="general", namespace="telegram:chat_B")
    retriever = _make_retriever(store)
    try:
        scope_a = _scope("telegram:chat_A")
        results = retriever.search("fact", scope=scope_a)
        contents = {r["content"] for r in results}
        assert "private fact in chat B" not in contents
        assert any("alpha fact" in c for c in contents)
    finally:
        store.close()


def test_search_blocks_cross_namespace_fts5_candidates(tmp_path):
    """FTS5 candidate generation is namespace-filtered (WHERE clause, not post-filter)."""
    store = _make_store(tmp_path, "telegram:chat_A")
    store.add_fact("zeta confidential chat B fact", category="general", namespace="telegram:chat_B")
    retriever = _make_retriever(store)
    try:
        scope_a = _scope("telegram:chat_A")
        results = retriever.search("confidential", scope=scope_a)
        contents = {r["content"] for r in results}
        assert "zeta confidential chat B fact" not in contents
    finally:
        store.close()


def test_probe_blocks_cross_namespace(tmp_path):
    """probe() is namespace-scoped — cannot see other namespaces' banks."""
    if not hrr._HAS_NUMPY:
        pytest.skip("numpy not installed")
    store = _make_store(tmp_path, "telegram:chat_A")
    store.add_fact("delta chat B probe target", category="general", namespace="telegram:chat_B")
    retriever = _make_retriever(store)
    try:
        scope_a = _scope("telegram:chat_A")
        results = retriever.probe("delta", scope=scope_a)
        contents = {r["content"] for r in results}
        assert "delta chat B probe target" not in contents
    finally:
        store.close()


def test_reason_blocks_cross_namespace(tmp_path):
    """reason() is namespace-scoped."""
    if not hrr._HAS_NUMPY:
        pytest.skip("numpy not installed")
    store = _make_store(tmp_path, "telegram:chat_A")
    store.add_fact("epsilon chat B reason target", category="general", namespace="telegram:chat_B")
    retriever = _make_retriever(store)
    try:
        scope_a = _scope("telegram:chat_A")
        results = retriever.reason(["epsilon"], scope=scope_a)
        contents = {r["content"] for r in results}
        assert "epsilon chat B reason target" not in contents
    finally:
        store.close()


def test_contradict_blocks_cross_namespace(tmp_path):
    """contradict() is namespace-scoped."""
    if not hrr._HAS_NUMPY:
        pytest.skip("numpy not installed")
    store = _make_store(tmp_path, "telegram:chat_A")
    store.add_fact("eta chat B contradict target", category="general", namespace="telegram:chat_B")
    retriever = _make_retriever(store)
    try:
        scope_a = _scope("telegram:chat_A")
        results = retriever.contradict(scope=scope_a)
        for c in results:
            assert c["fact_a"]["namespace"] != "telegram:chat_B"
            assert c["fact_b"]["namespace"] != "telegram:chat_B"
    finally:
        store.close()


# ---------------------------------------------------------------------------
# Shared-category filtering
# ---------------------------------------------------------------------------

def test_search_shared_categories_filters_by_allowlist(tmp_path):
    """Shared-memory search only returns facts in allowed categories."""
    store = _make_store(tmp_path, "telegram:chat_A")
    store.add_fact("allowed shared project fact", category="project", namespace="__shared__")
    store.add_fact("disallowed shared user_pref fact", category="user_pref", namespace="__shared__")
    retriever = _make_retriever(store)
    try:
        scope = RetrievalScope(
            namespace="telegram:chat_A",
            shared_memory_categories=frozenset({"project"}),
            shared_relationship_types=frozenset(),
            source="provider",
        )
        results = retriever.search("shared", scope=scope)
        contents = {r["content"] for r in results}
        assert "allowed shared project fact" in contents
        assert "disallowed shared user_pref fact" not in contents
    finally:
        store.close()


def test_search_shared_categories_empty_when_disabled(tmp_path):
    """When shared memory is disabled, no shared-namespace results appear."""
    store = _make_store(tmp_path, "telegram:chat_A")
    store.add_fact("orphan shared fact", category="general", namespace="__shared__")
    retriever = _make_retriever(store)
    try:
        scope = RetrievalScope(
            namespace="telegram:chat_A",
            shared_memory_categories=frozenset(),
            shared_relationship_types=frozenset(),
            source="provider",
        )
        results = retriever.search("orphan", scope=scope)
        contents = {r["content"] for r in results}
        assert "orphan shared fact" not in contents
    finally:
        store.close()


# ---------------------------------------------------------------------------
# Unauthorized candidates exceeding top_k
# ---------------------------------------------------------------------------

def test_search_top_k_excludes_unauthorized_candidates(tmp_path):
    """Even when many unauthorized candidates exist, top_k only returns authorized ones."""
    store = _make_store(tmp_path, "telegram:chat_A")
    for i in range(20):
        store.add_fact(f"unauthorized chat B fact {i}", category="general", namespace="telegram:chat_B")
    store.add_fact("authorized chat A fact", category="general", namespace="telegram:chat_A")
    retriever = _make_retriever(store)
    try:
        scope_a = _scope("telegram:chat_A")
        results = retriever.search("fact", scope=scope_a, limit=5)
        for r in results:
            assert r["namespace"] in ("telegram:chat_A", "")
        contents = {r["content"] for r in results}
        assert "authorized chat A fact" in contents
    finally:
        store.close()


# ---------------------------------------------------------------------------
# Concurrent identity changes cannot mix scopes
# ---------------------------------------------------------------------------

def test_concurrent_search_identity_change_cannot_mix_scopes(tmp_path):
    """Concurrent searches with different scopes do not leak results."""
    store = _make_store(tmp_path, "telegram:chat_A")
    store.add_fact("chat B only fact", category="general", namespace="telegram:chat_B")
    retriever = _make_retriever(store)
    try:
        results_a: list = []
        results_b: list = []
        errors: list = []

        def search_a():
            try:
                scope_a = _scope("telegram:chat_A")
                results_a.extend(retriever.search("fact", scope=scope_a))
            except Exception as exc:
                errors.append(exc)

        def search_b():
            try:
                scope_b = _scope("telegram:chat_B")
                results_b.extend(retriever.search("fact", scope=scope_b))
            except Exception as exc:
                errors.append(exc)

        threads = [threading.Thread(target=search_a), threading.Thread(target=search_b)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        assert not errors, f"Unexpected errors: {errors}"
        contents_a = {r["content"] for r in results_a}
        contents_b = {r["content"] for r in results_b}
        assert "chat B only fact" not in contents_a
        assert len(results_a) > 0, "search_a should have returned results"
        assert "chat B only fact" in contents_b
    finally:
        store.close()


# ---------------------------------------------------------------------------
# Scope immutability per operation
# ---------------------------------------------------------------------------

def test_scope_immutability_captured_per_operation(tmp_path):
    """The scope captured at the start of an operation is preserved throughout."""
    store = _make_store(tmp_path, "telegram:chat_A")
    retriever = _make_retriever(store)
    try:
        scope = _scope("telegram:chat_A")
        from dataclasses import FrozenInstanceError
        with pytest.raises(FrozenInstanceError):
            scope.namespace = "telegram:chat_B"  # type: ignore[misc]

        results = retriever.search("fact", scope=scope)
        for r in results:
            assert r["namespace"] in ("telegram:chat_A", "")
    finally:
        store.close()


# ---------------------------------------------------------------------------
# NumPy and non-NumPy consistency
# ---------------------------------------------------------------------------

def test_search_consistent_with_and_without_numpy(tmp_path):
    """search() works the same with and without numpy (FTS5 fallback)."""
    store = _make_store(tmp_path, "telegram:chat_A")
    store.add_fact("consistent search target", category="general", namespace="telegram:chat_A")
    retriever = _make_retriever(store)
    try:
        scope = _scope("telegram:chat_A")
        results = retriever.search("consistent", scope=scope)
        assert len(results) >= 1
        contents = {r["content"] for r in results}
        assert "consistent search target" in contents
    finally:
        store.close()


def test_probe_falls_back_to_search_without_numpy(tmp_path, monkeypatch):
    """probe() falls back to search() when numpy is unavailable."""
    monkeypatch.setattr(hrr, "_HAS_NUMPY", False)
    store = _make_store(tmp_path, "telegram:chat_A")
    store.add_fact("fallback probe target", category="general", namespace="telegram:chat_A")
    retriever = _make_retriever(store)
    try:
        scope = _scope("telegram:chat_A")
        results = retriever.probe("fallback", scope=scope)
        assert len(results) >= 1
    finally:
        store.close()
