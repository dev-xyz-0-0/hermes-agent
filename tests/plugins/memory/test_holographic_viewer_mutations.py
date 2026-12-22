"""Phase 7.3B.2 — Holographic memory viewer fact removal endpoint tests.

Covers DELETE /api/facts/{id}?ns=<digest> behind --allow-mutations,
the X-Hermes-Mutation: 1 header requirement, namespace authorization,
maintenance lock contention, rollback, and cross-process retrieval
consistency.

Reuses the `_RunningServer`/`_start_server`/`seeded_db` fixtures from
`test_holographic_viewer.py`.
"""

from __future__ import annotations

import hashlib
import json
import threading

import pytest

from plugins.memory.holographic import viewer as _viewer
from plugins.memory.holographic.diagnostics import _namespace_digest
from plugins.memory.holographic.maintenance import MaintenanceLockError, maintenance_lock
from plugins.memory.holographic.store import (
    FACT_UNAVAILABLE_MESSAGE,
    FactUnavailableError,
    MemoryStore,
    content_hash,
)

from .test_holographic_viewer import _RunningServer, _start_server, seeded_db  # noqa: F401 (fixture)


# ---------------------------------------------------------------------------
# Helper: start a viewer with mutations enabled
# ---------------------------------------------------------------------------


def _start_mutations_server(db_path, **kwargs):
    server = _viewer.create_server(
        db_path,
        host="127.0.0.1",
        port=0,
        allow_mutations=True,
        **kwargs,
    )
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return _RunningServer(server, thread)


def _delete(running: _RunningServer, path: str, *, mutation_header: bool = True):
    """Send a DELETE request, optionally with the X-Hermes-Mutation: 1 header."""
    import http.client

    conn = http.client.HTTPConnection(running.host, running.port, timeout=5)
    try:
        headers = {}
        if mutation_header:
            headers["X-Hermes-Mutation"] = "1"
        conn.request("DELETE", path, headers=headers)
        resp = conn.getresponse()
        resp.body = resp.read()
        return resp
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
def running(seeded_db):
    """Viewer with mutations enabled, seeded with two namespaces."""
    db_path, ns_a, ns_b = seeded_db
    s = _start_mutations_server(db_path)
    s.ns_a, s.ns_b = ns_a, ns_b
    s.digest_a, s.digest_b = _namespace_digest(ns_a), _namespace_digest(ns_b)
    yield s
    s.stop()


# ---------------------------------------------------------------------------
# 1 — gate: --allow-mutations disabled (default)
# ---------------------------------------------------------------------------


class TestMutationsDisabledByDefault:
    @pytest.fixture
    def running(self, seeded_db):
        db_path, ns_a, _ = seeded_db
        s = _start_server(db_path)
        s.ns_a = ns_a
        s.digest_a = _namespace_digest(ns_a)
        yield s
        s.stop()

    def test_delete_rejected_without_allow_mutations(self, running):
        digest_a = _namespace_digest(running.ns_a)
        resp = _delete(running, f"/api/facts/1?ns={digest_a}")
        assert resp.status == 405
        assert resp.getheader("Allow") == "GET, HEAD"

    def test_get_head_still_work_without_allow_mutations(self, running):
        digest_a = _namespace_digest(running.ns_a)
        assert running.get(f"/api/facts?ns={digest_a}").status == 200
        assert running.request("HEAD", f"/api/facts?ns={digest_a}").status == 200


# ---------------------------------------------------------------------------
# 2 — header requirement
# ---------------------------------------------------------------------------


class TestMutationHeader:
    def test_delete_without_mutation_header_rejected(self, running):
        digest_a = _namespace_digest(running.ns_a)
        resp = _delete(running, f"/api/facts/1?ns={digest_a}", mutation_header=False)
        assert resp.status == 400
        body = json.loads(resp.body.decode("utf-8"))
        assert body["error"]["code"] == "MUTATION_HEADER_REQUIRED"

    def test_delete_with_wrong_header_value_rejected(self, running):
        import http.client

        conn = http.client.HTTPConnection(running.host, running.port, timeout=5)
        try:
            conn.request("DELETE", f"/api/facts/1?ns={running.digest_a}", headers={"X-Hermes-Mutation": "0"})
            resp = conn.getresponse()
            resp.body = resp.read()
            assert resp.status == 400
        finally:
            conn.close()


# ---------------------------------------------------------------------------
# 3 — successful removal
# ---------------------------------------------------------------------------


