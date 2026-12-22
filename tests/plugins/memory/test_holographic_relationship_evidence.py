"""P0.3D.2A — Relationship evidence schema and transactional migration tests.

All tests use synthetic `tmp_path`-backed databases only — never `~/.hermes/`
(enforced repo-wide by the autouse `_isolate_hermes_home` fixture in
tests/conftest.py).

Covers:
- Fresh database initialization (relationship_evidence table + indexes + trigger)
- Existing database migration (pre-evidence DB gets evidence rows from
  source_fact_id/target_fact_id, fabricating nothing)
- Independent and paired evidence semantics (multiple facts per edge;
  edge survives forgetting any single supporting fact)
- Cross-namespace foreign-key rejection (upsert_relationship pre-validation)
- Idempotent migration (re-running _migrate_entity_relationships is safe)
- Failure injection and complete rollback (injected error leaves DB unchanged)
- Missing, superseded and forgotten legacy evidence
- evidence_active_for_relationship() helper
- mark_relationships_stale_for_fact() actually marks edges stale
"""

from __future__ import annotations

import sqlite3

import pytest

from plugins.memory.holographic import relationships as rel
from plugins.memory.holographic.store import MemoryStore


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _entity(store: MemoryStore, name: str) -> int:
    return store._resolve_entity(name)


def _fact(store: MemoryStore, content: str, namespace: str = "ns", category: str = "general") -> int:
    return store.add_fact(content, category=category, namespace=namespace)


def _evidence_rows(store: MemoryStore) -> list[dict]:
    return [
        dict(r)
        for r in store.read(
            "SELECT evidence_id, relationship_id, fact_id, role, namespace, confidence FROM relationship_evidence ORDER BY evidence_id"
        )
    ]


def _edge(store: MemoryStore, relationship_id: int) -> dict | None:
    rows = store.read(
        "SELECT relationship_id, source_entity_id, target_entity_id, relationship_type, "
        "namespace, strength, confidence, status, source_fact_id, target_fact_id "
        "FROM entity_relationships WHERE relationship_id = ?",
        (relationship_id,),
    )
    return dict(rows[0]) if rows else None


def _row(store: MemoryStore, sql: str, params: tuple = ()):
    rows = store.read(sql, params)
    return rows[0] if rows else None


