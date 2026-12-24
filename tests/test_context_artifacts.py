"""Tests for P2.2 — Session-scoped artifact store (context_artifacts.py).

Covers:
- Store / retrieve with pagination, line ranges, max_chars
- Namespace isolation (artifacts not visible across namespaces)
- Path traversal rejection for namespace/session_id
- Retention and cleanup of expired artifacts
- Per-session storage quota enforcement
- File permissions (0600 files, 0700 dirs)
- Hash tamper detection
- Concurrent session safety
- Disabled store raises RuntimeError
- Stats reporting

No writes to ~/.hermes — uses isolated tmp base_dir via get_hermes_home override.
"""

import threading
import time

import pytest

from agent.context_artifacts import (
    DEFAULT_DIR_MODE,
    DEFAULT_FILE_MODE,
    DEFAULT_MAX_SESSION_STORAGE_MB,
    DEFAULT_RETENTION_DAYS,
    ArtifactMetadata,
    ArtifactStore,
)

# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture()
def artifact_store(tmp_path, monkeypatch):
    """An ArtifactStore pointed at an isolated temp dir."""
    base = tmp_path / "hermes_home"
    base.mkdir()
    monkeypatch.setenv("HERMES_HOME", str(base))
    store = ArtifactStore(
        base_dir=base / "context_artifacts",
        retention_days=DEFAULT_RETENTION_DAYS,
        max_session_storage_mb=DEFAULT_MAX_SESSION_STORAGE_MB,
        file_mode=DEFAULT_FILE_MODE,
        dir_mode=DEFAULT_DIR_MODE,
        enabled=True,
    )
    yield store
    store.close()


# ---------------------------------------------------------------------------
# Store / retrieve
# ---------------------------------------------------------------------------


class TestArtifactStoreStoreRetrieve:
    def test_store_returns_artifact_id_and_metadata(self, artifact_store):
        content = "tool result content line one\nline two\nline three\n"
        aid = artifact_store.store(session_id="s1", namespace="ns1", tool_name="terminal", content=content)
        assert isinstance(aid, str)
        assert len(aid) == 24

        stats = artifact_store.get_stats()
        assert stats["artifact_count"] == 1

    def test_retrieve_returns_full_content(self, artifact_store):
        content = "alpha\nbeta\ngamma\ndelta\n"
        aid = artifact_store.store(session_id="s1", namespace="ns1", tool_name="terminal", content=content)
        got = artifact_store.retrieve(aid, "s1", "ns1")
        assert got == content

    def test_retrieve_nonexistent_returns_none(self, artifact_store):
        assert artifact_store.retrieve("does-not-exist", "s1", "ns1") is None

    def test_retrieve_wrong_session_returns_none(self, artifact_store):
        aid = artifact_store.store(session_id="s1", namespace="ns1", tool_name="terminal", content="x")
        assert artifact_store.retrieve(aid, "s2", "ns1") is None

    def test_retrieve_wrong_namespace_returns_none(self, artifact_store):
        aid = artifact_store.store(session_id="s1", namespace="ns1", tool_name="terminal", content="x")
        assert artifact_store.retrieve(aid, "s1", "ns2") is None

    def test_retrieve_line_range(self, artifact_store):
        content = "\n".join(f"line {i}" for i in range(1, 11)) + "\n"
        aid = artifact_store.store(session_id="s1", namespace="ns1", tool_name="terminal", content=content)
        got = artifact_store.retrieve(aid, "s1", "ns1", line_start=3, line_end=6)
        lines = got.splitlines()
        assert lines == ["line 3", "line 4", "line 5", "line 6"]

    def test_retrieve_pagination(self, artifact_store):
        content = "\n".join(f"line {i}" for i in range(1, 21)) + "\n"
        aid = artifact_store.store(session_id="s1", namespace="ns1", tool_name="terminal", content=content)
        page1 = artifact_store.retrieve(aid, "s1", "ns1", page=1, page_size=5)
        page2 = artifact_store.retrieve(aid, "s1", "ns1", page=2, page_size=5)
        assert len(page1.splitlines()) == 5
        assert len(page2.splitlines()) == 5
        assert page1.splitlines()[0] == "line 1"
        assert page2.splitlines()[0] == "line 6"

    def test_retrieve_max_chars(self, artifact_store):
        content = "x" * 1000
        aid = artifact_store.store(session_id="s1", namespace="ns1", tool_name="terminal", content=content)
        got = artifact_store.retrieve(aid, "s1", "ns1", max_chars=100)
        assert len(got) <= 100 + len("\n...[truncated by max_chars]...")
        assert got.endswith("...[truncated by max_chars]...")

    def test_store_and_retrieve_multiple_artifacts_same_session(self, artifact_store):
        ids = []
        for i in range(5):
            aid = artifact_store.store(session_id="s1", namespace="ns1", tool_name="terminal", content=f"content {i}")
            ids.append(aid)
        assert len(set(ids)) == 5
        for aid in ids:
            got = artifact_store.retrieve(aid, "s1", "ns1")
            assert got is not None


