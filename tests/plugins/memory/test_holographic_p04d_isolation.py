"""P0.4D — Shared Memory, Profile and Consumer Isolation regression tests.

Synthetic databases only (tmp_path). No production changes.

Covers the demonstrated isolation defect:
- MemoryStore.stats() entities count must be scoped to the requested namespace
  (the entities table is global and has no namespace column).
"""

from __future__ import annotations

from plugins.memory.holographic.scope import RetrievalScope
from plugins.memory.holographic.store import MemoryStore


def _scope(ns: str = "telegram:chat_A") -> RetrievalScope:
    return RetrievalScope(namespace=ns, source="provider")


def _seed_two_namespaces(store: MemoryStore) -> None:
    """Seed one entity-linked fact in chat_A and one in chat_B."""
    fact_a = store.add_fact("alpha fact", category="general", namespace="telegram:chat_A")
    entity_a = store._resolve_entity("Entity Alpha")
    store._link_fact_entity(fact_a, entity_a)

    fact_b = store.add_fact("beta fact", category="general", namespace="telegram:chat_B")
    entity_b = store._resolve_entity("Entity Beta")
    store._link_fact_entity(fact_b, entity_b)


def test_stats_entities_scoped_to_namespace(tmp_path):
    """stats() entities count only entities linked to facts in the requested namespace.

    The entities table is global (no namespace column), so a naive COUNT(*) FROM
    entities leaks cross-namespace entity totals into a per-namespace stats()
    response. Regression test for the P0.4D isolation defect.
    """
    store = MemoryStore(db_path=tmp_path / "store.db", hrr_dim=32)
    try:
        _seed_two_namespaces(store)

        s_a = store.stats(scope=_scope("telegram:chat_A"))
        assert s_a["namespace"] == "telegram:chat_A"
        assert s_a["facts"] == 1
        assert s_a["entities"] == 1, s_a  # only Entity Alpha, not Entity Beta

        s_b = store.stats(scope=_scope("telegram:chat_B"))
        assert s_b["namespace"] == "telegram:chat_B"
        assert s_b["facts"] == 1
        assert s_b["entities"] == 1, s_b  # only Entity Beta
    finally:
        store.close()


def test_stats_default_namespace_excludes_named_namespaces(tmp_path):
    """stats(namespace='') counts only default-namespace facts/entities, never global totals."""
    store = MemoryStore(db_path=tmp_path / "store.db", hrr_dim=32)
    try:
        _seed_two_namespaces(store)

        s_default = store.stats(namespace="")
        assert s_default["namespace"] == ""
        assert s_default["facts"] == 0
        assert s_default["entities"] == 0, s_default  # no default-namespace facts/entities
    finally:
        store.close()
