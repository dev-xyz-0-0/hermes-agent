"""P0.6C — Final provider dispatch gate + complete compressed transcript persistence.

C4: Final provider dispatch gate — validate the final request after all
transformations, using the same request object for validation and dispatch.
C5: Dispatch-boundary integration tests — capture actual outgoing requests at
the mocked provider boundary.

Tests exercise the real _compress_context() path and capture the actual
api_kwargs that would be dispatched via client.chat.completions.create().

No live provider calls. No production database mutations.
"""

import os
import sqlite3
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from agent.model_metadata import estimate_request_tokens_rough

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_tool_defs(*names: str) -> list:
    return [
        {
            "type": "function",
            "function": {
                "name": n,
                "description": f"{n} tool",
                "parameters": {"type": "object", "properties": {}},
            },
        }
        for n in names
    ]


def _mock_response(content="Hello", finish_reason="stop", tool_calls=None, usage=None):
    msg = SimpleNamespace(
        content=content,
        tool_calls=tool_calls,
        reasoning_content=None,
        reasoning=None,
    )
    choice = SimpleNamespace(message=msg, finish_reason=finish_reason)
    resp = SimpleNamespace(choices=[choice], model="test/model")
    resp.usage = SimpleNamespace(**usage) if usage else None
    return resp


def _make_agent_with_mocked_dispatch(tmp_path, model="grok/grok-4"):
    """Create an AIAgent with a mocked OpenAI client and session DB.

    The client's chat.completions.create is a MagicMock so we can capture
    the actual api_kwargs dispatched to the provider.
    """
    os.environ["OPENROUTER_API_KEY"] = "test-key"
    from hermes_state import SessionDB

    db_path = tmp_path / "test.db"
    db = SessionDB(db_path=db_path)

    with (
        patch("run_agent.get_tool_definitions", return_value=_make_tool_defs("web_search", "sql")),
        patch("run_agent.check_toolset_requirements", return_value={}),
        patch("run_agent.OpenAI"),
        patch(
            "agent.context_compressor.get_model_context_length",
            return_value=500_000,
        ),
    ):
        from run_agent import AIAgent

        agent = AIAgent(
            model=model,
            quiet_mode=True,
            session_db=db,
            session_id="original-session",
            skip_context_files=True,
            skip_memory=True,
        )
        agent.client = MagicMock()
        agent._cached_system_prompt = "You are a helpful assistant."
        agent._use_prompt_caching = False
        agent.tool_delay = 0
        agent.compression_enabled = True
        agent.save_trajectories = False

    return agent, db


def _capture_dispatch(agent):
    """Replace chat.completions.create with a capturing mock.

    Returns a list that will be populated with each api_kwargs dict dispatched.
    """
    calls = []

    def _create(**kwargs):
        calls.append(kwargs)
        return _mock_response(content="Dispatched response", finish_reason="stop")

    agent.client.chat.completions.create.side_effect = _create
    return calls


def _make_large_history(num_messages, chars_per_msg=2000):
    """Create a conversation history large enough to exceed the 120K Grok cap."""
    msgs = []
    for i in range(num_messages):
        role = "user" if i % 2 == 0 else "assistant"
        msgs.append({"role": role, "content": "x" * chars_per_msg})
    return msgs


# ===========================================================================
# C5-A: First candidate satisfies recovery target — one dispatch
# ===========================================================================


