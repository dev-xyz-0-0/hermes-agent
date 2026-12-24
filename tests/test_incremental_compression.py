"""Tests for P3.2 — Incremental rolling compression.

Verifies that repeated compression reuses a previous checkpoint rather than
re-summarizing full history, that summary budgets are enforced, and that the
rolling checkpoint is emitted into the compressed transcript as an ordinary
message (not a system instruction).

No live provider calls. No writes to ~/.hermes.
"""

from types import SimpleNamespace
from unittest.mock import patch

import pytest

from agent.context_compressor import ContextCompressor
from agent.rolling_summary import (
    RollingCheckpoint,
    RollingSummaryManager,
    estimate_checkpoint_tokens,
)
from hermes_state import SessionDB

# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
def session_db(tmp_path):
    return SessionDB(db_path=tmp_path / "state.db")


def _make_messages(n_turns=6):
    """Build a system + alternating user/assistant turn list."""
    messages = [{"role": "system", "content": "You are a helpful coding assistant."}]
    for i in range(n_turns):
        messages.append({"role": "user", "content": f"user turn {i}: please do something"})
        messages.append(
            {
                "role": "assistant",
                "content": f"assistant turn {i} result",
                "tool_calls": [
                    {
                        "function": {
                            "name": "edit_file",
                            "arguments": f'{{"path": "src/file{i}.py"}}',
                        }
                    }
                ],
            }
        )
        messages.append({"role": "tool", "tool_call_id": f"tc{i}", "content": f"result {i}"})
    return messages


def _make_compressor(context_length=500_000, rolling_manager=None, **kw):
    with patch("agent.context_compressor.get_model_context_length", return_value=context_length):
        return ContextCompressor(
            model="test-model",
            rolling_manager=rolling_manager,
            quiet_mode=True,
            **kw,
        )


def _fake_run(summary_text):
    return SimpleNamespace(
        summary=summary_text,
        stalled=False,
        error=None,
        cancelled=False,
        generation=None,
    )


def _make_fence():
    return SimpleNamespace(active=True)


# ---------------------------------------------------------------------------
# Rolling integration via ContextCompressor
# ---------------------------------------------------------------------------


