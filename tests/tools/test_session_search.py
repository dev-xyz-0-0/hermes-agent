"""Tests for tools/session_search_tool.py — helper functions and search dispatcher."""

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from tools.session_search_tool import (
    _HIDDEN_SESSION_SOURCES,
    MAX_SESSION_CHARS,
    SESSION_SEARCH_SCHEMA,
    _format_conversation,
    _format_timestamp,
    _get_recovery_timeouts,
    _summarize_session,
    _truncate_around_matches,
)


def _summary_response(content="summary"):
    return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=content))])


class TestSummarizeSessionRetries:
    def test_permanent_400_is_not_retried(self):
        error = ValueError("invalid parameter: something_else")
        error.status_code = 400
        llm = AsyncMock(side_effect=error)

        with patch("tools.session_search_tool.async_call_llm", llm):
            result = asyncio.run(_summarize_session("transcript", "query", {}))

        assert result is None
        assert llm.await_count == 1

    @pytest.mark.parametrize("status", [429, 500, 502, 503])
    def test_transient_http_errors_are_retried(self, status):
        error = ValueError("temporary provider failure")
        error.status_code = status
        llm = AsyncMock(side_effect=[error, _summary_response()])

        with (
            patch("tools.session_search_tool.async_call_llm", llm),
            patch("tools.session_search_tool.asyncio.sleep", new_callable=AsyncMock) as sleep,
        ):
            result = asyncio.run(_summarize_session("transcript", "query", {}))

        assert result == "summary"
        assert llm.await_count == 2
        sleep.assert_awaited_once_with(1)

    def test_concurrent_summaries_remain_independent(self):
        async def summarize(**kwargs):
            user_prompt = kwargs["messages"][1]["content"]
            query = user_prompt.splitlines()[0].split(": ", 1)[1]
            await asyncio.sleep(0)
            return _summary_response(f"summary:{query}")

        async def run_summaries():
            return await asyncio.gather(*(_summarize_session(f"transcript-{index}", f"query-{index}", {}) for index in range(4)))

        with patch(
            "tools.session_search_tool.async_call_llm",
            new=AsyncMock(side_effect=summarize),
        ):
            results = asyncio.run(run_summaries())

        assert results == [f"summary:query-{index}" for index in range(4)]


# =========================================================================
# Tool schema guidance
# =========================================================================


class TestHiddenSessionSources:
    """Verify the _HIDDEN_SESSION_SOURCES constant used for third-party isolation."""

    def test_tool_source_is_hidden(self):
        assert "tool" in _HIDDEN_SESSION_SOURCES

    def test_standard_sources_not_hidden(self):
        for src in ("cli", "telegram", "discord", "slack", "cron"):
            assert src not in _HIDDEN_SESSION_SOURCES


class TestSessionSearchSchema:
    def test_keeps_cross_session_recall_guidance_without_current_session_nudge(self):
        description = SESSION_SEARCH_SCHEMA["description"]
        assert "past conversations" in description
        assert "recent turns of the current session" not in description


# =========================================================================
# _format_timestamp
# =========================================================================


class TestFormatTimestamp:
    def test_unix_float(self):
        ts = 1700000000.0  # Nov 14, 2023
        result = _format_timestamp(ts)
        assert "2023" in result or "November" in result

    def test_unix_int(self):
        result = _format_timestamp(1700000000)
        assert isinstance(result, str)
        assert len(result) > 5

    def test_iso_string(self):
        result = _format_timestamp("2024-01-15T10:30:00")
        assert isinstance(result, str)

    def test_none_returns_unknown(self):
        assert _format_timestamp(None) == "unknown"

    def test_numeric_string(self):
        result = _format_timestamp("1700000000.0")
        assert isinstance(result, str)
        assert "unknown" not in result.lower()


# =========================================================================
# _format_conversation
# =========================================================================


class TestFormatConversation:
    def test_basic_messages(self):
        msgs = [
            {"role": "user", "content": "Hello"},
            {"role": "assistant", "content": "Hi there!"},
        ]
        result = _format_conversation(msgs)
        assert "[USER]: Hello" in result
        assert "[ASSISTANT]: Hi there!" in result

    def test_tool_message(self):
        msgs = [
            {"role": "tool", "content": "search results", "tool_name": "web_search"},
        ]
        result = _format_conversation(msgs)
        assert "[TOOL:web_search]" in result

    def test_long_tool_output_truncated(self):
        msgs = [
            {"role": "tool", "content": "x" * 1000, "tool_name": "terminal"},
        ]
        result = _format_conversation(msgs)
        assert "[truncated]" in result

    def test_assistant_with_tool_calls(self):
        msgs = [
            {
                "role": "assistant",
                "content": "",
                "tool_calls": [
                    {"function": {"name": "web_search"}},
                    {"function": {"name": "terminal"}},
                ],
            },
        ]
        result = _format_conversation(msgs)
        assert "web_search" in result
        assert "terminal" in result

    def test_empty_messages(self):
        result = _format_conversation([])
        assert result == ""


# =========================================================================
# _truncate_around_matches
# =========================================================================


