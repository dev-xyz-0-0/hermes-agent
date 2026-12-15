"""Regression tests for MemoryStore initialization in AIAgent.__init__.

Reproduces the silent built-in MemoryStore initialization failure (Phase 3)
and verifies the minimal logging fix.
"""

import json
import logging
from unittest.mock import MagicMock, patch

from agent.tool_executor import invoke_tool
from run_agent import AIAgent


def _make_agent(skip_memory=False, memory_enabled=True, **kwargs):
    """Create an AIAgent with memory init attempted when skip_memory=False."""
    cfg = {"memory": {"memory_enabled": memory_enabled}} if memory_enabled else {}
    with (
        patch("run_agent.get_tool_definitions", return_value=[]),
        patch("run_agent.check_toolset_requirements", return_value={}),
        patch("run_agent.OpenAI"),
        patch("hermes_cli.config.load_config", return_value=cfg),
    ):
        a = AIAgent(
            api_key="test-key-1234567890",
            quiet_mode=True,
            skip_context_files=True,
            skip_memory=skip_memory,
            **kwargs,
        )
        a.client = MagicMock()
        return a


class TestMemoryInitConstructorFailure:
    """Test 1: MemoryStore() constructor failure is logged, not silently swallowed."""

    def test_constructor_failure_logs_warning_and_continues(self, caplog):
        """Mock MemoryStore() to raise; verify warning logged and _memory_store stays None."""
        with patch("tools.memory_tool.MemoryStore", side_effect=RuntimeError("disk unreadable")):
            with caplog.at_level(logging.WARNING, logger="run_agent"):
                agent = _make_agent(skip_memory=False, memory_enabled=True)

        assert agent._memory_store is None
        assert any("memory" in rec.getMessage().lower() for rec in caplog.records), (
            f"Expected a memory-related warning log record, got: {[r.getMessage() for r in caplog.records]}"
        )
        # Agent initialization continued (no exception propagated)
        assert agent.session_id is not None
        assert agent.client is not None


class TestMemoryInitLoadFromDiskFailure:
    """Test 2: load_from_disk() failure is logged, not silently swallowed."""

    def test_load_from_disk_failure_logs_warning(self, caplog):
        """Mock load_from_disk() to raise; verify warning logged and init continues."""
        with patch(
            "tools.memory_tool.MemoryStore.load_from_disk",
            side_effect=OSError("permission denied"),
        ):
            with caplog.at_level(logging.WARNING, logger="run_agent"):
                agent = _make_agent(skip_memory=False, memory_enabled=True)

        # _memory_store was assigned before load_from_disk failed
        assert agent._memory_store is not None
        assert any("memory" in rec.getMessage().lower() for rec in caplog.records), (
            f"Expected a memory-related warning log record, got: {[r.getMessage() for r in caplog.records]}"
        )
        assert agent.session_id is not None


class TestMemoryInvokeToolValidStore:
    """Test 3: invoke_tool("memory") succeeds with a valid MemoryStore."""

    def test_valid_store_memory_tool_succeeds(self, tmp_path, monkeypatch):
        from tools.memory_tool import MemoryStore

        monkeypatch.setattr("tools.memory_tool.get_memory_dir", lambda: tmp_path)
        store = MemoryStore()
        store.load_from_disk()

        result = json.loads(
            invoke_tool(
                function_name="memory",
                function_args={"action": "add", "content": "test fact"},
                effective_task_id="test-task",
                memory_store=store,
            )
        )
        assert result["success"] is True


class TestMemoryInvokeToolMissingStore:
    """Test 4: invoke_tool("memory") returns error when memory_store is None."""

    def test_missing_store_returns_error(self):
        result = json.loads(
            invoke_tool(
                function_name="memory",
                function_args={"action": "add", "content": "test"},
                effective_task_id="test-task",
                memory_store=None,
            )
        )
        assert result["success"] is False
        assert "not available" in result["error"]
