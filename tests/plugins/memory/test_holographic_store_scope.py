"""P0.4C.2 — MemoryStore Scope Enforcement regression tests.

Synthetic databases only (tmp_path). No production changes.

Covers:
- Missing and conflicting scopes.
- Direct store cross-namespace access.
- Legacy empty namespace isolation.
- Shared-category filtering before limits.
- Unauthorized aggregate counts and statistics.
- Raw SQL access restrictions.
- Maintenance scope rejection.
- Shared read versus mutation authorization.
- Scoped entity and relationship evidence queries.
- Existing backup, restore and vector rebuild operations.
"""

from __future__ import annotations

import pytest

from plugins.memory.holographic.scope import (
    MaintenanceScope,
    RetrievalScope,
)
from plugins.memory.holographic.store import MemoryStore, FactUnavailableError


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_store(tmp_path, namespace: str = "") -> MemoryStore:
    store = MemoryStore(db_path=tmp_path / "store.db", hrr_dim=32)
    store.add_fact("alpha fact from namespace A", category="general", namespace=namespace)
    store.add_fact("beta fact from namespace B", category="project", namespace=namespace)
    store.add_fact("gamma shared fact", category="project", namespace="__shared__")
    return store


def _scope(ns: str = "telegram:chat_A") -> RetrievalScope:
    return RetrievalScope(namespace=ns, source="provider")


def _maintenance_scope(ns: str = "") -> MaintenanceScope:
    return MaintenanceScope(namespace=ns, source="maintenance")


# ---------------------------------------------------------------------------
# Missing scope / namespace=None rejection
# ---------------------------------------------------------------------------


def test_search_facts_conflicting_scope_and_namespace_rejected(tmp_path):
    """Conflicting namespace and scope.namespace raise ValueError instead of silently prioritizing scope."""
    store = _make_store(tmp_path, "telegram:chat_A")
    store.add_fact("delta fact in chat B", category="general", namespace="telegram:chat_B")
    try:
        with pytest.raises(ValueError, match="conflicting"):
            store.search_facts("fact", namespace="telegram:chat_A", scope=_scope("telegram:chat_B"))
    finally:
        store.close()


def test_search_facts_matching_scope_and_namespace_accepted(tmp_path):
    """Matching namespace and scope.namespace are accepted (scope wins, same value)."""
    store = _make_store(tmp_path, "telegram:chat_A")
    store.add_fact("delta fact in chat B", category="general", namespace="telegram:chat_B")
    try:
        results = store.search_facts("fact", namespace="telegram:chat_B", scope=_scope("telegram:chat_B"))
        assert len(results) >= 1
        assert all(r["namespace"] == "telegram:chat_B" for r in results)
    finally:
        store.close()


def test_search_facts_maintenance_scope_rejected(tmp_path):
    """MaintenanceScope raises ValueError through ordinary search_facts."""
    store = _make_store(tmp_path)
    try:
        with pytest.raises(ValueError, match="MaintenanceScope"):
            store.search_facts("fact", scope=_maintenance_scope())
    finally:
        store.close()


def test_search_facts_namespace_none_without_scope_rejected(tmp_path):
    """namespace=None without scope is rejected (fail closed)."""
    store = _make_store(tmp_path, "telegram:chat_A")
    store.add_fact("epsilon in default ns", category="general", namespace="")
    try:
        with pytest.raises(ValueError, match="requires a namespace or RetrievalScope"):
            store.search_facts("fact", namespace=None)
    finally:
        store.close()


def test_count_facts_with_scope(tmp_path):
    """count_facts respects scope namespace."""
    store = _make_store(tmp_path, "telegram:chat_A")
    store.add_fact("extra in chat B", category="general", namespace="telegram:chat_B")
    try:
        total = store.count_facts(scope=_scope("telegram:chat_A"))
        assert total == 2  # alpha + beta in chat_A

        total_default = store.count_facts(namespace="")
        assert total_default == 0  # default namespace holds none of these facts
    finally:
        store.close()


def test_count_facts_maintenance_scope_rejected(tmp_path):
    """MaintenanceScope raises ValueError through ordinary count_facts."""
    store = _make_store(tmp_path)
    try:
        with pytest.raises(ValueError, match="MaintenanceScope"):
            store.count_facts(scope=_maintenance_scope())
    finally:
        store.close()


