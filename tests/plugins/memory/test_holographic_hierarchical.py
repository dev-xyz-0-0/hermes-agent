"""P2.3 — L0/L1/L2 hierarchical retrieval over topic indexes.

Covers HierarchicalRetriever.retrieve(), topic relevance scoring, fact
deduplication across topics, token-budget compliance, namespace isolation,
MaintenanceScope rejection, and the fact_store `topic_retrieve` action gate.

All databases are isolated temp SQLite; nothing is persisted outside tmp_path.
"""

from __future__ import annotations

import json

import pytest

from plugins.memory.holographic.hierarchical import (
    FactEntry,
    HierarchicalRetriever,
    _topic_relevance,
)
from plugins.memory.holographic.scope import MaintenanceScope, RetrievalScope
from plugins.memory.holographic.store import MemoryStore
from plugins.memory.holographic.topic_index import Topic

# ---------------------------------------------------------------------------
# Fixtures / helpers
# ---------------------------------------------------------------------------


@pytest.fixture
def store(tmp_path):
    db = tmp_path / "hier.db"
    s = MemoryStore(db_path=str(db), hrr_dim=32)
    yield s
    s.close()


def _add_topic(
    store,
    namespace="n1",
    topic_id="proj:alpha",
    topic_type="project",
    name="Alpha Project",
    keywords=("alpha",),
    entity_keywords=("alpha",),
):
    return store.topic_create(
        topic_id=topic_id,
        topic_type=topic_type,
        name=name,
        namespace=namespace,
        keywords=list(keywords),
        entity_keywords=list(entity_keywords),
    )


def _add_fact(store, content, namespace, category="tool", tags=""):
    return store.add_fact(
        content=content,
        category=category,
        tags=tags,
        namespace=namespace,
    )


def _compile(store, topic_id, namespace="n1"):
    return store.topic_compile(topic_id=topic_id, namespace=namespace)


def _retrieve(store, query, namespace="n1", **kwargs):
    retriever = HierarchicalRetriever(store=store)
    return retriever.retrieve(query, namespace=namespace, **kwargs)


def _build_n1(store):
    # n1: project Alpha, tool UV, preference Theme
    _add_topic(
        store,
        namespace="n1",
        topic_id="proj:alpha",
        topic_type="project",
        name="Alpha Project",
        keywords=("alpha", "hermes"),
        entity_keywords=("alpha", "hermes"),
    )
    _add_topic(
        store,
        namespace="n1",
        topic_id="tool:uv",
        topic_type="tool",
        name="UV Tool",
        keywords=("uv", "python"),
        entity_keywords=("uv",),
    )
    _add_topic(
        store,
        namespace="n1",
        topic_id="pref:theme",
        topic_type="preference",
        name="Theme Preference",
        keywords=("theme", "dark"),
        entity_keywords=("theme",),
    )

    _add_fact(store, "I use Hermes for the Alpha project", namespace="n1", category="project")
    _add_fact(store, "I use uv for Python packaging", namespace="n1", category="tool")
    _add_fact(store, "I prefer the dark theme for the editor", namespace="n1", category="user_pref")
    # Cross-topic fact: mentions both hermes and uv → matches proj:alpha and tool:uv
    _add_fact(store, "Hermes and uv together for the Alpha build", namespace="n1", category="general")

    _compile(store, "proj:alpha", "n1")
    _compile(store, "tool:uv", "n1")
    _compile(store, "pref:theme", "n1")


# ---------------------------------------------------------------------------
# Topic relevance scoring
# ---------------------------------------------------------------------------


class TestTopicRelevance:
    def test_relevance_in_range(self):
        topic = Topic(
            topic_id="proj:alpha",
            topic_type="project",
            name="Alpha Project",
            path="project/alpha",
            namespace="n1",
            keywords=("alpha", "hermes"),
            entity_keywords=("alpha",),
        )
        rel = _topic_relevance(topic, frozenset({"alpha"}))
        assert 0.0 <= rel <= 1.0

    def test_relevance_zero_for_unrelated(self):
        topic = Topic(
            topic_id="tool:uv",
            topic_type="tool",
            name="UV Tool",
            path="tool/uv",
            namespace="n1",
            keywords=("uv",),
            entity_keywords=("uv",),
        )
        assert _topic_relevance(topic, frozenset({"alpha"})) == 0.0

    def test_relevance_full_for_exact_match(self):
        topic = Topic(
            topic_id="proj:alpha",
            topic_type="project",
            name="Alpha Project",
            path="project/alpha",
            namespace="n1",
            keywords=("alpha", "project"),
            entity_keywords=("alpha",),
        )
        assert _topic_relevance(topic, frozenset({"alpha", "project"})) == 1.0

    def test_relevance_empty_query(self):
        topic = Topic(
            topic_id="proj:alpha",
            topic_type="project",
            name="Alpha Project",
            path="project/alpha",
            namespace="n1",
            keywords=("alpha",),
            entity_keywords=(),
        )
        assert _topic_relevance(topic, frozenset()) == 0.0


