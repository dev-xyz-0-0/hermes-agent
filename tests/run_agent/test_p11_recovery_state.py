"""Offline Responses dispatch and attempt-local compression regressions."""

import json
from types import SimpleNamespace
from unittest.mock import Mock

import httpx
import pytest
from openai import OpenAI

from agent.context_compressor import SUMMARY_PREFIX
from agent.usage_anchor import install_usage_anchor
from tests.run_agent import test_grok_stream_recovery as recovery
from tests.run_agent.test_p08_core_compression import history

grok = recovery.grok
TOOL = {"type": "function", "name": "write_file", "parameters": {"type": "object"}}


@pytest.mark.parametrize("tools", [None, [], [TOOL]])
def test_default_builder_and_text_recovery(grok, monkeypatch, tools):
    monkeypatch.setattr(grok.agent, "_responses_tools", lambda: tools)
    payload = grok.agent._build_api_kwargs([{"role": "user", "content": "hello"}])
    if tools:
        assert payload["tool_choice"] == "auto"
        assert payload["parallel_tool_calls"] is True
    else:
        assert "tool_choice" not in payload
        assert "parallel_tool_calls" not in payload
        assert "tools" not in payload

    def stall():
        grok.clock.now += 181
        yield recovery.completed()

    grok.scripts.extend([stall, lambda: iter([recovery.completed()])])
    assert grok.agent.run_conversation("hello")["final_response"] == "Done."
    assert len(grok.requests) == 2
    for request in grok.requests:
        if tools:
            assert request["tool_choice"] == "auto"
            assert request["parallel_tool_calls"] is True
        else:
            assert "tool_choice" not in request
            assert "parallel_tool_calls" not in request
        assert request["store"] is False
        if tools:
            assert [tool["name"] for tool in request["tools"]] == ["write_file"]
        else:
            assert "tools" not in request


@pytest.mark.parametrize("tools", [None, [], [TOOL]])
def test_sdk_dispatch_after_tool_list_changes(grok, tools):
    sent = []

    def respond(request):
        sent.append(json.loads(request.content))
        return httpx.Response(
            200,
            headers={"content-type": "text/event-stream"},
            content=b'data: {"type":"response.completed","response":{"id":"r","output":[]}}\n\n',
        )

    payload = grok.agent._build_api_kwargs([{"role": "user", "content": "hello"}])
    payload.update(tools=tools, tool_choice="auto", parallel_tool_calls=True)
    with OpenAI(
        api_key="offline", base_url="https://api.x.ai/v1", max_retries=0, http_client=httpx.Client(transport=httpx.MockTransport(respond))
    ) as client:
        grok.agent._run_codex_stream(payload, client=client, recovery=True)
    (body,) = sent
    assert body["store"] is False and body["stream"] is True
    if tools:
        assert body["tools"] == tools
        assert body["tool_choice"] == "auto"
        assert body["parallel_tool_calls"] is True
    else:
        assert "tools" not in body
        assert "tool_choice" not in body
        assert "parallel_tool_calls" not in body


def test_post_tool_retry_rejects_repeated_side_effect(grok, monkeypatch):
    monkeypatch.setattr(grok.agent, "_responses_tools", lambda: [TOOL])
    executed = Mock()

    def execute(message, messages, *args):
        executed(message.tool_calls[0].id)
        messages.append({"role": "tool", "tool_call_id": "call_1", "content": "saved"})

    def write():
        yield recovery.completed(
            "",
            [
                SimpleNamespace(
                    type="function_call",
                    call_id="call_1",
                    id="fc_1",
                    status="completed",
                    name="write_file",
                    arguments="{}",
                )
            ],
        )

    def stall():
        grok.clock.now += 181
        yield recovery.completed()

    monkeypatch.setattr(grok.agent, "_execute_tool_calls", execute)
    grok.scripts.extend([write, stall, write])
    result = grok.agent.run_conversation("write once")
    executed.assert_called_once_with("call_1")
    first, second, retry = grok.requests
    assert first["tool_choice"] == second["tool_choice"] == "auto"
    assert second["input"] == retry["input"]
    assert "tools" not in retry
    assert "tool_choice" not in retry
    assert "parallel_tool_calls" not in retry
    assert result["original_failure"] == "model_timeout"


@pytest.fixture
def agent(grok, monkeypatch):
    agent = grok.agent
    agent.tools = []
    agent.compression_enabled = True
    agent._cached_system_prompt = "system"
    monkeypatch.setattr(agent, "flush_memories", lambda *args, **kwargs: None)
    monkeypatch.setattr(agent, "_build_system_prompt", lambda *args: "rebuilt")
    monkeypatch.setattr(agent.context_compressor, "_generate_summary", Mock(return_value=SUMMARY_PREFIX + "\nChecked files."))
    monkeypatch.setenv("HERMES_GROK_CONTEXT_CAP", "90000")
    return agent


def test_manual_refreshes_usage_and_replaces_preflight(agent):
    cc = agent.context_compressor
    cc.compression_trigger_source = "grok_preflight"
    cc.provider_preflight_cap = 120_000
    install_usage_anchor(agent, {"prompt_tokens": 101_671})
    cc.last_prompt_tokens = 101_671
    cc.last_prompt_tokens_source = "provider_usage"
    messages = history()
    result, _ = agent._compress_context(messages, "system", approx_tokens=101_671, manual=True)
    assert result is not messages
    assert agent._usage_anchor is agent._turn_base_usage_anchor is None
    assert cc.last_prompt_tokens_source == "local_estimate"
    assert 0 < cc.last_prompt_tokens == cc.last_total_tokens == cc.post_compression_tokens < 1000
    assert cc.compression_trigger_source == "manual"
    assert cc.provider_preflight_cap is None
    assert cc.recovery_target_tokens == 81_000
    cc.compress(result)
    assert cc.compression_trigger_source is None and cc.provider_preflight_cap is None


def test_grok_preflight_publishes_after_budget_check(agent, grok, monkeypatch):
    cc = agent.context_compressor
    original = cc.compress
    observed = []

    def check(*args, **kwargs):
        result = original(*args, **kwargs)
        observed.append((cc.compression_trigger_source, cc.provider_preflight_cap, kwargs["provider_input_cap"], cc.recovery_target_tokens))
        return result

    monkeypatch.setattr(cc, "compress", check)
    messages = history()
    grok.scripts.append(lambda: iter([recovery.completed()]))
    assert agent.run_conversation(messages[-1]["content"], conversation_history=messages[:-1])["final_response"] == "Done."
    assert observed == [(None, None, 90_000, 81_000)]
    assert cc.compression_trigger_source == "grok_preflight"
    assert cc.provider_preflight_cap == 90_000
    assert cc.request_budget_valid and cc.post_compression_tokens < 81_000


def test_manual_clears_diagnostics_without_bypassing_cap(agent):
    cc = agent.context_compressor
    cc.provider_preflight_cap = 120_000
    messages = history()
    assert cc.compress(messages, manual=True, provider_input_cap=90_000, candidate_tokens=lambda _: 85_000) is messages
    assert cc.commit_fence_state == "failed"
    assert cc.recovery_target_tokens == 81_000
    assert cc.request_budget_valid is False
    assert cc.provider_preflight_cap is None