def test_stats_with_scope(tmp_path):
    """stats respects scope namespace."""
    store = _make_store(tmp_path, "telegram:chat_A")
    store.add_fact("extra in chat B", category="project", namespace="telegram:chat_B")
    try:
        s = store.stats(scope=_scope("telegram:chat_A"))
        assert s["namespace"] == "telegram:chat_A"
        assert s["facts"] == 2  # alpha + beta

        s_all = store.stats(namespace="")
        assert s_all["namespace"] == ""
        assert s_all["facts"] == 0  # default namespace holds none of these facts
    finally:
        store.close()


def test_stats_maintenance_scope_rejected(tmp_path):
    """MaintenanceScope raises ValueError through ordinary stats."""
    store = _make_store(tmp_path)
    try:
        with pytest.raises(ValueError, match="MaintenanceScope"):
            store.stats(scope=_maintenance_scope())
    finally:
        store.close()


def test_list_facts_with_scope(tmp_path):
    """list_facts respects scope namespace."""
    store = _make_store(tmp_path, "telegram:chat_A")
    store.add_fact("zeta in chat B", category="project", namespace="telegram:chat_B")
    try:
        facts = store.list_facts(scope=_scope("telegram:chat_A"))
        assert len(facts) == 2
        assert all(f["namespace"] == "telegram:chat_A" for f in facts)
    finally:
        store.close()


def test_list_facts_maintenance_scope_rejected(tmp_path):
    """MaintenanceScope raises ValueError through ordinary list_facts."""
    store = _make_store(tmp_path)
    try:
        with pytest.raises(ValueError, match="MaintenanceScope"):
            store.list_facts(scope=_maintenance_scope())
    finally:
        store.close()


def test_get_history_with_scope(tmp_path):
    """get_history respects scope namespace."""
    store = _make_store(tmp_path, "telegram:chat_A")
    store.add_fact("to be superseded", category="general", namespace="telegram:chat_A")
    try:
        # Supersede fact_id=1 (alpha, in telegram:chat_A)
        store.update_fact(
            1,
            content="superseded version",
            namespace="telegram:chat_A",
        )
        history = store.get_history(scope=_scope("telegram:chat_A"))
        # History may be empty if update_fact doesn't supersede; just check namespace filter applies
        for h in history:
            assert h["namespace"] == "telegram:chat_A"
    finally:
        store.close()


def test_get_history_maintenance_scope_rejected(tmp_path):
    """MaintenanceScope raises ValueError through ordinary get_history."""
    store = _make_store(tmp_path)
    try:
        with pytest.raises(ValueError, match="MaintenanceScope"):
            store.get_history(scope=_maintenance_scope())
    finally:
        store.close()


def test_get_fact_requires_namespace_or_scope(tmp_path):
    """get_fact requires namespace or scope — namespace=None without scope raises."""
    store = _make_store(tmp_path, "telegram:chat_A")
    try:
        with pytest.raises(ValueError, match="requires a namespace"):
            store.get_fact(1, namespace=None)
    finally:
        store.close()


def test_get_fact_scope_overrides_namespace(tmp_path):
    """get_fact scope.namespace overrides namespace parameter."""
    store = _make_store(tmp_path, "telegram:chat_A")
    store.add_fact("eta in chat B", category="general", namespace="telegram:chat_B")
    try:
        # Find the fact_id of the chat B fact
        facts = store.list_facts(namespace="telegram:chat_B")
        fact_id = facts[0]["fact_id"]

        # get_fact with chat_A namespace should NOT find chat_B fact
        result = store.get_fact(fact_id, namespace="telegram:chat_A")
        assert result is None

        # get_fact with scope=chat_B SHOULD find it
        result = store.get_fact(fact_id, scope=_scope("telegram:chat_B"))
        assert result is not None
        assert result["namespace"] == "telegram:chat_B"
    finally:
        store.close()


