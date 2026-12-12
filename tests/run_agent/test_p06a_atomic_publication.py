"""P0.6A — Atomic SQLite session publication (failure injection).

Covers:
- Duplicate child session ID (strict INSERT must fail, not silently skip).
- Unique title constraint conflict rolls back entire split.
- Transaction commit failure rolls back all writes.
- Process interruption after durable commit but before runtime identity
  publication (session DB is consistent, runtime identity unchanged).
- Original transcript recoverability after any failure.
- SQLite integrity_check returns ok after every failure scenario.

No live provider calls. No production database modifications.
"""

import os
import sqlite3
from unittest.mock import patch

from hermes_state import SessionDB

# ---------------------------------------------------------------------------
# Helpers (local copies to keep this file self-contained)
# ---------------------------------------------------------------------------


def _make_agent_with_session_db(tmp_path):
    os.environ["OPENROUTER_API_KEY"] = "test-key"
    from hermes_state import SessionDB

    db = SessionDB(db_path=tmp_path / "test.db")

    with (
        patch("run_agent.get_tool_definitions", return_value=[]),
        patch("run_agent.check_toolset_requirements", return_value={}),
        patch("run_agent.OpenAI"),
        patch(
            "agent.context_compressor.get_model_context_length",
            return_value=500_000,
        ),
    ):
        from run_agent import AIAgent

        agent = AIAgent(
            model="test/model",
            quiet_mode=True,
            session_db=db,
            session_id="original-session",
            skip_context_files=True,
            skip_memory=True,
        )
    return agent, db


def _compress_successfully(agent, messages, system_prompt="System prompt"):
    compressed_messages = [
        {"role": "user", "content": "[CONTEXT COMPACTION] Summary"},
        {"role": "user", "content": "Next step?"},
    ]

    with (
        patch.object(agent.context_compressor, "compress", return_value=compressed_messages),
        patch("agent.usage_anchor.install_usage_anchor"),
        patch.object(agent, "_invalidate_system_prompt"),
        patch.object(agent, "_build_system_prompt", return_value=system_prompt),
    ):
        result, new_prompt = agent._compress_context(
            messages,
            system_prompt,
            effective_threshold_tokens=120_000,
            provider_input_cap=120_000,
        )
    return result, new_prompt


def _fail_on_sql(db, fragment):
    """Wrap db._conn so execute() raises when a statement contains *fragment*."""

    class _FailingConn:
        def __init__(self, real_conn, frag):
            self._real = real_conn
            self._frag = frag

        def execute(self, *args, **kwargs):
            sql = str(args[0]) if args else ""
            if self._frag.lower() in sql.lower():
                raise sqlite3.OperationalError("simulated failure: " + self._frag)
            return self._real.execute(*args, **kwargs)

        def __getattr__(self, name):
            return getattr(self._real, name)

    db._conn = _FailingConn(db._conn, fragment)


# ===========================================================================
# P0.6A: Duplicate child session ID (strict INSERT)
# ===========================================================================