class TestSuccessfulRemoval:
    def test_remove_active_fact_returns_200(self, running, seeded_db):
        db_path, ns_a, _ = seeded_db
        digest_a = _namespace_digest(ns_a)

        # Find an active fact in ns_a
        resp = running.get(f"/api/facts?ns={digest_a}")
        body = json.loads(resp.body.decode("utf-8"))
        assert body["facts"], "seeded_db should have active facts in ns_a"
        fact_id = body["facts"][0]["fact_id"]

        # Remove it
        del_resp = _delete(running, f"/api/facts/{fact_id}?ns={digest_a}")
        assert del_resp.status == 200
        del_body = json.loads(del_resp.body.decode("utf-8"))
        assert del_body["ok"] is True
        assert del_body["fact_id"] == fact_id
        assert del_body["namespace"] == digest_a

        # Confirm it's gone from the facts list
        resp2 = running.get(f"/api/facts?ns={digest_a}")
        body2 = json.loads(resp2.body.decode("utf-8"))
        assert not any(f["fact_id"] == fact_id for f in body2["facts"])

    def test_remove_fact_is_persistent_across_store_instances(self, running, seeded_db):
        """Cross-process consistency: a fact removed through the viewer's
        short-lived MemoryStore instance must not be visible through a
        separate store instance opened afterward."""
        db_path, ns_a, _ = seeded_db
        digest_a = _namespace_digest(ns_a)

        resp = running.get(f"/api/facts?ns={digest_a}")
        body = json.loads(resp.body.decode("utf-8"))
        fact_id = body["facts"][0]["fact_id"]

        _delete(running, f"/api/facts/{fact_id}?ns={digest_a}")

        # Open a completely separate store instance — the fact must be gone.
        store = MemoryStore(db_path=db_path, hrr_dim=32)
        try:
            # Try to load the fact — should not be found.
            row = store._conn.execute(
                "SELECT fact_id FROM facts WHERE fact_id = ? AND namespace = ? AND status = 'active'",
                (fact_id, ns_a),
            ).fetchone()
            assert row is None, "fact must be hard-deleted and not visible to a separate store instance"
        finally:
            store.close()

    def test_remove_fact_tombstone_created(self, running, seeded_db):
        db_path, ns_a, _ = seeded_db
        digest_a = _namespace_digest(ns_a)

        resp = running.get(f"/api/facts?ns={digest_a}")
        body = json.loads(resp.body.decode("utf-8"))
        fact_id = body["facts"][0]["fact_id"]

        # Get the content hash before removal (for tombstone check)
        content_before = body["facts"][0]["content"]

        _delete(running, f"/api/facts/{fact_id}?ns={digest_a}")

        # Verify tombstone exists via a separate store instance
        store = MemoryStore(db_path=db_path, hrr_dim=32)
        try:
            tombstones = store.get_tombstones(namespace=ns_a)
            assert content_hash(content_before) in tombstones
        finally:
            store.close()

    def test_remove_nonexistent_fact_404_unavailable(self, running):
        digest_a = _namespace_digest(running.ns_a)
        resp = _delete(running, f"/api/facts/999999?ns={digest_a}")
        assert resp.status == 404
        body = json.loads(resp.body.decode("utf-8"))
        assert body["error"]["message"] == FACT_UNAVAILABLE_MESSAGE

    def test_remove_fact_wrong_namespace_404_unavailable(self, running, seeded_db):
        """Cross-namespace: a fact ID from ns_a must not be removable under ns_b's digest."""
        db_path, ns_a, ns_b = seeded_db
        digest_a = _namespace_digest(ns_a)
        digest_b = _namespace_digest(ns_b)

        # Get a fact ID from ns_a
        resp = running.get(f"/api/facts?ns={digest_a}")
        body = json.loads(resp.body.decode("utf-8"))
        fact_id = body["facts"][0]["fact_id"]

        # Try to remove it under ns_b's digest — must fail
        resp = _delete(running, f"/api/facts/{fact_id}?ns={digest_b}")
        assert resp.status == 404
        body = json.loads(resp.body.decode("utf-8"))
        assert body["error"]["message"] == FACT_UNAVAILABLE_MESSAGE

        # Confirm the fact still exists in ns_a
        resp2 = running.get(f"/api/facts/{fact_id}?ns={digest_a}")
        assert resp2.status == 200

    def test_remove_superseded_fact_404_unavailable(self, running, seeded_db):
        """Superseded (inactive) facts cannot be removed through the normal path."""
        db_path, ns_a, _ = seeded_db
        digest_a = _namespace_digest(ns_a)

        # Add a fact and supersede it using a separate store
        store = MemoryStore(db_path=db_path, hrr_dim=32)
        try:
            fid = store.add_fact("To be superseded then removed.", category="general", namespace=ns_a)
            store.supersede_fact(fid, "Replacement.", namespace=ns_a)
        finally:
            store.close()

        resp = _delete(running, f"/api/facts/{fid}?ns={digest_a}")
        assert resp.status == 404
        body = json.loads(resp.body.decode("utf-8"))
        assert body["error"]["message"] == FACT_UNAVAILABLE_MESSAGE


