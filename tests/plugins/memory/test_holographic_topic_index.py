"""P2.2 — Topic indexing / Maps of Content tests.

Covers topic_create/get/list/assign/unassign/mark_dirty/compile/compile_dirty/
browse/search/facts_for_fact, plus dirty-topic hooking on add_fact/supersede_fact/
remove_fact and namespace isolation fail-closed behavior.

All databases are isolated temp SQLite; nothing is persisted outside tmp_path.
"""

from __future__ import annotations

import pytest

from plugins.memory.holographic.store import FactUnavailableError, MemoryStore
from plugins.memory.holographic.topic_index import (
    InvalidTopicIdError,
    InvalidTopicTypeError,
    TopicNotFoundError,
    compute_assignments,
    topic_type_for_category,
    validate_namespace,
    validate_path_for_type,
    validate_topic_id,
    validate_topic_type,
)

# ---------------------------------------------------------------------------
# Fixtures / helpers
# ---------------------------------------------------------------------------


@pytest.fixture
def store(tmp_path):
    db = tmp_path / "topics.db"
    s = MemoryStore(db_path=str(db), hrr_dim=32)
    yield s
    s.close()


def _add_topic(
    store, namespace="n1", topic_id="proj:demo", topic_type="project", name="Demo Project", keywords=("demo",), entity_keywords=("demo",)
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


def _make_topic(topic_id, topic_type, name, namespace="n1", keywords=(), entity_keywords=()):
    from plugins.memory.holographic.topic_index import Topic

    return Topic(
        topic_id=topic_id,
        topic_type=topic_type,
        name=name,
        path=f"{topic_type}/{topic_id}",
        namespace=namespace,
        keywords=keywords,
        entity_keywords=entity_keywords,
    )


# ---------------------------------------------------------------------------
# Dataclass / validation helpers (topic_index.py)
# ---------------------------------------------------------------------------


class TestTopicValidation:
    def test_valid_topic_id(self):
        for tid in ["proj:hermes", "tool:uv", "pref:theme", "a:b:c", "simple"]:
            validate_topic_id(tid)

    def test_invalid_topic_id(self):
        for bad in ["", "Proj:hermes", "proj:-hermes", "proj:hermes-", "proj:", "proj..hermes", "proj/hermes", "proj:he rmes"]:
            with pytest.raises(InvalidTopicIdError):
                validate_topic_id(bad)

    def test_valid_topic_type(self):
        for tt in ("project", "concept", "tool", "preference"):
            validate_topic_type(tt)

    def test_invalid_topic_type(self):
        with pytest.raises(InvalidTopicTypeError):
            validate_topic_type("unknown")

    def test_validate_path_for_type(self):
        validate_path_for_type("project/hermes", "project")
        with pytest.raises(InvalidTopicTypeError):
            validate_path_for_type("tool/hermes", "project")

    def test_validate_namespace_required(self):
        with pytest.raises(ValueError):
            validate_namespace(None)

    def test_category_to_topic_type(self):
        assert topic_type_for_category("project") == "project"
        assert topic_type_for_category("tool") == "tool"
        assert topic_type_for_category("user_pref") == "preference"
        assert topic_type_for_category("preference") == "preference"
        assert topic_type_for_category("decision") == "concept"
        assert topic_type_for_category("general") is None
        assert topic_type_for_category("unknown") is None


class TestComputeAssignments:
    def test_category_match(self):
        assignments = compute_assignments(
            fact_id=1,
            fact_category="tool",
            fact_tags="hermes,agent",
            fact_content="I use Hermes for orchestration",
            fact_entities=["Hermes"],
            topics=[_make_topic("tool:hermes", "tool", "Hermes Tool", keywords=("hermes",), entity_keywords=("hermes",))],
        )
        methods = {a.assignment_method for a in assignments}
        assert "tag" in methods

    def test_no_category_hint_weak_match(self):
        # category="general" has no type hint, so no category match is possible
        assignments = compute_assignments(
            fact_id=1,
            fact_category="general",
            fact_tags="",
            fact_content="zzz unique word qqq",
            fact_entities=[],
            topics=[_make_topic("proj:x", "project", "X", keywords=("random",), entity_keywords=())],
        )
        methods = {a.assignment_method for a in assignments}
        assert methods == set()

    def test_deterministic_ordering(self):
        t1 = _make_topic("proj:b", "project", "B", keywords=("x",), entity_keywords=())
        t2 = _make_topic("proj:a", "project", "A", keywords=("x",), entity_keywords=())
        assignments = compute_assignments(
            fact_id=1,
            fact_category="project",
            fact_tags="x",
            fact_content="x content",
            fact_entities=[],
            topics=[t1, t2],
        )
        topic_ids = [a.topic_id for a in assignments]
        assert topic_ids == sorted(topic_ids)


# ---------------------------------------------------------------------------
# MemoryStore topic methods
# ---------------------------------------------------------------------------


class TestTopicCreate:
    def test_create_topic(self, store):
        t = _add_topic(store)
        assert t.topic_id == "proj:demo"
        assert t.topic_type == "project"
        assert t.path == "project/demo-project"
        assert t.namespace == "n1"
        assert t.dirty is True
        assert t.compiled_at is None

    def test_create_topic_with_parent(self, store):
        _add_topic(store, topic_id="proj:parent", name="Parent")
        child = store.topic_create(
            topic_id="proj:parent:child",
            topic_type="project",
            name="Child",
            namespace="n1",
            parent_topic_id="proj:parent",
        )
        assert child.parent_topic_id == "proj:parent"
        assert child.path == "project/parent/child"

    def test_create_duplicate_rejected(self, store):
        _add_topic(store)
        with pytest.raises(InvalidTopicIdError):
            _add_topic(store, topic_id="proj:demo")

    def test_create_invalid_id_rejected(self, store):
        with pytest.raises(InvalidTopicIdError):
            store.topic_create(topic_id="Bad ID", topic_type="project", name="X", namespace="n1")

    def test_create_invalid_type_rejected(self, store):
        with pytest.raises(InvalidTopicTypeError):
            store.topic_create(topic_id="proj:x", topic_type="unknown", name="X", namespace="n1")

    def test_create_requires_namespace(self, store):
        with pytest.raises(ValueError):
            store.topic_create(topic_id="proj:x", topic_type="project", name="X", namespace=None)

    def test_create_cross_namespace_parent_rejected(self, store):
        _add_topic(store, namespace="n1", topic_id="proj:parent", name="Parent")
        with pytest.raises(TopicNotFoundError):
            store.topic_create(
                topic_id="proj:child",
                topic_type="project",
                name="Child",
                namespace="n2",
                parent_topic_id="proj:parent",
            )


class TestTopicGet:
    def test_get_existing(self, store):
        _add_topic(store)
        t = store.topic_get(topic_id="proj:demo", namespace="n1")
        assert t is not None
        assert t.topic_id == "proj:demo"

    def test_get_missing_returns_none(self, store):
        assert store.topic_get(topic_id="proj:missing", namespace="n1") is None

    def test_get_cross_namespace_returns_none(self, store):
        _add_topic(store, namespace="n1")
        assert store.topic_get(topic_id="proj:demo", namespace="n2") is None

    def test_get_requires_namespace(self, store):
        with pytest.raises(ValueError):
            store.topic_get(topic_id="proj:demo", namespace=None)


class TestTopicList:
    def test_list_all(self, store):
        _add_topic(store, topic_id="proj:a", name="A")
        _add_topic(store, topic_id="tool:b", topic_type="tool", name="B")
        topics = store.topic_list(namespace="n1")
        assert len(topics) == 2

    def test_list_filtered_by_type(self, store):
        _add_topic(store, topic_id="proj:a", name="A")
        _add_topic(store, topic_id="tool:b", topic_type="tool", name="B")
        tools = store.topic_list(namespace="n1", topic_type="tool")
        assert len(tools) == 1
        assert tools[0].topic_id == "tool:b"

    def test_list_exclude_dirty(self, store):
        _add_topic(store, topic_id="proj:a", name="A")
        store.topic_mark_dirty(topic_id="proj:a", namespace="n1")
        clean = store.topic_list(namespace="n1", include_dirty=False)
        assert len(clean) == 0
        all_topics = store.topic_list(namespace="n1", include_dirty=True)
        assert len(all_topics) == 1


class TestTopicAssignUnassign:
    def test_assign_and_get_facts(self, store):
        _add_topic(store)
        fid = _add_fact(store, "I use Hermes for orchestration", "n1", category="tool", tags="hermes")
        store.topic_assign(topic_id="proj:demo", fact_id=fid, namespace="n1")
        t = store.topic_get(topic_id="proj:demo", namespace="n1", include_facts=True)
        assert fid in t.fact_ids

    def test_assign_unknown_topic_rejected(self, store):
        fid = _add_fact(store, "content", "n1")
        with pytest.raises(TopicNotFoundError):
            store.topic_assign(topic_id="proj:missing", fact_id=fid, namespace="n1")

    def test_assign_inactive_fact_rejected(self, store):
        _add_topic(store)
        fid = _add_fact(store, "content", "n1")
        store.remove_fact(fid, namespace="n1", tombstone=False)
        with pytest.raises(FactUnavailableError):
            store.topic_assign(topic_id="proj:demo", fact_id=fid, namespace="n1")

    def test_unassign_removes_fact(self, store):
        _add_topic(store)
        fid = _add_fact(store, "content", "n1")
        store.topic_assign(topic_id="proj:demo", fact_id=fid, namespace="n1")
        store.topic_unassign(topic_id="proj:demo", fact_id=fid, namespace="n1")
        t = store.topic_get(topic_id="proj:demo", namespace="n1", include_facts=True)
        assert fid not in t.fact_ids


class TestTopicMarkDirty:
    def test_mark_dirty(self, store):
        _add_topic(store)
        result = store.topic_compile(topic_id="proj:demo", namespace="n1")
        assert result.dirty is False
        store.topic_mark_dirty(topic_id="proj:demo", namespace="n1")
        t = store.topic_get(topic_id="proj:demo", namespace="n1")
        assert t.dirty is True


class TestTopicCompile:
    def test_compile_assigns_fact(self, store):
        _add_topic(store, topic_id="tool:hermes", topic_type="tool", name="Hermes Tool", keywords=("hermes",), entity_keywords=("hermes",))
        fid = _add_fact(store, "I use Hermes for orchestration", "n1", category="tool", tags="hermes")
        result = store.topic_compile(topic_id="tool:hermes", namespace="n1")
        assert result.facts_after == 1
        assert fid in result.added
        assert result.dirty is False

    def test_compile_removes_stale_assignments(self, store):
        _add_topic(store, topic_id="tool:hermes", topic_type="tool", name="Hermes Tool", keywords=("hermes",), entity_keywords=("hermes",))
        fid = _add_fact(store, "I use Hermes for orchestration", "n1", category="tool", tags="hermes")
        store.topic_compile(topic_id="tool:hermes", namespace="n1")
        # Change both content and category so nothing matches anymore
        store.update_fact(
            fid,
            content="I use something else entirely",
            category="general",
            tags="",
            namespace="n1",
        )
        result = store.topic_compile(topic_id="tool:hermes", namespace="n1")
        assert fid in result.removed

    def test_compile_unknown_topic_rejected(self, store):
        with pytest.raises(TopicNotFoundError):
            store.topic_compile(topic_id="proj:missing", namespace="n1")

    def test_compile_requires_namespace(self, store):
        with pytest.raises(ValueError):
            store.topic_compile(topic_id="proj:demo", namespace=None)


class TestTopicCompileDirty:
    def test_compile_dirty_only_dirty(self, store):
        _add_topic(store, topic_id="proj:a", name="A")
        _add_topic(store, topic_id="tool:b", topic_type="tool", name="B")
        # Compile tool:b first so it's clean; only proj:a stays dirty
        store.topic_compile(topic_id="tool:b", namespace="n1")
        store.topic_mark_dirty(topic_id="proj:a", namespace="n1")
        results = store.topic_compile_dirty(namespace="n1")
        compiled_ids = {r.topic_id for r in results}
        assert compiled_ids == {"proj:a"}

    def test_compile_dirty_limit(self, store):
        _add_topic(store, topic_id="proj:a", name="A")
        _add_topic(store, topic_id="tool:b", topic_type="tool", name="B")
        store.topic_mark_dirty(topic_id="proj:a", namespace="n1")
        store.topic_mark_dirty(topic_id="tool:b", namespace="n1")
        results = store.topic_compile_dirty(namespace="n1", limit=1)
        assert len(results) == 1


class TestTopicBrowse:
    def test_browse_returns_map(self, store):
        _add_topic(store, topic_id="proj:a", name="A")
        _add_topic(store, topic_id="tool:b", topic_type="tool", name="B")
        moc = store.topic_browse(namespace="n1")
        assert moc.namespace == "n1"
        assert len(moc.topics) == 2
        assert moc.total_facts == 0
        assert "proj:a" in moc.root_topics
        assert "tool:b" in moc.root_topics

    def test_browse_hierarchy(self, store):
        _add_topic(store, topic_id="proj:parent", name="Parent")
        store.topic_create(topic_id="proj:parent:child", topic_type="project", name="Child", namespace="n1", parent_topic_id="proj:parent")
        moc = store.topic_browse(namespace="n1")
        assert "proj:parent" in moc.root_topics
        assert "proj:parent:child" in moc.leaf_topics

    def test_browse_cross_namespace_isolation(self, store):
        _add_topic(store, namespace="n1")
        _add_topic(store, namespace="n2", topic_id="proj:demo", name="Demo 2")
        moc1 = store.topic_browse(namespace="n1")
        moc2 = store.topic_browse(namespace="n2")
        assert len(moc1.topics) == 1
        assert len(moc2.topics) == 1


class TestTopicSearch:
    def test_search_by_keyword(self, store):
        _add_topic(store, topic_id="proj:hermes", name="Hermes Project")
        found = store.topic_search(query="hermes", namespace="n1")
        assert len(found) == 1
        assert found[0].topic_id == "proj:hermes"

    def test_search_empty_query(self, store):
        _add_topic(store)
        assert store.topic_search(query="", namespace="n1") == ()

    def test_search_filtered_by_type(self, store):
        _add_topic(store, topic_id="proj:a", name="Alpha Project")
        _add_topic(store, topic_id="tool:b", topic_type="tool", name="Beta Tool")
        found = store.topic_search(query="alpha", namespace="n1", topic_type="project")
        assert len(found) == 1


class TestTopicFactsForFact:
    def test_facts_for_fact(self, store):
        _add_topic(store)
        fid = _add_fact(store, "content", "n1")
        store.topic_assign(topic_id="proj:demo", fact_id=fid, namespace="n1")
        topics = store.topic_facts_for_fact(fact_id=fid, namespace="n1")
        assert len(topics) == 1
        assert topics[0].topic_id == "proj:demo"

    def test_facts_for_fact_no_assignments(self, store):
        _add_topic(store)
        fid = _add_fact(store, "content", "n1")
        assert store.topic_facts_for_fact(fact_id=fid, namespace="n1") == ()

    def test_facts_for_fact_cross_namespace_empty(self, store):
        _add_topic(store, namespace="n1")
        fid = _add_fact(store, "content", "n1")
        assert store.topic_facts_for_fact(fact_id=fid, namespace="n2") == ()


# ---------------------------------------------------------------------------
# Dirty-topic hooking on fact mutations
# ---------------------------------------------------------------------------


class TestDirtyHooks:
    def test_add_fact_marks_dirty(self, store):
        _add_topic(store)
        store.topic_compile(topic_id="proj:demo", namespace="n1")
        assert store.topic_get(topic_id="proj:demo", namespace="n1").dirty is False
        _add_fact(store, "I use Hermes", "n1", category="tool", tags="hermes")
        assert store.topic_get(topic_id="proj:demo", namespace="n1").dirty is True

    def test_supersede_fact_marks_dirty(self, store):
        _add_topic(store)
        fid = _add_fact(store, "I use Hermes", "n1", category="tool", tags="hermes")
        store.topic_compile(topic_id="proj:demo", namespace="n1")
        assert store.topic_get(topic_id="proj:demo", namespace="n1").dirty is False
        store.supersede_fact(fid, "I use uv now", namespace="n1")
        assert store.topic_get(topic_id="proj:demo", namespace="n1").dirty is True

    def test_remove_fact_marks_dirty(self, store):
        _add_topic(store)
        fid = _add_fact(store, "I use Hermes", "n1", category="tool", tags="hermes")
        store.topic_compile(topic_id="proj:demo", namespace="n1")
        assert store.topic_get(topic_id="proj:demo", namespace="n1").dirty is False
        store.remove_fact(fid, namespace="n1", tombstone=False)
        assert store.topic_get(topic_id="proj:demo", namespace="n1").dirty is True


# ---------------------------------------------------------------------------
# Namespace isolation fail-closed
# ---------------------------------------------------------------------------


class TestNamespaceIsolation:
    def test_create_requires_namespace(self, store):
        with pytest.raises(ValueError):
            store.topic_create(topic_id="proj:x", topic_type="project", name="X", namespace=None)

    def test_get_requires_namespace(self, store):
        with pytest.raises(ValueError):
            store.topic_get(topic_id="proj:x", namespace=None)

    def test_list_requires_namespace(self, store):
        with pytest.raises(ValueError):
            store.topic_list(namespace=None)

    def test_compile_requires_namespace(self, store):
        with pytest.raises(ValueError):
            store.topic_compile(topic_id="proj:x", namespace=None)

    def test_browse_requires_namespace(self, store):
        with pytest.raises(ValueError):
            store.topic_browse(namespace=None)

    def test_search_requires_namespace(self, store):
        with pytest.raises(ValueError):
            store.topic_search(query="x", namespace=None)

    def test_facts_for_fact_requires_namespace(self, store):
        with pytest.raises(ValueError):
            store.topic_facts_for_fact(fact_id=1, namespace=None)

    def test_mark_dirty_requires_namespace(self, store):
        with pytest.raises(ValueError):
            store.topic_mark_dirty(topic_id="proj:x", namespace=None)

    def test_assign_requires_namespace(self, store):
        with pytest.raises(ValueError):
            store.topic_assign(topic_id="proj:x", fact_id=1, namespace=None)


# ---------------------------------------------------------------------------
# Schema is additive (no ALTER TABLE)
# ---------------------------------------------------------------------------


class TestSchemaAdditive:
    def test_topic_tables_exist(self, store):
        tables = {r[0] for r in store._conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
        assert "topics" in tables
        assert "topic_facts" in tables
        assert "dirty_topics" in tables