# ---------------------------------------------------------------------------
# Namespace isolation
# ---------------------------------------------------------------------------


class TestNamespaceIsolation:
    def test_artifacts_isolated_by_namespace(self, artifact_store):
        aid_a = artifact_store.store(session_id="s1", namespace="ns_a", tool_name="terminal", content="secret-a")
        aid_b = artifact_store.store(session_id="s1", namespace="ns_b", tool_name="terminal", content="secret-b")
        # ns_a cannot see ns_b's artifact even with same session_id
        assert artifact_store.retrieve(aid_b, "s1", "ns_a") is None
        assert artifact_store.retrieve(aid_a, "s1", "ns_b") is None
        assert artifact_store.retrieve(aid_a, "s1", "ns_a") == "secret-a"
        assert artifact_store.retrieve(aid_b, "s1", "ns_b") == "secret-b"

    def test_list_for_session_only_returns_that_namespace(self, artifact_store):
        artifact_store.store(session_id="s1", namespace="ns_a", tool_name="terminal", content="a")
        artifact_store.store(session_id="s1", namespace="ns_b", tool_name="terminal", content="b")
        a_list = artifact_store.list_for_session("s1", "ns_a")
        b_list = artifact_store.list_for_session("s1", "ns_b")
        assert len(a_list) == 1
        assert len(b_list) == 1
        assert a_list[0].namespace == "ns_a"
        assert b_list[0].namespace == "ns_b"


# ---------------------------------------------------------------------------
# Path traversal rejection
# ---------------------------------------------------------------------------


class TestPathTraversalRejection:
    def test_rejects_slash_in_namespace(self, artifact_store):
        with pytest.raises(ValueError):
            artifact_store.store(session_id="s1", namespace="../etc", tool_name="terminal", content="x")

    def test_rejects_dotdot_in_session_id(self, artifact_store):
        with pytest.raises(ValueError):
            artifact_store.store(session_id="..", namespace="ns1", tool_name="terminal", content="x")

    def test_rejects_null_byte(self, artifact_store):
        with pytest.raises(ValueError):
            artifact_store.store(session_id="s1\0", namespace="ns1", tool_name="terminal", content="x")

    def test_rejects_empty_namespace(self, artifact_store):
        with pytest.raises(ValueError):
            artifact_store.store(session_id="s1", namespace="", tool_name="terminal", content="x")

    def test_retrieve_rejects_unsafe_segment(self, artifact_store):
        with pytest.raises(ValueError):
            artifact_store.retrieve("aid", "../s1", "ns1")

    def test_allows_dash_underscore_period(self, artifact_store):
        aid = artifact_store.store(session_id="sess-1_2.3", namespace="my-ns_1.2", tool_name="terminal", content="x")
        assert artifact_store.retrieve(aid, "sess-1_2.3", "my-ns_1.2") == "x"


# ---------------------------------------------------------------------------
# Retention and cleanup
# ---------------------------------------------------------------------------


class TestRetentionAndCleanup:
    def test_cleanup_expired_removes_old_artifacts(self, artifact_store):
        aid = artifact_store.store(session_id="s1", namespace="ns1", tool_name="terminal", content="x")
        # Manually set created_at far in the past
        conn = artifact_store._get_conn()
        conn.execute("UPDATE artifacts SET created_at = ? WHERE artifact_id = ?", (time.time() - 20 * 86400, aid))
        conn.commit()
        removed = artifact_store.cleanup_expired()
        assert removed >= 1
        assert artifact_store.retrieve(aid, "s1", "ns1") is None

    def test_cleanup_expired_keeps_recent_artifacts(self, artifact_store):
        aid = artifact_store.store(session_id="s1", namespace="ns1", tool_name="terminal", content="x")
        removed = artifact_store.cleanup_expired()
        assert removed == 0
        assert artifact_store.retrieve(aid, "s1", "ns1") == "x"

    def test_cleanup_all_expired_touches_all_stores(self, artifact_store):
        aid = artifact_store.store(session_id="s1", namespace="ns1", tool_name="terminal", content="x")
        conn = artifact_store._get_conn()
        conn.execute("UPDATE artifacts SET created_at = ? WHERE artifact_id = ?", (time.time() - 20 * 86400, aid))
        conn.commit()
        removed = artifact_store.cleanup_all_expired()
        assert removed >= 1


# ---------------------------------------------------------------------------
# Per-session quota
# ---------------------------------------------------------------------------


