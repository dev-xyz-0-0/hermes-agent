"""P0.3B atomic fact-mutation and rollback regressions."""

from __future__ import annotations

import json
import sqlite3

import pytest

from plugins.memory.holographic import HolographicMemoryProvider
from plugins.memory.holographic import holographic as hrr
from plugins.memory.holographic import relationships
from plugins.memory.holographic.store import MemoryStore, content_hash


# Authoritative + derived mutation state. SELECT * includes raw HRR blobs
# (facts.hrr_vector, memory_banks.vector) so rollback comparisons cover both
# relational rows and encoded vectors without a separate vector query.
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


def _fail(message: str):
    """Return a named injector that always raises RuntimeError(message)."""

    def _raise(*_args, **_kwargs):
        raise RuntimeError(message)

    _raise.__name__ = f"fail_{message.replace(' ', '_')}"
    return _raise


def _snapshot(store: MemoryStore) -> dict:
    """Canonical before/after state for mutation atomicity assertions.

    Covers every table a fact mutation may write, including raw HRR vector
    bytes on facts and memory banks. Optional tables are included only when
    present so older schema fixtures still compare cleanly.
    """
    state = {name: sorted((tuple(row) for row in store.read(sql)), key=repr) for name, sql in _SNAPSHOT_QUERIES.items()}
    tables = {row[0] for row in store.read("SELECT name FROM sqlite_master WHERE type = 'table'")}
    for table in ("retrieval_events", "sqlite_sequence", "relationship_evidence"):
        if table in tables:
            state[table] = sorted(
                (tuple(row) for row in store.read(f"SELECT * FROM {table}")),
                key=repr,
            )
    state["foreign_keys"] = sorted(
        (tuple(row) for row in store.read("PRAGMA foreign_key_check")),
        key=repr,
    )
    return state


def _assert_contexts_clean(store: MemoryStore) -> None:
    """No residual transaction, rollback-only, or deferred-bank state."""
    assert not store._conn.in_transaction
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
        monkeypatch.setattr(store, "_extract_entities", _fail("extract failed"))
    elif stage == "resolve":
        calls = 0
        original = store._resolve_entity

        def fail_second_resolve(name):
            nonlocal calls
            calls += 1
            if calls == 2:
                raise RuntimeError("resolve failed")
            return original(name)

        monkeypatch.setattr(store, "_resolve_entity", fail_second_resolve)
    elif stage == "vector":
        monkeypatch.setattr(store, "_compute_hrr_vector", _fail("vector failed"))
    else:
        if not hrr._HAS_NUMPY:
            pytest.skip("bank rebuild stage is absent without NumPy")
        original = store.rebuild_bank

        def fail_final_rebuild(category, namespace=""):
            # Only fail the outer deferred flush, not nested queueing calls.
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
    store,
    monkeypatch,
    mutation,
):
    fact_id = store.add_fact('Original content names "Existing Entity".', namespace="ns")
    before = _snapshot(store)
    monkeypatch.setattr(store, "_extract_entities", _fail("entity refresh failed"))

    with pytest.raises(RuntimeError, match="entity refresh failed"):
        if mutation == "update":
            store.update_fact(
                fact_id,
                content='Replacement names "New Entity".',
                namespace="ns",
            )
        else:
            store.supersede_fact(
                fact_id,
                'Replacement names "New Entity".',
                namespace="ns",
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
        '"Alice Example" manages "Bob Example".',
        namespace="ns",
    )
    entities = store.read(
        "SELECT entity_id FROM fact_entities WHERE fact_id = ? ORDER BY entity_id",
        (fact_id,),
    )
    assert len(entities) == 2
    relationships.upsert_relationship(
        store,
        entities[0][0],
        entities[1][0],
        "manages",
        namespace="ns",
        source_fact_id=fact_id,
    )
    before = _snapshot(store)

    # P0.3D.2B: invalidate_relationships_for_fact clears the legacy
    # source_fact_id/target_fact_id hint columns before remove_fact deletes the
    # fact row, so a plain referenced remove no longer raises FOREIGN KEY.
    # Inject a failure at the facts DELETE (BEFORE DELETE trigger) to keep
    # exercising the rollback-only path within the same atomic transaction.
    store._conn.execute(
        """
        CREATE TRIGGER p03d_abort_fact_delete BEFORE DELETE ON facts
        BEGIN SELECT RAISE(ABORT, 'injected fact-delete failure'); END
        """
    )
    store._conn.commit()

    with pytest.raises(sqlite3.IntegrityError, match="injected fact-delete failure"):
        store.remove_fact(fact_id, namespace="ns", tombstone=True)

    assert _snapshot(store) == before
    unrelated_id = store.add_fact("An unrelated successful write.", namespace="other")
    assert unrelated_id != fact_id
    assert len(store.read("SELECT 1 FROM fact_entities WHERE fact_id = ?", (fact_id,))) == 2
    # Rollback undid the invalidation too, so the legacy hint column is intact.
    assert (
        len(
            store.read(
                "SELECT 1 FROM entity_relationships WHERE source_fact_id = ?",
                (fact_id,),
            )
        )
        == 1
    )
    assert (
        store.read(
            "SELECT 1 FROM forgotten_facts WHERE content_hash = ?",
            (content_hash(before["facts"][0][1]),),
        )
        == []
    )
    _assert_contexts_clean(store)


