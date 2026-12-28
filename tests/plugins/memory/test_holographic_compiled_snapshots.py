"""P2.4 — Persistent Knowledge Compilation & Incremental Maintenance.

Covers the additive ``topic_compiled_snapshots`` table:
- schema creation (additive; schema version unchanged)
- L0/L1 snapshot persistence on topic_compile (only when gate enabled)
- snapshot invalidation on add_fact / update_fact / supersede_fact / remove_fact
- get_valid_compiled_snapshot staleness rejection (valid=1 + revision match)
- HierarchicalRetriever serves snapshots when valid, falls back to live when stale
- default-off gate (no snapshots when compiled_snapshots_enabled=False)
- namespace isolation for snapshots

All databases are isolated temp SQLite; nothing is persisted outside tmp_path.
"""

from __future__ import annotations

import json

import pytest

from plugins.memory.holographic.hierarchical import HierarchicalRetriever
from plugins.memory.holographic.store import (
    MemoryStore,
    fact_content_revision,
)

# ---------------------------------------------------------------------------
# Fixtures / helpers
# ---------------------------------------------------------------------------


@pytest.fixture
def store(tmp_path):
    db = tmp_path / "p24.db"
    s = MemoryStore(db_path=str(db), hrr_dim=32, compiled_snapshots_enabled=True)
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


def _snapshot(store, topic_id, namespace, tier):
    return store.get_topic_compiled_snapshot(topic_id, namespace, tier)


def _valid_snapshot(store, topic_id, namespace, tier):
    return store.get_valid_compiled_snapshot(topic_id, namespace, tier)


def _raw_valid(store, topic_id, namespace, tier):
    """Read the `valid` flag directly (bypasses the valid=1 filter)."""
    row = store._conn.execute(
        "SELECT valid FROM topic_compiled_snapshots WHERE topic_id = ? AND namespace = ? AND tier = ?",
        (topic_id, namespace, tier),
    ).fetchone()
    return None if row is None else int(row[0])


def _build_n1(store):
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
        store, namespace="n1", topic_id="tool:uv", topic_type="tool", name="UV Tool", keywords=("uv", "python"), entity_keywords=("uv",)
    )
    _add_fact(store, "I use Hermes for the Alpha project", namespace="n1", category="project")
    _add_fact(store, "I use uv for Python packaging", namespace="n1", category="tool")
    _compile(store, "proj:alpha", "n1")
    _compile(store, "tool:uv", "n1")


# ---------------------------------------------------------------------------
# Schema / gate defaults
# ---------------------------------------------------------------------------


class TestSchemaAndGate:
    def test_compiled_snapshots_table_exists(self, store):
        row = store._conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='topic_compiled_snapshots'").fetchone()
        assert row is not None

    def test_table_has_required_columns(self, store):
        cols = {r[1] for r in store._conn.execute("PRAGMA table_info(topic_compiled_snapshots)")}
        required = {
            "topic_id",
            "namespace",
            "tier",
            "content",
            "supporting_fact_ids",
            "fact_content_revision",
            "compiled_at",
            "valid",
        }
        assert required <= cols

    def test_schema_version_unchanged(self, store):
        row = store._conn.execute("SELECT value FROM schema_metadata WHERE key='schema_version'").fetchone()
        assert row is not None
        assert row[0] == "2"

    def test_no_snapshots_when_gate_disabled(self, tmp_path):
        db = tmp_path / "nodefault.db"
        s = MemoryStore(db_path=str(db), hrr_dim=32)  # compiled_snapshots_enabled=False
        try:
            _add_topic(s, namespace="n1", topic_id="proj:alpha", name="Alpha", keywords=("alpha",), entity_keywords=("alpha",))
            _add_fact(s, "I use Hermes for Alpha", namespace="n1", category="project")
            _compile(s, "proj:alpha", "n1")
            assert s.get_topic_compiled_snapshot("proj:alpha", "n1", "L1") is None
            assert s.get_topic_compiled_snapshot("proj:alpha", "n1", "L0") is None
        finally:
            s.close()


# ---------------------------------------------------------------------------
# Snapshot persistence on compile
# ---------------------------------------------------------------------------


