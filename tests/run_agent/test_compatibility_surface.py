"""Compatibility surface characterization tests for run_agent.py.

Locks down module exports, class/exception identities, AIAgent constructor
and method signatures, minimal __new__ construction, subclassing,
external private-method contracts, and runtime monkeypatch interception
prior to incremental refactoring.
"""

import inspect
import threading
from unittest.mock import MagicMock, patch

import run_agent
from run_agent import (
    AIAgent,
    IterationBudget,
    ModelStreamTimeout,
    _CompressionControl,
    _RecoveryCheckpoint,
    _SafeWriter,
    _extract_parallel_scope_path,
    _paths_overlap,
    _sanitize_surrogates,
    _should_parallelize_tool_batch,
    _strip_budget_warnings_from_history,
)


class TestModuleExportsAndIdentity:
    """Verify top-level exports and class/exception identities."""

    def test_exported_class_identities(self):
        assert AIAgent is run_agent.AIAgent
        assert IterationBudget is run_agent.IterationBudget
        assert ModelStreamTimeout is run_agent.ModelStreamTimeout
        assert _CompressionControl is run_agent._CompressionControl
        assert _SafeWriter is run_agent._SafeWriter
        assert _RecoveryCheckpoint is run_agent._RecoveryCheckpoint

    def test_exported_helper_identities(self):
        assert _sanitize_surrogates is run_agent._sanitize_surrogates
        assert (
            _strip_budget_warnings_from_history
            is run_agent._strip_budget_warnings_from_history
        )
        assert _should_parallelize_tool_batch is run_agent._should_parallelize_tool_batch
        assert _extract_parallel_scope_path is run_agent._extract_parallel_scope_path
        assert _paths_overlap is run_agent._paths_overlap

    def test_model_stream_timeout_is_timeout_error(self):
        err = ModelStreamTimeout("stalled", partial=True)
        assert isinstance(err, TimeoutError)
        assert err.partial is True
        assert str(err) == "stalled"

    def test_iteration_budget_semantics(self):
        budget = IterationBudget(3)
        assert budget.remaining == 3
        assert budget.used == 0
        assert budget.consume() is True
        assert budget.remaining == 2
        assert budget.used == 1
        budget.refund()
        assert budget.remaining == 3
        assert budget.used == 0


class TestAIAgentSignatureCompatibility:
    """Verify AIAgent constructor, properties, and public/external-private methods."""

    def test_init_accepts_expected_parameters(self):
        sig = inspect.signature(AIAgent.__init__)
        expected_params = {
            "self",
            "base_url",
            "api_key",
            "provider",
            "api_mode",
            "acp_command",
            "acp_args",
            "command",
            "args",
            "model",
            "max_iterations",
            "tool_delay",
            "enabled_toolsets",
            "disabled_toolsets",
            "save_trajectories",
            "verbose_logging",
            "quiet_mode",
            "ephemeral_system_prompt",
            "log_prefix_chars",
            "log_prefix",
            "providers_allowed",
            "providers_ignored",
            "providers_order",
            "provider_sort",
            "provider_require_parameters",
            "provider_data_collection",
            "session_id",
            "tool_progress_callback",
            "tool_start_callback",
            "tool_complete_callback",
            "thinking_callback",
            "reasoning_callback",
            "clarify_callback",
            "step_callback",
            "stream_delta_callback",
            "tool_gen_callback",
            "status_callback",
            "max_tokens",
            "reasoning_config",
            "prefill_messages",
            "platform",
            "user_id",
            "chat_id",
            "thread_id",
            "skip_context_files",
            "skip_memory",
            "session_db",
            "parent_session_id",
            "iteration_budget",
            "fallback_model",
            "credential_pool",
            "checkpoints_enabled",
            "checkpoint_max_snapshots",
            "pass_session_id",
            "persist_session",
        }
        assert expected_params.issubset(set(sig.parameters.keys()))

    def test_public_methods_and_properties_present(self):
        assert isinstance(AIAgent.base_url, property)
        assert isinstance(AIAgent.is_interrupted, property)
        for name in (
            "reset_session_state",
            "switch_model",
            "interrupt",
            "clear_interrupt",
            "get_activity_summary",
            "shutdown_memory_provider",
            "release_memory_provider",
            "flush_memories",
            "run_conversation",
            "chat",
        ):
            assert callable(getattr(AIAgent, name))

    def test_external_private_methods_present(self):
        # Private methods called directly by cli.py, batch_runner.py, acp_adapter/server.py
        for name in (
            "_compress_context",
            "_convert_to_trajectory_format",
            "_invalidate_system_prompt",
            "_persist_session",
            "_build_system_prompt",
        ):
            assert callable(getattr(AIAgent, name))