# ---------------------------------------------------------------------------
# L0/L1/L2 end-to-end
# ---------------------------------------------------------------------------


class TestHierarchicalRetrieve:
    def test_l0_returns_relevant_topics(self):
        store = MemoryStore(db_path=":memory:", hrr_dim=32)
        try:
            _build_n1(store)
            result = _retrieve(store, "alpha project")
            topic_ids = {t.topic_id for t in result.l0_topics}
            assert "proj:alpha" in topic_ids
            alpha = next(t for t in result.l0_topics if t.topic_id == "proj:alpha")
            assert alpha.relevance > 0
            assert result.topics_searched >= 1
        finally:
            store.close()

    def test_l1_overviews_have_fact_ids(self):
        store = MemoryStore(db_path=":memory:", hrr_dim=32)
        try:
            _build_n1(store)
            result = _retrieve(store, "alpha project")
            alpha_overview = next(o for o in result.l1_overviews if o.topic_id == "proj:alpha")
            assert alpha_overview.fact_count >= 1
            assert all(isinstance(fid, int) for fid in alpha_overview.fact_ids)
        finally:
            store.close()

    def test_l2_full_facts_have_content_and_entities(self):
        store = MemoryStore(db_path=":memory:", hrr_dim=32)
        try:
            _build_n1(store)
            result = _retrieve(store, "alpha project")
            assert len(result.l2_facts) >= 1
            fact = result.l2_facts[0]
            assert isinstance(fact, FactEntry)
            assert fact.content
            assert fact.category
            assert isinstance(fact.entities, tuple)
            assert fact.trust_score >= 0.0
        finally:
            store.close()

    def test_dedup_across_topics(self):
        store = MemoryStore(db_path=":memory:", hrr_dim=32)
        try:
            _build_n1(store)
            result = _retrieve(store, "hermes")
            l2_ids = [f.fact_id for f in result.l2_facts]
            assert len(l2_ids) == len(set(l2_ids)), f"duplicate fact IDs in L2: {l2_ids}"
            contents = " ".join(f.content for f in result.l2_facts)
            assert "Hermes and uv together" in contents
        finally:
            store.close()

    def test_multi_topic_fact_membership(self):
        store = MemoryStore(db_path=":memory:", hrr_dim=32)
        try:
            _build_n1(store)
            result = _retrieve(store, "hermes uv build")
            cross = [f for f in result.l2_facts if "Hermes and uv together" in f.content]
            assert cross, "cross-topic fact should be retrieved"
            assert len(cross[0].topic_ids) >= 2, f"fact should belong to multiple topics: {cross[0].topic_ids}"
        finally:
            store.close()

    def test_empty_query_returns_empty(self):
        store = MemoryStore(db_path=":memory:", hrr_dim=32)
        try:
            _build_n1(store)
            result = _retrieve(store, "")
            assert result.l0_topics == ()
            assert result.l1_overviews == ()
            assert result.l2_facts == ()
            assert result.total_facts == 0
        finally:
            store.close()

    def test_no_matching_topic_returns_empty(self):
        store = MemoryStore(db_path=":memory:", hrr_dim=32)
        try:
            _build_n1(store)
            result = _retrieve(store, "zzzunknownqqq")
            assert result.l0_topics == ()
            assert result.l2_facts == ()
        finally:
            store.close()


# ---------------------------------------------------------------------------
# Token budget
# ---------------------------------------------------------------------------


class TestTokenBudget:
    def test_budget_respected(self):
        store = MemoryStore(db_path=":memory:", hrr_dim=32)
        try:
            _build_n1(store)
            result = _retrieve(store, "alpha", token_budget=50)
            # Very small budget: header alone may consume most; L2 omitted.
            assert result.estimated_tokens <= 50 or result.l2_facts == ()
        finally:
            store.close()

    def test_oversized_fact_omitted_not_truncated(self):
        store = MemoryStore(db_path=":memory:", hrr_dim=32)
        try:
            _build_n1(store)
            store.add_fact(content="x" * 5000, category="project", namespace="n1")
            _compile(store, "proj:alpha", "n1")
            result = _retrieve(store, "alpha", token_budget=200)
            for f in result.l2_facts:
                assert len(f.content) < 5000
        finally:
            store.close()

    def test_estimated_tokens_within_budget_when_facts_fit(self):
        store = MemoryStore(db_path=":memory:", hrr_dim=32)
        try:
            _build_n1(store)
            result = _retrieve(store, "alpha project", token_budget=700)
            assert result.estimated_tokens <= result.token_budget
        finally:
            store.close()


# ---------------------------------------------------------------------------
# Namespace isolation
# ---------------------------------------------------------------------------