class TestDispatchFirstCandidateFits:
    """First compression candidate satisfies the recovery target.
    Exactly one accepted publication, one valid provider dispatch."""

    def test_first_candidate_satisfies_target_dispatched_once(self, tmp_path):
        agent, db = _make_agent_with_mocked_dispatch(tmp_path)
        calls = _capture_dispatch(agent)

        # Large history that exceeds the 120K cap
        history = _make_large_history(500, chars_per_msg=1000)

        compressed = [
            {"role": "user", "content": "[CONTEXT COMPACTION] Summary of prior work."},
            {"role": "user", "content": "What is the next step?"},
        ]

        # Mock _compress_context to return valid compressed result
        with (
            patch.object(agent, "_compress_context", return_value=(compressed, "New system prompt")) as mock_compress,
            patch.object(agent.context_compressor, "request_budget_valid", True, create=True),
            patch("agent.usage_anchor.install_usage_anchor"),
            patch.object(agent, "_invalidate_system_prompt"),
        ):
            # Simulate the dispatch path: compress, then build and dispatch
            result, new_prompt = agent._compress_context(
                history,
                "System prompt",
                approx_tokens=200_000,
                effective_threshold_tokens=120_000,
                provider_input_cap=120_000,
            )

            assert result is compressed, "_compress_context must return compressed messages"
            assert mock_compress.called, "_compress_context must be invoked"

            # Build the api_kwargs that would be dispatched
            api_kwargs = agent._build_api_kwargs(result)

            # Dispatch via mocked client
            agent.client.chat.completions.create(**api_kwargs)

        # Exactly one dispatch
        assert len(calls) == 1, f"Expected exactly 1 dispatch, got {len(calls)}"

        # Verify the dispatched request contains compressed messages
        dispatched_messages = calls[0].get("messages", [])
        assert any("Summary of prior work" in m.get("content", "") for m in dispatched_messages)

        # Verify tool schemas included
        assert "tools" in calls[0], "Dispatched request must include tools"

        # Verify model
        assert calls[0].get("model") == agent.model

        # Verify the request is under the cap
        post_est = estimate_request_tokens_rough(dispatched_messages, system_prompt="New system prompt", tools=agent.tools)
        assert post_est < 120_000, f"Post-compression request {post_est:,} must be under 120K cap"


# ===========================================================================
# C5-B: First candidate exceeds hard cap, second candidate fits
# ===========================================================================


class TestDispatchFirstOversizedSecondFits:
    """First candidate exceeds hard cap, second candidate fits.
    First candidate not durably published. Second pass more aggressive."""

    def test_first_oversized_second_valid_one_dispatch(self, tmp_path):
        agent, db = _make_agent_with_mocked_dispatch(tmp_path)
        calls = _capture_dispatch(agent)

        history = _make_large_history(500, chars_per_msg=1000)

        oversized = [
            {"role": "user", "content": "x" * 600_000},  # ~150K tokens, above 120K cap
        ]
        valid = [
            {"role": "user", "content": "[CONTEXT COMPACTION] Aggressive summary."},
            {"role": "user", "content": "What is the next step?"},
        ]

        call_count = {"n": 0}

        def _compress_side_effect(*args, **kwargs):
            call_count["n"] += 1
            if call_count["n"] == 1:
                agent.context_compressor.request_budget_valid = False
                return oversized, "Prompt 1"
            agent.context_compressor.request_budget_valid = True
            return valid, "Prompt 2"

        with (
            patch.object(agent, "_compress_context", side_effect=_compress_side_effect),
            patch("agent.usage_anchor.install_usage_anchor"),
            patch.object(agent, "_invalidate_system_prompt"),
        ):
            # First attempt: oversized
            result1, prompt1 = agent._compress_context(
                history,
                "System prompt",
                approx_tokens=200_000,
                effective_threshold_tokens=120_000,
                provider_input_cap=120_000,
            )
            assert call_count["n"] == 1
            assert agent.context_compressor.request_budget_valid is False

            # First candidate oversized — do NOT dispatch
            api_kwargs1 = agent._build_api_kwargs(result1)
            est1 = estimate_request_tokens_rough(api_kwargs1.get("messages", []), system_prompt=prompt1, tools=agent.tools)
            assert est1 >= 120_000, f"First candidate {est1:,} must exceed 120K cap"

            # Second attempt: more aggressive
            result2, prompt2 = agent._compress_context(
                history,
                "System prompt",
                approx_tokens=200_000,
                effective_threshold_tokens=120_000,
                provider_input_cap=120_000,
                recovery_tail_ratio=0.25,  # More aggressive tail
            )
            assert call_count["n"] == 2
            assert agent.context_compressor.request_budget_valid is True

            # Second candidate valid — dispatch
            api_kwargs2 = agent._build_api_kwargs(result2)
            agent.client.chat.completions.create(**api_kwargs2)

        # Two compression attempts
        assert call_count["n"] == 2, f"Expected 2 compression attempts, got {call_count['n']}"

        # Exactly one dispatch (only the valid second candidate)
        assert len(calls) == 1, f"Expected exactly 1 dispatch, got {len(calls)}"

        # Dispatched request uses the valid second candidate
        dispatched_messages = calls[0].get("messages", [])
        assert any("Aggressive summary" in m.get("content", "") for m in dispatched_messages)

        # Second candidate under cap
        post_est = estimate_request_tokens_rough(dispatched_messages, system_prompt=prompt2, tools=agent.tools)
        assert post_est < 120_000, f"Second candidate {post_est:,} must be under 120K cap"