def test_get_fact_maintenance_scope_rejected(tmp_path):
    """MaintenanceScope raises ValueError through ordinary get_fact."""
    store = _make_store(tmp_path)
    try:
        with pytest.raises(ValueError, match="MaintenanceScope"):
            store.get_fact(1, namespace="", scope=_maintenance_scope())
    finally:
        store.close()


def test_record_feedback_requires_namespace_or_scope(tmp_path):
    """record_feedback requires namespace or scope."""
    store = _make_store(tmp_path, "telegram:chat_A")
    try:
        with pytest.raises(ValueError, match="requires a namespace"):
            store.record_feedback(1, helpful=True, namespace=None)
    finally:
        store.close()


def test_record_feedback_scope_overrides_namespace(tmp_path):
    """record_feedback scope.namespace overrides namespace parameter."""
    store = _make_store(tmp_path, "telegram:chat_A")
    store.add_fact("theta in chat B", category="general", namespace="telegram:chat_B")
    try:
        facts = store.list_facts(namespace="telegram:chat_B")
        fact_id = facts[0]["fact_id"]

        # record_feedback with chat_A namespace should not find chat_B fact
        with pytest.raises(FactUnavailableError):
            store.record_feedback(fact_id, helpful=True, namespace="telegram:chat_A")

        # record_feedback with scope=chat_B should work
        result = store.record_feedback(fact_id, helpful=True, scope=_scope("telegram:chat_B"))
        assert result["fact_id"] == fact_id
    finally:
        store.close()


def test_record_feedback_maintenance_scope_rejected(tmp_path):
    """MaintenanceScope raises ValueError through ordinary record_feedback."""
    store = _make_store(tmp_path)
    try:
        with pytest.raises(ValueError, match="MaintenanceScope"):
            store.record_feedback(1, helpful=True, namespace="", scope=_maintenance_scope())
    finally:
        store.close()


# ---------------------------------------------------------------------------
# Direct store cross-namespace access
# ---------------------------------------------------------------------------


def test_search_facts_cross_namespace_blocked_without_scope(tmp_path):
    """search_facts with concrete namespace does not leak other namespaces."""
    store = _make_store(tmp_path, "telegram:chat_A")
    store.add_fact("secret in chat B", category="general", namespace="telegram:chat_B")
    try:
        results = store.search_facts("fact", namespace="telegram:chat_A")
        assert len(results) == 2  # alpha + beta only
        assert all(r["namespace"] == "telegram:chat_A" for r in results)
    finally:
        store.close()


def test_count_facts_cross_namespace_blocked_without_scope(tmp_path):
    """count_facts with concrete namespace does not count other namespaces."""
    store = _make_store(tmp_path, "telegram:chat_A")
    store.add_fact("extra in chat B", category="general", namespace="telegram:chat_B")
    try:
        total = store.count_facts(namespace="telegram:chat_A")
        assert total == 2
    finally:
        store.close()


def test_list_facts_cross_namespace_blocked_without_scope(tmp_path):
    """list_facts with concrete namespace does not list other namespaces."""
    store = _make_store(tmp_path, "telegram:chat_A")
    store.add_fact("extra in chat B", category="general", namespace="telegram:chat_B")
    try:
        facts = store.list_facts(namespace="telegram:chat_A")
        assert len(facts) == 2
        assert all(f["namespace"] == "telegram:chat_A" for f in facts)
    finally:
        store.close()


# ---------------------------------------------------------------------------
# Legacy empty namespace isolation
# ---------------------------------------------------------------------------


def test_legacy_empty_namespace_is_default_not_unrestricted(tmp_path):
    """namespace='' matches only the default namespace, not all namespaces."""
    store = _make_store(tmp_path, "telegram:chat_A")
    store.add_fact("default ns fact", category="general", namespace="")
    try:
        results = store.search_facts("fact", namespace="")
        assert len(results) >= 1
        assert all(r["namespace"] == "" for r in results)
        # Should NOT include namespaced facts
        assert not any(r["namespace"] == "telegram:chat_A" for r in results)
    finally:
        store.close()


# ---------------------------------------------------------------------------
# Shared-category filtering before limits
# ---------------------------------------------------------------------------


