"""SQLite backup/restore utilities for PR 3 production hardening.

Pure functions operating on file paths — no dependency on a live
MemoryStore/HolographicMemoryProvider instance, so they can run safely
against a closed database file. The provider orchestrates calling these
(see HolographicMemoryProvider.backup()/restore_from_backup()); restore is
deliberately NOT exposed as a model-callable `fact_store` tool action — see
the module docstring note in __init__.py for why.

Uses sqlite3.Connection.backup() (the SQLite online backup API) rather than
copying the file, so a concurrently-written WAL-mode database still yields
a consistent snapshot without pausing writers.

Restore is namespace-aware: tombstones are (content_hash, namespace) pairs,
never bare hashes.  Bare hashes passed by legacy callers are treated as
unscoped-only (namespace="") — fail closed, never matching namespaced facts.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import sqlite3
import time
from dataclasses import dataclass
from pathlib import Path

_FILENAME_RE = re.compile(r"^memory-(\d{8}-\d{6})(?:-(\d+))?\.db$")


@dataclass
class BackupInfo:
    path: str
    sidecar_path: str
    checksum: str
    timestamp: str
    fact_count: int


@dataclass
class VerifyResult:
    ok: bool
    reason: str = ""


@dataclass
class RestoreResult:
    ok: bool
    reason: str = ""
    reactivated_blocked: int = 0
    safety_copy_path: str = ""


def _sha256_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def create_backup(db_path: str, backup_dir: str) -> BackupInfo:
    """Snapshot db_path into backup_dir using SQLite's online backup API.

    Safe against a concurrently-open WAL-mode connection — this does NOT
    require the caller to close their MemoryStore first (unlike restore,
    which does). Writes a `<file>.json` sidecar with checksum/metadata and
    sets restrictive (0600) permissions on both files.
    """
    os.makedirs(backup_dir, exist_ok=True)
    timestamp = time.strftime("%Y%m%d-%H%M%S")
    dest_path = str(Path(backup_dir) / f"memory-{timestamp}.db")
    # Disambiguate same-second backups (e.g. rapid manual calls, or tests)
    # rather than silently overwriting an earlier one.
    suffix = 1
    while os.path.exists(dest_path):
        suffix += 1
        dest_path = str(Path(backup_dir) / f"memory-{timestamp}-{suffix}.db")

    src = sqlite3.connect(db_path)
    try:
        dst = sqlite3.connect(dest_path)
        try:
            src.backup(dst)
        finally:
            dst.close()
    finally:
        src.close()

    os.chmod(dest_path, 0o600)
    checksum = _sha256_file(dest_path)

    conn = sqlite3.connect(dest_path)
    try:
        fact_count = int(conn.execute("SELECT COUNT(*) FROM facts").fetchone()[0])
    finally:
        conn.close()

    sidecar_path = dest_path + ".json"
    sidecar = {
        "timestamp": timestamp,
        "checksum_sha256": checksum,
        "fact_count": fact_count,
        "source_db": os.path.basename(db_path),
    }
    with open(sidecar_path, "w", encoding="utf-8") as f:
        json.dump(sidecar, f, indent=2)
    os.chmod(sidecar_path, 0o600)

    return BackupInfo(path=dest_path, sidecar_path=sidecar_path, checksum=checksum,
                       timestamp=timestamp, fact_count=fact_count)


def verify_backup(backup_path: str) -> VerifyResult:
    """Checksum + SQLite integrity_check a backup file against its sidecar."""
    if not os.path.exists(backup_path):
        return VerifyResult(ok=False, reason="backup file does not exist")

    sidecar_path = backup_path + ".json"
    if not os.path.exists(sidecar_path):
        return VerifyResult(ok=False, reason="missing sidecar metadata file")

    try:
        with open(sidecar_path, "r", encoding="utf-8") as f:
            sidecar = json.load(f)
    except Exception as exc:
        return VerifyResult(ok=False, reason=f"unreadable sidecar: {exc}")

    expected = sidecar.get("checksum_sha256")
    if not expected:
        return VerifyResult(ok=False, reason="sidecar missing checksum")

    actual = _sha256_file(backup_path)
    if actual != expected:
        return VerifyResult(ok=False, reason="checksum mismatch — backup file may be corrupted or tampered with")

    try:
        conn = sqlite3.connect(backup_path)
        try:
            result = conn.execute("PRAGMA integrity_check").fetchone()[0]
        finally:
            conn.close()
    except Exception as exc:
        return VerifyResult(ok=False, reason=f"could not open backup for integrity check: {exc}")

    if result != "ok":
        return VerifyResult(ok=False, reason=f"PRAGMA integrity_check failed: {result}")

    return VerifyResult(ok=True)


# ---------------------------------------------------------------------------
# Namespace-safe tombstone helpers
# ---------------------------------------------------------------------------

def _normalize_tombstones(tombstones) -> frozenset:
    """Normalize tombstone input into (content_hash, namespace) pairs.

    Accepts either:
      * ``frozenset[tuple[str, str]]`` — new, namespace-scoped pairs; or
      * ``frozenset[str]`` — legacy bare content hashes, treated as
        unscoped-only (namespace="") so they never match namespaced facts
        (fail closed).
    """
    normalized: set[tuple[str, str]] = set()
    for t in tombstones:
        if isinstance(t, tuple) and len(t) == 2:
            normalized.add((str(t[0]), str(t[1] or "")))
        else:
            # Legacy bare hash — fail closed: only matches unscoped facts.
            normalized.add((str(t), ""))
    return frozenset(normalized)


def _run_staging_validation(conn: sqlite3.Connection) -> tuple[bool, str]:
    """Run all application-level validation checks on the staging connection.

    Returns ``(ok, reason)``.  On failure the caller must roll back and not
    swap the staging file into the live location.
    """
    # 1. SQLite integrity check.
    result = conn.execute("PRAGMA integrity_check").fetchone()[0]
    if result != "ok":
        return False, f"integrity_check failed: {result}"

    # 2. Foreign-key constraint check.
    fk_violations = conn.execute("PRAGMA foreign_key_check").fetchall()
    if fk_violations:
        return False, f"foreign_key_check: {len(fk_violations)} violation(s)"

    # 3. FTS5 parity — every facts row must be indexed and vice versa.
    try:
        facts_ids = {int(r[0]) for r in conn.execute("SELECT fact_id FROM facts").fetchall()}
        indexed_ids = {int(r[0]) for r in conn.execute("SELECT rowid FROM facts_fts_docsize").fetchall()}
    except sqlite3.DatabaseError as exc:
        return False, f"facts_fts shadow tables unreadable: {exc}"
    if facts_ids != indexed_ids:
        missing = len(facts_ids - indexed_ids)
        extra = len(indexed_ids - facts_ids)
        return False, (
            f"FTS parity mismatch: {missing} unindexed fact(s), {extra} stale index entr(y/ies)"
        )

    # 4. Orphaned fact_entities.
    orphan_fe = conn.execute(
        """
        SELECT COUNT(*) FROM fact_entities fe
        WHERE NOT EXISTS (SELECT 1 FROM facts f WHERE f.fact_id = fe.fact_id)
           OR NOT EXISTS (SELECT 1 FROM entities e WHERE e.entity_id = fe.entity_id)
        """
    ).fetchone()[0]
    if orphan_fe:
        return False, f"{orphan_fe} orphaned fact_entities row(s)"

    # 5. Orphaned fact_sources.
    orphan_fs = conn.execute(
        """
        SELECT COUNT(*) FROM fact_sources fs
        WHERE NOT EXISTS (SELECT 1 FROM facts f WHERE f.fact_id = fs.fact_id)
        """
    ).fetchone()[0]
    if orphan_fs:
        return False, f"{orphan_fs} orphaned fact_sources row(s)"

    # 6. Orphaned entity_relationships (dangling entity references).
    orphan_rel = conn.execute(
        """
        SELECT COUNT(*) FROM entity_relationships r
        WHERE NOT EXISTS (SELECT 1 FROM entities e WHERE e.entity_id = r.source_entity_id)
           OR NOT EXISTS (SELECT 1 FROM entities e WHERE e.entity_id = r.target_entity_id)
        """
    ).fetchone()[0]
    if orphan_rel:
        return False, f"{orphan_rel} orphaned entity_relationships row(s)"

    # 7. HRR bank consistency — every bank row must correspond to a
    #    namespace-scoped (namespace, category) pair that has active facts.
    #    bank_name() folds namespaces through a one-way digest, so we cannot
    #    reverse-lookup the raw namespace from a bank key; instead we recompute
    #    the expected bank set from the active facts and compare.
    expected_banks = _expected_bank_names(conn)
    try:
        bank_rows = conn.execute(
            "SELECT bank_name, vector, dim FROM memory_banks"
        ).fetchall()
    except sqlite3.DatabaseError:
        bank_rows = []
    for bank_name, vector, dim in bank_rows:
        if vector is None or dim is None or len(vector) != int(dim) * 8:
            return False, f"bank {bank_name} has malformed/wrong-dimension vector"
        if bank_name not in expected_banks:
            return False, f"bank {bank_name} is orphaned (no active facts)"

    return True, ""


def _bank_name_to_pair(bank_name: str) -> tuple[str, str]:
    """Invert ``store.bank_name()``: ``cat:<category>`` -> ("", category);
    ``cat:ns:<digest>:<category>`` -> (digest, category).

    The digest cannot be reversed to the raw namespace, but for validation
    purposes we only need to confirm *some* namespace with that digest has
    active facts in that category — which we check by trying the digest as
    the namespace column directly.  Since the namespace column stores the
    *raw* namespace (not the digest), this lookup is a no-op match for
    namespaced banks; the real check is that the bank's (digest, category)
    pair corresponds to at least one active fact in a namespace that hashes
    to that digest.  To keep the validation simple and correct, we instead
    check that the bank name matches a bank that *would* be expected from
    the active facts — see the caller which enumerates expected banks.
    """
    if bank_name.startswith("cat:ns:"):
        parts = bank_name.split(":", 3)
        # parts = ["cat", "ns", digest, category]
        digest = parts[2]
        category = parts[3] if len(parts) > 3 else "general"
        return (digest, category)
    if bank_name.startswith("cat:"):
        return ("", bank_name[4:])
    return ("", bank_name)


def _expected_bank_names(conn: sqlite3.Connection) -> set[str]:
    """Bank names expected from the active facts in staging."""
    from .store import bank_name  # local import: avoid a hard module-level cycle

    expected: set[str] = set()
    rows = conn.execute(
        "SELECT DISTINCT namespace, category FROM facts WHERE status != 'superseded'"
    ).fetchall()
    for row in rows:
        ns = row["namespace"] or ""
        cat = row["category"] or "general"
        expected.add(bank_name(ns, cat))
    return expected


def _reconcile_staging_banks(
    conn: sqlite3.Connection,
    affected_pairs: set[tuple[str, str]],
    hrr_dim: int,
) -> None:
    """Rebuild HRR banks for affected (namespace, category) pairs and delete
    orphan bank rows.  Runs inside the staging transaction.

    With NumPy: recomputes bank vectors from remaining active fact vectors.
    Without NumPy: bank rebuild is a documented no-op; orphan banks are still
    removed so no bank references a factless pair.
    """
    try:
        from . import holographic as hrr
        from .store import bank_name
    except ImportError:
        import holographic as hrr  # type: ignore[no-redef]
        from store import bank_name  # type: ignore[no-redef]

    # Rebuild banks for pairs that had facts deleted.
    for ns, cat in affected_pairs:
        name = bank_name(ns, cat)
        rows = conn.execute(
            """
            SELECT hrr_vector FROM facts
            WHERE category = ? AND namespace = ? AND hrr_vector IS NOT NULL
              AND status != 'superseded'
            """,
            (cat, ns),
        ).fetchall()
        if not rows:
            conn.execute("DELETE FROM memory_banks WHERE bank_name = ?", (name,))
            continue
        if hrr._HAS_NUMPY:
            vectors = [hrr.bytes_to_phases(row["hrr_vector"]) for row in rows]
            # Derive the actual vector dimension from the stored bytes (each
            # phase is one float64 = 8 bytes).  Using the configured hrr_dim
            # here would write a mismatched dim into the bank row when a
            # restore targets a database built with a different dim.
            actual_dim = len(rows[0]["hrr_vector"]) // 8
            bank_vector = hrr.bundle(*vectors)
            fact_count = len(vectors)
            try:
                hrr.snr_estimate(actual_dim, fact_count)
            except Exception:
                pass
            conn.execute(
                """
                INSERT INTO memory_banks (bank_name, vector, dim, fact_count, updated_at)
                VALUES (?, ?, ?, ?, CURRENT_TIMESTAMP)
                ON CONFLICT(bank_name) DO UPDATE SET
                    vector = excluded.vector,
                    dim = excluded.dim,
                    fact_count = excluded.fact_count,
                    updated_at = excluded.updated_at
                """,
                (name, hrr.phases_to_bytes(bank_vector), actual_dim, fact_count),
            )
        else:
            # No NumPy: cannot recompute the vector; keep the existing row
            # if it exists, otherwise delete (no active vectors to back it).
            existing = conn.execute(
                "SELECT bank_name FROM memory_banks WHERE bank_name = ?", (name,)
            ).fetchone()
            if existing is None:
                conn.execute("DELETE FROM memory_banks WHERE bank_name = ?", (name,))

    # Delete orphan banks — pairs with no active facts remain.
    expected = _expected_bank_names(conn)
    existing = {r[0] for r in conn.execute("SELECT bank_name FROM memory_banks").fetchall()}
    for name in sorted(existing - expected):
        conn.execute("DELETE FROM memory_banks WHERE bank_name = ?", (name,))


def _wal_checkpoint_and_cleanup(db_path: str) -> None:
    """Checkpoint the WAL for ``db_path`` and remove -wal/-shm sidecars.

    Call after closing the connection that wrote to ``db_path`` so the main
    database file contains all committed changes and can be atomically
    replaced without losing WAL-resident data.
    """
    try:
        conn = sqlite3.connect(db_path)
        try:
            conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        finally:
            conn.close()
    except sqlite3.DatabaseError:
        pass
    for ext in ("-wal", "-shm"):
        sidecar = db_path + ext
        if os.path.exists(sidecar):
            try:
                os.remove(sidecar)
            except OSError:
                pass


def _exclusive_ownership_check(db_path: str) -> bool:
    """Best-effort check that no other connection holds a write lock on
    ``db_path``.  Returns True if we can acquire a short-lived RESERVED
    lock (i.e. no concurrent writer), False otherwise.

    This is a racy TOCTOU check by itself; callers that need stronger
    guarantees (e.g. ``maintenance.restore``) should also hold the
    maintenance lock for the database.
    """
    if not os.path.exists(db_path):
        return True  # Nothing to conflict with on a fresh target.
    try:
        conn = sqlite3.connect(db_path, timeout=2.0)
        try:
            conn.execute("BEGIN IMMEDIATE")
            conn.rollback()
            return True
        finally:
            conn.close()
    except sqlite3.DatabaseError:
        return False


def restore_backup(
    backup_path: str,
    target_db_path: str,
    *,
    tombstones: frozenset = frozenset(),
    hrr_dim: int = 1024,
) -> RestoreResult:
    """Restore backup_path onto target_db_path, namespace-safe and deletion-aware.

    Precondition: the caller must have already closed any live MemoryStore
    on target_db_path — this does file-level replacement, which an open
    WAL-mode connection could otherwise corrupt or silently ignore.

    Tombstones are ``(content_hash, namespace)`` pairs.  Facts in the
    backup whose ``(content_hash(content), namespace)`` matches a tombstone
    are removed from the staging copy — so restoring an old backup can't
    silently reactivate something the user explicitly forgot in a specific
    namespace.  Identical content in a *different* namespace is never
    deleted.

    Order of operations (fail-closed at every step — the live DB is never
    touched until the backup is fully validated):
      1. verify_backup() — checksum + integrity_check on the backup itself.
      2. Copy the backup into a staging file and integrity_check AGAIN there.
      3. Open staging with PRAGMA foreign_keys=ON; begin a transaction.
      4. Tombstone sweep on staging: delete facts matching scoped tombstone
         pairs, invalidating their relationships, entity links and FTS rows
         first.  fact_sources are cascade-deleted via ON DELETE CASCADE.
      5. Merge live tombstones into staging's forgotten_facts so no
         forgetting record is lost across the restore.
      6. Reconcile HRR memory banks for affected (namespace, category)
         pairs; delete orphan banks.
      7. Validate: integrity_check, foreign_key_check, FTS parity, orphan
         detection, bank consistency.  On any failure: roll back, close,
         remove staging, return RestoreResult(ok=False) — live DB untouched.
      8. Commit staging, checkpoint WAL, remove sidecars.
      9. Exclusive-ownership check on the target; fail if another writer
         holds the database.
      10. Safety-copy the current target_db_path (if it exists).
      11. Remove target -wal/-shm, atomically swap staging into place.
    """
    verified = verify_backup(backup_path)
    if not verified.ok:
        return RestoreResult(ok=False, reason=f"backup failed verification: {verified.reason}")

    staging_path = target_db_path + ".restore-staging"
    for ext in ("", "-wal", "-shm"):
        stale = staging_path + ext
        if os.path.exists(stale):
            os.remove(stale)
    shutil.copy2(backup_path, staging_path)

    conn = sqlite3.connect(staging_path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    try:
        result = conn.execute("PRAGMA integrity_check").fetchone()[0]
        if result != "ok":
            return RestoreResult(ok=False, reason=f"staged copy failed integrity_check: {result}")

        pairs = _normalize_tombstones(tombstones)
        reactivated_blocked = 0
        affected_pairs: set[tuple[str, str]] = set()

        conn.execute("BEGIN IMMEDIATE")
        try:
            # --- 4. Namespace-scoped tombstone sweep ---
            if pairs:
                rows = conn.execute(
                    "SELECT fact_id, content, namespace, category FROM facts"
                ).fetchall()
                to_delete = []
                for row in rows:
                    from .store import content_hash  # local import: avoid a hard module-level cycle

                    ch = content_hash(row["content"])
                    ns = row["namespace"] or ""
                    if (ch, ns) in pairs:
                        to_delete.append((row["fact_id"], ns, row["category"]))

                if to_delete:
                    # Evidence-aware relationship invalidation (P0.3D.2C)
                    affected_edges: set[int] = set()
                    for fact_id, ns, _ in to_delete:
                        ev_rows = conn.execute(
                            "SELECT relationship_id FROM relationship_evidence WHERE fact_id = ? AND namespace = ?",
                            (fact_id, ns),
                        ).fetchall()
                        for er in ev_rows:
                            affected_edges.add(int(er["relationship_id"]))
                        conn.execute(
                            "DELETE FROM relationship_evidence WHERE fact_id = ? AND namespace = ?",
                            (fact_id, ns),
                        )
                        conn.execute(
                            "UPDATE entity_relationships SET source_fact_id = NULL WHERE source_fact_id = ? AND namespace = ?",
                            (fact_id, ns),
                        )
                        conn.execute(
                            "UPDATE entity_relationships SET target_fact_id = NULL WHERE target_fact_id = ? AND namespace = ?",
                            (fact_id, ns),
                        )

                    for rid in affected_edges:
                        edge_row = conn.execute(
                            "SELECT namespace FROM entity_relationships WHERE relationship_id = ?",
                            (rid,),
                        ).fetchone()
                        if edge_row is None:
                            continue
                        edge_ns = edge_row["namespace"] or ""
                        remaining = conn.execute(
                            "SELECT COUNT(*) FROM relationship_evidence WHERE relationship_id = ?",
                            (rid,),
                        ).fetchone()[0]
                        if remaining == 0:
                            conn.execute(
                                "DELETE FROM entity_relationships WHERE relationship_id = ?",
                                (rid,),
                            )
                        else:
                            conn.execute(
                                "UPDATE entity_relationships SET confidence = (SELECT MAX(re.confidence) FROM relationship_evidence re JOIN facts f ON f.fact_id = re.fact_id WHERE re.relationship_id = ? AND re.namespace = ? AND f.status = 'active'), updated_at = CURRENT_TIMESTAMP WHERE relationship_id = ?",
                                (rid, edge_ns, rid),
                            )

                    # Delete entity links, then the fact rows themselves.
                    # fact_sources are cascade-deleted via ON DELETE CASCADE.
                    fact_ids = [fid for fid, _, _ in to_delete]
                    placeholders = ",".join("?" * len(fact_ids))
                    conn.execute(
                        f"DELETE FROM fact_entities WHERE fact_id IN ({placeholders})",
                        fact_ids,
                    )
                    conn.execute(
                        f"DELETE FROM facts WHERE fact_id IN ({placeholders})",
                        fact_ids,
                    )
                    conn.execute("INSERT INTO facts_fts(facts_fts) VALUES('rebuild')")
                    reactivated_blocked = len(to_delete)

                    for _, ns, cat in to_delete:
                        affected_pairs.add((ns, cat))

            # --- 5. Merge live tombstones into staging ---
            # Preserves every forgetting record so future restores cannot
            # reactivate the same content.  INSERT OR REPLACE is idempotent
            # for tombstones already present in the backup.
            for ch, ns in pairs:
                conn.execute(
                    "INSERT OR REPLACE INTO forgotten_facts (content_hash, namespace, forgotten_at) "
                    "VALUES (?, ?, CURRENT_TIMESTAMP)",
                    (ch, ns),
                )

            # --- 6. Reconcile HRR banks ---
            _reconcile_staging_banks(conn, affected_pairs, hrr_dim)

            # --- 7. Validate staging before commit ---
            ok, reason = _run_staging_validation(conn)
            if not ok:
                conn.rollback()
                return RestoreResult(
                    ok=False, reason=f"staging validation failed: {reason}",
                    reactivated_blocked=0,
                )

            conn.commit()
        except Exception:
            conn.rollback()
            raise
    finally:
        conn.close()

    # --- 8. WAL checkpoint + sidecar cleanup on staging ---
    _wal_checkpoint_and_cleanup(staging_path)

    # --- 9. Exclusive-ownership check on target ---
    if not _exclusive_ownership_check(target_db_path):
        # Clean up staging so a failed restore leaves no residue.
        for ext in ("", "-wal", "-shm"):
            stale = staging_path + ext
            if os.path.exists(stale):
                try:
                    os.remove(stale)
                except OSError:
                    pass
        return RestoreResult(
            ok=False,
            reason="could not obtain exclusive database ownership — another writer holds the target DB",
        )

    # --- 10. Safety copy of the current target ---
    # --- 11. Atomic swap ---
    # Wrapped so an activation failure (e.g. os.replace racing with another
    # writer, or an I/O error) returns RestoreResult(ok=False) and cleans up
    # staging instead of propagating an exception and leaving residue behind.
    # The live database is never touched unless os.replace succeeds.
    safety_copy_path = ""
    try:
        if os.path.exists(target_db_path):
            safety_copy_path = (
                f"{target_db_path}.pre-restore-{time.strftime('%Y%m%d-%H%M%S')}.bak"
            )
            shutil.copy2(target_db_path, safety_copy_path)
            os.chmod(safety_copy_path, 0o600)
            for ext in ("-wal", "-shm"):
                sidecar = target_db_path + ext
                if os.path.exists(sidecar):
                    try:
                        os.remove(sidecar)
                    except OSError:
                        pass

        os.replace(staging_path, target_db_path)
        os.chmod(target_db_path, 0o600)
    except Exception as exc:  # noqa: BLE001 — activation failure must fail closed
        for ext in ("", "-wal", "-shm"):
            stale = staging_path + ext
            if os.path.exists(stale):
                try:
                    os.remove(stale)
                except OSError:
                    pass
        return RestoreResult(
            ok=False,
            reason=f"activation failed: {exc}",
            reactivated_blocked=0,
        )

    return RestoreResult(
        ok=True,
        reactivated_blocked=reactivated_blocked,
        safety_copy_path=safety_copy_path,
    )


def prune_backups(backup_dir: str, keep: int) -> list[str]:
    """Keep the `keep` most recent backups (by filename timestamp), remove the rest.

    Returns the paths removed. A non-positive `keep` is treated as "keep
    all" (a no-op) — pruning is opt-in, never surprising.
    """
    if keep <= 0:
        return []
    if not os.path.isdir(backup_dir):
        return []

    candidates = []
    for name in os.listdir(backup_dir):
        m = _FILENAME_RE.match(name)
        if m:
            suffix = int(m.group(2)) if m.group(2) else 1
            candidates.append((m.group(1), suffix, name))
    candidates.sort(reverse=True)  # newest timestamp (then suffix) first

    removed = []
    for _, _, name in candidates[keep:]:
        path = str(Path(backup_dir) / name)
        sidecar = path + ".json"
        try:
            os.remove(path)
            removed.append(path)
        except OSError:
            continue
        if os.path.exists(sidecar):
            try:
                os.remove(sidecar)
            except OSError:
                pass
    return removed
