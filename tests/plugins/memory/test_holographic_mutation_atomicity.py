"""P0.3B atomic fact-mutation and rollback regressions."""

from __future__ import annotations

import json
import sqlite3

import pytest

from plugins.memory.holographic import HolographicMemoryProvider
from plugins.memory.holographic import holographic as hrr
from plugins.memory.holographic import relationships
from plugins.memory.holographic.store import MemoryStore, content_hash


_SNAPSHOT_QUERIES = {
    "facts": "SELECT * FROM facts ORDER BY fact_id",
    "fts": "SELECT rowid, content, tags FROM facts_fts ORDER BY rowid",
    "entities": "SELECT * FROM entities ORDER BY entity_id",
    "fact_entities": "SELECT * FROM fact_entities ORDER BY fact_id, entity_id",
    "sources": "SELECT * FROM fact_sources ORDER BY source_id",
    "tombstones": "SELECT * FROM forgotten_facts ORDER BY content_hash, namespace",
    "banks": "SELECT * FROM memory_banks ORDER BY bank_name",
    "relationships": "SELECT * FROM entity_relationships ORDER BY relationship_id",
}


def _snapshot(store: MemoryStore) -> dict:
    state = {
        name: [tuple(row) for row in store.read(sql)]
        for name, sql in _SNAPSHOT_QUERIES.items()
    }
    state["foreign_keys"] = [tuple(row) for row in store.read("PRAGMA foreign_key_check")]
    return state


def _assert_contexts_clean(store: MemoryStore) -> None:
    assert store._txn_depth == 0
    assert store._txn_rollback_only is False
    assert store._defer_bank_rebuild_depth == 0
    assert store._bank_rebuilds_failed is False
    assert store._pending_bank_rebuilds == set()


@pytest.fixture
def store(tmp_path):
    instance = MemoryStore(tmp_path / "atomic.db", hrr_dim=32)
    yield instance
    instance.close()


@pytest.mark.parametrize("stage", ["extract", "resolve", "vector", "bank"])
def test_add_rolls_back_each_derived_stage(store, monkeypatch, stage):
    before = _snapshot(store)

    if stage == "extract":
        monkeypatch.setattr(
            store, "_extract_entities",
            lambda _content: (_ for _ in ()).throw(RuntimeError("extract failed")),
        )
    elif stage == "resolve":
        calls = 0
        original = store._resolve_entity

        def fail_second(name):
            nonlocal calls
            calls += 1
            if calls == 2:
                raise RuntimeError("resolve failed")
            return original(name)

        monkeypatch.setattr(store, "_resolve_entity", fail_second)
    elif stage == "vector":
        monkeypatch.setattr(
            store, "_compute_hrr_vector",
            lambda *_args, **_kwargs: (_ for _ in ()).throw(RuntimeError("vector failed")),
        )
    else:
        if not hrr._HAS_NUMPY:
            pytest.skip("bank rebuild stage is absent without NumPy")
        original = store.rebuild_bank

        def fail_final_rebuild(category, namespace=""):
            if store._defer_bank_rebuild_depth == 0:
                raise RuntimeError("bank failed")
            return original(category, namespace)

        monkeypatch.setattr(store, "rebuild_bank", fail_final_rebuild)

    with pytest.raises(RuntimeError):
        store.add_fact('"Alpha Entity" works with "Beta Entity".', namespace="ns")

    assert _snapshot(store) == before
    _assert_contexts_clean(store)


def test_fts_trigger_failure_rolls_back_fact_insert(store):
    store._conn.execute(
        """
        CREATE TRIGGER p03b_abort_fact BEFORE INSERT ON facts
        BEGIN SELECT RAISE(ABORT, 'injected fts-stage failure'); END
        """
    )
    store._conn.commit()
    before = _snapshot(store)

    with pytest.raises(sqlite3.IntegrityError, match="injected fts-stage failure"):
        store.add_fact("The insertion must be rolled back.", namespace="ns")

    assert _snapshot(store) == before
    _assert_contexts_clean(store)


@pytest.mark.parametrize("mutation", ["update", "supersede"])
def test_content_mutations_roll_back_after_fact_and_fts_change(
    store, monkeypatch, mutation,
):
    fact_id = store.add_fact('Original content names "Existing Entity".', namespace="ns")
    before = _snapshot(store)
    monkeypatch.setattr(
        store, "_extract_entities",
        lambda _content: (_ for _ in ()).throw(RuntimeError("entity refresh failed")),
    )

    with pytest.raises(RuntimeError, match="entity refresh failed"):
        if mutation == "update":
            store.update_fact(
                fact_id, content='Replacement names "New Entity".', namespace="ns",
            )
        else:
            store.supersede_fact(
                fact_id, 'Replacement names "New Entity".', namespace="ns",
            )

    assert _snapshot(store) == before
    _assert_contexts_clean(store)


def test_tombstone_failure_rolls_back_remove(store):
    fact_id = store.add_fact('Forget candidate with "Linked Entity".', namespace="ns")
    store._conn.execute(
        """
        CREATE TRIGGER p03b_abort_tombstone BEFORE INSERT ON forgotten_facts
        BEGIN SELECT RAISE(ABORT, 'injected tombstone failure'); END
        """
    )
    store._conn.commit()
    before = _snapshot(store)

    with pytest.raises(sqlite3.IntegrityError, match="injected tombstone failure"):
        store.remove_fact(fact_id, namespace="ns", tombstone=True)

    assert _snapshot(store) == before
    _assert_contexts_clean(store)