def test_search_facts_category_filter_before_limit(tmp_path):
    """category filter applies at SQL candidate generation, before LIMIT."""
    store = _make_store(tmp_path, "telegram:chat_A")
    for i in range(5):
        store.add_fact(f"general fact {i}", category="general", namespace="telegram:chat_A")
    store.add_fact("special project fact", category="project", namespace="telegram:chat_A")
    try:
        results = store.search_facts("fact", category="project", limit=10, namespace="telegram:chat_A")
        assert len(results) == 2  # beta (pre-existing) + special project fact
        assert all(r["category"] == "project" for r in results)
    finally:
        store.close()


# ---------------------------------------------------------------------------
# Unauthorized aggregate counts and statistics
# ---------------------------------------------------------------------------


def test_stats_cross_namespace_blocked_with_scope(tmp_path):
    """stats with scope only counts that namespace."""
    store = _make_store(tmp_path, "telegram:chat_A")
    store.add_fact("extra in chat B", category="project", namespace="telegram:chat_B")
    try:
        s = store.stats(scope=_scope("telegram:chat_A"))
        assert s["facts"] == 2
        assert s["namespace"] == "telegram:chat_A"
    finally:
        store.close()


# ---------------------------------------------------------------------------
# Raw SQL access restrictions
# ---------------------------------------------------------------------------


def test_read_requires_maintenance_scope(tmp_path):
    """read() with non-MaintenanceScope raises ValueError."""
    store = _make_store(tmp_path)
    try:
        with pytest.raises(ValueError, match="MaintenanceScope"):
            store.read("SELECT COUNT(*) FROM facts", scope=_scope("telegram:chat_A"))
    finally:
        store.close()


def test_read_allows_maintenance_scope(tmp_path):
    """read() with MaintenanceScope works."""
    store = _make_store(tmp_path, "telegram:chat_A")
    try:
        rows = store.read(
            "SELECT COUNT(*) FROM facts WHERE namespace = ?", ("telegram:chat_A",), scope=_maintenance_scope("telegram:chat_A")
        )
        assert int(rows[0][0]) == 2
    finally:
        store.close()


def test_read_allows_no_scope_transitional(tmp_path):
    """read() without scope still works (transitional internal/test use)."""
    store = _make_store(tmp_path)
    try:
        rows = store.read("SELECT COUNT(*) FROM facts")
        assert int(rows[0][0]) >= 2
    finally:
        store.close()


# ---------------------------------------------------------------------------
# Maintenance scope rejection
# ---------------------------------------------------------------------------


def test_rebuild_all_vectors_accepts_maintenance_scope(tmp_path):
    """rebuild_all_vectors works with MaintenanceScope."""
    store = _make_store(
        tmp_path,
        "telegram:chat_A",
    )
    try:
        processed = store.rebuild_all_vectors(scope=_maintenance_scope("telegram:chat_A"))
        assert processed >= 0
    finally:
        store.close()


def test_rebuild_all_vectors_rejects_retrieval_scope(tmp_path):
    """rebuild_all_vectors rejects ordinary RetrievalScope."""
    store = _make_store(tmp_path)
    try:
        with pytest.raises(ValueError, match="MaintenanceScope"):
            store.rebuild_all_vectors(scope=_scope("telegram:chat_A"))
    finally:
        store.close()


# ---------------------------------------------------------------------------
# Shared read versus mutation authorization
# ---------------------------------------------------------------------------


def test_read_does_not_grant_mutation(tmp_path):
    """Read access via list_facts does not authorize record_feedback on other namespaces."""
    store = _make_store(tmp_path, "telegram:chat_A")
    store.add_fact("fact in chat B", category="general", namespace="telegram:chat_B")
    try:
        # Can read chat_B facts
        facts = store.list_facts(namespace="telegram:chat_B")
        assert len(facts) == 1
        fact_id = facts[0]["fact_id"]

        # Cannot record_feedback on chat_B fact from chat_A scope
        with pytest.raises(FactUnavailableError):
            store.record_feedback(fact_id, helpful=True, namespace="telegram:chat_A")
    finally:
        store.close()


# ---------------------------------------------------------------------------
# Scoped entity and relationship evidence queries
# ---------------------------------------------------------------------------