class TestSnapshotPersistence:
    def test_l1_snapshot_persisted_on_compile(self, store):
        _build_n1(store)
        snap = _snapshot(store, "proj:alpha", "n1", "L1")
        assert snap is not None
        assert snap["valid"] == 1
        assert snap["fact_content_revision"]
        ids = json.loads(snap["supporting_fact_ids"])
        assert isinstance(ids, list) and len(ids) >= 1

    def test_l0_snapshot_persisted_on_compile(self, store):
        _build_n1(store)
        snap = _snapshot(store, "proj:alpha", "n1", "L0")
        assert snap is not None
        assert snap["valid"] == 1
        content = json.loads(snap["content"])
        assert content["topic_id"] == "proj:alpha"
        assert content["fact_count"] >= 1

    def test_l1_revision_matches_fact_content_revision(self, store):
        _build_n1(store)
        snap = _snapshot(store, "proj:alpha", "n1", "L1")
        ids = json.loads(snap["supporting_fact_ids"])
        rows = store._conn.execute("SELECT fact_id, content FROM facts WHERE namespace='n1' AND status='active'").fetchall()
        content_map = {int(r["fact_id"]): r["content"] or "" for r in rows}
        expected = fact_content_revision("n1", [(int(fid), content_map.get(int(fid), "")) for fid in ids])
        assert snap["fact_content_revision"] == expected

    def test_valid_snapshot_returns_snapshot_when_current(self, store):
        _build_n1(store)
        snap = _valid_snapshot(store, "proj:alpha", "n1", "L1")
        assert snap is not None
        assert snap["valid"] is True

    def test_invalid_tier_returns_none(self, store):
        _build_n1(store)
        assert store.get_topic_compiled_snapshot("proj:alpha", "n1", "L2") is None


# ---------------------------------------------------------------------------
# Staleness / invalidation
# ---------------------------------------------------------------------------


class TestStalenessAndInvalidation:
    def test_snapshot_becomes_stale_after_add_fact(self, store):
        _build_n1(store)
        assert _valid_snapshot(store, "proj:alpha", "n1", "L1") is not None
        _add_fact(store, "new alpha fact for the project", namespace="n1", category="project")
        assert _valid_snapshot(store, "proj:alpha", "n1", "L1") is None
        assert _raw_valid(store, "proj:alpha", "n1", "L1") == 0

    def test_snapshot_becomes_stale_after_update_fact(self, store):
        _build_n1(store)
        assert _valid_snapshot(store, "proj:alpha", "n1", "L1") is not None
        rows = store._conn.execute("SELECT fact_id FROM topic_facts WHERE topic_id='proj:alpha' AND namespace='n1'").fetchall()
        assert rows
        fid = int(rows[0]["fact_id"])
        assert store.update_fact(fact_id=fid, content="updated Hermes content", namespace="n1") is True
        assert _valid_snapshot(store, "proj:alpha", "n1", "L1") is None
        assert _raw_valid(store, "proj:alpha", "n1", "L1") == 0

    def test_snapshot_becomes_stale_after_supersede_fact(self, store):
        _build_n1(store)
        assert _valid_snapshot(store, "proj:alpha", "n1", "L1") is not None
        rows = store._conn.execute("SELECT fact_id FROM topic_facts WHERE topic_id='proj:alpha' AND namespace='n1'").fetchall()
        assert rows
        fid = int(rows[0]["fact_id"])
        store.supersede_fact(old_fact_id=fid, new_content="superseded Hermes content", namespace="n1")
        assert _valid_snapshot(store, "proj:alpha", "n1", "L1") is None

    def test_snapshot_becomes_stale_after_remove_fact(self, store):
        _build_n1(store)
        assert _valid_snapshot(store, "proj:alpha", "n1", "L1") is not None
        rows = store._conn.execute("SELECT fact_id FROM topic_facts WHERE topic_id='proj:alpha' AND namespace='n1'").fetchall()
        assert rows
        fid = int(rows[0]["fact_id"])
        # remove_fact does not pre-clean topic_facts (pre-existing FK behavior,
        # orthogonal to P2.4); drop the assignment first so the DELETE can proceed.
        store._conn.execute("DELETE FROM topic_facts WHERE fact_id = ?", (fid,))
        assert store.remove_fact(fid, namespace="n1", tombstone=False) is True
        assert _valid_snapshot(store, "proj:alpha", "n1", "L1") is None

    def test_recompilation_clears_staleness(self, store):
        _build_n1(store)
        _add_fact(store, "new alpha fact for the project", namespace="n1", category="project")
        assert _valid_snapshot(store, "proj:alpha", "n1", "L1") is None
        _compile(store, "proj:alpha", "n1")
        assert _valid_snapshot(store, "proj:alpha", "n1", "L1") is not None

    def test_snapshot_invalidated_per_namespace_only(self, store):
        _build_n1(store)
        _add_topic(
            store,
            namespace="n2",
            topic_id="proj:beta",
            topic_type="project",
            name="Beta Project",
            keywords=("beta",),
            entity_keywords=("beta",),
        )
        _add_fact(store, "I use Beta for production", namespace="n2", category="project")
        _compile(store, "proj:beta", "n2")
        assert _valid_snapshot(store, "proj:beta", "n2", "L1") is not None
        assert _valid_snapshot(store, "proj:alpha", "n1", "L1") is not None
        _add_fact(store, "extra n1 fact", namespace="n1", category="project")
        assert _valid_snapshot(store, "proj:beta", "n2", "L1") is not None
        assert _valid_snapshot(store, "proj:alpha", "n1", "L1") is None


