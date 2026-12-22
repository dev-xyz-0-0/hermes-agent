"""P1 — `hermes memory restore` service-layer tests.

See docs plan "Holographic Memory P1 Fix Plan — `hermes memory restore`
CLI". These tests exercise `maintenance.restore()` directly (the service
layer), independent of the CLI wrapper covered in
tests/hermes_cli/test_memory_restore_cli.py.
"""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3


from plugins.memory.holographic import backup as backup_module
from plugins.memory.holographic import diagnostics, maintenance
from plugins.memory.holographic.store import MemoryStore, bank_name, content_hash


def _file_hash(path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _make_backup(tmp_path, name, *, facts, bank_warning=False):
    """Build a standalone db with ``facts`` and return its verified backup info."""
    src_path = tmp_path / f"{name}_source.sqlite"
    store = MemoryStore(db_path=src_path, hrr_dim=32)
    for content, category, namespace in facts:
        store.add_fact(content, category=category, namespace=namespace)
    if bank_warning:
        store._conn.execute("UPDATE memory_banks SET fact_count = fact_count + 5")
        store._conn.commit()
    store.close()
    return backup_module.create_backup(str(src_path), str(tmp_path / f"{name}_backups"))


def _make_live(tmp_path, *, facts):
    db_path = tmp_path / "live.sqlite"
    store = MemoryStore(db_path=db_path, hrr_dim=32)
    for content, category, namespace in facts:
        store.add_fact(content, category=category, namespace=namespace)
    store.close()
    return db_path


def _fact_pairs(db_path: str) -> list[tuple[str, str]]:
    """Return [(content, namespace)] for all active facts in db_path.

    Uses raw SQLite because test fixtures span multiple namespaces and
    ordinary store reads now require an explicit namespace/scope.
    """
    conn = sqlite3.connect(db_path)
    try:
        return [(row[0], row[1] or "") for row in conn.execute("SELECT content, namespace FROM facts WHERE status = 'active'").fetchall()]
    finally:
        conn.close()


def _tombstone_pairs(db_path: str) -> set[tuple[str, str]]:
    store = MemoryStore(db_path=db_path, hrr_dim=32)
    try:
        return store.get_tombstone_pairs()
    finally:
        store.close()


def _seed_live(db_path, facts):
    store = MemoryStore(db_path=db_path, hrr_dim=32)
    try:
        for content, category, namespace in facts:
            store.add_fact(content, category=category, namespace=namespace)
    finally:
        store.close()


# ---------------------------------------------------------------------------
# Task 1 — dry-run plan is read-only and reports a correct diff/gates
# ---------------------------------------------------------------------------


class TestRestoreDryRun:
    def test_dry_run_is_read_only_and_reports_diff(self, tmp_path):
        live_path = _make_live(
            tmp_path,
            facts=[
                ("live fact one", "general", ""),
                ("live fact two", "general", ""),
            ],
        )
        info = _make_backup(tmp_path, "clean", facts=[("backup fact", "general", "")])

        before_hash = _file_hash(live_path)

        result = maintenance.restore(
            live_path,
            backup_path=info.path,
            hermes_home=tmp_path,
            dry_run=True,
        )

        after_hash = _file_hash(live_path)
        assert before_hash == after_hash

        assert result.dry_run is True
        d = result.to_dict()
        assert d["backup_verify"]["ok"] is True
        assert d["diff"]["facts"]["backup"] == 1
        assert d["diff"]["facts"]["live"] == 2
        assert d["diff"]["facts"]["delta"] == -1
        assert d["gates"]["apply_allowed"] is True
        assert d["gates"]["block_reasons"] == []
        assert result.exit_code == maintenance.EXIT_OK

    def test_dry_run_reports_tombstone_count(self, tmp_path):
        live_path = _make_live(tmp_path, facts=[("live fact", "general", "")])
        store = MemoryStore(db_path=live_path, hrr_dim=32)
        row = store._conn.execute("SELECT fact_id FROM facts").fetchone()
        store.remove_fact(row[0])
        store.close()

        info = _make_backup(tmp_path, "clean", facts=[("backup fact", "general", "")])

        result = maintenance.restore(
            live_path,
            backup_path=info.path,
            hermes_home=tmp_path,
            dry_run=True,
        )
        assert result.to_dict()["tombstones_live_count"] == 1
        assert result.to_dict()["would_block_reactivation"] is True

    def test_dry_run_against_nonexistent_live_db_still_plans(self, tmp_path):
        """Restoring onto a brand-new profile that has no live DB yet must
        not crash — there's simply nothing to diff against."""
        live_path = tmp_path / "does_not_exist.sqlite"
        info = _make_backup(tmp_path, "clean", facts=[("backup fact", "general", "")])

        result = maintenance.restore(
            live_path,
            backup_path=info.path,
            hermes_home=tmp_path,
            dry_run=True,
        )
        assert result.dry_run is True
        assert result.to_dict()["live_health"] is None
        assert result.to_dict()["gates"]["apply_allowed"] is True


# ---------------------------------------------------------------------------
# Task 3 — apply refuses invalid/unhealthy backups
# ---------------------------------------------------------------------------


class TestRestoreGatesRefuseInvalidBackups:
    def test_missing_backup_path_refused(self, tmp_path):
        live_path = _make_live(tmp_path, facts=[("live fact", "general", "")])
        before_hash = _file_hash(live_path)

        result = maintenance.restore(
            live_path,
            backup_path=tmp_path / "nope.db",
            hermes_home=tmp_path,
            dry_run=False,
        )
        assert result.ok is False
        assert result.exit_code == maintenance.EXIT_CANNOT_RUN
        assert _file_hash(live_path) == before_hash

    def test_missing_sidecar_refused(self, tmp_path):
        live_path = _make_live(tmp_path, facts=[("live fact", "general", "")])
        info = _make_backup(tmp_path, "clean", facts=[("backup fact", "general", "")])
        os.remove(info.path + ".json")
        before_hash = _file_hash(live_path)

        result = maintenance.restore(
            live_path,
            backup_path=info.path,
            hermes_home=tmp_path,
            dry_run=False,
        )
        assert result.ok is False
        assert result.exit_code == maintenance.EXIT_ERRORS
        assert _file_hash(live_path) == before_hash

    def test_checksum_mismatch_refused(self, tmp_path):
        live_path = _make_live(tmp_path, facts=[("live fact", "general", "")])
        info = _make_backup(tmp_path, "clean", facts=[("backup fact", "general", "")])
        with open(info.path, "r+b") as f:
            f.seek(50)
            f.write(b"\xff" * 16)
        before_hash = _file_hash(live_path)

        result = maintenance.restore(
            live_path,
            backup_path=info.path,
            hermes_home=tmp_path,
            dry_run=False,
        )
        assert result.ok is False
        assert result.exit_code == maintenance.EXIT_ERRORS
        assert _file_hash(live_path) == before_hash

    def test_backup_health_error_refused(self, tmp_path):
        live_path = _make_live(tmp_path, facts=[("live fact", "general", "")])

        src_path = tmp_path / "bad_source.sqlite"
        store = MemoryStore(db_path=src_path, hrr_dim=32)
        store.add_fact("bad fact", category="general")
        store._conn.execute("UPDATE facts SET superseded_by = 999999 WHERE content = 'bad fact'")
        store._conn.commit()
        store.close()
        info = backup_module.create_backup(str(src_path), str(tmp_path / "bad_backups"))

        before_hash = _file_hash(live_path)
        result = maintenance.restore(
            live_path,
            backup_path=info.path,
            hermes_home=tmp_path,
            dry_run=False,
        )
        assert result.ok is False
        assert result.exit_code == maintenance.EXIT_ERRORS
        assert _file_hash(live_path) == before_hash

    def test_backup_health_warning_blocks_apply_without_flag(self, tmp_path, numpy_enabled):
        live_path = _make_live(tmp_path, facts=[("live fact", "general", "")])
        info = _make_backup(tmp_path, "warn", facts=[("backup fact", "general", "")], bank_warning=True)

        before_hash = _file_hash(live_path)
        result = maintenance.restore(
            live_path,
            backup_path=info.path,
            hermes_home=tmp_path,
            dry_run=False,
            allow_backup_warnings=False,
        )
        assert result.ok is False
        assert result.exit_code == maintenance.EXIT_WARNINGS
        assert _file_hash(live_path) == before_hash

        dry = maintenance.restore(
            live_path,
            backup_path=info.path,
            hermes_home=tmp_path,
            dry_run=True,
        )
        assert dry.to_dict()["gates"]["apply_allowed"] is False
        assert dry.to_dict()["gates"]["backup_health_warnings"] >= 1

    def test_backup_health_warning_allowed_with_flag(self, tmp_path):
        live_path = _make_live(tmp_path, facts=[("live fact", "general", "")])
        info = _make_backup(tmp_path, "warn", facts=[("backup fact", "general", "")], bank_warning=True)

        result = maintenance.restore(
            live_path,
            backup_path=info.path,
            hermes_home=tmp_path,
            dry_run=False,
            allow_backup_warnings=True,
        )
        assert result.ok is True
        assert result.to_dict()["gates"]["apply_allowed"] is True


# ---------------------------------------------------------------------------
# Task 4 — apply actually restores, tombstones respected, idempotent-ish
# ---------------------------------------------------------------------------


class TestRestoreApply:
    def test_apply_restores_facts_and_returns_safety_copy(self, tmp_path):
        live_path = _make_live(tmp_path, facts=[("old live fact", "general", "")])
        info = _make_backup(tmp_path, "clean", facts=[("restored fact", "general", "")])

        result = maintenance.restore(
            live_path,
            backup_path=info.path,
            hermes_home=tmp_path,
            dry_run=False,
        )
        assert result.ok is True
        d = result.to_dict()
        assert d["safety_copy_path"]
        assert os.path.exists(d["safety_copy_path"])
        assert d["post_health"]["exit_code"] == diagnostics.EXIT_OK

        store = MemoryStore(db_path=live_path, hrr_dim=32)
        contents = [f["content"] for f in store.list_facts(limit=10, namespace="")]
        store.close()
        assert "restored fact" in contents
        assert "old live fact" not in contents

    def test_apply_does_not_reactivate_tombstoned_fact(self, tmp_path):
        live_path = _make_live(
            tmp_path,
            facts=[
                ("keep this fact", "general", ""),
                ("forget this fact", "general", ""),
            ],
        )
        info = _make_backup(
            tmp_path,
            "clean",
            facts=[
                ("keep this fact", "general", ""),
                ("forget this fact", "general", ""),
            ],
        )

        store = MemoryStore(db_path=live_path, hrr_dim=32)
        row = store._conn.execute("SELECT fact_id FROM facts WHERE content = 'forget this fact'").fetchone()
        store.remove_fact(row[0])
        store.close()

        result = maintenance.restore(
            live_path,
            backup_path=info.path,
            hermes_home=tmp_path,
            dry_run=False,
        )
        assert result.ok is True
        assert result.to_dict()["reactivated_blocked"] == 1

        store = MemoryStore(db_path=live_path, hrr_dim=32)
        contents = [f["content"] for f in store.list_facts(limit=10, namespace="")]
        store.close()
        assert "forget this fact" not in contents
        assert "keep this fact" in contents

    def test_apply_on_fresh_target_with_no_existing_live_db(self, tmp_path):
        live_path = tmp_path / "fresh.sqlite"
        info = _make_backup(tmp_path, "clean", facts=[("fresh fact", "general", "")])

        result = maintenance.restore(
            live_path,
            backup_path=info.path,
            hermes_home=tmp_path,
            dry_run=False,
        )
        assert result.ok is True
        assert result.to_dict()["safety_copy_path"] == ""

        store = MemoryStore(db_path=live_path, hrr_dim=32)
        contents = [f["content"] for f in store.list_facts(limit=10, namespace="")]
        store.close()
        assert "fresh fact" in contents


# ---------------------------------------------------------------------------
# P1b — .enc refusal + gateway advisory warning
# ---------------------------------------------------------------------------


class TestRestoreP1bGuards:
    def test_enc_input_is_refused_without_touching_live(self, tmp_path):
        live_path = _make_live(tmp_path, facts=[("live fact", "general", "")])
        before = _file_hash(live_path)
        enc_path = tmp_path / "skills-pack-snapshot.enc"
        enc_path.write_bytes(b"not-a-sqlite-db")

        result = maintenance.restore(
            live_path,
            backup_path=enc_path,
            hermes_home=tmp_path,
            dry_run=True,
        )
        assert result.ok is False
        assert result.exit_code == maintenance.EXIT_CANNOT_RUN
        assert result.gates["apply_allowed"] is False
        assert result.gates.get("input_format") == "skills_pack_encrypted"
        joined = " ".join(result.issues + result.gates["block_reasons"])
        assert "hermes_backup" in joined
        assert ".enc" in joined
        assert before == _file_hash(live_path)

    def test_gateway_running_is_advisory_warning_not_hard_block(self, tmp_path, monkeypatch):
        live_path = _make_live(tmp_path, facts=[("live fact", "general", "")])
        info = _make_backup(tmp_path, "clean", facts=[("backup fact", "general", "")])

        monkeypatch.setattr(maintenance, "_gateway_running_for_home", lambda _home: True)

        result = maintenance.restore(
            live_path,
            backup_path=info.path,
            hermes_home=tmp_path,
            dry_run=True,
        )
        d = result.to_dict()
        assert d["gates"]["gateway_running"] is True
        assert d["gates"]["apply_allowed"] is True
        assert any("gateway" in w.lower() for w in d["gates"]["warnings"])
        # Advisory only — clean backup still exits 0.
        assert result.exit_code == maintenance.EXIT_OK


# ---------------------------------------------------------------------------
# P0.3C.2 — Namespace-safe backup and restore
# Objectives 1-12. All databases are synthetic (tmp_path).
# ---------------------------------------------------------------------------


class TestP03C2NamespaceSafeRestore:
    # --- Objective 3 & 4: namespace-scoped matching; no cross-namespace deletion ---

    def test_identical_content_only_forgotten_namespace_is_deleted(self, tmp_path):
        """Identical content in two namespaces: forgetting in one namespace must
        never delete the same content belonging to another namespace (obj 3, 4)."""
        live_path = tmp_path / "live.sqlite"
        # Live target carries the tombstone for ns_a only.
        store = MemoryStore(db_path=live_path, hrr_dim=32)
        store.add_fact("unrelated survivor", category="general", namespace="ns_a")
        row = store._conn.execute("SELECT fact_id FROM facts WHERE content = 'unrelated survivor'").fetchone()
        store.remove_fact(row[0], namespace="ns_a", tombstone=True)
        store.close()

        # Backup contains identical content in both namespaces.
        info = _make_backup(
            tmp_path,
            "src",
            facts=[
                ("shared secret", "general", "ns_a"),
                ("shared secret", "general", "ns_b"),
            ],
        )

        tombstones = frozenset({(content_hash("shared secret"), "ns_a")})
        result = backup_module.restore_backup(
            info.path,
            str(live_path),
            tombstones=tombstones,
            hrr_dim=32,
        )
        assert result.ok is True, result.reason

        pairs = _fact_pairs(str(live_path))
        assert ("shared secret", "ns_a") not in pairs  # forgotten in ns_a
        assert ("shared secret", "ns_b") in pairs  # identical content, other ns, kept

    # --- Objective 2: merge current + backup tombstones, no forgetting record lost ---

    def test_live_and_backup_tombstones_both_preserved_after_restore(self, tmp_path):
        """Tombstones from the live DB and from the backup are merged into the
        restored DB; no forgetting record is lost (obj 2)."""
        # Live target has its own tombstone.
        live_path = tmp_path / "live.sqlite"
        store = MemoryStore(db_path=live_path, hrr_dim=32)
        store.add_fact("live-forgotten", category="general", namespace="live_ns")
        row = store._conn.execute("SELECT fact_id FROM facts WHERE content = 'live-forgotten'").fetchone()
        store.remove_fact(row[0], namespace="live_ns", tombstone=True)
        store.close()

        # Backup was made from a source that forgot a different fact.
        src_path = tmp_path / "src.sqlite"
        s2 = MemoryStore(db_path=src_path, hrr_dim=32)
        s2.add_fact("backup-forgotten", category="general", namespace="backup_ns")
        row = s2._conn.execute("SELECT fact_id FROM facts WHERE content = 'backup-forgotten'").fetchone()
        s2.remove_fact(row[0], namespace="backup_ns", tombstone=True)
        s2.close()
        info = backup_module.create_backup(str(src_path), str(tmp_path / "backups"))

        result = maintenance.restore(
            live_path,
            backup_path=info.path,
            hermes_home=tmp_path,
            dry_run=False,
        )
        assert result.ok is True, result.reason

        tombstones = _tombstone_pairs(str(live_path))
        live_hash = content_hash("live-forgotten")
        backup_hash = content_hash("backup-forgotten")
        assert (live_hash, "live_ns") in tombstones
        assert (backup_hash, "backup_ns") in tombstones

    # --- Objective 2 & 3: restore of a backup taken BEFORE a fact was forgotten ---

    def test_backup_created_before_forget_does_not_reactivate_fact(self, tmp_path):
        """Restoring an older backup (taken before the fact was forgotten) must
        not resurrect the forgotten fact (obj 2, 3)."""
        live_path = tmp_path / "live.sqlite"
        store = MemoryStore(db_path=live_path, hrr_dim=32)
        store.add_fact("to forget", category="general", namespace="ns1")
        row = store._conn.execute("SELECT fact_id FROM facts WHERE content = 'to forget'").fetchone()
        store.remove_fact(row[0], namespace="ns1", tombstone=True)
        store.close()

        # Backup taken BEFORE the forget — it still contains "to forget".
        src_path = tmp_path / "src.sqlite"
        s2 = MemoryStore(db_path=src_path, hrr_dim=32)
        s2.add_fact("to forget", category="general", namespace="ns1")
        s2.add_fact("other fact", category="general", namespace="ns1")
        s2.close()
        info = backup_module.create_backup(str(src_path), str(tmp_path / "backups"))

        result = maintenance.restore(
            live_path,
            backup_path=info.path,
            hermes_home=tmp_path,
            dry_run=False,
        )
        assert result.ok is True, result.reason
        assert result.to_dict()["reactivated_blocked"] >= 1

        pairs = _fact_pairs(str(live_path))
        assert ("to forget", "ns1") not in pairs  # still forgotten after restore
        assert ("other fact", "ns1") in pairs  # from the backup

    # --- Objective 2: repeated restoration of progressively older backups ---

    def test_repeated_older_backups_keep_tombstoned_fact_deleted(self, tmp_path):
        """Restoring successively older backups never reactivates a tombstoned
        fact, because live tombstones are merged into every staging copy (obj 2)."""
        live_path = tmp_path / "live.sqlite"
        store = MemoryStore(db_path=live_path, hrr_dim=32)
        store.add_fact("doomed", category="general", namespace="ns1")
        row = store._conn.execute("SELECT fact_id FROM facts WHERE content = 'doomed'").fetchone()
        store.remove_fact(row[0], namespace="ns1", tombstone=True)
        store.close()

        # Three backups, progressively older: newest retains 'doomed', oldest drops it.
        def _mk_backup(name, contents):
            src = tmp_path / f"{name}_src.sqlite"
            s = MemoryStore(db_path=src, hrr_dim=32)
            for content in contents:
                s.add_fact(content, category="general", namespace="ns1")
            s.close()
            return backup_module.create_backup(str(src), str(tmp_path / f"{name}_backups"))

        newest = _mk_backup("newest", ["doomed", "kept"])
        middle = _mk_backup("middle", ["kept"])  # 'doomed' already removed pre-backup
        oldest = _mk_backup("oldest", ["kept"])

        for info in (newest, middle, oldest):
            result = maintenance.restore(
                live_path,
                backup_path=info.path,
                hermes_home=tmp_path,
                dry_run=False,
            )
            assert result.ok is True, f"{info.path}: {result.reason}"
            pairs = _fact_pairs(str(live_path))
            assert ("doomed", "ns1") not in pairs, f"doomed reactivated by {info.path}"
            assert ("kept", "ns1") in pairs

    # --- Objective 6: relationship-referenced forgotten fact is swept cleanly ---

    def test_relationship_referenced_forgotten_fact_swept_without_orphans(self, tmp_path):
        """A fact referenced by a relationship is forgotten; restore deletes the
        fact, invalidates the relationship namespace-scoped, leaves no orphaned
        relationship or entity link rows (obj 6)."""
        src_path = tmp_path / "src.sqlite"
        store = MemoryStore(db_path=src_path, hrr_dim=32)
        f1 = store.add_fact("Alice Smith knows Bob Jones", category="general", namespace="ns1")
        f2 = store.add_fact("Bob Jones likes Carol White", category="general", namespace="ns1")
        alice = store._conn.execute("SELECT entity_id FROM entities WHERE name = 'Alice Smith'").fetchone()["entity_id"]
        bob = store._conn.execute("SELECT entity_id FROM entities WHERE name = 'Bob Jones'").fetchone()["entity_id"]
        store.upsert_relationship(
            alice,
            bob,
            "knows",
            namespace="ns1",
            source_fact_id=f1,
            target_fact_id=f2,
        )
        store.close()
        info = backup_module.create_backup(str(src_path), str(tmp_path / "backups"))

        # Live target: forget F1 ("Alice Smith knows Bob Jones") in ns1.
        live_path = tmp_path / "live.sqlite"
        store = MemoryStore(db_path=live_path, hrr_dim=32)
        store.add_fact("Alice Smith knows Bob Jones", category="general", namespace="ns1")
        store.add_fact("Bob Jones likes Carol White", category="general", namespace="ns1")
        row = store._conn.execute("SELECT fact_id FROM facts WHERE content = 'Alice Smith knows Bob Jones'").fetchone()
        store.remove_fact(row[0], namespace="ns1", tombstone=True)
        tombstones = store.get_tombstone_pairs()
        store.close()

        result = backup_module.restore_backup(
            info.path,
            str(live_path),
            tombstones=tombstones,
            hrr_dim=32,
        )
        assert result.ok is True, result.reason

        pairs = _fact_pairs(str(live_path))
        assert ("Alice Smith knows Bob Jones", "ns1") not in pairs
        assert ("Bob Jones likes Carol White", "ns1") in pairs

        # No orphaned relationships remain (dangling entity or fact references).
        conn = sqlite3.connect(str(live_path))
        try:
            orphans = conn.execute("""
                SELECT COUNT(*) FROM entity_relationships r
                WHERE NOT EXISTS (SELECT 1 FROM entities e WHERE e.entity_id = r.source_entity_id)
                   OR NOT EXISTS (SELECT 1 FROM entities e WHERE e.entity_id = r.target_entity_id)
            """).fetchone()[0]
            assert orphans == 0
        finally:
            conn.close()

    # --- Objective 8: validation detects orphans and fails closed ---

    def test_orphaned_relationship_in_backup_fails_closed_live_untouched(self, tmp_path):
        """A backup containing an orphaned entity_relationship (dangling entity
        reference) is rejected by staging validation; the live DB is unchanged
        (obj 8, 9)."""
        live_path = tmp_path / "live.sqlite"
        _seed_live(live_path, [("live fact", "general", "")])
        before = _file_hash(live_path)

        info = _make_backup(tmp_path, "clean", facts=[("orphan fact", "general", "")])

        # Corrupt the backup by adding an orphaned relationship row, then fix
        # the sidecar checksum so verification passes and FK check is reached.
        conn = sqlite3.connect(info.path)
        conn.execute("PRAGMA foreign_keys=OFF")
        conn.execute(
            "INSERT INTO entity_relationships "
            "(source_entity_id, target_entity_id, relationship_type, namespace, source_fact_id) "
            "VALUES (999999, 1, 'links', '', 1)"
        )
        conn.commit()
        conn.close()

        new_checksum = hashlib.sha256(open(info.path, "rb").read()).hexdigest()
        sidecar_path = info.path + ".json"
        with open(sidecar_path, "r", encoding="utf-8") as f:
            sidecar = json.load(f)
        sidecar["checksum_sha256"] = new_checksum
        with open(sidecar_path, "w", encoding="utf-8") as f:
            json.dump(sidecar, f)

        result = maintenance.restore(
            live_path,
            backup_path=info.path,
            hermes_home=tmp_path,
            dry_run=False,
        )
        assert result.ok is False
        assert _file_hash(live_path) == before

    # --- Objective 7: HRR bank consistency after restoration ---

    def test_hrr_bank_consistency_after_restore(self, tmp_path, numpy_enabled):
        """After restore, HRR banks reflect only surviving active facts: correct
        dim and fact_count; no orphan bank rows (obj 7)."""
        src_path = tmp_path / "src.sqlite"
        store = MemoryStore(db_path=src_path, hrr_dim=32)
        store.add_fact("alpha fact one", category="general", namespace="ns1")
        store.add_fact("alpha fact two", category="general", namespace="ns1")
        store.close()
        info = backup_module.create_backup(str(src_path), str(tmp_path / "backups"))

        live_path = tmp_path / "live.sqlite"
        store = MemoryStore(db_path=live_path, hrr_dim=32)
        store.add_fact("alpha fact one", category="general", namespace="ns1")
        row = store._conn.execute("SELECT fact_id FROM facts WHERE content = 'alpha fact one'").fetchone()
        store.remove_fact(row[0], namespace="ns1", tombstone=True)
        store.close()

        result = backup_module.restore_backup(
            info.path,
            str(live_path),
            tombstones=frozenset({(content_hash("alpha fact one"), "ns1")}),
            hrr_dim=32,
        )
        assert result.ok is True, result.reason

        conn = sqlite3.connect(str(live_path))
        conn.row_factory = sqlite3.Row
        try:
            assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
            assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
            bank = conn.execute(
                "SELECT fact_count, dim, vector FROM memory_banks WHERE bank_name = ?",
                (bank_name("ns1", "general"),),
            ).fetchone()
            assert bank is not None
            assert bank["fact_count"] == 1  # only 'alpha fact two' survived
            assert len(bank["vector"]) == bank["dim"] * 8
        finally:
            conn.close()

    # --- Objective 8: corrupted backup rejection ---

    def test_corrupted_backup_rejected_live_untouched(self, tmp_path):
        """A corrupted backup (checksum mismatch) is refused; live DB unchanged
        (obj 8, 9)."""
        live_path = tmp_path / "live.sqlite"
        _seed_live(live_path, [("live fact", "general", "")])
        before = _file_hash(live_path)

        info = _make_backup(tmp_path, "clean", facts=[("backup fact", "general", "")])
        with open(info.path, "r+b") as f:
            f.seek(50)
            f.write(b"\xff" * 16)

        result = maintenance.restore(
            live_path,
            backup_path=info.path,
            hermes_home=tmp_path,
            dry_run=False,
        )
        assert result.ok is False
        assert _file_hash(live_path) == before

    # --- Objective 9: failure injection during staging leaves live unchanged ---

    def test_staging_validation_failure_leaves_live_unchanged(self, tmp_path, monkeypatch):
        """Inject a staging-validation failure: restore fails closed, live DB
        untouched (obj 9)."""
        live_path = tmp_path / "live.sqlite"
        _seed_live(live_path, [("live fact", "general", "")])
        before = _file_hash(live_path)

        info = _make_backup(tmp_path, "clean", facts=[("backup fact", "general", "")])

        monkeypatch.setattr(
            backup_module,
            "_run_staging_validation",
            lambda conn: (False, "injected staging failure"),
        )

        result = maintenance.restore(
            live_path,
            backup_path=info.path,
            hermes_home=tmp_path,
            dry_run=False,
        )
        assert result.ok is False
        assert any("injected staging failure" in issue for issue in result.issues)
        assert _file_hash(live_path) == before

    # --- Objective 9: failure injection during activation (swap) ---

    def test_activation_swap_failure_leaves_live_unchanged(self, tmp_path, monkeypatch):
        """Inject an os.replace failure during activation: restore fails, live
        DB untouched, no staging residue left behind (obj 9, 10)."""
        live_path = tmp_path / "live.sqlite"
        _seed_live(live_path, [("live fact", "general", "")])
        before = _file_hash(live_path)

        info = _make_backup(tmp_path, "clean", facts=[("backup fact", "general", "")])

        monkeypatch.setattr(
            backup_module.os,
            "replace",
            lambda *a, **k: (_ for _ in ()).throw(OSError("injected swap failure")),
        )

        result = maintenance.restore(
            live_path,
            backup_path=info.path,
            hermes_home=tmp_path,
            dry_run=False,
        )
        assert result.ok is False
        assert _file_hash(live_path) == before
        assert not os.path.exists(str(live_path) + ".restore-staging")

    # --- Objective 10 & 11: concurrent writer / active-connection protection ---

    def test_concurrent_writer_blocks_restore_live_unchanged(self, tmp_path):
        """Another writer holding a write lock on the target DB causes restore
        to refuse (exclusive-ownership check); live DB unchanged (obj 10, 11)."""
        live_path = tmp_path / "live.sqlite"
        _seed_live(live_path, [("live fact", "general", "")])
        info = _make_backup(tmp_path, "clean", facts=[("backup fact", "general", "")])
        before = _file_hash(live_path)

        # Hold a RESERVED write lock on the target.
        blocker = sqlite3.connect(str(live_path), timeout=2.0)
        blocker.execute("BEGIN IMMEDIATE")

        try:
            result = backup_module.restore_backup(
                info.path,
                str(live_path),
                tombstones=frozenset(),
                hrr_dim=32,
            )
            assert result.ok is False
            reason = (result.reason or "").lower()
            assert "exclusive" in reason or "ownership" in reason
        finally:
            blocker.rollback()
            blocker.close()

        assert _file_hash(live_path) == before

        # With the writer gone, the same restore succeeds.
        result = backup_module.restore_backup(
            info.path,
            str(live_path),
            tombstones=frozenset(),
            hrr_dim=32,
        )
        assert result.ok is True, result.reason
        assert _fact_pairs(str(live_path)) == [("backup fact", "")]

    # --- Objective 9: failed restore followed by a successful normal mutation ---

    def test_failed_restore_then_successful_normal_mutation(self, tmp_path):
        """After a failed restore (live unchanged), a normal add/forget mutation
        still succeeds (obj 9)."""
        live_path = tmp_path / "live.sqlite"
        _seed_live(live_path, [("live fact", "general", "")])
        before = _file_hash(live_path)

        # Corrupt the backup -> restore fails.
        info = _make_backup(tmp_path, "clean", facts=[("backup fact", "general", "")])
        with open(info.path, "r+b") as f:
            f.seek(50)
            f.write(b"\xff" * 16)
        result = maintenance.restore(
            live_path,
            backup_path=info.path,
            hermes_home=tmp_path,
            dry_run=False,
        )
        assert result.ok is False
        assert _file_hash(live_path) == before

        # Normal mutation still works on the untouched live DB.
        store = MemoryStore(db_path=live_path, hrr_dim=32)
        store.add_fact("new fact after failed restore", category="general", namespace="")
        row = store._conn.execute("SELECT fact_id FROM facts WHERE content = 'new fact after failed restore'").fetchone()
        store.remove_fact(row[0], tombstone=True)
        store.close()

        pairs = _fact_pairs(str(live_path))
        assert ("live fact", "") in pairs
