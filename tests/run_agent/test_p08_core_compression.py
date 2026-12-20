"""Offline regressions for token-driven compression of short tool histories."""

from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from agent.context_compressor import ContextCompressor, SUMMARY_PREFIX
from agent.conversation_runtime import coordinate_post_tool_execution
from agent.model_metadata import estimate_messages_tokens_rough, estimate_request_tokens_rough
from run_agent import AIAgent


def group(*ids):
    calls = [{"id": key, "type": "function", "function": {"name": "read", "arguments": "{}"}} for key in ids]
    return [{"role": "assistant", "content": None, "tool_calls": calls}] + [
        {"role": "tool", "tool_call_id": key, "content": "ok"} for key in ids
    ]


def history():
    messages = [
        {"role": "user", "content": "Investigate."},
        {"role": "assistant", "content": "Starting."},
        {"role": "user", "content": "Check the files."},
        *group("one", "two"),
        {"role": "assistant", "content": "Read."},
        *group("three"),
        {"role": "assistant", "content": "Ready."},
        {"role": "user", "content": "Report findings."},
    ]
    messages[4]["content"] += "x" * (4 * (101_671 - estimate_messages_tokens_rough(messages)))
    return messages


@pytest.fixture
def compressor(monkeypatch):
    monkeypatch.setattr("agent.context_compressor.get_model_context_length", lambda *a, **kw: 120_000)
    c = ContextCompressor("test", threshold_percent=0.75, quiet_mode=True)
    monkeypatch.setattr(c, "_generate_summary", Mock(return_value=SUMMARY_PREFIX + "\nInspected both files."))
    return c


@pytest.fixture
def agent(compressor, monkeypatch):
    a = AIAgent(model="test", quiet_mode=True, skip_context_files=True, skip_memory=True)
    a.api_mode = "chat_completions"
    a.compression_enabled = True
    a.context_compressor = compressor
    a.tools = []
    a._cached_system_prompt = "system"
    monkeypatch.setattr(a, "flush_memories", lambda *args, **kwargs: None)
    monkeypatch.setattr(a, "_build_system_prompt", lambda *args: "rebuilt")
    return a


@pytest.mark.parametrize("manual", [False, True])
def test_short_history_budget(compressor, manual):
    messages = history()
    before = deepcopy(messages)
    assert len(messages) == 11 and estimate_messages_tokens_rough(messages) == 101_671
    if manual:
        compressor.threshold_tokens = 250_000
    out = compressor.compress(messages, manual=manual)
    assert out is not messages and messages == before
    assert out[-1] == messages[-1]
    assert [m["tool_call_id"] for m in out if m["role"] == "tool"] == ["three"]
    assert [tc["id"] for m in out for tc in m.get("tool_calls", [])] == ["three"]
    assert compressor.post_compression_tokens == estimate_messages_tokens_rough(out) < 1000
    assert compressor.commit_fence_state == "committed"
    print("History tokens", compressor.pre_compression_tokens, compressor.post_compression_tokens)


def test_automatic_preflight_dispatches_compressed_context(agent, monkeypatch):
    requests = []

    def send(payload, **kwargs):
        requests.append(deepcopy(payload["messages"]))
        return SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(content="Done", tool_calls=None), finish_reason="stop")], usage=None
        )

    monkeypatch.setattr(agent, "_interruptible_streaming_api_call", send)
    messages = history()
    agent.prefill_messages = [{"role": "assistant", "content": "prefill"}]
    agent.ephemeral_system_prompt = "ephemeral"
    agent.run_conversation(messages[-1]["content"], conversation_history=messages[:-1])
    assert len(requests) == 1
    c = agent.context_compressor
    assert c.compression_count == 1 and c.request_budget_valid
    assert SUMMARY_PREFIX in str(requests[0]) and messages[-1]["content"] in str(requests[0])
    assert "prefill" in str(requests[0]) and "ephemeral" in str(requests[0])
    assert c.post_compression_tokens == estimate_request_tokens_rough(requests[0], tools=agent.tools) < 1000
    print("Request tokens", c.pre_compression_tokens, c.post_compression_tokens)


def test_new_tool_output_can_cross_threshold_inside_protected_head(agent, monkeypatch):
    c = agent.context_compressor
    c.last_prompt_tokens = 100
    c.last_completion_tokens = 10
    call, result = group("large")
    result["content"] = "x" * 410_000
    user = {"role": "user", "content": "Explain this result."}
    messages = [user, call]
    monkeypatch.setattr(agent, "_execute_tool_calls", lambda *args: messages.append(result))
    monkeypatch.setattr(agent, "_save_session_log", lambda *args: None)
    assistant = SimpleNamespace(tool_calls=[SimpleNamespace(id="large", function=SimpleNamespace(name="read"))])
    out, prompt, changed, completed = coordinate_post_tool_execution(
        agent,
        assistant_message=assistant,
        messages=messages,
        system_message="system",
        active_system_prompt="system",
        effective_task_id="test",
        api_call_count=1,
        estimate_messages_tokens_rough_fn=estimate_messages_tokens_rough,
    )
    assert changed and completed and out is not messages
    assert out[0] == user and SUMMARY_PREFIX in out[1]["content"]
    assert c._generate_summary.call_args.args[0] == [call, result]
    assert agent._session_messages is out
    assert c.last_prompt_tokens == c.post_compression_tokens < 1000
    assert c.last_completion_tokens == 0 and prompt == "rebuilt"