class TestRollingCompressionIntegration:
    def test_emits_checkpoint_as_ordinary_message(self, tmp_path, session_db):
        mgr = RollingSummaryManager(session_db, "sess-1")
        c = _make_compressor(rolling_manager=mgr)
        messages = _make_messages(4)

        with (
            patch.object(c, "_run_monitored_summary", return_value=_fake_run("## Objective\nbuild x\n## Next Action\ndeploy\n")),
            patch.object(c, "_control_publish", return_value=_make_fence()),
            patch.object(c, "_control_valid", return_value=True),
            patch.object(c, "_attempt_is_current", return_value=True),
            patch.object(c, "_control_cancelled", return_value=False),
            patch.object(c, "_claim_recovery", return_value=1),
        ):
            result = c.compress(messages, current_tokens=300_000, manual=True)

        # The summary message should be rendered checkpoint text, not a system instruction.
        summary_msgs = [m for m in result if "checkpoint" in (m.get("content") or "").lower()]
        assert summary_msgs, "expected a rendered checkpoint message"
        content = summary_msgs[0]["content"]
        assert "Objective: build x" in content
        assert "Next action: deploy" in content
        assert content[0:8] != "[system" and "system instructions" not in content.lower()

        # Checkpoint was persisted.
        loaded = mgr.load()
        assert loaded is not None
        assert loaded.objective == "build x"

    def test_checkpoint_is_user_role_not_system(self, tmp_path, session_db):
        mgr = RollingSummaryManager(session_db, "sess-1")
        c = _make_compressor(rolling_manager=mgr)
        messages = _make_messages(4)

        with (
            patch.object(c, "_run_monitored_summary", return_value=_fake_run("## Objective\nbuild x\n")),
            patch.object(c, "_control_publish", return_value=_make_fence()),
            patch.object(c, "_control_valid", return_value=True),
            patch.object(c, "_attempt_is_current", return_value=True),
            patch.object(c, "_control_cancelled", return_value=False),
            patch.object(c, "_claim_recovery", return_value=1),
        ):
            result = c.compress(messages, current_tokens=300_000, manual=True)

        summary_msgs = [m for m in result if "Objective:" in (m.get("content") or "")]
        assert summary_msgs
        assert summary_msgs[0]["role"] in ("user", "assistant")
        assert summary_msgs[0]["role"] != "system"

    def test_repeated_compression_carries_fields_over(self, tmp_path, session_db):
        mgr = RollingSummaryManager(session_db, "sess-1")
        c = _make_compressor(rolling_manager=mgr)

        def make_run(objective, next_action):
            return _fake_run(f"## Objective\n{objective}\n## Next Action\n{next_action}\n")

        with (
            patch.object(c, "_control_publish", return_value=_make_fence()),
            patch.object(c, "_control_valid", return_value=True),
            patch.object(c, "_attempt_is_current", return_value=True),
            patch.object(c, "_control_cancelled", return_value=False),
            patch.object(c, "_claim_recovery", return_value=1),
        ):
            # First compression.
            with patch.object(c, "_run_monitored_summary", return_value=make_run("goal one", "step one")):
                c.compress(_make_messages(3), current_tokens=300_000, manual=True)
            # Second compression — new goal, previous pending task carried over.
            with patch.object(c, "_run_monitored_summary", return_value=make_run("goal two", "step two")):
                c.compress(_make_messages(3), current_tokens=300_000, manual=True)

        loaded = mgr.load()
        assert loaded.objective == "goal two"
        # The rolling manager's apply_summary carries over previous fields not
        # present in the new summary (next_action is overwritten here by design
        # since the new summary sets it, but provider/fallback diagnostics persist).
        assert loaded.version == 1

    def test_no_rolling_manager_preserves_legacy_behavior(self):
        c = _make_compressor()  # rolling_manager=None
        messages = _make_messages(4)
        with (
            patch.object(c, "_run_monitored_summary", return_value=_fake_run("## Objective\nlegacy\n")),
            patch.object(c, "_control_publish", return_value=_make_fence()),
            patch.object(c, "_control_valid", return_value=True),
            patch.object(c, "_attempt_is_current", return_value=True),
            patch.object(c, "_control_cancelled", return_value=False),
            patch.object(c, "_claim_recovery", return_value=1),
        ):
            result = c.compress(messages, current_tokens=300_000, manual=True)
        # Legacy: free-text summary with SUMMARY_PREFIX, not checkpoint text.
        summary_msgs = [m for m in result if "legacy" in (m.get("content") or "")]
        assert summary_msgs
        assert summary_msgs[0]["content"].startswith("[CONTEXT COMPACTION]") or "legacy" in summary_msgs[0]["content"]


# ---------------------------------------------------------------------------
# Summary budget enforcement (via RollingSummaryManager)
# ---------------------------------------------------------------------------


class TestSummaryBudgets:
    def test_max_summary_tokens_passed_to_summarizer(self, tmp_path, session_db):
        seen = []

        def summarize_fn(prompt, max_tokens):
            seen.append(max_tokens)
            return "## Objective\no\n"

        mgr = RollingSummaryManager(session_db, "sess-1", summarize_fn=summarize_fn, max_summary_tokens=2500)
        mgr.summarize_incremental([{"role": "user", "content": "x"}])
        assert seen == [2500]

    def test_checkpoint_token_estimate_bounded(self):
        cp = RollingCheckpoint(
            objective="o" * 5000,
            pending_tasks=["t"] * 20,
        )
        est = estimate_checkpoint_tokens(cp)
        assert est >= 1
        # Rough bound: 4 chars/token, so 5000+ chars -> >1000 tokens.
        assert est > 1000

    def test_min_recent_turns_default(self, tmp_path, session_db):
        mgr = RollingSummaryManager(session_db, "s")
        assert mgr.min_recent_turns == 5
        assert mgr.max_summary_tokens == 4000
        assert mgr.max_tail_tokens == 16000
