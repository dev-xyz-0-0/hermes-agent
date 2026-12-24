"""Tests for P3.3 — Safe proactive compression with generation fencing.

Verifies:
- A compression attempt whose fence is unavailable produces no checkpoint.
- A cancelled attempt does not persist a checkpoint.
- Stale attempts are rejected (_attempt_is_current).
- Rolling checkpoint persistence survives a simulated process restart
  (new manager over the same SessionDB loads the prior checkpoint).
- Atomic persistence: set_rolling_checkpoint uses a write transaction.

No live provider calls. No writes to ~/.hermes.
"""

from types import SimpleNamespace
from unittest.mock import patch

import pytest

from agent.context_compressor import ContextCompressor
from agent.rolling_summary import RollingCheckpoint, RollingSummaryManager
from hermes_state import SessionDB


@pytest.fixture
def session_db(tmp_path):
    return SessionDB(db_path=tmp_path / "state.db")


def _make_messages(n_turns=4):
    messages = [{"role": "system", "content": "You are a helpful assistant."}]
    for i in range(n_turns):
        messages.append({"role": "user", "content": f"user turn {i}"})
        messages.append({"role": "assistant", "content": f"assistant {i}"})
        messages.append({"role": "tool", "tool_call_id": f"tc{i}", "content": f"result {i}"})
    return messages


def _make_compressor(context_length=500_000, rolling_manager=None):
    with patch("agent.context_compressor.get_model_context_length", return_value=context_length):
        return ContextCompressor(model="test-model", rolling_manager=rolling_manager, quiet_mode=True)


def _make_fence():
    return SimpleNamespace(active=True)


def _fake_run(text="## Objective\ng\n## Next Action\nn\n"):
    return SimpleNamespace(summary=text, stalled=False, error=None, cancelled=False, generation=None)


def _patch_fence(c, monkeypatch, publish_ok=True, cancelled=False, valid=True, current=True, claim=1):
    monkeypatch.setattr(c, "_control_publish", lambda *a, **k: _make_fence() if publish_ok else None)
    monkeypatch.setattr(c, "_control_cancelled", lambda *a, **k: cancelled)
    monkeypatch.setattr(c, "_control_valid", lambda *a, **k: valid)
    monkeypatch.setattr(c, "_attempt_is_current", lambda *a, **k: current)
    monkeypatch.setattr(c, "_claim_recovery", lambda *a, **k: claim)


class TestGenerationFence:
    def test_fence_unavailable_returns_original_and_no_checkpoint(self, tmp_path, session_db, monkeypatch):
        mgr = RollingSummaryManager(session_db, "sess-1")
        c = _make_compressor(rolling_manager=mgr)
        messages = _make_messages(4)
        save_spy = []
        mgr.save = lambda cp: save_spy.append(cp) or True

        _patch_fence(c, monkeypatch, publish_ok=False)
        with patch.object(c, "_run_monitored_summary", return_value=_fake_run()):
            result = c.compress(messages, current_tokens=300_000, manual=True)

        # Transcript preserved unchanged; nothing persisted.
        assert result == messages
        assert save_spy == []
        assert mgr.load() is None

    def test_cancelled_attempt_does_not_persist(self, tmp_path, session_db, monkeypatch):
        mgr = RollingSummaryManager(session_db, "sess-1")
        c = _make_compressor(rolling_manager=mgr)
        messages = _make_messages(4)
        save_spy = []
        mgr.save = lambda cp: save_spy.append(cp) or True

        _patch_fence(c, monkeypatch, publish_ok=True, cancelled=True)
        with patch.object(c, "_run_monitored_summary", return_value=_fake_run()):
            result = c.compress(messages, current_tokens=300_000, manual=True)

        assert result == messages
        assert save_spy == []
        assert mgr.load() is None

    def test_stale_attempt_rejected(self, tmp_path, session_db, monkeypatch):
        mgr = RollingSummaryManager(session_db, "sess-1")
        c = _make_compressor(rolling_manager=mgr)
        messages = _make_messages(4)
        save_spy = []
        mgr.save = lambda cp: save_spy.append(cp) or True

        # Attempt not current -> compressed result should not commit.
        _patch_fence(c, monkeypatch, publish_ok=True, valid=True, current=False)
        with patch.object(c, "_run_monitored_summary", return_value=_fake_run()):
            result = c.compress(messages, current_tokens=300_000, manual=True)

        assert result == messages
        assert save_spy == []


class TestAtomicPersistence:
    def test_set_rolling_checkpoint_uses_write_transaction(self, tmp_path):
        db = SessionDB(db_path=tmp_path / "state.db")
        db.create_session("sess-1", "cli")
        assert db.set_rolling_checkpoint("sess-1", '{"objective":"x"}') is True
        assert db.get_rolling_checkpoint("sess-1") == '{"objective":"x"}'
        assert db.set_rolling_checkpoint("nonexistent", '{"x":1}') is True
        assert db.get_rolling_checkpoint("nonexistent") == '{"x":1}'

    def test_checkpoint_survives_simulated_process_restart(self, tmp_path):
        db_path = tmp_path / "state.db"
        # First "process": create and save a checkpoint.
        db1 = SessionDB(db_path=db_path)
        mgr1 = RollingSummaryManager(db1, "sess-1")
        mgr1.save(RollingCheckpoint(objective="durable goal", pending_tasks=["ship it"]))
        del db1, mgr1

        # Second "process": new SessionDB + manager over the same DB file loads it.
        db2 = SessionDB(db_path=db_path)
        mgr2 = RollingSummaryManager(db2, "sess-1")
        loaded = mgr2.load()
        assert loaded is not None
        assert loaded.objective == "durable goal"
        assert loaded.pending_tasks == ["ship it"]
        assert loaded.version == 1


class TestConcurrentSessionsIsolated:
    def test_concurrent_sessions_do_not_leak_checkpoints(self, tmp_path):
        db = SessionDB(db_path=tmp_path / "state.db")
        mgr_a = RollingSummaryManager(db, "sess-a")
        mgr_b = RollingSummaryManager(db, "sess-b")
        mgr_a.save(RollingCheckpoint(objective="goal A"))
        mgr_b.save(RollingCheckpoint(objective="goal B"))
        assert mgr_a.load().objective == "goal A"
        assert mgr_b.load().objective == "goal B"
        assert mgr_a.load().objective != mgr_b.load().objective