class TestTruncateAroundMatches:
    def test_short_text_unchanged(self):
        text = "Short text about docker"
        result = _truncate_around_matches(text, "docker")
        assert result == text

    def test_long_text_truncated(self):
        # Create text longer than MAX_SESSION_CHARS with query term in middle
        padding = "x" * (MAX_SESSION_CHARS + 5000)
        text = padding + " KEYWORD_HERE " + padding
        result = _truncate_around_matches(text, "KEYWORD_HERE")
        assert len(result) <= MAX_SESSION_CHARS + 100  # +100 for prefix/suffix markers
        assert "KEYWORD_HERE" in result

    def test_truncation_adds_markers(self):
        text = "a" * 50000 + " target " + "b" * (MAX_SESSION_CHARS + 5000)
        result = _truncate_around_matches(text, "target")
        assert "truncated" in result.lower()

    def test_no_match_takes_from_start(self):
        text = "x" * (MAX_SESSION_CHARS + 5000)
        result = _truncate_around_matches(text, "nonexistent")
        # Should take from the beginning
        assert result.startswith("x")

    def test_match_at_beginning(self):
        text = "KEYWORD " + "x" * (MAX_SESSION_CHARS + 5000)
        result = _truncate_around_matches(text, "KEYWORD")
        assert "KEYWORD" in result


# =========================================================================
# session_search (dispatcher)
# =========================================================================


class TestSessionSearch:
    def test_no_db_returns_error(self):
        from tools.session_search_tool import session_search

        result = json.loads(session_search(query="test"))
        assert result["success"] is False
        assert "not available" in result["error"].lower()

    def test_empty_query_returns_error(self):
        from tools.session_search_tool import session_search

        mock_db = object()
        result = json.loads(session_search(query="", db=mock_db))
        assert result["success"] is False

    def test_whitespace_query_returns_error(self):
        from tools.session_search_tool import session_search

        mock_db = object()
        result = json.loads(session_search(query="   ", db=mock_db))
        assert result["success"] is False

    def test_current_session_excluded(self):
        """session_search should never return the current session."""
        from unittest.mock import MagicMock

        from tools.session_search_tool import session_search

        mock_db = MagicMock()
        current_sid = "20260304_120000_abc123"

        # Simulate FTS5 returning matches only from the current session
        mock_db.search_messages.return_value = [
            {"session_id": current_sid, "content": "test match", "source": "cli", "session_started": 1709500000, "model": "test"},
        ]
        mock_db.get_session.return_value = {"parent_session_id": None}

        result = json.loads(
            session_search(
                query="test",
                db=mock_db,
                current_session_id=current_sid,
            )
        )
        assert result["success"] is True
        assert result["count"] == 0
        assert result["results"] == []

    def test_current_session_excluded_keeps_others(self):
        """Other sessions should still be returned when current is excluded."""
        from unittest.mock import MagicMock

        from tools.session_search_tool import session_search

        mock_db = MagicMock()
        current_sid = "20260304_120000_abc123"
        other_sid = "20260303_100000_def456"

        mock_db.search_messages.return_value = [
            {"session_id": current_sid, "content": "match 1", "source": "cli", "session_started": 1709500000, "model": "test"},
            {"session_id": other_sid, "content": "match 2", "source": "telegram", "session_started": 1709400000, "model": "test"},
        ]
        mock_db.get_session.return_value = {"parent_session_id": None}
        mock_db.get_messages_as_conversation.return_value = [
            {"role": "user", "content": "hello"},
            {"role": "assistant", "content": "hi there"},
        ]

        # Mock async_call_llm to raise RuntimeError → summarizer returns None
        from unittest.mock import AsyncMock
        from unittest.mock import patch as _patch

        with _patch("tools.session_search_tool.async_call_llm", new_callable=AsyncMock, side_effect=RuntimeError("no provider")):
            result = json.loads(
                session_search(
                    query="test",
                    db=mock_db,
                    current_session_id=current_sid,
                )
            )

        assert result["success"] is True
        # Current session should be skipped, only other_sid should appear
        assert result["sessions_searched"] == 1
        assert current_sid not in [r.get("session_id") for r in result.get("results", [])]

    def test_current_child_session_excludes_parent_lineage(self):
        """Compression/delegation parents should be excluded for the active child session."""
        from unittest.mock import MagicMock

        from tools.session_search_tool import session_search

        mock_db = MagicMock()
        mock_db.search_messages.return_value = [
            {"session_id": "parent_sid", "content": "match", "source": "cli", "session_started": 1709500000, "model": "test"},
        ]

        def _get_session(session_id):
            if session_id == "child_sid":
                return {"parent_session_id": "parent_sid"}
            if session_id == "parent_sid":
                return {"parent_session_id": None}
            return None

        mock_db.get_session.side_effect = _get_session

        result = json.loads(
            session_search(
                query="test",
                db=mock_db,
                current_session_id="child_sid",
            )
        )

        assert result["success"] is True
        assert result["count"] == 0
        assert result["results"] == []
        assert result["sessions_searched"] == 0

    def test_current_root_session_excludes_child_lineage(self):
        """Delegation child hits should be excluded when they resolve to the current root session."""
        from unittest.mock import MagicMock

        from tools.session_search_tool import session_search

        mock_db = MagicMock()
        mock_db.search_messages.return_value = [
            {"session_id": "child_sid", "content": "match", "source": "cli", "session_started": 1709500000, "model": "test"},
        ]

        def _get_session(session_id):
            if session_id == "root_sid":
                return {"parent_session_id": None}
            if session_id == "child_sid":
                return {"parent_session_id": "root_sid"}
            return None

        mock_db.get_session.side_effect = _get_session

        result = json.loads(
            session_search(
                query="test",
                db=mock_db,
                current_session_id="root_sid",
            )
        )

        assert result["success"] is True
        assert result["count"] == 0
        assert result["results"] == []
        assert result["sessions_searched"] == 0