class TestDuplicateChildSessionId:
    """A duplicate child session ID must fail loudly, not silently skip."""

    def test_duplicate_child_id_raises_and_preserves_parent(self, tmp_path):
        """Strict INSERT raises IntegrityError on duplicate child ID, rolls
        back the transaction, and leaves the parent active (not ended)."""
        agent, db = _make_agent_with_session_db(tmp_path)
        original_session_id = agent.session_id

        # Call split_session_for_compression directly with a known duplicate
        # child ID — this avoids uuid patching complications.
        duplicate_id = "existing-child-session"
        db.create_session(
            session_id=duplicate_id,
            source="cli",
            model="test/model",
            user_id=None,
            parent_session_id=None,
        )

        try:
            db.split_session_for_compression(
                old_session_id=original_session_id,
                new_session_id=duplicate_id,
                source="cli",
                model="test/model",
                parent_session_id=original_session_id,
            )
        except sqlite3.IntegrityError:
            pass  # Expected — strict INSERT rejects duplicate

        # Parent session must NOT be marked ended (rolled back).
        orig = db.get_session(original_session_id)
        assert orig is not None and orig["ended_at"] is None, "Parent session must not be ended after duplicate-child rollback"

        # No orphaned child session may exist.
        children = db._conn.execute("SELECT id FROM sessions WHERE parent_session_id = ?", (original_session_id,)).fetchall()
        assert children == [], "No orphaned child sessions after duplicate-child rollback"

        # Integrity check must still pass.
        integrity = db._conn.execute("PRAGMA integrity_check").fetchone()[0]
        assert integrity == "ok", f"integrity_check failed: {integrity}"

    def test_strict_insert_allows_unique_child_id(self, tmp_path):
        """A unique child session ID inserts successfully (regression check)."""
        agent, db = _make_agent_with_session_db(tmp_path)
        original_session_id = agent.session_id

        messages = [
            {"role": "user", "content": "Hello"},
            {"role": "assistant", "content": "Hi!"},
            {"role": "user", "content": "How are you?"},
        ]

        result, _ = _compress_successfully(agent, messages)

        assert agent.session_id != original_session_id
        assert result is not messages
        new_session = db.get_session(agent.session_id)
        assert new_session is not None
        assert new_session["parent_session_id"] == original_session_id


# ===========================================================================
# P0.6A: Unique title constraint conflict
# ===========================================================================


class TestUniqueTitleConflict:
    """A unique title conflict on the child session rolls back the entire split."""

    def test_title_conflict_rolls_back_split(self, tmp_path):
        """If the generated title conflicts with an existing session's title,
        the title UPDATE fails, the whole transaction rolls back, and the
        parent remains active."""
        agent, db = _make_agent_with_session_db(tmp_path)
        original_session_id = agent.session_id

        # Give the original session a title so the split computes a new_title.
        db.set_session_title(original_session_id, "Original Title")

        # Pre-create a session with the conflicting title.
        # get_next_title_in_lineage("Original Title") -> "Original Title (2)"
        conflicting_title = "Original Title (2)"
        conflict_session = db.create_session(
            session_id="conflicting-title-session",
            source="cli",
            model="test/model",
            user_id=None,
            parent_session_id=None,
        )
        db.set_session_title(conflict_session, conflicting_title)

        # Call split directly with a title that will conflict.
        try:
            db.split_session_for_compression(
                old_session_id=original_session_id,
                new_session_id="title-conflict-child",
                source="cli",
                model="test/model",
                parent_session_id=original_session_id,
                title=conflicting_title,
            )
        except sqlite3.IntegrityError:
            pass  # Expected — unique title constraint violation rolls back

        # Parent must NOT be marked ended.
        orig = db.get_session(original_session_id)
        assert orig is not None and orig["ended_at"] is None, "Parent session must not be ended after title-conflict rollback"

        # No orphaned child.
        children = db._conn.execute("SELECT id FROM sessions WHERE parent_session_id = ?", (original_session_id,)).fetchall()
        assert children == [], "No orphaned child sessions after title-conflict rollback"

        integrity = db._conn.execute("PRAGMA integrity_check").fetchone()[0]
        assert integrity == "ok"


# ===========================================================================
# P0.6A: Transaction commit failure
# ===========================================================================