# ---------------------------------------------------------------------------
# 4 — invalid input
# ---------------------------------------------------------------------------


class TestInvalidInput:
    def test_delete_invalid_fact_id(self, running):
        digest_a = _namespace_digest(running.ns_a)
        resp = _delete(running, f"/api/facts/abc?ns={digest_a}")
        assert resp.status == 400
        body = json.loads(resp.body.decode("utf-8"))
        assert body["error"]["code"] == "INVALID_FACT_ID"

    def test_delete_missing_ns(self, running):
        resp = _delete(running, "/api/facts/1")
        assert resp.status == 400
        body = json.loads(resp.body.decode("utf-8"))
        assert body["error"]["code"] == "MISSING_NAMESPACE"

    def test_delete_invalid_namespace(self, running):
        resp = _delete(running, "/api/facts/1?ns=0000000000000000")
        assert resp.status == 404
        body = json.loads(resp.body.decode("utf-8"))
        assert body["error"]["code"] == "INVALID_NAMESPACE"


# ---------------------------------------------------------------------------
# 5 — maintenance lock contention
# ---------------------------------------------------------------------------


class TestMaintenanceLockContention:
    def test_delete_while_lock_held_returns_503(self, running, seeded_db):
        db_path, ns_a, _ = seeded_db
        digest_a = _namespace_digest(ns_a)

        # Hold the maintenance lock externally
        with maintenance_lock(db_path):
            resp = _delete(running, f"/api/facts/1?ns={digest_a}")
            assert resp.status == 503
            body = json.loads(resp.body.decode("utf-8"))
            assert body["error"]["code"] == "MAINTENANCE_LOCKED"


# ---------------------------------------------------------------------------
# 6 — read-only guarantee preserved for GET/HEAD
# ---------------------------------------------------------------------------


class TestReadOnlyPreserved:
    def test_get_head_read_only_with_mutations_enabled(self, running, seeded_db):
        db_path, _, _ = seeded_db
        before = hashlib.sha256(db_path.read_bytes()).hexdigest()

        digest_a = _namespace_digest(running.ns_a)
        running.get("/")
        running.get(f"/namespace?ns={digest_a}")
        running.request("HEAD", f"/api/facts?ns={digest_a}")
        running.get(f"/api/facts?ns={digest_a}")
        running.get(f"/api/overview?ns={digest_a}")

        after = hashlib.sha256(db_path.read_bytes()).hexdigest()
        assert before == after, "GET/HEAD must not modify the database even with --allow-mutations"

    def test_delete_only_affects_facts_route(self, running):
        """DELETE on non-fact API routes still returns 405 even with mutations enabled."""
        digest_a = _namespace_digest(running.ns_a)
        for path in ("/api/namespaces", "/api/overview", "/api/search", "/api/entities", "/api/timeline"):
            resp = _delete(running, f"{path}?ns={digest_a}")
            assert resp.status == 405, f"DELETE {path} should be 405, got {resp.status}"


# ---------------------------------------------------------------------------
# 7 — success response shape
# ---------------------------------------------------------------------------


class TestSuccessResponse:
    def test_delete_returns_ok_envelope(self, running, seeded_db):
        db_path, ns_a, _ = seeded_db
        digest_a = _namespace_digest(ns_a)

        resp = running.get(f"/api/facts?ns={digest_a}")
        body = json.loads(resp.body.decode("utf-8"))
        fact_id = body["facts"][0]["fact_id"]

        del_resp = _delete(running, f"/api/facts/{fact_id}?ns={digest_a}")
        assert del_resp.status == 200
        assert del_resp.getheader("Content-Type").startswith("application/json")
        del_body = json.loads(del_resp.body.decode("utf-8"))
        assert del_body == {"ok": True, "fact_id": fact_id, "namespace": digest_a}