# =========================================================================
# P9: summarization deadline behavior (root-cause fix)
# =========================================================================


class TestSummarizeSessionDeadlines:
    # Hard per-call deadline + shared monotonic total deadline bound the
    # entire retry sequence so a hung provider cannot block callers.

    def _install_fake_clock(self, monkeypatch, start=1000.0):
        clock = {"now": float(start)}

        def fake_monotonic():
            return clock["now"]

        async def fake_sleep(seconds):
            clock["now"] += float(seconds)

        monkeypatch.setattr("tools.session_search_tool.time.monotonic", fake_monotonic)
        monkeypatch.setattr("tools.session_search_tool.asyncio.sleep", fake_sleep)
        return clock

    def test_each_attempt_bounded_by_hard_then_gives_up(self, monkeypatch):
        self._install_fake_clock(monkeypatch, 1000.0)
        calls = {"n": 0}

        async def hanging_llm(**kwargs):
            calls["n"] += 1
            raise asyncio.TimeoutError("simulated per-call hard timeout")

        with (
            patch("tools.session_search_tool.async_call_llm", hanging_llm),
            patch("tools.session_search_tool._get_recovery_timeouts", return_value=(1.0, 20.0)),
        ):
            result = asyncio.run(_summarize_session("transcript", "query", {}))

        assert result is None
        assert calls["n"] == 3  # max_retries exhausted before total deadline

    def test_total_deadline_cuts_short_before_max_retries(self, monkeypatch):
        self._install_fake_clock(monkeypatch, 1000.0)
        calls = {"n": 0}

        async def hanging_llm(**kwargs):
            calls["n"] += 1
            raise asyncio.TimeoutError("simulated per-call hard timeout")

        with (
            patch("tools.session_search_tool.async_call_llm", hanging_llm),
            patch("tools.session_search_tool._get_recovery_timeouts", return_value=(10.0, 2.0)),  # hard=10s, total=2s)
        ):
            result = asyncio.run(_summarize_session("transcript", "query", {}))

        assert result is None
        # t=1000 attempt0 (remaining 2 -> call_timeout 2) timeout, sleep 1 -> t=1001
        # t=1001 attempt1 (remaining 1 -> call_timeout 1) timeout, sleep min(2,1)=1 -> t=1002
        # t=1002 attempt2 remaining <= 0 -> give up, llm never called
        assert calls["n"] == 2  # cut short by total deadline

    def test_empty_content_is_retried_then_none(self, monkeypatch):
        self._install_fake_clock(monkeypatch, 1000.0)
        calls = {"n": 0}

        async def empty_llm(**kwargs):
            calls["n"] += 1
            return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=None))])

        with (
            patch("tools.session_search_tool.async_call_llm", empty_llm),
            patch("tools.session_search_tool._get_recovery_timeouts", return_value=(1.0, 20.0)),
            patch("tools.session_search_tool.asyncio.sleep", new_callable=AsyncMock),
        ):
            result = asyncio.run(_summarize_session("transcript", "query", {}))

        # extract_content_or_reasoning returns "" for content=None; the last
        # attempt returns the empty string rather than None.
        assert result == ""
        assert calls["n"] == 3


class TestRecoveryTimeouts:
    def test_defaults_when_config_unreadable(self, monkeypatch):
        monkeypatch.setattr(
            "hermes_cli.config.load_config",
            lambda: (_ for _ in ()).throw(RuntimeError("no config")),
        )
        hard, total = _get_recovery_timeouts()
        assert (hard, total) == (90.0, 180.0)

    def test_reads_compression_recovery_values(self, monkeypatch):
        monkeypatch.setattr(
            "hermes_cli.config.load_config",
            lambda: {"compression": {"recovery": {"summary_hard_timeout": 45, "total_timeout": 90}}},
        )
        hard, total = _get_recovery_timeouts()
        assert (hard, total) == (45.0, 90.0)

    def test_total_is_floored_at_hard(self, monkeypatch):
        monkeypatch.setattr(
            "hermes_cli.config.load_config",
            lambda: {"compression": {"recovery": {"summary_hard_timeout": 60, "total_timeout": 10}}},
        )
        hard, total = _get_recovery_timeouts()
        assert hard == 60.0
        assert total == 60.0  # max(hard, total)