def test_failed_mutation_leaves_other_namespace_intact(store, monkeypatch):
    """Cross-namespace isolation: a rolled-back write cannot alter another NS."""
    other_id = store.add_fact(
        'Pre-existing "Other Namespace Entity" must survive.',
        namespace="other",
    )
    before = _snapshot(store)
    monkeypatch.setattr(store, "_extract_entities", _fail("cross-ns extract failed"))

    with pytest.raises(RuntimeError, match="cross-ns extract failed"):
        store.add_fact(
            'Failed "Local Namespace Entity" must not leak.',
            namespace="ns",
        )

    after = _snapshot(store)
    assert after == before
    other_rows = store.read("SELECT * FROM facts WHERE namespace = ?", ("other",))
    assert len(other_rows) == 1
    assert other_rows[0]["fact_id"] == other_id
    assert store.read("SELECT 1 FROM facts WHERE namespace = ?", ("ns",)) == []
    assert store.read("SELECT 1 FROM facts_fts WHERE content LIKE ?", ("%Local%",)) == []
    _assert_contexts_clean(store)


def test_nested_failure_marks_outer_transaction_rollback_only(store, monkeypatch):
    before = _snapshot(store)
    actual_rebuilds = []
    original_rebuild = store.rebuild_bank

    def record_actual_rebuild(category, namespace=""):
        if store._defer_bank_rebuild_depth == 0:
            actual_rebuilds.append((namespace, category))
        return original_rebuild(category, namespace)

    monkeypatch.setattr(store, "rebuild_bank", record_actual_rebuild)

    with pytest.raises(RuntimeError, match="rollback-only"):
        with store.transaction(), store.defer_bank_rebuilds():
            store.add_fact("This outer write must roll back.", namespace="ns")
            try:
                store.add_fact("   ", namespace="ns")
            except ValueError:
                pass

    assert _snapshot(store) == before
    assert actual_rebuilds == []
    _assert_contexts_clean(store)


def test_provider_provenance_failure_rolls_back_fact(tmp_path, monkeypatch):
    provider = HolographicMemoryProvider(
        config={"db_path": str(tmp_path / "provider.db"), "hrr_dim": 32},
    )
    provider.initialize(session_id="p03b", platform="cli", hermes_home=str(tmp_path))
    store = provider._store
    assert store is not None
    try:
        before = _snapshot(store)
        monkeypatch.setattr(store, "record_source", _fail("source failed"))

        response = json.loads(
            provider._handle_fact_store(
                {
                    "action": "add",
                    "content": "A fact whose provenance fails.",
                }
            )
        )

        assert "source failed" in response["error"]
        assert _snapshot(store) == before
        _assert_contexts_clean(store)
    finally:
        provider.shutdown()