class TestNamespaceIsolation:
    def test_facts_isolated_by_namespace(self):
        store_a = MemoryStore(db_path=":memory:", hrr_dim=32)
        store_b = MemoryStore(db_path=":memory:", hrr_dim=32)
        try:
            _add_topic(
                store_a,
                namespace="ns_a",
                topic_id="proj:alpha",
                topic_type="project",
                name="Alpha",
                keywords=("alpha",),
                entity_keywords=("alpha",),
            )
            _add_fact(store_a, "Alpha secret fact", namespace="ns_a", category="project")
            _compile(store_a, "proj:alpha", "ns_a")

            _add_topic(
                store_b,
                namespace="ns_b",
                topic_id="proj:alpha",
                topic_type="project",
                name="Alpha",
                keywords=("alpha",),
                entity_keywords=("alpha",),
            )
            _add_fact(store_b, "Beta secret fact", namespace="ns_b", category="project")
            _compile(store_b, "proj:alpha", "ns_b")

            ra = _retrieve(store_a, "alpha", namespace="ns_a")
            rb = _retrieve(store_b, "alpha", namespace="ns_b")
            contents_a = " ".join(f.content for f in ra.l2_facts)
            contents_b = " ".join(f.content for f in rb.l2_facts)
            assert "Alpha secret fact" in contents_a
            assert "Alpha secret fact" not in contents_b
            assert "Beta secret fact" in contents_b
            assert "Beta secret fact" not in contents_a
            assert ra.namespace == "ns_a"
            assert rb.namespace == "ns_b"
        finally:
            store_a.close()
            store_b.close()


# ---------------------------------------------------------------------------
# Scope validation
# ---------------------------------------------------------------------------


class TestScopeValidation:
    def test_maintenance_scope_rejected(self):
        store = MemoryStore(db_path=":memory:", hrr_dim=32)
        try:
            _add_topic(
                store,
                namespace="n1",
                topic_id="proj:alpha",
                topic_type="project",
                name="Alpha",
                keywords=("alpha",),
                entity_keywords=("alpha",),
            )
            _add_fact(store, "Alpha fact", namespace="n1", category="project")
            _compile(store, "proj:alpha", "n1")
            scope = MaintenanceScope(namespace="", source="maintenance")
            with pytest.raises(ValueError):
                HierarchicalRetriever(store=store).retrieve("alpha", namespace="n1", scope=scope)
        finally:
            store.close()

    def test_retrieval_scope_accepted(self):
        store = MemoryStore(db_path=":memory:", hrr_dim=32)
        try:
            _add_topic(
                store,
                namespace="n1",
                topic_id="proj:alpha",
                topic_type="project",
                name="Alpha",
                keywords=("alpha",),
                entity_keywords=("alpha",),
            )
            _add_fact(store, "Alpha fact", namespace="n1", category="project")
            _compile(store, "proj:alpha", "n1")
            scope = RetrievalScope(namespace="n1", source="provider")
            result = HierarchicalRetriever(store=store).retrieve("alpha", namespace="n1", scope=scope)
            assert len(result.l2_facts) >= 1
        finally:
            store.close()


# ---------------------------------------------------------------------------
# fact_store topic_retrieve action gate
# ---------------------------------------------------------------------------


class TestTopicRetrieveActionGate:
    def _provider(self, config, db_path=":memory:"):
        from plugins.memory.holographic import HolographicMemoryProvider

        provider = HolographicMemoryProvider(config={**config, "db_path": db_path})
        provider.initialize(session_id="test", platform="cli")
        return provider

    def test_disabled_returns_error(self):
        provider = self._provider({"memory_hierarchical_retrieval_enabled": False})
        result = provider._handle_fact_store({"action": "topic_retrieve", "query": "alpha"})
        assert "hierarchical retrieval is disabled" in result

    def test_enabled_returns_result(self):
        provider = self._provider({"memory_hierarchical_retrieval_enabled": True})
        ns = provider._namespace
        store = provider._store
        _add_topic(
            store,
            namespace=ns,
            topic_id="proj:alpha",
            topic_type="project",
            name="Alpha",
            keywords=("alpha",),
            entity_keywords=("alpha",),
        )
        _add_fact(store, "Alpha fact content", namespace=ns, category="project")
        _compile(store, "proj:alpha", ns)

        result = provider._handle_fact_store({"action": "topic_retrieve", "query": "alpha"})
        data = json.loads(result)
        assert data["status"] == "ok"
        assert data["namespace"] == ns
        assert data["total_facts"] >= 1
        assert len(data["l2_facts"]) >= 1
        assert data["l2_facts"][0]["content"] == "Alpha fact content"

    def test_missing_query_returns_error(self):
        provider = self._provider({"memory_hierarchical_retrieval_enabled": True})
        result = provider._handle_fact_store({"action": "topic_retrieve"})
        assert "requires a 'query' string" in result


__all__ = [
    "HierarchicalRetriever",
    "FactEntry",
    "_topic_relevance",
    "_build_n1",
]