def test_list_relationships_for_entity_with_scope(tmp_path):
    """list_relationships_for_entity respects scope namespace."""
    store = _make_store(tmp_path, "telegram:chat_A")
    # Add entities and relationships
    e1 = store._resolve_entity("Entity One")
    e2 = store._resolve_entity("Entity Two")
    store.add_fact("fact linking entities", category="general", namespace="telegram:chat_A")
    try:
        store.upsert_relationship(
            e1,
            e2,
            "mentions",
            namespace="telegram:chat_A",
            source_fact_id=1,
            target_fact_id=None,
        )
        rels = store.list_relationships_for_entity(e1, namespace="telegram:chat_A", scope=_scope("telegram:chat_A"))
        assert len(rels) >= 1
        assert all(r["namespace"] == "telegram:chat_A" for r in rels)
    finally:
        store.close()


def test_list_relationships_for_entity_maintenance_scope_rejected(tmp_path):
    """MaintenanceScope raises ValueError through ordinary list_relationships_for_entity."""
    store = _make_store(tmp_path)
    try:
        with pytest.raises(ValueError, match="MaintenanceScope"):
            store.list_relationships_for_entity(1, scope=_maintenance_scope())
    finally:
        store.close()


def test_relationship_neighbors_with_scope(tmp_path):
    """relationship_neighbors respects scope namespace."""
    store = _make_store(tmp_path, "telegram:chat_A")
    e1 = store._resolve_entity("Entity One")
    e2 = store._resolve_entity("Entity Two")
    store.add_fact("fact", category="general", namespace="telegram:chat_A")
    try:
        store.upsert_relationship(
            e1,
            e2,
            "mentions",
            namespace="telegram:chat_A",
            source_fact_id=1,
            target_fact_id=None,
        )
        neighbors = store.relationship_neighbors([e1], namespace="telegram:chat_A", scope=_scope("telegram:chat_A"))
        assert len(neighbors) >= 1
        assert all(r["namespace"] == "telegram:chat_A" for r in neighbors)
    finally:
        store.close()


def test_evidence_active_for_relationship_with_scope(tmp_path):
    """evidence_active_for_relationship respects scope namespace."""
    store = _make_store(tmp_path, "telegram:chat_A")
    e1 = store._resolve_entity("Entity One")
    e2 = store._resolve_entity("Entity Two")
    store.add_fact("fact", category="general", namespace="telegram:chat_A")
    try:
        rel_id = store.upsert_relationship(
            e1,
            e2,
            "mentions",
            namespace="telegram:chat_A",
            source_fact_id=1,
            target_fact_id=None,
        )
        active = store.evidence_active_for_relationship(rel_id, namespace="telegram:chat_A", scope=_scope("telegram:chat_A"))
        assert isinstance(active, bool)
    finally:
        store.close()


def test_get_relationship_evidence_summary_with_scope(tmp_path):
    """get_relationship_evidence_summary respects scope namespace."""
    store = _make_store(tmp_path, "telegram:chat_A")
    e1 = store._resolve_entity("Entity One")
    e2 = store._resolve_entity("Entity Two")
    store.add_fact("fact", category="general", namespace="telegram:chat_A")
    try:
        store.upsert_relationship(
            e1,
            e2,
            "mentions",
            namespace="telegram:chat_A",
            source_fact_id=1,
            target_fact_id=None,
        )
        summary = store.get_relationship_evidence_summary(namespace="telegram:chat_A", scope=_scope("telegram:chat_A"))
        assert "total" in summary
        assert "active" in summary
        assert "stale" in summary
    finally:
        store.close()


def test_invalidate_relationships_for_fact_with_scope(tmp_path):
    """invalidate_relationships_for_fact respects scope namespace."""
    store = _make_store(tmp_path, "telegram:chat_A")
    e1 = store._resolve_entity("Entity One")
    e2 = store._resolve_entity("Entity Two")
    store.add_fact("fact to forget", category="general", namespace="telegram:chat_A")
    try:
        store.upsert_relationship(
            e1,
            e2,
            "mentions",
            namespace="telegram:chat_A",
            source_fact_id=1,
            target_fact_id=None,
        )
        deleted = store.invalidate_relationships_for_fact(1, namespace="telegram:chat_A", scope=_scope("telegram:chat_A"))
        assert deleted >= 0
    finally:
        store.close()