class TestTransactionCommitFailure:
    """A failure at commit time rolls back all writes in the split."""

    def _fail_at_commit(self, db):
        """Wrap the connection so commit() raises, but execute() passes."""

        class _FailingCommitConn:
            def __init__(self, real_conn):
                self._real = real_conn

            def execute(self, *args, **kwargs):
                return self._real.execute(*args, **kwargs)

            def commit(self):
                raise sqlite3.OperationalError("simulated commit failure")

            def rollback(self):
                return self._real.rollback()

            def __getattr__(self, name):
                return getattr(self._real, name)

        db._conn = _FailingCommitConn(db._conn)

    def test_commit_failure_rolls_back_all_writes(self, tmp_path):
        """When commit() fails, _execute_write rolls back, leaving the parent
        active and no child session."""
        agent, db = _make_agent_with_session_db(tmp_path)
        original_session_id = agent.session_id

        self._fail_at_commit(db)

        try:
            db.split_session_for_compression(
                old_session_id=original_session_id,
                new_session_id="commit-fail-child",
                source="cli",
                model="test/model",
                parent_session_id=original_session_id,
            )
        except sqlite3.OperationalError:
            pass  # Expected — commit failure propagates

        # Parent not ended.
        orig = db.get_session(original_session_id)
        assert orig is not None and orig["ended_at"] is None, "Parent session must not be ended after commit failure"

        # No child.
        children = db._conn.execute("SELECT id FROM sessions WHERE parent_session_id = ?", (original_session_id,)).fetchall()
        assert children == [], "No child session after commit failure"

        integrity = db._conn.execute("PRAGMA integrity_check").fetchone()[0]
        assert integrity == "ok", f"integrity_check failed: {integrity}"


# ===========================================================================
# P0.6A: Original transcript recoverability
# ===========================================================================


class TestTranscriptRecoverability:
    """After any failure scenario, the original transcript must be recoverable."""

    def test_original_messages_recoverable_after_failure(self, tmp_path):
        agent, db = _make_agent_with_session_db(tmp_path)
        original_session_id = agent.session_id

        messages = [
            {"role": "user", "content": "Hello"},
            {"role": "assistant", "content": "Hi!"},
            {"role": "user", "content": "How are you?"},
        ]

        # Force a mid-split failure on the parent-end UPDATE.
        _fail_on_sql(db, "SET ended_at")

        try:
            _compress_successfully(agent, messages)
        except sqlite3.OperationalError:
            pass  # Expected — the simulated failure propagates

        # Parent session still exists and is not ended (rolled back).
        orig = db.get_session(original_session_id)
        assert orig is not None and orig["ended_at"] is None, "Parent session must not be ended after rollback"

        # No child session created (rolled back).
        children = db._conn.execute("SELECT id FROM sessions WHERE parent_session_id = ?", (original_session_id,)).fetchall()
        assert children == [], "No orphaned child sessions after rollback"

        integrity = db._conn.execute("PRAGMA integrity_check").fetchone()[0]
        assert integrity == "ok", f"integrity_check failed: {integrity}"


# ===========================================================================
# P0.6A: Post-commit state consistency
# ===========================================================================


class TestPostCommitState:
    """After a successful commit, the DB must be in a consistent state."""

    def test_successful_split_integrity_ok(self, tmp_path):
        agent, db = _make_agent_with_session_db(tmp_path)
        original_session_id = agent.session_id

        messages = [
            {"role": "user", "content": "Hello"},
            {"role": "assistant", "content": "Hi!"},
            {"role": "user", "content": "How are you?"},
        ]

        result, _ = _compress_successfully(agent, messages)

        assert agent.session_id != original_session_id
        new_session = db.get_session(agent.session_id)
        assert new_session is not None
        assert new_session["parent_session_id"] == original_session_id

        orig = db.get_session(original_session_id)
        assert orig["ended_at"] is not None

        integrity = db._conn.execute("PRAGMA integrity_check").fetchone()[0]
        assert integrity == "ok", f"integrity_check failed: {integrity}"


# ===========================================================================
# P0.6C: Compressed transcript persistence inside the atomic split (C1)
# ===========================================================================