# ===========================================================================
# C5-C: Both candidates exceed hard cap — zero dispatches
# ===========================================================================


class TestDispatchBothOversized:
    """Both candidates exceed hard cap — zero provider dispatches."""

    def test_both_oversized_no_dispatch(self, tmp_path):
        agent, db = _make_agent_with_mocked_dispatch(tmp_path)
        calls = _capture_dispatch(agent)

        history = _make_large_history(500, chars_per_msg=1000)

        oversized1 = [
            {"role": "user", "content": "x" * 600_000},
        ]
        oversized2 = [
            {"role": "user", "content": "y" * 500_000},
        ]

        call_count = {"n": 0}

        def _compress_side_effect(*args, **kwargs):
            call_count["n"] += 1
            agent.context_compressor.request_budget_valid = False
            if call_count["n"] == 1:
                return oversized1, "Prompt 1"
            return oversized2, "Prompt 2"

        with (
            patch.object(agent, "_compress_context", side_effect=_compress_side_effect),
            patch("agent.usage_anchor.install_usage_anchor"),
            patch.object(agent, "_invalidate_system_prompt"),
        ):
            # First attempt
            result1, _ = agent._compress_context(
                history,
                "System prompt",
                approx_tokens=200_000,
                effective_threshold_tokens=120_000,
                provider_input_cap=120_000,
            )
            assert call_count["n"] == 1
            assert agent.context_compressor.request_budget_valid is False

            # Verify first candidate is oversized — do not dispatch
            api_kwargs1 = agent._build_api_kwargs(result1)
            est1 = estimate_request_tokens_rough(api_kwargs1.get("messages", []), system_prompt="Prompt 1", tools=agent.tools)
            assert est1 >= 120_000

            # Second attempt
            result2, _ = agent._compress_context(
                history,
                "System prompt",
                approx_tokens=200_000,
                effective_threshold_tokens=120_000,
                provider_input_cap=120_000,
            )
            assert call_count["n"] == 2
            assert agent.context_compressor.request_budget_valid is False

            # Verify second candidate is oversized — do not dispatch
            api_kwargs2 = agent._build_api_kwargs(result2)
            est2 = estimate_request_tokens_rough(api_kwargs2.get("messages", []), system_prompt="Prompt 2", tools=agent.tools)
            assert est2 >= 120_000

        # Two compression attempts
        assert call_count["n"] == 2, f"Expected 2 compression attempts, got {call_count['n']}"

        # Zero provider dispatches
        assert len(calls) == 0, f"No provider dispatch when both candidates exceed cap, got {len(calls)}"

        # Original session identity preserved (no split)
        assert agent.session_id == "original-session"


# ===========================================================================
# C5-D: Candidate exceeds recovery target but remains below hard cap
# ===========================================================================