# ---------------------------------------------------------------------------
# HierarchicalRetriever snapshot serving
# ---------------------------------------------------------------------------


class TestRetrieverSnapshotServing:
    def _retriever(self, store):
        return HierarchicalRetriever(
            store=store,
            compiled_snapshots_enabled=store._compiled_snapshots_enabled,
        )

    def test_retriever_live_when_gate_disabled(self, tmp_path):
        # Gate off: compile writes no snapshot; retriever must still serve live facts.
        db = tmp_path / "live.db"
        s = MemoryStore(db_path=str(db), hrr_dim=32, compiled_snapshots_enabled=False)
        try:
            _add_topic(s, namespace="n1", topic_id="proj:alpha", name="Alpha", keywords=("alpha",), entity_keywords=("alpha",))
            _add_fact(s, "I use Hermes for Alpha", namespace="n1", category="project")
            _compile(s, "proj:alpha", "n1")
            assert s.get_topic_compiled_snapshot("proj:alpha", "n1", "L1") is None
            result = HierarchicalRetriever(store=s, compiled_snapshots_enabled=False).retrieve("alpha", namespace="n1")
            assert len(result.l2_facts) >= 1
            assert "Hermes for Alpha" in " ".join(f.content for f in result.l2_facts)
        finally:
            s.close()

    def test_retriever_serves_snapshot_when_valid(self, store):
        _build_n1(store)
        result = self._retriever(store).retrieve("alpha", namespace="n1")
        assert len(result.l2_facts) >= 1
        alpha = next((o for o in result.l1_overviews if o.topic_id == "proj:alpha"), None)
        assert alpha is not None
        assert alpha.fact_count >= 1

    def test_retriever_falls_back_to_live_when_snapshot_stale(self, store):
        _build_n1(store)
        # Invalidate the snapshot by adding a fact; retriever must still return live results.
        _add_fact(store, "extra alpha fact", namespace="n1", category="project")
        assert _valid_snapshot(store, "proj:alpha", "n1", "L1") is None
        result = self._retriever(store).retrieve("alpha", namespace="n1")
        assert len(result.l2_facts) >= 1
        contents = " ".join(f.content for f in result.l2_facts)
        assert "extra alpha fact" in contents or "Hermes for the Alpha" in contents

    def test_namespace_isolation_in_retriever(self, store):
        _build_n1(store)
        _add_topic(
            store, namespace="n2", topic_id="proj:beta", topic_type="project", name="Beta", keywords=("beta",), entity_keywords=("beta",)
        )
        _add_fact(store, "Beta is production", namespace="n2", category="project")
        _compile(store, "proj:beta", "n2")
        ra = self._retriever(store).retrieve("alpha", namespace="n1")
        rb = self._retriever(store).retrieve("beta", namespace="n2")
        ca = " ".join(f.content for f in ra.l2_facts)
        cb = " ".join(f.content for f in rb.l2_facts)
        assert "Beta is production" not in ca
        assert "Beta is production" in cb


# ---------------------------------------------------------------------------
# fact_content_revision determinism
# ---------------------------------------------------------------------------


class TestFactContentRevision:
    def test_deterministic_and_order_independent(self):
        pairs = [(3, "c"), (1, "a"), (2, "b")]
        r1 = fact_content_revision("ns", pairs)
        r2 = fact_content_revision("ns", [(2, "b"), (1, "a"), (3, "c")])
        assert r1 == r2
        assert len(r1) == 64  # SHA-256 hex

    def test_different_contents_differ(self):
        assert fact_content_revision("ns", [(1, "a")]) != fact_content_revision("ns", [(1, "b")])