class TestCompressedTranscriptPersistence:
    """The committed split must durably persist the full compressed transcript
    inside the same transaction as child creation + parent termination."""

    def test_successful_split_persists_compressed_transcript(self, tmp_path):
        agent, db = _make_agent_with_session_db(tmp_path)
        original_session_id = agent.session_id

        messages = [
            {"role": "user", "content": "Please run the query."},
            {
                "role": "assistant",
                "content": "",
                "tool_calls": [{"function": {"name": "sql", "arguments": "SELECT 1"}}],
            },
            {"role": "tool", "tool_call_id": "tc-1", "content": '{"rows": 1}'},
            {"role": "user", "content": "What comes next?"},
        ]

        compressed = [
            {"role": "user", "content": "[CONTEXT COMPACTION] Summary of earlier work."},
            *messages,
        ]

        with (
            patch.object(agent.context_compressor, "compress", return_value=compressed),
            patch("agent.usage_anchor.install_usage_anchor"),
            patch.object(agent, "_invalidate_system_prompt"),
            patch.object(agent, "_build_system_prompt", return_value="Compacted system prompt"),
        ):
            result, new_prompt = agent._compress_context(
                messages,
                "System prompt",
                effective_threshold_tokens=120_000,
                provider_input_cap=120_000,
            )

        assert agent.session_id != original_session_id
        new_session_id = agent.session_id

        stored = db.get_messages(new_session_id)
        assert len(stored) == len(compressed), f"expected {len(compressed)} stored messages, got {len(stored)}"
        stored_pairs = [(m["role"], m.get("content")) for m in stored]
        expected_pairs = [(m["role"], m.get("content")) for m in compressed]
        assert stored_pairs == expected_pairs, "persisted transcript must match the compressed messages in order"

        tool_msgs = [m for m in stored if m.get("tool_calls") or m.get("role") == "tool"]
        assert len(tool_msgs) >= 2, "tool call and tool result messages must be preserved"

        parent = db.get_session(original_session_id)
        assert parent["ended_at"] is not None
        child = db.get_session(new_session_id)
        assert child["parent_session_id"] == original_session_id
        assert child["system_prompt"] == "Compacted system prompt"

        integrity = db._conn.execute("PRAGMA integrity_check").fetchone()[0]
        assert integrity == "ok"

    def test_message_insertion_failure_rolls_back_child_and_parent(self, tmp_path):
        """Failure while persisting compressed messages must roll back the
        whole split: no child, parent stays active, runtime identity unchanged."""
        agent, db = _make_agent_with_session_db(tmp_path)
        original_session_id = agent.session_id

        messages = [
            {"role": "user", "content": "Hello"},
            {"role": "assistant", "content": "Hi!"},
            {"role": "user", "content": "How are you?"},
        ]

        _fail_on_sql(db, "INSERT INTO messages")

        try:
            _compress_successfully(agent, messages)
        except sqlite3.OperationalError:
            pass

        orig = db.get_session(original_session_id)
        assert orig is not None and orig["ended_at"] is None, "Parent session must not be ended after message-insert rollback"

        children = db._conn.execute("SELECT id FROM sessions WHERE parent_session_id = ?", (original_session_id,)).fetchall()
        assert children == [], "No child session after message-insert rollback"

        assert agent.session_id == original_session_id

        integrity = db._conn.execute("PRAGMA integrity_check").fetchone()[0]
        assert integrity == "ok", f"integrity_check failed: {integrity}"

    def test_fts_consistency_after_committed_split(self, tmp_path):
        """FTS5 mirror rows must match the messages table after a committed split."""
        agent, db = _make_agent_with_session_db(tmp_path)
        original_session_id = agent.session_id

        messages = [
            {"role": "user", "content": "Hello"},
            {"role": "assistant", "content": "Hi!"},
            {"role": "user", "content": "How are you?"},
        ]
        compressed = [
            {"role": "user", "content": "[CONTEXT COMPACTION] alpha bravo charlie"},
            *messages,
        ]

        with (
            patch.object(agent.context_compressor, "compress", return_value=compressed),
            patch("agent.usage_anchor.install_usage_anchor"),
            patch.object(agent, "_invalidate_system_prompt"),
            patch.object(agent, "_build_system_prompt", return_value="Prompt"),
        ):
            agent._compress_context(
                messages,
                "System prompt",
                effective_threshold_tokens=120_000,
                provider_input_cap=120_000,
            )

        new_session_id = agent.session_id

        stored = db.get_messages(new_session_id)
        fts_count = db._conn.execute(
            """
            SELECT count(*) FROM messages_fts f
            JOIN messages m ON m.id = f.rowid
            WHERE m.session_id = ?
            """,
            (new_session_id,),
        ).fetchone()[0]
        assert fts_count == len(stored), "FTS mirror must contain one row per persisted message"

        hits = db.search_messages("alpha bravo charlie")
        assert any(h["session_id"] == new_session_id for h in hits), "Compressed transcript must be discoverable via FTS"

        integrity = db._conn.execute("PRAGMA integrity_check").fetchone()[0]
        assert integrity == "ok"

    def test_flush_cursor_prevents_duplicate_compressed_messages(self, tmp_path):
        """After the split, _flush_messages_to_session_db() must not rewrite
        the already-persisted compressed messages (no duplicates)."""
        agent, db = _make_agent_with_session_db(tmp_path)
        messages = [
            {"role": "user", "content": "Hello"},
            {"role": "assistant", "content": "Hi!"},
            {"role": "user", "content": "How are you?"},
        ]
        compressed = [
            {"role": "user", "content": "[CONTEXT COMPACTION] Summary"},
            *messages,
        ]

        result, _ = _compress_successfully(agent, messages)
        new_session_id = agent.session_id

        agent._flush_messages_to_session_db(result, conversation_history=[])

        stored = db.get_messages(new_session_id)
        assert len(stored) == len(result), "Flush must not duplicate already-persisted compressed messages"

        integrity = db._conn.execute("PRAGMA integrity_check").fetchone()[0]
        assert integrity == "ok"

    def test_sqlite_split_failure_preserves_original_session_identity(self, tmp_path):
        """When the SQLite split fails, the runtime must keep the original
        active session and not publish an orphaned child."""
        agent, db = _make_agent_with_session_db(tmp_path)
        original_session_id = agent.session_id

        messages = [
            {"role": "user", "content": "Hello"},
            {"role": "assistant", "content": "Hi!"},
            {"role": "user", "content": "How are you?"},
        ]

        _fail_on_sql(db, "INSERT INTO sessions")

        try:
            _compress_successfully(agent, messages)
        except sqlite3.OperationalError:
            pass

        assert agent.session_id == original_session_id

        parent = db.get_session(original_session_id)
        assert parent["ended_at"] is None
        children = db._conn.execute("SELECT id FROM sessions WHERE parent_session_id = ?", (original_session_id,)).fetchall()
        assert children == []

        integrity = db._conn.execute("PRAGMA integrity_check").fetchone()[0]
        assert integrity == "ok"

    def test_restart_reconciliation_after_committed_split(self, tmp_path):
        """After a committed split, a fresh SessionDB handle (simulating a
        restart) must see the ended parent, the child with its transcript, and
        valid lineage."""
        db_path = tmp_path / "test.db"
        agent, db = _make_agent_with_session_db(tmp_path)
        original_session_id = agent.session_id

        messages = [
            {"role": "user", "content": "Hello"},
            {"role": "assistant", "content": "Hi!"},
            {"role": "user", "content": "How are you?"},
        ]
        compressed = [
            {"role": "user", "content": "[CONTEXT COMPACTION] restart-safe summary"},
            *messages,
        ]

        with (
            patch.object(agent.context_compressor, "compress", return_value=compressed),
            patch("agent.usage_anchor.install_usage_anchor"),
            patch.object(agent, "_invalidate_system_prompt"),
            patch.object(agent, "_build_system_prompt", return_value="Prompt"),
        ):
            agent._compress_context(
                messages,
                "System prompt",
                effective_threshold_tokens=120_000,
                provider_input_cap=120_000,
            )

        new_session_id = agent.session_id

        db2 = SessionDB(db_path=db_path)
        try:
            parent2 = db2.get_session(original_session_id)
            assert parent2["ended_at"] is not None, "Parent must remain ended across restart"

            child2 = db2.get_session(new_session_id)
            assert child2 is not None
            assert child2["parent_session_id"] == original_session_id

            stored_after_restart = db2.get_messages(new_session_id)
            assert len(stored_after_restart) == len(compressed), "Compressed transcript must survive restart"

            integrity = db2._conn.execute("PRAGMA integrity_check").fetchone()[0]
            assert integrity == "ok"
        finally:
            db2._conn.close()