class TestMinimalConstructionAndSubclassing:
    """Verify AIAgent.__new__ and subclassing patterns used across callers/tests."""

    def test_minimal_new_construction_supports_property_and_helpers(self):
        agent = AIAgent.__new__(AIAgent)
        agent.base_url = "https://example.invalid/v1"
        assert agent.base_url == "https://example.invalid/v1"
        assert agent._base_url_lower == "https://example.invalid/v1"

        agent._interrupt_requested = False
        assert agent.is_interrupted is False
        agent._interrupt_requested = True
        assert agent.is_interrupted is True

    def test_subclass_can_override_internal_hooks(self):
        class _CustomAgent(AIAgent):
            def _build_system_prompt(self, system_message=None):
                return "custom-prompt"

        with (
            patch("run_agent.get_tool_definitions", return_value=[]),
            patch("run_agent.check_toolset_requirements", return_value={}),
            patch("run_agent.OpenAI"),
        ):
            agent = _CustomAgent(
                api_key="test-key-1234567890",
                quiet_mode=True,
                skip_context_files=True,
                skip_memory=True,
            )
            assert agent._build_system_prompt() == "custom-prompt"


class TestRuntimeMonkeypatchInterception:
    """Verify run_agent.* monkeypatch targets are resolved at invocation time."""

    def test_init_uses_patched_openai_and_tool_discovery(self, monkeypatch):
        mock_openai = MagicMock()
        mock_get_tools = MagicMock(
            return_value=[{"type": "function", "function": {"name": "web_search"}}]
        )
        mock_check_reqs = MagicMock(return_value={})

        monkeypatch.setattr(run_agent, "OpenAI", mock_openai)
        monkeypatch.setattr(run_agent, "get_tool_definitions", mock_get_tools)
        monkeypatch.setattr(run_agent, "check_toolset_requirements", mock_check_reqs)

        agent = AIAgent(
            api_key="test-key-1234567890",
            quiet_mode=False,
            skip_context_files=True,
            skip_memory=True,
        )
        assert mock_openai.called
        assert mock_get_tools.called
        assert mock_check_reqs.called
        assert agent.client is mock_openai.return_value

    def test_interrupt_uses_patched_set_interrupt(self, monkeypatch):
        calls = []
        monkeypatch.setattr(run_agent, "_set_interrupt", lambda val: calls.append(val))

        agent = AIAgent.__new__(AIAgent)
        agent._interrupt_requested = False
        agent._interrupt_message = None
        agent._active_children_lock = threading.Lock()
        agent._active_children = []
        agent.quiet_mode = True
        agent._compression_control = _CompressionControl(agent)

        agent.interrupt("stop")
        assert calls == [True]
        agent.clear_interrupt()
        assert calls == [True, False]


class TestRecoveryCheckpointContract:
    """Verify _RecoveryCheckpoint retains required recovery-budget and failure fields."""

    def test_recovery_checkpoint_fields(self):
        cp = _RecoveryCheckpoint(
            session_id="sess-1",
            turn=2,
            messages=[{"role": "user", "content": "hi"}],
            conversation_history=None,
            original_failure="stream_timeout",
            recovery_failure=None,
            recovery_attempt=1,
            recovery_deadline=1234.5,
            todo_state=None,
            completed_tool_ids=frozenset({"call_1"}),
        )
        assert cp.session_id == "sess-1"
        assert cp.turn == 2
        assert cp.original_failure == "stream_timeout"
        assert cp.recovery_failure is None
        assert cp.recovery_attempt == 1
        assert cp.recovery_deadline == 1234.5
        assert cp.completed_tool_ids == frozenset({"call_1"})
        assert cp.persisted is False