class TestSessionQuota:
    def test_enforce_session_quota_removes_oldest(self, artifact_store):
        # Small quota: 1 MB
        artifact_store.max_session_storage_bytes = 1024 * 1024
        big = "x" * (600 * 1024)  # ~600 KB each
        for _i in range(5):
            artifact_store.store(session_id="s1", namespace="ns1", tool_name="terminal", content=big)
        removed = artifact_store.enforce_session_quota("s1", "ns1")
        # Should have removed at least one to get under quota
        remaining = artifact_store.list_for_session("s1", "ns1")
        total_size = sum(r.original_size for r in remaining)
        assert total_size <= artifact_store.max_session_storage_bytes
        assert removed >= 1


# ---------------------------------------------------------------------------
# File permissions
# ---------------------------------------------------------------------------


class TestFilePermissions:
    def test_artifact_file_mode_0600(self, artifact_store, tmp_path):
        artifact_store.store(session_id="s1", namespace="ns1", tool_name="terminal", content="x")
        # Find the .dat file
        dat_files = list((artifact_store.base_dir / "ns1" / "s1").glob("*.dat"))
        assert len(dat_files) == 1
        mode = dat_files[0].stat().st_mode & 0o777
        assert mode == DEFAULT_FILE_MODE

    def test_directory_mode_0700(self, artifact_store):
        artifact_store.store(session_id="s1", namespace="ns1", tool_name="terminal", content="x")
        dir_mode = (artifact_store.base_dir / "ns1" / "s1").stat().st_mode & 0o777
        assert dir_mode == DEFAULT_DIR_MODE


# ---------------------------------------------------------------------------
# Hash tamper detection
# ---------------------------------------------------------------------------


class TestTamperDetection:
    def test_tampered_artifact_returns_none(self, artifact_store):
        aid = artifact_store.store(session_id="s1", namespace="ns1", tool_name="terminal", content="original")
        dat_path = artifact_store._artifact_path("ns1", "s1", aid)
        dat_path.write_bytes(b"tampered-content")
        assert artifact_store.retrieve(aid, "s1", "ns1") is None


# ---------------------------------------------------------------------------
# Disabled store
# ---------------------------------------------------------------------------


class TestDisabledStore:
    def test_disabled_store_raises_on_store(self, tmp_path, monkeypatch):
        base = tmp_path / "hermes_home2"
        base.mkdir()
        monkeypatch.setenv("HERMES_HOME", str(base))
        store = ArtifactStore(base_dir=base / "art", enabled=False)
        with pytest.raises(RuntimeError, match="disabled"):
            store.store(session_id="s1", namespace="ns1", tool_name="terminal", content="x")
        with pytest.raises(RuntimeError, match="disabled"):
            store.retrieve("aid", "s1", "ns1")
        store.close()


# ---------------------------------------------------------------------------
# Concurrent session safety
# ---------------------------------------------------------------------------


class TestConcurrentSessionSafety:
    def test_concurrent_stores_different_sessions(self, artifact_store):
        errors = []

        def worker(session_id):
            try:
                for i in range(20):
                    aid = artifact_store.store(session_id=session_id, namespace="ns1", tool_name="terminal", content=f"content {i}")
                    got = artifact_store.retrieve(aid, session_id, "ns1")
                    assert got == f"content {i}"
            except Exception as exc:  # pragma: no cover
                errors.append(exc)

        threads = [threading.Thread(target=worker, args=(f"sess-{i}",)) for i in range(5)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        assert not errors, f"Concurrent errors: {errors}"

        # Verify each session isolated
        for i in range(5):
            lst = artifact_store.list_for_session(f"sess-{i}", "ns1")
            assert len(lst) == 20


# ---------------------------------------------------------------------------
# Stats
# ---------------------------------------------------------------------------


class TestStats:
    def test_get_stats_returns_counts(self, artifact_store):
        artifact_store.store(session_id="s1", namespace="ns1", tool_name="terminal", content="a")
        artifact_store.store(session_id="s1", namespace="ns1", tool_name="web", content="b")
        stats = artifact_store.get_stats()
        assert stats["artifact_count"] == 2
        assert stats["total_size_bytes"] > 0
        assert stats["total_estimated_tokens"] > 0

    def test_artifact_metadata_dataclass(self):
        meta = ArtifactMetadata(
            artifact_id="aid",
            session_id="s1",
            namespace="ns1",
            tool_name="terminal",
            created_at=time.time(),
            content_hash="hash",
            original_size=10,
            estimated_tokens=3,
            content_type="text/plain",
            file_path="/tmp/aid.dat",
        )
        assert meta.artifact_id == "aid"
        assert meta.retrieved_count == 0
