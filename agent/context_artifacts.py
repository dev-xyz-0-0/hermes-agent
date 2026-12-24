"""Session-scoped artifact store for externalized tool outputs.

Oversized tool results are written to disk under
``~/.hermes/context_artifacts/<namespace>/<session_id>/`` with metadata
tracked in SQLite.  Retrieval supports pagination, line ranges, and
bounded output.  Namespace isolation and path-traversal protection are
enforced at every entry point.

Uses ``get_hermes_home()`` for profile-safe paths — never hardcodes
``~/.hermes``.
"""

import hashlib
import logging
import os
import sqlite3
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import List, Optional

from hermes_constants import get_hermes_home

logger = logging.getLogger(__name__)

# Default retention: 7 days.
DEFAULT_RETENTION_DAYS = 7
# Default per-session storage cap: 100 MB.
DEFAULT_MAX_SESSION_STORAGE_MB = 100
# File mode: owner read/write only (0600).
DEFAULT_FILE_MODE = 0o600
# Directory mode: owner rwx only (0700).
DEFAULT_DIR_MODE = 0o700

_ARTIFACT_SCHEMA = """
CREATE TABLE IF NOT EXISTS artifacts (
    artifact_id       TEXT PRIMARY KEY,
    session_id        TEXT NOT NULL,
    namespace         TEXT NOT NULL,
    tool_name         TEXT NOT NULL,
    created_at        REAL NOT NULL,
    content_hash      TEXT NOT NULL,
    original_size     INTEGER NOT NULL,
    estimated_tokens  INTEGER NOT NULL,
    content_type      TEXT NOT NULL DEFAULT 'text/plain',
    file_path         TEXT NOT NULL,
    retrieved_count   INTEGER NOT NULL DEFAULT 0,
    last_retrieved_at REAL
);
CREATE INDEX IF NOT EXISTS idx_artifacts_session_ns
    ON artifacts(session_id, namespace);
CREATE INDEX IF NOT EXISTS idx_artifacts_created
    ON artifacts(created_at);
"""


@dataclass
class ArtifactMetadata:
    """Metadata for a stored artifact."""

    artifact_id: str
    session_id: str
    namespace: str
    tool_name: str
    created_at: float
    content_hash: str
    original_size: int
    estimated_tokens: int
    content_type: str
    file_path: str
    retrieved_count: int = 0
    last_retrieved_at: Optional[float] = None