def test_provider_update_provenance_failure_restores_old_content(tmp_path, monkeypatch):
    provider = HolographicMemoryProvider(
        config={"db_path": str(tmp_path / "provider-update.db"), "hrr_dim": 32},
    )
    provider.initialize(session_id="p03b", platform="cli", hermes_home=str(tmp_path))
    store = provider._store
    assert store is not None
    try:
        fact_id = store.add_fact("Original provider fact.")
        before = _snapshot(store)
        monkeypatch.setattr(store, "record_source", _fail("source failed"))

        response = json.loads(
            provider._handle_fact_store(
                {
                    "action": "update",
                    "fact_id": fact_id,
                    "content": "Changed provider fact.",
                }
            )
        )

        assert "source failed" in response["error"]
        assert _snapshot(store) == before
        _assert_contexts_clean(store)
    finally:
        provider.shutdown()


def test_outer_commit_failure_attempts_rollback_and_leaves_no_fact(store):
    before = _snapshot(store)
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
    assert _snapshot(store) == before
    _assert_contexts_clean(store)

    # Successful writes must work again after commit-failure cleanup.
    store.add_fact("A successful write after commit failure.", namespace="ns")
    assert store.read("SELECT content FROM facts WHERE namespace = ?", ("ns",))[0][0] == ("A successful write after commit failure.")
    assert len(store.read("SELECT * FROM facts")) == 1
    _assert_contexts_clean(store)


@pytest.mark.skipif(not hrr._HAS_NUMPY, reason="NumPy-only HRR bank failure stage")
def test_numpy_bundle_failure_rolls_back_vector_and_fact(store, monkeypatch):
    before = _snapshot(store)
    monkeypatch.setattr(hrr, "bundle", _fail("bundle failed"))

    with pytest.raises(RuntimeError, match="bundle failed"):
        store.add_fact("NumPy-backed mutation must remain atomic.", namespace="ns")

    assert _snapshot(store) == before
    _assert_contexts_clean(store)


@pytest.mark.skipif(not hrr._HAS_NUMPY, reason="NumPy-only HRR bank rebuild-before-commit")
def test_deferred_bank_rebuild_finishes_before_commit(store, monkeypatch):
    """Explicit contract: outer deferred flush rebuilds before the owning commit."""
    events = []
    real_connection = store._conn
    original_rebuild = store.rebuild_bank

    class RecordingConnection:
        def commit(self):
            events.append("commit")
            return real_connection.commit()

        def __getattr__(self, name):
            return getattr(real_connection, name)

    def record_rebuild(category, namespace=""):
        if store._defer_bank_rebuild_depth == 0:
            events.append(("rebuild", namespace, category))
        return original_rebuild(category, namespace)

    store._conn = RecordingConnection()
    monkeypatch.setattr(store, "rebuild_bank", record_rebuild)
    try:
        store.add_fact("Commit ordering includes the final HRR bank.", namespace="ns")
    finally:
        store._conn = real_connection

    assert "commit" in events
    assert events.index(("rebuild", "ns", "general")) < events.index("commit")
    assert events.count("commit") == 1
    _assert_contexts_clean(store)


@pytest.mark.skipif(not hrr._HAS_NUMPY, reason="NumPy-only HRR bank failure stage")
def test_bank_failure_rolls_back_fact_provenance_entities_vector_and_bank(
    store,
    monkeypatch,
):
    before = _snapshot(store)
    monkeypatch.setattr(hrr, "bundle", _fail("bundle failed"))

    with pytest.raises(RuntimeError, match="bundle failed"):
        with store.transaction(), store.defer_bank_rebuilds():
            fact_id = store.add_fact(
                '"Atomic Entity" is stored with a vector.',
                namespace="ns",
            )
            store.record_source(fact_id, via="transaction-test")

    assert _snapshot(store) == before
    _assert_contexts_clean(store)


@pytest.mark.skipif(not hrr._HAS_NUMPY, reason="NumPy-only multi-bank failure stage")
def test_second_bank_failure_rolls_back_all_affected_banks(store, monkeypatch):
    store.add_fact("Existing alpha category fact.", category="alpha", namespace="ns")
    store.add_fact("Existing beta category fact.", category="beta", namespace="ns")
    before = _snapshot(store)
    original_rebuild = store.rebuild_bank
    actual_rebuilds = []

    def fail_after_first_actual_rebuild(category, namespace=""):
        if store._defer_bank_rebuild_depth == 0:
            actual_rebuilds.append((namespace, category))
            if len(actual_rebuilds) == 2:
                raise RuntimeError("second bank failed")
        return original_rebuild(category, namespace)

    monkeypatch.setattr(store, "rebuild_bank", fail_after_first_actual_rebuild)

    with pytest.raises(RuntimeError, match="second bank failed"):
        with store.transaction(), store.defer_bank_rebuilds():
            alpha = store.add_fact(
                "New alpha category fact.",
                category="alpha",
                namespace="ns",
            )
            store.record_source(alpha, via="transaction-test")
            beta = store.add_fact(
                "New beta category fact.",
                category="beta",
                namespace="ns",
            )
            store.record_source(beta, via="transaction-test")

    # Do not require a specific bank rebuild order beyond production's sorted
    # flush; only that both queued pairs were attempted and the full state rolled back.
    assert len(actual_rebuilds) == 2
    assert set(actual_rebuilds) == {("ns", "alpha"), ("ns", "beta")}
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