@pytest.mark.parametrize("failure", ["summary", "budget"])
def test_abort_preserves_transcript_and_accounting(agent, monkeypatch, failure):
    c = agent.context_compressor
    c.last_prompt_tokens = 101_671
    messages = history()
    original = deepcopy(messages)
    if failure == "summary":
        c._generate_summary.side_effect = RuntimeError("offline")
    else:
        monkeypatch.setattr(agent, "_build_system_prompt", lambda *args: "s" * 180_000)
        monkeypatch.setattr(agent._todo_store, "format_for_injection", lambda: "t" * 100_000)
        agent.ephemeral_system_prompt = "e" * 50_000
        agent.prefill_messages = [{"role": "user", "content": "p" * 20_000}]
        agent.tools = [{"description": "d" * 20_000}]
    out, prompt = agent._compress_context(messages, "system", approx_tokens=101_671)
    assert out is messages and messages == original and prompt == "system"
    assert c.commit_fence_state == "failed" and c.compression_count == 0
    assert c.last_prompt_tokens == 101_671 and not c._previous_summary
    if failure == "budget":
        assert c.request_budget_valid is False and c.post_compression_tokens >= 90_000


def test_fixed_cost_leaves_no_room_for_recent_parallel_results(compressor):
    messages = history()
    messages[4]["content"] = "x" * 63_000
    messages[7:9] = group("three", "four")
    messages[8]["content"] = "y" * 40_000
    messages[9]["content"] = "z" * 20_000
    result = compressor.compress(messages, system_prompt_tokens=76_000)
    assert result is not messages and result[-1] == messages[-1]
    assert compressor.post_compression_tokens == estimate_messages_tokens_rough(result) + 76_000 < 90_000
    assert not any(m.get("role") == "tool" or m.get("tool_calls") for m in result)
    summarized = compressor._generate_summary.call_args.args[0]
    assert [m["tool_call_id"] for m in summarized if m["role"] == "tool"] == ["one", "two", "three", "four"]


def test_active_request_survives_when_latest_group_exceeds_tail(compressor):
    messages = history()[:3] + [
        {"role": "assistant", "content": "Ready."},
        {"role": "user", "content": "Check both files."},
        *group("left", "right"),
    ]
    messages[-1]["content"] = "x" * 405_000
    result = compressor.compress(messages)
    assert messages[4] in result
    assert messages[4] not in compressor._generate_summary.call_args.args[0]
    assert compressor._generate_summary.call_args.args[0][-3:] == messages[-3:]
    assert not any(m.get("role") == "tool" or m.get("tool_calls") for m in result)


def test_grok_manual_rebuild_rejects_over_cap_without_publishing(agent, monkeypatch):
    agent.model = "grok-test"
    monkeypatch.setenv("HERMES_GROK_CONTEXT_CAP", "80000")
    c = agent.context_compressor
    c.threshold_tokens = 250_000
    messages = history()
    monkeypatch.setattr(agent, "_build_system_prompt", lambda *args: "s" * 300_000)
    out, _ = agent._compress_context(messages, "system", manual=True, user_context="extra" * 5000)
    assert out is messages and c.post_compression_tokens > 80_000
    assert c.commit_fence_state == "failed" and c.request_budget_valid is False
    assert agent._cached_system_prompt == "system" and c.compression_count == 0


def test_manual_request_without_savings_does_not_commit(compressor):
    messages = history()
    compressor._generate_summary.return_value = SUMMARY_PREFIX + "x" * 420_000
    compressor.threshold_tokens = 250_000
    assert compressor.compress(messages, manual=True) is messages
    assert not compressor.request_budget_valid and compressor.compression_count == 0


def test_failed_grok_preflight_only_limits_outgoing_request(agent, monkeypatch):
    agent.model = "grok-test"
    agent.platform = "cli"
    monkeypatch.setenv("HERMES_GROK_CONTEXT_CAP", "80000")
    c = agent.context_compressor
    c.threshold_tokens = 250_000
    c._generate_summary.side_effect = RuntimeError("offline")
    sent = []

    def send(payload, **kwargs):
        sent.append(payload["messages"])
        return SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(content="Done", tool_calls=None), finish_reason="stop")], usage=None
        )

    monkeypatch.setattr(agent, "_interruptible_streaming_api_call", send)
    messages = history()
    result = agent.run_conversation(messages[-1]["content"], conversation_history=messages[:-1])
    assert len(sent) == 1 and estimate_messages_tokens_rough(sent[0]) < 80_000
    assert sent[0][-1] == messages[-1]
    assert result["messages"][:11] == messages
    assert c.compression_count == 0 and c.commit_fence_state == "failed"
    c._generate_summary.assert_called_once()
