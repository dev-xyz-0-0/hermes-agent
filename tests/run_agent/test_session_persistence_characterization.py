"""Characterization tests for session and trajectory persistence (Phase 4.0)."""

import json
from datetime import datetime
from unittest.mock import MagicMock

from run_agent import AIAgent


def _make_bare_agent(tmp_path=None):
    agent = AIAgent.__new__(AIAgent)
    agent.tools = [
        {"type": "function", "function": {"name": "read_file", "description": "Read", "parameters": {"type": "object"}}}
    ]
    agent.model = "gpt-4o"
    agent.base_url = "https://api.openai.com/v1"
    agent.platform = "cli"
    agent.session_id = "sess_p4"
    agent.session_start = datetime(2026, 12, 11, 9, 0, 0)
    agent._cached_system_prompt = "sys"
    agent.verbose_logging = False
    agent.persist_session = True
    agent.save_trajectories = False
    agent._session_db = None
    agent._session_messages = []
    agent._last_flushed_db_idx = 0
    agent.session_log_file = (tmp_path / "session.json") if tmp_path else None
    return agent


class TestTrajectoryHelpersCharacterization:
    def test_clean_session_content_and_get_messages_up_to_last_assistant(self):
        cleaned = AIAgent._clean_session_content("<REASONING_SCRATCHPAD>r</REASONING_SCRATCHPAD>\n\nhi")
        assert cleaned == "<think>r</think>\nhi"
        assert AIAgent._clean_session_content("") == ""

        agent = _make_bare_agent()
        msgs = [{"role": "user", "content": "1"}, {"role": "assistant", "content": "2"}, {"role": "tool", "content": "3"}]
        assert agent._get_messages_up_to_last_assistant(msgs) == [{"role": "user", "content": "1"}]
        assert agent._get_messages_up_to_last_assistant([]) == []

    def test_convert_to_trajectory_format_and_polymorphic_tools(self, monkeypatch):
        agent = _make_bare_agent()
        monkeypatch.setattr(agent, "_format_tools_for_system_message", lambda: '[{"name": "poly"}]')

        messages = [
            {"role": "user", "content": "q"},
            {
                "role": "assistant",
                "reasoning": "think",
                "content": "calling",
                "tool_calls": [{"function": {"name": "read_file", "arguments": '{"path": "a"}'}}],
            },
            {"role": "tool", "tool_call_id": "c1", "content": '{"ok": true}'},
            {"role": "assistant", "content": "done"},
        ]
        traj = agent._convert_to_trajectory_format(messages, "q", True)
        assert traj[0]["from"] == "system"
        assert '[{"name": "poly"}]' in traj[0]["value"]
        assert traj[1] == {"from": "human", "value": "q"}
        assert traj[2]["from"] == "gpt"
        assert "<think>\nthink\n</think>" in traj[2]["value"]
        assert traj[3]["from"] == "tool"
        assert traj[4] == {"from": "gpt", "value": "<think>\n</think>\ndone"}


class TestSessionPersistenceCharacterization:
    def test_persist_session_ordering_and_override(self, tmp_path):
        agent = _make_bare_agent(tmp_path)
        db = MagicMock()
        agent._session_db = db
        agent._persist_user_message_idx = 0
        agent._persist_user_message_override = "clean user"

        msgs = [{"role": "user", "content": "synthetic user"}, {"role": "assistant", "content": "hi"}]
        agent._persist_session(msgs)

        assert msgs[0]["content"] == "clean user"
        assert agent.session_log_file.exists()
        saved = json.loads(agent.session_log_file.read_text(encoding="utf-8"))
        assert saved["message_count"] == 2
        assert saved["messages"][0]["content"] == "clean user"
        db.ensure_session.assert_called_once_with("sess_p4", source="cli", model="gpt-4o")
        assert db.append_message.call_count == 2
        assert agent._last_flushed_db_idx == 2

    def test_save_session_log_does_not_clobber_larger_existing_log(self, tmp_path):
        agent = _make_bare_agent(tmp_path)
        agent.session_log_file.write_text(json.dumps({"message_count": 5, "messages": [{}] * 5}), encoding="utf-8")
        agent._save_session_log([{"role": "user", "content": "only one"}])
        data = json.loads(agent.session_log_file.read_text(encoding="utf-8"))
        assert data["message_count"] == 5