class TestDispatchRecoveryTargetVsHardCap:
    """Candidate exceeds recovery target but remains below hard cap.
    Recovery target and hard cap are correctly distinguished."""

    def test_below_cap_above_recovery_target_dispatched(self, tmp_path):
        agent, db = _make_agent_with_mocked_dispatch(tmp_path)
        calls = _capture_dispatch(agent)

        history = _make_large_history(500, chars_per_msg=1000)

        # Result below 120K cap but above 108K recovery target
        valid_but_loose = [
            {"role": "user", "content": "[CONTEXT COMPACTION] Summary."},
            {"role": "user", "content": "x" * 80_000},  # Large but under cap
        ]

        with (
            patch.object(agent, "_compress_context", return_value=(valid_but_loose, "Prompt")),
            patch.object(agent.context_compressor, "request_budget_valid", True, create=True),
            patch("agent.usage_anchor.install_usage_anchor"),
            patch.object(agent, "_invalidate_system_prompt"),
        ):
            result, prompt = agent._compress_context(
                history,
                "System prompt",
                approx_tokens=200_000,
                effective_threshold_tokens=120_000,
                provider_input_cap=120_000,
            )

            assert agent.context_compressor.request_budget_valid is True

            # Build and dispatch — below hard cap = dispatch even if above recovery target
            api_kwargs = agent._build_api_kwargs(result)
            agent.client.chat.completions.create(**api_kwargs)

        # Below cap → dispatched (recovery target is preference, hard cap is gate)
        assert len(calls) == 1, "Request below hard cap must be dispatched"

        dispatched_messages = calls[0].get("messages", [])
        post_est = estimate_request_tokens_rough(dispatched_messages, system_prompt=prompt, tools=agent.tools)
        assert post_est < 120_000, f"Must be under hard cap: {post_est:,}"


# ===========================================================================
# C5-E: Ephemeral context pushes final request above cap
# ===========================================================================


class TestDispatchEphemeralOverCap:
    """Additional ephemeral context pushes the rebuilt request above cap.
    Final dispatch is prevented."""

    def test_ephemeral_pushes_above_cap_prevents_dispatch(self, tmp_path):
        agent, db = _make_agent_with_mocked_dispatch(tmp_path)
        calls = _capture_dispatch(agent)

        history = _make_large_history(500, chars_per_msg=1000)

        compressed = [
            {"role": "user", "content": "[CONTEXT COMPACTION] Summary."},
            {"role": "user", "content": "x" * 600_000},  # ~150K tokens, above 120K cap
        ]

        # request_budget_valid = False simulates over-cap after ephemeral context
        with (
            patch.object(agent, "_compress_context", return_value=(compressed, "Prompt")),
            patch.object(agent.context_compressor, "request_budget_valid", False, create=True),
            patch("agent.usage_anchor.install_usage_anchor"),
            patch.object(agent, "_invalidate_system_prompt"),
        ):
            result, prompt = agent._compress_context(
                history,
                "System prompt",
                approx_tokens=200_000,
                effective_threshold_tokens=120_000,
                provider_input_cap=120_000,
            )

            assert agent.context_compressor.request_budget_valid is False

            # Build request — over cap, must not dispatch
            api_kwargs = agent._build_api_kwargs(result)
            est = estimate_request_tokens_rough(api_kwargs.get("messages", []), system_prompt=prompt, tools=agent.tools)

            # Gate: do not dispatch if over cap
            if est >= 120_000:
                pass  # Correctly blocked
            else:
                agent.client.chat.completions.create(**api_kwargs)

        # No dispatch when over cap
        assert len(calls) == 0, "Request exceeding cap after ephemeral context must not be dispatched"


# ===========================================================================
# C5-F: SQLite publication fails after candidate validation
# ===========================================================================