@pytest.mark.skipif(not hrr._HAS_NUMPY, reason="NumPy-only HRR recovery stage")
def test_successful_write_after_failed_bank_rebuild(store, monkeypatch):
    store.add_fact('Existing "Other Entity" survives.', namespace="other")
    before = _snapshot(store)
    failed_content = 'Failed "Rollback Entity" must never persist.'
    successful_content = 'Successful "Recovery Entity" persists.'

    with monkeypatch.context() as patch:
        patch.setattr(hrr, "bundle", _fail("bundle failed"))
        with pytest.raises(RuntimeError, match="bundle failed"):
            with store.transaction(), store.defer_bank_rebuilds():
                fact_id = store.add_fact(failed_content, namespace="ns")
                store.record_source(fact_id, via="transaction-test")

    assert _snapshot(store) == before
    _assert_contexts_clean(store)

    fact_id = store.add_fact(successful_content, namespace="ns")
    assert store.get_fact(fact_id, namespace="ns") is not None
    assert store.read("SELECT 1 FROM facts WHERE content = ?", (failed_content,)) == []
    assert (
        store.read(
            "SELECT rowid FROM facts_fts WHERE content = ?",
            (failed_content,),
        )
        == []
    )
    assert len(store.read("SELECT * FROM facts")) == len(before["facts"]) + 1
    assert len(store.read("SELECT * FROM fact_sources")) == len(before["sources"])
    other_facts = store.read("SELECT * FROM facts WHERE namespace = ?", ("other",))
    assert len(other_facts) == 1
    assert tuple(other_facts[0]) in before["facts"]
    assert store.read("PRAGMA foreign_key_check") == []
    _assert_contexts_clean(store)


def test_reader_sees_only_committed_mutation(store):
    """Independent reader connection sees no partial mutation until commit.

    Sequential interleaving is deterministic and exercises SQLite isolation
    without threads or sleeps.
    """
    db_path = store._conn.execute("PRAGMA database_list").fetchone()[2]
    reader = sqlite3.connect(db_path, timeout=2)

    def reader_snapshot():
        return {name: sorted((tuple(row) for row in reader.execute(sql)), key=repr) for name, sql in _SNAPSHOT_QUERIES.items()}

    try:
        before = reader_snapshot()
        with store.transaction(), store.defer_bank_rebuilds():
            fact_id = store.add_fact(
                'Reader isolation includes "Visible Entity".',
                namespace="ns",
            )
            store.record_source(fact_id, via="transaction-test")
            assert reader_snapshot() == before
            assert store.read("SELECT 1 FROM facts WHERE fact_id = ?", (fact_id,))

        # SELECTs above finish before the writer commits. Start a fresh read
        # transaction for the complete post-commit snapshot.
        reader.execute("BEGIN")
        after = reader_snapshot()
        reader.commit()
        expected = _snapshot(store)
        assert after == {name: expected[name] for name in _SNAPSHOT_QUERIES}
        assert len(after["facts"]) == len(before["facts"]) + 1
        assert len(after["sources"]) == len(before["sources"]) + 1
        assert after["fts"] != before["fts"]
        if hrr._HAS_NUMPY:
            assert after["banks"] != before["banks"]
            # Raw vector bytes must be present after a successful NumPy write.
            fact_vectors = [row for row in store.read("SELECT hrr_vector FROM facts") if row["hrr_vector"] is not None]
            assert fact_vectors
            assert store.read("SELECT vector FROM memory_banks")
        _assert_contexts_clean(store)
    finally:
        reader.close()