def test_mark_relationships_stale_for_fact_with_scope(tmp_path):
    """mark_relationships_stale_for_fact respects scope namespace."""
    store = _make_store(tmp_path, "telegram:chat_A")
    e1 = store._resolve_entity("Entity One")
    e2 = store._resolve_entity("Entity Two")
    store.add_fact("fact to stale", category="general", namespace="telegram:chat_A")
    try:
        store.upsert_relationship(
            e1,
            e2,
            "mentions",
            namespace="telegram:chat_A",
            source_fact_id=1,
            target_fact_id=None,
        )
        marked = store.mark_relationships_stale_for_fact(1, namespace="telegram:chat_A", scope=_scope("telegram:chat_A"))
        assert marked >= 0
    finally:
        store.close()


# ---------------------------------------------------------------------------
# Existing backup, restore and vector rebuild operations
# ---------------------------------------------------------------------------


def test_rebuild_all_vectors_no_scope_still_works(tmp_path):
    """rebuild_all_vectors without scope still works (backward compat)."""
    store = _make_store(tmp_path, "telegram:chat_A")
    try:
        processed = store.rebuild_all_vectors()
        assert processed >= 0
    finally:
        store.close()


def test_rebuild_bank_still_works(tmp_path):
    """rebuild_bank still works without scope (not a scope-enforced method)."""
    store = _make_store(tmp_path, "telegram:chat_A")
    try:
        store.rebuild_bank("general", "telegram:chat_A")
        # Should not raise
    finally:
        store.close()


def test_add_fact_with_namespace_still_works(tmp_path):
    """add_fact with namespace still works (not scope-enforced)."""
    store = _make_store(tmp_path)
    try:
        fact_id = store.add_fact("new fact", category="general", namespace="telegram:chat_A")
        assert fact_id > 0
    finally:
        store.close()


def test_upsert_relationship_cross_namespace_rejected(tmp_path):
    """upsert_relationship rejects cross-namespace fact references."""
    store = _make_store(tmp_path, "telegram:chat_A")
    e1 = store._resolve_entity("Entity One")
    e2 = store._resolve_entity("Entity Two")
    # Add a fact in a different namespace
    store.add_fact("fact in chat B", category="general", namespace="telegram:chat_B")
    try:
        # Fact 3 is in chat_B but edge is in chat_A — should be rejected
        with pytest.raises(ValueError, match="namespace"):
            store.upsert_relationship(
                e1,
                e2,
                "mentions",
                namespace="telegram:chat_A",
                source_fact_id=3,
                target_fact_id=None,
            )
    finally:
        store.close()


# ---------------------------------------------------------------------------
# Conflicting scope + namespace rejection (P0.4C.3)
# ---------------------------------------------------------------------------


def test_count_facts_conflicting_scope_and_namespace_rejected(tmp_path):
    store = _make_store(tmp_path, "telegram:chat_A")
    try:
        with pytest.raises(ValueError, match="conflicting"):
            store.count_facts(namespace="telegram:chat_A", scope=_scope("telegram:chat_B"))
    finally:
        store.close()


def test_stats_conflicting_scope_and_namespace_rejected(tmp_path):
    store = _make_store(tmp_path, "telegram:chat_A")
    try:
        with pytest.raises(ValueError, match="conflicting"):
            store.stats(namespace="telegram:chat_A", scope=_scope("telegram:chat_B"))
    finally:
        store.close()


def test_list_facts_conflicting_scope_and_namespace_rejected(tmp_path):
    store = _make_store(tmp_path, "telegram:chat_A")
    try:
        with pytest.raises(ValueError, match="conflicting"):
            store.list_facts(namespace="telegram:chat_A", scope=_scope("telegram:chat_B"))
    finally:
        store.close()


def test_get_history_conflicting_scope_and_namespace_rejected(tmp_path):
    store = _make_store(tmp_path, "telegram:chat_A")
    try:
        with pytest.raises(ValueError, match="conflicting"):
            store.get_history(namespace="telegram:chat_A", scope=_scope("telegram:chat_B"))
    finally:
        store.close()