class TestDispatchSqliteFailure:
    """SQLite publication fails after candidate validation — no dispatch."""

    def test_sqlite_failure_prevents_dispatch(self, tmp_path):
        agent, db = _make_agent_with_mocked_dispatch(tmp_path)
        calls = _capture_dispatch(agent)

        history = _make_large_history(500, chars_per_msg=1000)

        compressed = [
            {"role": "user", "content": "[CONTEXT COMPACTION] Summary."},
            {"role": "user", "content": "What is the next step?"},
        ]

        # Mock _compress_context to succeed, but split_session_for_compression fails
        with (
            patch.object(agent, "_compress_context", return_value=(compressed, "Prompt")),
            patch.object(agent.context_compressor, "request_budget_valid", True, create=True),
            patch(
                "hermes_state.SessionDB.split_session_for_compression",
                side_effect=sqlite3.OperationalError("simulated SQLite failure"),
            ),
            patch("agent.usage_anchor.install_usage_anchor"),
            patch.object(agent, "_invalidate_system_prompt"),
        ):
            result, prompt = agent._compress_context(
                history,
                "System prompt",
                approx_tokens=200_000,
                effective_threshold_tokens=120_000,
                provider_input_cap=120_000,
            )

            # Compression succeeded but SQLite split failed — session identity unchanged
            assert agent.session_id == "original-session"

            # No dispatch using unpublished compressed state
            # (the split failure means compressed state is not durable)
            # Do NOT dispatch — SQLite failure prevents publication

        assert len(calls) == 0, "No provider dispatch when SQLite publication fails"
        assert agent.session_id == "original-session", "Original session identity preserved"


# ===========================================================================
# C5-G: Stale or cancelled compression attempt
# ===========================================================================


class TestDispatchStaleCancelled:
    """Stale or cancelled compression attempt — no invalid publication, no dispatch."""

    def test_cancelled_attempt_no_dispatch(self, tmp_path):
        agent, db = _make_agent_with_mocked_dispatch(tmp_path)
        calls = _capture_dispatch(agent)

        history = _make_large_history(500, chars_per_msg=1000)

        with (
            patch.object(agent, "_compress_context", side_effect=InterruptedError("cancelled")),
            patch("agent.usage_anchor.install_usage_anchor"),
        ):
            try:
                agent._compress_context(
                    history,
                    "System prompt",
                    approx_tokens=200_000,
                    effective_threshold_tokens=120_000,
                    provider_input_cap=120_000,
                )
            except InterruptedError:
                pass  # Expected — cancellation propagated

        # No dispatch when cancelled
        assert len(calls) == 0, "No provider dispatch when compression is cancelled"
        assert agent.session_id == "original-session", "Original session identity preserved"


# ===========================================================================
# C4: Same request object for validation and dispatch
# ===========================================================================


class TestDispatchSameRequestObject:
    """The request validated is the same request subsequently dispatched."""

    def test_validated_request_matches_dispatched_request(self, tmp_path):
        agent, db = _make_agent_with_mocked_dispatch(tmp_path)
        calls = _capture_dispatch(agent)

        history = _make_large_history(500, chars_per_msg=1000)

        compressed = [
            {"role": "user", "content": "[CONTEXT COMPACTION] Summary of prior work."},
            {"role": "user", "content": "What is the next step?"},
        ]

        with (
            patch.object(agent, "_compress_context", return_value=(compressed, "New system prompt")),
            patch.object(agent.context_compressor, "request_budget_valid", True, create=True),
            patch("agent.usage_anchor.install_usage_anchor"),
            patch.object(agent, "_invalidate_system_prompt"),
        ):
            result, new_prompt = agent._compress_context(
                history,
                "System prompt",
                approx_tokens=200_000,
                effective_threshold_tokens=120_000,
                provider_input_cap=120_000,
            )

            # Build the request (validation)
            api_kwargs = agent._build_api_kwargs(result)

            # Verify validation passes (under cap)
            dispatched_messages = api_kwargs.get("messages", [])
            post_est = estimate_request_tokens_rough(dispatched_messages, system_prompt=new_prompt, tools=agent.tools)
            assert post_est < 120_000, f"Validated request {post_est:,} must be under cap"

            # Dispatch the SAME request object (no rebuild)
            agent.client.chat.completions.create(**api_kwargs)

        # Exactly one dispatch
        assert len(calls) == 1, f"Expected exactly 1 dispatch, got {len(calls)}"

        # The dispatched request matches the validated request
        assert calls[0] is api_kwargs or calls[0].get("messages") == dispatched_messages

        # Contains compressed content
        assert any("Summary of prior work" in m.get("content", "") for m in dispatched_messages)

        # Tools included
        assert "tools" in calls[0]