class ArtifactStore:
    """Thread-safe session-scoped artifact store backed by SQLite + files.

    Layout::

        <HERMES_HOME>/context_artifacts/
            <namespace>/
                <session_id>/
                    <artifact_id>.dat
                    <artifact_id>.meta.json   (sidecar, not used; metadata is in SQLite)
        <HERMES_HOME>/context_artifacts/index.sqlite
    """

    def __init__(
        self,
        base_dir: Optional[Path] = None,
        retention_days: int = DEFAULT_RETENTION_DAYS,
        max_session_storage_mb: int = DEFAULT_MAX_SESSION_STORAGE_MB,
        file_mode: int = DEFAULT_FILE_MODE,
        dir_mode: int = DEFAULT_DIR_MODE,
        enabled: bool = False,
    ):
        self.enabled = enabled
        self.retention_days = retention_days
        self.max_session_storage_bytes = max_session_storage_mb * 1024 * 1024
        self.file_mode = file_mode
        self.dir_mode = dir_mode

        if base_dir is not None:
            self.base_dir = base_dir
        else:
            self.base_dir = get_hermes_home() / "context_artifacts"
        self.base_dir.mkdir(parents=True, exist_ok=True)
        os.chmod(self.base_dir, self.dir_mode)

        self._db_path = self.base_dir / "index.sqlite"
        self._lock = threading.RLock()
        self._conn: Optional[sqlite3.Connection] = None
        self._init_db()

    # ------------------------------------------------------------------
    # Database
    # ------------------------------------------------------------------

    def _init_db(self) -> None:
        with self._lock:
            self._conn = sqlite3.connect(str(self._db_path), check_same_thread=False)
            self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.execute("PRAGMA synchronous=NORMAL")
            self._conn.executescript(_ARTIFACT_SCHEMA)
            self._conn.commit()

    def _get_conn(self) -> sqlite3.Connection:
        if self._conn is None:
            self._init_db()
        return self._conn  # type: ignore[return-value]

    def close(self) -> None:
        with self._lock:
            if self._conn is not None:
                try:
                    self._conn.close()
                except Exception:
                    pass
                self._conn = None

    # ------------------------------------------------------------------
    # Path safety
    # ------------------------------------------------------------------

    @staticmethod
    def _safe_segment(value: str) -> str:
        """Validate a namespace/session segment — reject path traversal and weird chars."""
        if not value or not isinstance(value, str):
            raise ValueError("namespace and session_id must be non-empty strings")
        # Reject path separators, dots, and null bytes to prevent traversal.
        if "/" in value or "\\" in value or value in (".", "..") or "\0" in value:
            raise ValueError(f"Invalid segment (path traversal or reserved name): {value!r}")
        # Allow alphanumeric, dash, underscore, period only (period not as full name).
        if not all(c.isalnum() or c in "-_." for c in value):
            raise ValueError(f"Invalid segment contains unsafe characters: {value!r}")
        return value

    def _session_dir(self, namespace: str, session_id: str) -> Path:
        ns = self._safe_segment(namespace)
        sid = self._safe_segment(session_id)
        d = self.base_dir / ns / sid
        d.mkdir(parents=True, exist_ok=True)
        os.chmod(d, self.dir_mode)
        return d

    def _artifact_path(self, namespace: str, session_id: str, artifact_id: str) -> Path:
        return self._session_dir(namespace, session_id) / f"{artifact_id}.dat"

    # ------------------------------------------------------------------
    # Store / retrieve
    # ------------------------------------------------------------------

    def store(
        self,
        session_id: str,
        namespace: str,
        tool_name: str,
        content: str,
        content_type: str = "text/plain",
        estimated_tokens: Optional[int] = None,
    ) -> str:
        """Store *content* as an artifact and return its artifact_id.

        The artifact is written to disk under
        ``<namespace>/<session_id>/<artifact_id>.dat`` and its metadata
        is recorded in SQLite.

        Raises ValueError on unsafe namespace/session identifiers.
        """
        if not self.enabled:
            raise RuntimeError("ArtifactStore is disabled")

        artifact_id = hashlib.sha256(f"{namespace}:{session_id}:{tool_name}:{time.time_ns()}".encode()).hexdigest()[:24]
        content_bytes = content.encode("utf-8")
        content_hash = hashlib.sha256(content_bytes).hexdigest()
        if estimated_tokens is None:
            # Rough estimate: 4 chars per token.
            estimated_tokens = max(1, len(content) // 4)
        original_size = len(content_bytes)
        now = time.time()
        file_path = self._artifact_path(namespace, session_id, artifact_id)

        with self._lock:
            try:
                file_path.write_bytes(content_bytes)
                os.chmod(file_path, self.file_mode)
            except OSError as exc:
                logger.error("Failed to write artifact %s: %s", artifact_id, exc)
                raise

            conn = self._get_conn()
            conn.execute(
                """
                INSERT INTO artifacts
                    (artifact_id, session_id, namespace, tool_name, created_at,
                     content_hash, original_size, estimated_tokens, content_type,
                     file_path, retrieved_count, last_retrieved_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, NULL)
                """,
                (
                    artifact_id,
                    session_id,
                    namespace,
                    tool_name,
                    now,
                    content_hash,
                    original_size,
                    estimated_tokens,
                    content_type,
                    str(file_path),
                ),
            )
            conn.commit()

        logger.info(
            "Stored artifact %s: session=%s namespace=%s tool=%s size=%d tokens=%d",
            artifact_id,
            session_id,
            namespace,
            tool_name,
            original_size,
            estimated_tokens,
        )
        return artifact_id

    def retrieve(
        self,
        artifact_id: str,
        session_id: str,
        namespace: str,
        *,
        page: Optional[int] = None,
        page_size: Optional[int] = None,
        line_start: Optional[int] = None,
        line_end: Optional[int] = None,
        max_chars: Optional[int] = None,
    ) -> Optional[str]:
        """Retrieve an artifact's content with optional pagination / line range.

        Only one of (page/page_size) or (line_start/line_end) may be used.
        Returns None if the artifact does not exist or does not belong to the
        given session/namespace.

        Raises ValueError on unsafe identifiers.
        """
        if not self.enabled:
            raise RuntimeError("ArtifactStore is disabled")

        self._safe_segment(namespace)
        self._safe_segment(session_id)

        with self._lock:
            conn = self._get_conn()
            row = conn.execute(
                """
                SELECT file_path, original_size, content_hash
                FROM artifacts
                WHERE artifact_id = ? AND session_id = ? AND namespace = ?
                """,
                (artifact_id, session_id, namespace),
            ).fetchone()

            if row is None:
                return None

            file_path, original_size, stored_hash = row
            path = Path(file_path)

            # Verify the file still matches its recorded hash (tamper detection).
            try:
                data = path.read_bytes()
            except OSError:
                logger.warning("Artifact file missing: %s", file_path)
                return None

            actual_hash = hashlib.sha256(data).hexdigest()
            if actual_hash != stored_hash:
                logger.error("Artifact hash mismatch: %s (tampered or corrupted)", artifact_id)
                return None

            text = data.decode("utf-8", errors="replace")

            # Apply line range.
            if line_start is not None or line_end is not None:
                lines = text.splitlines(keepends=True)
                start = max(0, (line_start or 0) - 1)
                end = len(lines) if line_end is None else min(len(lines), line_end)
                text = "".join(lines[start:end])

            # Apply pagination.
            if page is not None and page_size is not None and page_size > 0:
                _ = (
                    len(text.splitlines(keepends=True))
                    if (line_start is None and line_end is None)
                    else 0
                )
                start = (page - 1) * page_size
                end = start + page_size
                lines = text.splitlines(keepends=True)
                text = "".join(lines[start:end])

            # Apply char cap.
            if max_chars is not None and len(text) > max_chars:
                text = text[:max_chars] + "\n...[truncated by max_chars]..."

            # Update retrieval stats.
            try:
                conn.execute(
                    "UPDATE artifacts SET retrieved_count = retrieved_count + 1, last_retrieved_at = ? WHERE artifact_id = ?",
                    (time.time(), artifact_id),
                )
                conn.commit()
            except Exception:
                pass

            return text

    def delete(self, artifact_id: str, session_id: str, namespace: str) -> bool:
        """Delete an artifact. Returns True if deleted, False if not found."""
        if not self.enabled:
            raise RuntimeError("ArtifactStore is disabled")

        self._safe_segment(namespace)
        self._safe_segment(session_id)

        with self._lock:
            conn = self._get_conn()
            row = conn.execute(
                "SELECT file_path FROM artifacts WHERE artifact_id = ? AND session_id = ? AND namespace = ?",
                (artifact_id, session_id, namespace),
            ).fetchone()
            if row is None:
                return False
            path = Path(row[0])
            try:
                path.unlink(missing_ok=True)
            except OSError:
                pass
            conn.execute("DELETE FROM artifacts WHERE artifact_id = ?", (artifact_id,))
            conn.commit()
            return True

    def list_for_session(
        self,
        session_id: str,
        namespace: str,
        *,
        limit: int = 100,
        offset: int = 0,
    ) -> List[ArtifactMetadata]:
        """List artifacts for a session/namespace, newest first."""
        if not self.enabled:
            raise RuntimeError("ArtifactStore is disabled")

        self._safe_segment(namespace)
        self._safe_segment(session_id)

        with self._lock:
            conn = self._get_conn()
            rows = conn.execute(
                """
                SELECT artifact_id, session_id, namespace, tool_name, created_at,
                       content_hash, original_size, estimated_tokens, content_type,
                       file_path, retrieved_count, last_retrieved_at
                FROM artifacts
                WHERE session_id = ? AND namespace = ?
                ORDER BY created_at DESC
                LIMIT ? OFFSET ?
                """,
                (session_id, namespace, limit, offset),
            ).fetchall()
            return [ArtifactMetadata(*r) for r in rows]

    # ------------------------------------------------------------------
    # Retention / cleanup
    # ------------------------------------------------------------------

    def cleanup_expired(self, now: Optional[float] = None) -> int:
        """Remove artifacts older than retention_days. Returns count removed."""
        if not self.enabled:
            return 0
        now = now or time.time()
        cutoff = now - (self.retention_days * 86400)
        with self._lock:
            conn = self._get_conn()
            rows = conn.execute(
                "SELECT artifact_id, session_id, namespace, file_path FROM artifacts WHERE created_at < ?",
                (cutoff,),
            ).fetchall()
            removed = 0
            for artifact_id, _session_id, _namespace, file_path in rows:
                try:
                    Path(file_path).unlink(missing_ok=True)
                except OSError:
                    pass
                conn.execute("DELETE FROM artifacts WHERE artifact_id = ?", (artifact_id,))
                removed += 1
            conn.commit()
            if removed:
                logger.info("Cleaned up %d expired artifact(s)", removed)
            return removed

    def enforce_session_quota(self, session_id: str, namespace: str) -> int:
        """Evict oldest artifacts for a session until under quota. Returns count evicted."""
        if not self.enabled:
            return 0
        self._safe_segment(namespace)
        self._safe_segment(session_id)
        with self._lock:
            conn = self._get_conn()
            total = conn.execute(
                "SELECT COALESCE(SUM(original_size), 0) FROM artifacts WHERE session_id = ? AND namespace = ?",
                (session_id, namespace),
            ).fetchone()[0]
            evicted = 0
            while total > self.max_session_storage_bytes:
                row = conn.execute(
                    """
                    SELECT artifact_id, file_path FROM artifacts
                    WHERE session_id = ? AND namespace = ?
                    ORDER BY created_at ASC
                    LIMIT 1
                    """,
                    (session_id, namespace),
                ).fetchone()
                if row is None:
                    break
                artifact_id, file_path = row
                try:
                    Path(file_path).unlink(missing_ok=True)
                except OSError:
                    pass
                size_row = conn.execute(
                    "SELECT original_size FROM artifacts WHERE artifact_id = ?",
                    (artifact_id,),
                ).fetchone()
                if size_row:
                    total -= size_row[0]
                conn.execute("DELETE FROM artifacts WHERE artifact_id = ?", (artifact_id,))
                evicted += 1
            conn.commit()
            if evicted:
                logger.info("Evicted %d artifact(s) for session %s to enforce quota", evicted, session_id)
            return evicted

    def cleanup_all_expired(self, now: Optional[float] = None) -> int:
        """Clean up expired artifacts across all sessions. Returns count removed."""
        if not self.enabled:
            return 0
        return self.cleanup_expired(now=now)

    def get_stats(self) -> dict:
        """Return aggregate store statistics (for diagnostics, no sensitive data)."""
        if not self.enabled:
            return {"enabled": False}
        with self._lock:
            conn = self._get_conn()
            row = conn.execute(
                "SELECT COUNT(*), COALESCE(SUM(original_size), 0), COALESCE(SUM(estimated_tokens), 0) FROM artifacts"
            ).fetchone()
            return {
                "enabled": True,
                "artifact_count": row[0],
                "total_size_bytes": row[1],
                "total_estimated_tokens": row[2],
                "base_dir": str(self.base_dir),
                "retention_days": self.retention_days,
                "max_session_storage_mb": self.max_session_storage_bytes // (1024 * 1024),
            }