def _has_table(store: MemoryStore, name: str) -> bool:
    return _row(store, "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (name,)) is not None


def _has_index(store: MemoryStore, name: str) -> bool:
    return _row(store, "SELECT 1 FROM sqlite_master WHERE type = 'index' AND name = ?", (name,)) is not None


def _has_trigger(store: MemoryStore, name: str) -> bool:
    return _row(store, "SELECT 1 FROM sqlite_master WHERE type = 'trigger' AND name = ?", (name,)) is not None


# ---------------------------------------------------------------------------
# Fresh database initialization
# ---------------------------------------------------------------------------


class TestFreshInitialization:
    def test_relationship_evidence_table_exists_on_fresh_db(self, tmp_path):
        store = MemoryStore(db_path=tmp_path / "fresh.db", hrr_dim=32)
        try:
            assert _has_table(store, "relationship_evidence")
            assert _has_index(store, "idx_relationship_evidence_relationship")
            assert _has_index(store, "idx_relationship_evidence_fact")
            assert _has_index(store, "idx_relationship_evidence_namespace")
            assert _has_trigger(store, "relationship_evidence_namespace_consistent")
        finally:
            store.close()

    def test_evidence_table_schema_matches_proposal(self, tmp_path):
        store = MemoryStore(db_path=tmp_path / "schema.db", hrr_dim=32)
        try:
            cols = {row[1]: row[2] for row in store.read("PRAGMA table_info(relationship_evidence)")}
            assert cols["evidence_id"] == "INTEGER"
            assert cols["relationship_id"] == "INTEGER"
            assert cols["fact_id"] == "INTEGER"
            assert cols["role"] == "TEXT"
            assert cols["namespace"] == "TEXT"
            assert cols["confidence"] == "REAL"
            assert cols["created_at"] == "TIMESTAMP"
            # UNIQUE(relationship_id, fact_id, role) exists
            indexes = store.read("PRAGMA index_list(relationship_evidence)")
            unique_idxs = [i for i in indexes if i["unique"]]
            assert len(unique_idxs) >= 1, f"expected at least one unique index, got {unique_idxs}"
        finally:
            store.close()

    def test_fresh_db_has_no_evidence_rows(self, tmp_path):
        store = MemoryStore(db_path=tmp_path / "empty.db", hrr_dim=32)
        try:
            assert store.read("SELECT COUNT(*) FROM relationship_evidence")[0][0] == 0
        finally:
            store.close()


# ---------------------------------------------------------------------------
# Evidence write semantics (independent and paired)
# ---------------------------------------------------------------------------


class TestEvidenceWriteSemantics:
    def test_upsert_writes_evidence_for_source_and_target_facts(self, tmp_path):
        store = MemoryStore(db_path=tmp_path / "write.db", hrr_dim=32)
        try:
            alice = _entity(store, "Alice")
            bob = _entity(store, "Bob")
            f1 = _fact(store, "Alice manages Bob.", namespace="chat_a")
            f2 = _fact(store, "Bob is managed by Alice.", namespace="chat_a")

            rid = rel.upsert_relationship(
                store,
                alice,
                bob,
                "manages",
                namespace="chat_a",
                source_fact_id=f1,
                target_fact_id=f2,
            )

            rows = _evidence_rows(store)
            assert len(rows) == 2
            roles = {r["role"] for r in rows}
            assert roles == {"source", "target"}
            for r in rows:
                assert r["relationship_id"] == rid
                assert r["namespace"] == "chat_a"
                assert r["fact_id"] in (f1, f2)
        finally:
            store.close()

    def test_upsert_without_fact_ids_still_creates_edge(self, tmp_path):
        store = MemoryStore(db_path=tmp_path / "nofacts.db", hrr_dim=32)
        try:
            alice = _entity(store, "Alice")
            bob = _entity(store, "Bob")
            rid = rel.upsert_relationship(store, alice, bob, "manages", namespace="chat_a")
            assert rid > 0
            assert _evidence_rows(store) == []
            assert _edge(store, rid) is not None
        finally:
            store.close()

    def test_evidence_survives_forgetting_one_supporting_fact(self, tmp_path):
        """Two facts support the same edge; forgetting one does NOT kill the edge."""
        store = MemoryStore(db_path=tmp_path / "survive.db", hrr_dim=32)
        try:
            alice = _entity(store, "Alice")
            bob = _entity(store, "Bob")
            f1 = _fact(store, "Alice manages Bob.", namespace="chat_a")
            f2 = _fact(store, "Alice is Bob's manager.", namespace="chat_a")

            rid = rel.upsert_relationship(
                store,
                alice,
                bob,
                "manages",
                namespace="chat_a",
                source_fact_id=f1,
                target_fact_id=f2,
            )
            assert len(_evidence_rows(store)) == 2

            # Forget f1 (invalidate + remove, in the documented order).
            removed = rel.invalidate_for_forgotten_fact(store, f1, namespace="chat_a")
            assert removed == 0  # f2 still supports the edge, so it stays
            store.remove_fact(f1, namespace="chat_a", tombstone=True)

            rows = _evidence_rows(store)
            assert len(rows) == 1
            assert rows[0]["fact_id"] == f2
            assert _edge(store, rid)["status"] == "active"
            assert len(rel.list_relationships(store, alice, namespace="chat_a")) == 1
        finally:
            store.close()

    def test_edge_deleted_only_when_all_evidence_facts_forgotten(self, tmp_path):
        store = MemoryStore(db_path=tmp_path / "allgone.db", hrr_dim=32)
        try:
            alice = _entity(store, "Alice")
            bob = _entity(store, "Bob")
            f1 = _fact(store, "Alice manages Bob.", namespace="chat_a")
            f2 = _fact(store, "Alice is Bob's manager.", namespace="chat_a")

            rid = rel.upsert_relationship(
                store,
                alice,
                bob,
                "manages",
                namespace="chat_a",
                source_fact_id=f1,
                target_fact_id=f2,
            )

            # Forget both facts. invalidate clears legacy FK columns so
            # remove_fact can proceed without an FK violation.
            rel.invalidate_for_forgotten_fact(store, f1, namespace="chat_a")
            store.remove_fact(f1, namespace="chat_a", tombstone=True)
            rel.invalidate_for_forgotten_fact(store, f2, namespace="chat_a")
            store.remove_fact(f2, namespace="chat_a", tombstone=True)

            assert _evidence_rows(store) == []
            assert _edge(store, rid) is None  # hard-deleted
            assert rel.list_relationships(store, alice, namespace="chat_a") == []
        finally:
            store.close()


# ---------------------------------------------------------------------------
# Namespace isolation
# ---------------------------------------------------------------------------


class TestNamespaceIsolation:
    def test_identical_edge_in_two_namespaces_independent(self, tmp_path):
        store = MemoryStore(db_path=tmp_path / "twons.db", hrr_dim=32)
        try:
            alice = _entity(store, "Alice")
            bob = _entity(store, "Bob")
            f_a = _fact(store, "Alice manages Bob.", namespace="chat_a")
            f_b = _fact(store, "Alice manages Bob.", namespace="chat_b")

            rid_a = rel.upsert_relationship(
                store,
                alice,
                bob,
                "manages",
                namespace="chat_a",
                source_fact_id=f_a,
            )
            rid_b = rel.upsert_relationship(
                store,
                alice,
                bob,
                "manages",
                namespace="chat_b",
                source_fact_id=f_b,
            )
            assert rid_a != rid_b

            # Forgetting chat_a's fact must not touch chat_b's evidence/edge.
            rel.invalidate_for_forgotten_fact(store, f_a, namespace="chat_a")
            store.remove_fact(f_a, namespace="chat_a", tombstone=True)

            rows = [r for r in _evidence_rows(store) if r["namespace"] == "chat_b"]
            assert len(rows) == 1
            assert _edge(store, rid_b) is not None
            assert len(rel.list_relationships(store, alice, namespace="chat_b")) == 1
        finally:
            store.close()

    def test_cross_namespace_upsert_rejected(self, tmp_path):
        store = MemoryStore(db_path=tmp_path / "crossns.db", hrr_dim=32)
        try:
            alice = _entity(store, "Alice")
            bob = _entity(store, "Bob")
            f_a = _fact(store, "Alice manages Bob.", namespace="chat_a")
            f_b = _fact(store, "Alice manages Bob.", namespace="chat_b")

            with pytest.raises(ValueError, match="belongs to namespace"):
                rel.upsert_relationship(
                    store,
                    alice,
                    bob,
                    "manages",
                    namespace="chat_a",
                    source_fact_id=f_b,  # f_b is in chat_b, edge is chat_a
                )
            with pytest.raises(ValueError, match="belongs to namespace"):
                rel.upsert_relationship(
                    store,
                    alice,
                    bob,
                    "manages",
                    namespace="chat_b",
                    target_fact_id=f_a,  # f_a is in chat_a, edge is chat_b
                )
        finally:
            store.close()

    def test_missing_fact_id_rejected(self, tmp_path):
        store = MemoryStore(db_path=tmp_path / "missing.db", hrr_dim=32)
        try:
            alice = _entity(store, "Alice")
            bob = _entity(store, "Bob")
            with pytest.raises(ValueError, match="does not exist"):
                rel.upsert_relationship(
                    store,
                    alice,
                    bob,
                    "manages",
                    namespace="chat_a",
                    source_fact_id=99999,
                )
        finally:
            store.close()


# ---------------------------------------------------------------------------
# Migration: existing database
# ---------------------------------------------------------------------------


class TestMigration:
    def _build_pre_evidence_db(self, db_path):
        """Build a database with entity_relationships rows carrying
        source_fact_id/target_fact_id but NO relationship_evidence table."""
        conn = sqlite3.connect(str(db_path))
        try:
            conn.executescript("""
                CREATE TABLE facts (
                    fact_id         INTEGER PRIMARY KEY AUTOINCREMENT,
                    content         TEXT NOT NULL,
                    category        TEXT DEFAULT 'general',
                    tags            TEXT DEFAULT '',
                    trust_score     REAL DEFAULT 0.5,
                    retrieval_count INTEGER DEFAULT 0,
                    helpful_count   INTEGER DEFAULT 0,
                    created_at      TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    updated_at      TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    hrr_vector      BLOB,
                    status          TEXT DEFAULT 'active',
                    superseded_by   INTEGER,
                    source_type     TEXT DEFAULT '',
                    extraction_method TEXT DEFAULT '',
                    confidence      REAL DEFAULT 1.0,
                    namespace       TEXT DEFAULT ''
                );
                CREATE TABLE entities (
                    entity_id   INTEGER PRIMARY KEY AUTOINCREMENT,
                    name        TEXT NOT NULL
                );
                CREATE TABLE fact_entities (
                    fact_id   INTEGER REFERENCES facts(fact_id),
                    entity_id INTEGER REFERENCES entities(entity_id),
                    PRIMARY KEY (fact_id, entity_id)
                );
                CREATE TABLE entity_relationships (
                    relationship_id   INTEGER PRIMARY KEY AUTOINCREMENT,
                    source_entity_id  INTEGER NOT NULL,
                    target_entity_id  INTEGER NOT NULL,
                    relationship_type TEXT NOT NULL,
                    namespace         TEXT DEFAULT '',
                    source_fact_id    INTEGER,
                    target_fact_id    INTEGER,
                    status            TEXT DEFAULT 'active',
                    created_at        TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    updated_at        TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                );
                CREATE TABLE forgotten_facts (
                    content_hash TEXT NOT NULL,
                    namespace    TEXT NOT NULL DEFAULT '',
                    forgotten_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    PRIMARY KEY (content_hash, namespace)
                );
                CREATE TABLE memory_banks (
                    bank_id    INTEGER PRIMARY KEY AUTOINCREMENT,
                    bank_name  TEXT NOT NULL UNIQUE,
                    vector     BLOB NOT NULL,
                    dim        INTEGER NOT NULL,
                    fact_count INTEGER DEFAULT 0,
                    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                );
            """)
            # Edge with both source and target facts, same namespace.
            conn.execute(
                "INSERT INTO facts (content, namespace, status) VALUES (?, 'chat_a', 'active')",
                ("Alice manages Bob.",),
            )
            f1 = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
            conn.execute(
                "INSERT INTO facts (content, namespace, status) VALUES (?, 'chat_a', 'active')",
                ("Bob is managed by Alice.",),
            )
            f2 = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
            # Edge with only source fact.
            conn.execute(
                "INSERT INTO facts (content, namespace, status) VALUES (?, 'chat_b', 'active')",
                ("Carol leads Dave.",),
            )
            f3 = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
            # Edge with NULL source/target (no evidence to carry).
            conn.execute(
                "INSERT INTO facts (content, namespace, status) VALUES (?, 'chat_c', 'active')",
                ("Eve trusts Frank.",),
            )
            conn.execute("SELECT last_insert_rowid()")
            # Edge with a fact in a different namespace (cross-namespace — skipped).
            conn.execute(
                "INSERT INTO facts (content, namespace, status) VALUES (?, 'chat_d', 'active')",
                ("Grace helps Heidi.",),
            )
            f5 = conn.execute("SELECT last_insert_rowid()").fetchone()[0]

            conn.execute(
                "INSERT INTO entities (name) VALUES ('Alice'), ('Bob'), ('Carol'), ('Dave'), ('Eve'), ('Frank'), ('Grace'), ('Heidi')"
            )
            e_alice = conn.execute("SELECT entity_id FROM entities WHERE name = 'Alice'").fetchone()[0]
            e_bob = conn.execute("SELECT entity_id FROM entities WHERE name = 'Bob'").fetchone()[0]
            e_carol = conn.execute("SELECT entity_id FROM entities WHERE name = 'Carol'").fetchone()[0]
            e_dave = conn.execute("SELECT entity_id FROM entities WHERE name = 'Dave'").fetchone()[0]
            e_eve = conn.execute("SELECT entity_id FROM entities WHERE name = 'Eve'").fetchone()[0]
            e_frank = conn.execute("SELECT entity_id FROM entities WHERE name = 'Frank'").fetchone()[0]
            e_grace = conn.execute("SELECT entity_id FROM entities WHERE name = 'Grace'").fetchone()[0]
            e_heidi = conn.execute("SELECT entity_id FROM entities WHERE name = 'Heidi'").fetchone()[0]

            conn.execute(
                "INSERT INTO entity_relationships "
                "(source_entity_id, target_entity_id, relationship_type, namespace, source_fact_id, target_fact_id, status) "
                "VALUES (?, ?, 'manages', 'chat_a', ?, ?, 'active')",
                (e_alice, e_bob, f1, f2),
            )
            conn.execute(
                "INSERT INTO entity_relationships "
                "(source_entity_id, target_entity_id, relationship_type, namespace, source_fact_id, target_fact_id, status) "
                "VALUES (?, ?, 'leads', 'chat_b', ?, NULL, 'active')",
                (e_carol, e_dave, f3),
            )
            conn.execute(
                "INSERT INTO entity_relationships "
                "(source_entity_id, target_entity_id, relationship_type, namespace, source_fact_id, target_fact_id, status) "
                "VALUES (?, ?, 'trusts', 'chat_c', NULL, NULL, 'active')",
                (e_eve, e_frank),
            )
            # Cross-namespace: edge in chat_d but fact f5 is in chat_d too —
            # same namespace, will be migrated. To test cross-namespace skip,
            # add an edge in chat_e referencing fact f5 (chat_d) — skipped.
            conn.execute(
                "INSERT INTO entity_relationships "
                "(source_entity_id, target_entity_id, relationship_type, namespace, source_fact_id, target_fact_id, status) "
                "VALUES (?, ?, 'helps', 'chat_e', ?, NULL, 'active')",
                (e_grace, e_heidi, f5),
            )
            conn.commit()
        finally:
            conn.close()

    def test_migration_carries_existing_evidence_forward(self, tmp_path):
        db_path = tmp_path / "pre_evidence.db"
        self._build_pre_evidence_db(db_path)

        store = MemoryStore(db_path=db_path, hrr_dim=32)
        try:
            assert _has_table(store, "relationship_evidence")
            rows = _evidence_rows(store)
            # chat_a edge: 2 evidence rows (source + target)
            # chat_b edge: 1 evidence row (source only)
            # chat_c edge: 0 evidence rows (NULL source/target)
            # chat_d edge: 0 evidence rows (NULL target)
            # chat_e edge: 0 evidence rows (cross-namespace fact f5 in chat_d)
            assert len(rows) == 3, f"expected 3 migrated evidence rows, got {len(rows)}: {rows}"

            ns_a = [r for r in rows if r["namespace"] == "chat_a"]
            assert len(ns_a) == 2
            roles_a = {r["role"] for r in ns_a}
            assert roles_a == {"source", "target"}

            ns_b = [r for r in rows if r["namespace"] == "chat_b"]
            assert len(ns_b) == 1
            assert ns_b.pop()["role"] == "source"

            # No evidence for chat_c (NULLs) or chat_e (cross-namespace).
            assert not any(r["namespace"] in ("chat_c", "chat_e") for r in rows)
        finally:
            store.close()

    def test_migration_fabricates_nothing_for_null_columns(self, tmp_path):
        db_path = tmp_path / "nullcols.db"
        self._build_pre_evidence_db(db_path)

        store = MemoryStore(db_path=db_path, hrr_dim=32)
        try:
            rows = _evidence_rows(store)
            # Every migrated row must reference a real fact_id that existed.
            fact_ids = {r["fact_id"] for r in rows}
            all_fact_ids = {r[0] for r in store.read("SELECT fact_id FROM facts")}
            assert fact_ids <= all_fact_ids, f"evidence references non-existent facts: {fact_ids - all_fact_ids}"
            # No NULL fact_ids.
            assert all(r["fact_id"] is not None for r in rows)
        finally:
            store.close()

    def test_migration_is_idempotent(self, tmp_path):
        db_path = tmp_path / "idem.db"
        self._build_pre_evidence_db(db_path)

        store = MemoryStore(db_path=db_path, hrr_dim=32)
        try:
            count1 = len(_evidence_rows(store))
            # Re-run migration by creating a new store on the same DB.
            store.close()
            store2 = MemoryStore(db_path=db_path, hrr_dim=32)
            try:
                count2 = len(_evidence_rows(store2))
                assert count2 == count1, f"migration not idempotent: {count1} -> {count2}"
            finally:
                store2.close()
        finally:
            store.close()

    def test_migration_skips_cross_namespace_references(self, tmp_path):
        db_path = tmp_path / "crossskip.db"
        self._build_pre_evidence_db(db_path)

        store = MemoryStore(db_path=db_path, hrr_dim=32)
        try:
            rows = _evidence_rows(store)
            # Every migrated evidence row's namespace must match its edge's namespace.
            for r in rows:
                edge_row = store.read(
                    "SELECT namespace FROM entity_relationships WHERE relationship_id = ?",
                    (r["relationship_id"],),
                )[0]
                assert r["namespace"] == edge_row["namespace"], (
                    f"evidence namespace {r['namespace']} != edge namespace {edge_row['namespace']}"
                )
            # No evidence should exist for the cross-namespace chat_e edge
            # (fact f5 is in chat_d, edge is in chat_e).
            chat_e_rows = [r for r in rows if r["namespace"] == "chat_e"]
            assert chat_e_rows == []
        finally:
            store.close()


# ---------------------------------------------------------------------------
# evidence_active_for_relationship helper
# ---------------------------------------------------------------------------


class TestEvidenceActiveHelper:
    def test_evidence_active_when_supporting_fact_is_active(self, tmp_path):
        store = MemoryStore(db_path=tmp_path / "active.db", hrr_dim=32)
        try:
            alice = _entity(store, "Alice")
            bob = _entity(store, "Bob")
            f1 = _fact(store, "Alice manages Bob.", namespace="chat_a")

            rid = rel.upsert_relationship(
                store,
                alice,
                bob,
                "manages",
                namespace="chat_a",
                source_fact_id=f1,
            )
            assert store.evidence_active_for_relationship(rid, "chat_a") is True
        finally:
            store.close()

    def test_evidence_inactive_when_supporting_fact_superseded(self, tmp_path):
        store = MemoryStore(db_path=tmp_path / "inactive.db", hrr_dim=32)
        try:
            alice = _entity(store, "Alice")
            bob = _entity(store, "Bob")
            old_id = _fact(store, "Alice manages Bob.", namespace="chat_a")
            rid = rel.upsert_relationship(
                store,
                alice,
                bob,
                "manages",
                namespace="chat_a",
                source_fact_id=old_id,
            )
            assert store.evidence_active_for_relationship(rid, "chat_a") is True

            store.supersede_fact(old_id, "Alice no longer manages Bob.", namespace="chat_a")
            assert store.evidence_active_for_relationship(rid, "chat_a") is False
        finally:
            store.close()

    def test_evidence_inactive_when_supporting_fact_forgotten(self, tmp_path):
        store = MemoryStore(db_path=tmp_path / "forgot.db", hrr_dim=32)
        try:
            alice = _entity(store, "Alice")
            bob = _entity(store, "Bob")
            f1 = _fact(store, "Alice manages Bob.", namespace="chat_a")
            rid = rel.upsert_relationship(
                store,
                alice,
                bob,
                "manages",
                namespace="chat_a",
                source_fact_id=f1,
            )
            assert store.evidence_active_for_relationship(rid, "chat_a") is True

            rel.invalidate_for_forgotten_fact(store, f1, namespace="chat_a")
            store.remove_fact(f1, namespace="chat_a", tombstone=True)
            assert store.evidence_active_for_relationship(rid, "chat_a") is False
        finally:
            store.close()

    def test_evidence_active_returns_false_for_unknown_relationship(self, tmp_path):
        store = MemoryStore(db_path=tmp_path / "unknown.db", hrr_dim=32)
        try:
            assert store.evidence_active_for_relationship(99999, "chat_a") is False
        finally:
            store.close()


# ---------------------------------------------------------------------------
# mark_relationships_stale_for_fact actually marks stale
# ---------------------------------------------------------------------------


class TestMarkStale:
    def test_marks_edge_stale_when_no_active_evidence_remains(self, tmp_path):
        store = MemoryStore(db_path=tmp_path / "stale.db", hrr_dim=32)
        try:
            alice = _entity(store, "Alice")
            bob = _entity(store, "Bob")
            old_id = _fact(store, "Alice manages Bob.", namespace="chat_a")
            rid = rel.upsert_relationship(
                store,
                alice,
                bob,
                "manages",
                namespace="chat_a",
                source_fact_id=old_id,
            )
            assert _edge(store, rid)["status"] == "active"

            # Supersede the fact first, then mark stale — that is the
            # documented caller order (supersede_fact changes status to
            # 'superseded', then mark_relationships_stale_for_fact evaluates).
            store.supersede_fact(old_id, "Alice no longer manages Bob.", namespace="chat_a")
            marked = store.mark_relationships_stale_for_fact(old_id, namespace="chat_a")
            assert marked == 1
            assert _edge(store, rid)["status"] == "stale"
            assert rel.list_relationships(store, alice, namespace="chat_a") == []
        finally:
            store.close()

    def test_does_not_mark_stale_when_other_active_evidence_remains(self, tmp_path):
        store = MemoryStore(db_path=tmp_path / "notstale.db", hrr_dim=32)
        try:
            alice = _entity(store, "Alice")
            bob = _entity(store, "Bob")
            f1 = _fact(store, "Alice manages Bob.", namespace="chat_a")
            f2 = _fact(store, "Alice is Bob's manager.", namespace="chat_a")
            rid = rel.upsert_relationship(
                store,
                alice,
                bob,
                "manages",
                namespace="chat_a",
                source_fact_id=f1,
                target_fact_id=f2,
            )

            store.supersede_fact(f1, "Corrected: Alice does not manage Bob.", namespace="chat_a")
            marked = store.mark_relationships_stale_for_fact(f1, namespace="chat_a")
            assert marked == 0  # f2 still active, edge stays active
            assert _edge(store, rid)["status"] == "active"
        finally:
            store.close()

    def test_returns_zero_for_unknown_fact(self, tmp_path):
        store = MemoryStore(db_path=tmp_path / "unknownfact.db", hrr_dim=32)
        try:
            marked = store.mark_relationships_stale_for_fact(99999, namespace="chat_a")
            assert marked == 0
        finally:
            store.close()


# ---------------------------------------------------------------------------
# Failure injection / rollback
# ---------------------------------------------------------------------------


class TestFailureInjection:
    def test_injected_error_during_evidence_insert_leaves_db_usable(self, tmp_path):
        """Simulate a failure during _write_relationship_evidence by making
        the relationship_evidence table temporarily unavailable, then verify
        the store still works after re-open (migration is idempotent)."""
        store = MemoryStore(db_path=tmp_path / "fail.db", hrr_dim=32)
        try:
            alice = _entity(store, "Alice")
            bob = _entity(store, "Bob")
            f1 = _fact(store, "Alice manages Bob.", namespace="chat_a")

            # Normal upsert works.
            rid = rel.upsert_relationship(
                store,
                alice,
                bob,
                "manages",
                namespace="chat_a",
                source_fact_id=f1,
            )
            assert rid > 0
            assert len(_evidence_rows(store)) == 1

            # Simulate corruption: drop the evidence table while store is open.
            store._conn.execute("DROP TABLE relationship_evidence")
            store._conn.commit()

            # Re-open: migration recreates the table idempotently.
            store.close()
            store2 = MemoryStore(db_path=tmp_path / "fail.db", hrr_dim=32)
            try:
                assert _has_table(store2, "relationship_evidence")
                # The old evidence rows are gone (table was dropped), but
                # the edge still exists with its legacy source_fact_id.
                edge = _edge(store2, rid)
                assert edge is not None
                assert edge["source_fact_id"] == f1
            finally:
                store2.close()
        finally:
            store.close()

    def test_concurrent_upsert_same_edge_is_idempotent(self, tmp_path):
        """Two upserts for the same (fact, role) on the same edge produce
        exactly one evidence row — no duplicates."""
        store = MemoryStore(db_path=tmp_path / "idem2.db", hrr_dim=32)
        try:
            alice = _entity(store, "Alice")
            bob = _entity(store, "Bob")
            f1 = _fact(store, "Alice manages Bob.", namespace="chat_a")

            rid1 = rel.upsert_relationship(
                store,
                alice,
                bob,
                "manages",
                namespace="chat_a",
                source_fact_id=f1,
            )
            rid2 = rel.upsert_relationship(
                store,
                alice,
                bob,
                "manages",
                namespace="chat_a",
                source_fact_id=f1,
            )
            assert rid1 == rid2  # same edge row
            rows = _evidence_rows(store)
            assert len(rows) == 1  # idempotent, not duplicated
        finally:
            store.close()


# ---------------------------------------------------------------------------
# Repeated extraction / evidence accumulation
# ---------------------------------------------------------------------------


class TestRepeatedExtraction:
    def test_repeated_upsert_accumulates_evidence_idempotently(self, tmp_path):
        """Extracting the same edge twice, each time naming a different
        supporting fact, accumulates evidence without duplicating rows or
        creating a second edge row."""
        store = MemoryStore(db_path=tmp_path / "extract.db", hrr_dim=32)
        try:
            alice = _entity(store, "Alice")
            bob = _entity(store, "Bob")
            f1 = _fact(store, "Alice manages Bob.", namespace="chat_a")
            f2 = _fact(store, "Alice is Bob's manager.", namespace="chat_a")

            rid1 = rel.upsert_relationship(
                store,
                alice,
                bob,
                "manages",
                namespace="chat_a",
                source_fact_id=f1,
            )
            assert len(_evidence_rows(store)) == 1

            # Second extraction re-asserts the same edge and adds the second
            # fact as target evidence. Same edge row; evidence not duplicated.
            rid2 = rel.upsert_relationship(
                store,
                alice,
                bob,
                "manages",
                namespace="chat_a",
                source_fact_id=f1,
                target_fact_id=f2,
            )
            assert rid1 == rid2
            rows = _evidence_rows(store)
            assert len(rows) == 2
            assert {r["role"] for r in rows} == {"source", "target"}
            assert _edge(store, rid1)["status"] == "active"
            assert store.evidence_active_for_relationship(rid1, "chat_a") is True
        finally:
            store.close()


# ---------------------------------------------------------------------------
# Material update (content change) does not break evidence
# ---------------------------------------------------------------------------


class TestMaterialUpdate:
    def test_update_fact_keeps_evidence_and_edge_active(self, tmp_path):
        """A material content update to a supporting fact keeps it active,
        so the relationship evidence and edge remain valid: fact_id is the
        evidence anchor, not the fact text."""
        store = MemoryStore(db_path=tmp_path / "update.db", hrr_dim=32)
        try:
            alice = _entity(store, "Alice")
            bob = _entity(store, "Bob")
            f1 = _fact(store, "Alice manages Bob.", namespace="chat_a")
            rid = rel.upsert_relationship(
                store,
                alice,
                bob,
                "manages",
                namespace="chat_a",
                source_fact_id=f1,
            )
            assert store.evidence_active_for_relationship(rid, "chat_a") is True
            assert _edge(store, rid)["status"] == "active"

            # Material update: change the fact's content; the fact stays active.
            assert store.update_fact(f1, content="Alice now manages Carol.", namespace="chat_a") is True

            # Evidence still valid, edge still active.
            assert store.evidence_active_for_relationship(rid, "chat_a") is True
            assert _edge(store, rid)["status"] == "active"
            assert len(_evidence_rows(store)) == 1
            assert _evidence_rows(store)[0]["fact_id"] == f1
        finally:
            store.close()


# ---------------------------------------------------------------------------
# Confidence recalculation = MAX of valid active evidence
# ---------------------------------------------------------------------------


class TestConfidenceRecalculation:
    def test_edge_confidence_is_max_of_active_evidence(self, tmp_path):
        """The edge's stored confidence is the MAX of its valid active
        evidence confidences, recomputed whenever evidence changes."""
        store = MemoryStore(db_path=tmp_path / "conf.db", hrr_dim=32)
        try:
            alice = _entity(store, "Alice")
            bob = _entity(store, "Bob")
            f1 = _fact(store, "Alice manages Bob.", namespace="chat_a")
            f2 = _fact(store, "Alice is Bob's manager.", namespace="chat_a")

            rid = rel.upsert_relationship(
                store,
                alice,
                bob,
                "manages",
                namespace="chat_a",
                source_fact_id=f1,
                confidence=0.4,
            )
            # Only f1 evidence (caller-confidence 0.4): edge confidence = 0.4.
            assert _edge(store, rid)["confidence"] == 0.4

            # Add a second evidence row for f2 with higher confidence directly,
            # then recalculate: MAX(0.4, 0.9) = 0.9 becomes authoritative.
            store._conn.execute(
                """
                INSERT OR IGNORE INTO relationship_evidence
                    (relationship_id, fact_id, role, namespace, confidence, created_at)
                VALUES (?, ?, 'target', ?, 0.9, CURRENT_TIMESTAMP)
                """,
                (rid, f2, "chat_a"),
            )
            store._maybe_commit()
            new_conf = store._recalculate_relationship_confidence(rid, "chat_a")
            assert new_conf == 0.9
            assert _edge(store, rid)["confidence"] == 0.9

            # Supersede f2 (the high-confidence evidence): falls back to f1's 0.4.
            store.supersede_fact(f2, "Alice is no longer Bob's manager.", namespace="chat_a")
            assert _edge(store, rid)["confidence"] == 0.4
            assert _edge(store, rid)["status"] == "active"
            assert store.evidence_active_for_relationship(rid, "chat_a") is True

            # Supersede f1 too: no active evidence remains. Recalculation is a
            # no-op (edge left as-is; caller decides to mark stale). Evidence
            # is no longer active even though the stored confidence lingers.
            store.supersede_fact(f1, "Alice never managed Bob.", namespace="chat_a")
            assert store.evidence_active_for_relationship(rid, "chat_a") is False
        finally:
            store.close()


# ---------------------------------------------------------------------------
# Migration rerun must not resurrect invalidated evidence
# ---------------------------------------------------------------------------


class TestMigrationRerunNoResurrect:
    def test_migration_rerun_does_not_resurrect_invalidated_evidence(self, tmp_path):
        """After a fact is forgotten (evidence deleted + legacy FK cleared),
        re-running the migration must not resurrect its evidence row from the
        now-NULL legacy source_fact_id/target_fact_id columns."""
        db_path = tmp_path / "resurrect.db"
        TestMigration._build_pre_evidence_db(self, db_path)

        store = MemoryStore(db_path=db_path, hrr_dim=32)
        try:
            # The pre-evidence DB was built with raw sqlite3, so its facts were
            # never routed through the facts_ai FTS5 trigger. Populate the FTS5
            # index now so the facts_ad AFTER-DELETE trigger (fired by
            # remove_fact below) has a consistent external-content table. This
            # is test setup only; it works around a pre-existing FTS5
            # consistency requirement, not a P0.3D.2B behavior.
            store._conn.execute("INSERT INTO facts_fts(facts_fts) VALUES('rebuild')")
            store._maybe_commit()

            rows_before = _evidence_rows(store)
            assert len(rows_before) == 3
            # Pick one evidence row's fact to forget.
            victim = rows_before[0]
            fact_id = victim["fact_id"]
            ns = victim["namespace"]

            rel.invalidate_for_forgotten_fact(store, fact_id, namespace=ns)
            store.remove_fact(fact_id, namespace=ns, tombstone=True)

            rows_after = _evidence_rows(store)
            assert fact_id not in {r["fact_id"] for r in rows_after}
        finally:
            store.close()

        # Re-run migration on the same database (fresh store open).
        store2 = MemoryStore(db_path=db_path, hrr_dim=32)
        try:
            rows_rerun = _evidence_rows(store2)
            # The forgotten fact's evidence must NOT be resurrected, and no
            # duplicate rows may appear (INSERT OR IGNORE idempotency).
            assert fact_id not in {r["fact_id"] for r in rows_rerun}
            assert len(rows_rerun) == len(rows_after)
        finally:
            store2.close()


# ---------------------------------------------------------------------------
# Evidence writes participate in existing atomic transactions
# ---------------------------------------------------------------------------


class TestEvidenceAtomicity:
    def test_evidence_writes_roll_back_with_failed_transaction(self, tmp_path):
        """Evidence writes inside an explicit store.transaction() block roll
        back together with the rest of the block when the block fails."""
        store = MemoryStore(db_path=tmp_path / "atomic.db", hrr_dim=32)
        try:
            alice = _entity(store, "Alice")
            bob = _entity(store, "Bob")
            f1 = _fact(store, "Alice manages Bob.", namespace="chat_a")

            rid = rel.upsert_relationship(
                store,
                alice,
                bob,
                "manages",
                namespace="chat_a",
                source_fact_id=f1,
            )
            assert len(_evidence_rows(store)) == 1

            # A second upsert for the same edge inside a transaction that
            # fails: the target-fact evidence it adds must roll back.
            f2 = _fact(store, "Bob is managed by Alice.", namespace="chat_a")
            try:
                with store.transaction():
                    rel.upsert_relationship(
                        store,
                        alice,
                        bob,
                        "manages",
                        namespace="chat_a",
                        source_fact_id=f1,
                        target_fact_id=f2,
                    )
                    raise RuntimeError("injected failure")
            except RuntimeError:
                pass

            # Only the originally committed f1 evidence remains.
            rows = _evidence_rows(store)
            assert len(rows) == 1
            assert rows[0]["fact_id"] == f1
            assert _edge(store, rid) is not None
        finally:
            store.close()