def test_failed_referenced_remove_cannot_leak_into_later_commit(store):
    fact_id = store.add_fact(
        '"Alice Example" manages "Bob Example".', namespace="ns",
    )
    entities = store.read(
        "SELECT entity_id FROM fact_entities WHERE fact_id = ? ORDER BY entity_id",
        (fact_id,),
    )
    assert len(entities) == 2
    relationships.upsert_relationship(
        store, entities[0][0], entities[1][0], "manages",
        namespace="ns", source_fact_id=fact_id,
    )
    before = _snapshot(store)

    with pytest.raises(sqlite3.IntegrityError, match="FOREIGN KEY"):
        store.remove_fact(fact_id, namespace="ns", tombstone=True)

    assert _snapshot(store) == before
    unrelated_id = store.add_fact("An unrelated successful write.", namespace="other")
    assert unrelated_id != fact_id
    assert len(store.read("SELECT 1 FROM fact_entities WHERE fact_id = ?", (fact_id,))) == 2
    assert len(store.read("SELECT 1 FROM entity_relationships WHERE source_fact_id = ?", (fact_id,))) == 1
    assert store.read("SELECT 1 FROM forgotten_facts WHERE content_hash = ?", (content_hash(before["facts"][0][1]),)) == []
    _assert_contexts_clean(store)


def test_nested_failure_marks_outer_transaction_rollback_only(store):
    before = _snapshot(store)

    with pytest.raises(RuntimeError, match="rollback-only"):
        with store.transaction(), store.defer_bank_rebuilds():
            store.add_fact("This outer write must roll back.", namespace="ns")
            try:
                store.add_fact("   ", namespace="ns")
            except ValueError:
                pass

    assert _snapshot(store) == before
    _assert_contexts_clean(store)


def test_provider_provenance_failure_rolls_back_fact(tmp_path, monkeypatch):
    provider = HolographicMemoryProvider(
        config={"db_path": str(tmp_path / "provider.db"), "hrr_dim": 32},
    )
    provider.initialize(session_id="p03b", platform="cli", hermes_home=str(tmp_path))
    try:
        before = _snapshot(provider._store)
        monkeypatch.setattr(
            provider._store, "record_source",
            lambda *_args, **_kwargs: (_ for _ in ()).throw(RuntimeError("source failed")),
        )

        response = json.loads(provider._handle_fact_store({
            "action": "add", "content": "A fact whose provenance fails.",
        }))

        assert "source failed" in response["error"]
        assert _snapshot(provider._store) == before
        _assert_contexts_clean(provider._store)
    finally:
        provider.shutdown()


def test_provider_update_provenance_failure_restores_old_content(tmp_path, monkeypatch):
    provider = HolographicMemoryProvider(
        config={"db_path": str(tmp_path / "provider-update.db"), "hrr_dim": 32},
    )
    provider.initialize(session_id="p03b", platform="cli", hermes_home=str(tmp_path))
    try:
        fact_id = provider._store.add_fact("Original provider fact.")
        before = _snapshot(provider._store)
        monkeypatch.setattr(
            provider._store, "record_source",
            lambda *_args, **_kwargs: (_ for _ in ()).throw(RuntimeError("source failed")),
        )

        response = json.loads(provider._handle_fact_store({
            "action": "update", "fact_id": fact_id,
            "content": "Changed provider fact.",
        }))

        assert "source failed" in response["error"]
        assert _snapshot(provider._store) == before
        _assert_contexts_clean(provider._store)
    finally:
        provider.shutdown()


def test_outer_commit_failure_attempts_rollback_and_leaves_no_fact(store):
    real_connection = store._conn

    class FailingCommitConnection:
        def __init__(self, connection):
            self.connection = connection
            self.rollback_calls = 0

        def commit(self):
            raise sqlite3.OperationalError("injected commit failure")

        def rollback(self):
            self.rollback_calls += 1
            return self.connection.rollback()

        def __getattr__(self, name):
            return getattr(self.connection, name)

    failing = FailingCommitConnection(real_connection)
    store._conn = failing
    try:
        with pytest.raises(sqlite3.OperationalError, match="injected commit failure"):
            store.add_fact("Commit-stage rollback fact.", namespace="ns")
    finally:
        store._conn = real_connection

    assert failing.rollback_calls >= 1
    assert store.count_facts() == 0
    _assert_contexts_clean(store)


@pytest.mark.skipif(not hrr._HAS_NUMPY, reason="NumPy-only HRR bank failure stage")
def test_numpy_bundle_failure_rolls_back_vector_and_fact(store, monkeypatch):
    before = _snapshot(store)
    monkeypatch.setattr(
        hrr, "bundle",
        lambda *_vectors: (_ for _ in ()).throw(RuntimeError("bundle failed")),
    )

    with pytest.raises(RuntimeError, match="bundle failed"):
        store.add_fact("NumPy-backed mutation must remain atomic.", namespace="ns")

    assert _snapshot(store) == before
    _assert_contexts_clean(store)


@pytest.mark.skipif(hrr._HAS_NUMPY, reason="non-NumPy degraded-mode assertion")
def test_non_numpy_success_has_no_vector_or_bank(store):
    fact_id = store.add_fact("FTS-only degraded mode remains atomic.", namespace="ns")

    row = store.read("SELECT hrr_vector FROM facts WHERE fact_id = ?", (fact_id,))[0]
    assert row["hrr_vector"] is None
    assert store.read("SELECT * FROM memory_banks") == []
    assert store.search_facts("degraded", namespace="ns")[0]["fact_id"] == fact_id
    _assert_contexts_clean(store)
