"""P0.12 provider recovery payload-shape tests.

Covers:
- builder omit: _responses_tool_params([]) returns {}
- builder keep-auto: non-empty tools keep tool_choice=auto
- SDK body strips a stale auto: normalize_responses_tool_payload strips tool_choice when tools missing
- explicit required is preserved: non-empty tools + explicit tool_choice kept
- fallback omit: run_codex_create_stream_fallback strips tool keys
- text recovery omit: text-only recovery omits tool keys
- post-tool recovery omit + no replay: disable_tools=True strips everything, committed results stay in input
- log sanitization: api_request_shape log has counts/bools only, no tool names/schemas/secrets
- preflight_codex_api_kwargs direct normalization (missing + empty tools strip all keys)
- exact P0.11 regression payload (tools=[], tool_choice=none, parallel_tool_calls=false) stripped in stream
- all normalize combinations parametrized
"""

import json
import logging
from types import SimpleNamespace

import httpx
import pytest
from openai import OpenAI

from agent.codex_adapter import (
    normalize_responses_tool_payload,
    preflight_codex_api_kwargs,
)
from tests.run_agent import test_grok_stream_recovery as recovery

grok = recovery.grok
TOOL = {"type": "function", "name": "write_file", "parameters": {"type": "object"}}
NORMALIZED_TOOL = {
    "type": "function",
    "name": "write_file",
    "description": "",
    "strict": False,
    "parameters": {"type": "object"},
}


# ── Builder: _responses_tool_params ─────────────────────────────────────────


def test_builder_omit_empty_tools(grok):
    """Empty tools -> {} (no tools, no tool_choice, no parallel_tool_calls)."""
    assert grok.agent._responses_tool_params([]) == {}
    assert grok.agent._responses_tool_params(None) == {}


def test_builder_keep_auto(grok):
    """Non-empty tools -> full triple with tool_choice=auto."""
    params = grok.agent._responses_tool_params([TOOL])
    assert params["tools"] == [TOOL]
    assert params["tool_choice"] == "auto"
    assert params["parallel_tool_calls"] is True


# ── normalize_responses_tool_payload ────────────────────────────────────────


def test_normalize_strips_stale_auto_with_no_tools():
    """Stale tool_choice=auto is stripped when tools is missing/empty."""
    kwargs = {"model": "grok-4.5", "instructions": "hi", "input": [], "tool_choice": "auto", "parallel_tool_calls": True}
    out = normalize_responses_tool_payload(dict(kwargs))
    assert "tools" not in out
    assert "tool_choice" not in out
    assert "parallel_tool_calls" not in out


def test_normalize_keeps_explicit_required_with_tools():
    """Non-empty tools + explicit tool_choice=required is preserved."""
    kwargs = {
        "model": "grok-4.5",
        "instructions": "hi",
        "input": [],
        "tools": [TOOL],
        "tool_choice": "required",
        "parallel_tool_calls": False,
    }
    out = normalize_responses_tool_payload(dict(kwargs))
    assert out["tool_choice"] == "required"
    assert out["parallel_tool_calls"] is False
    assert out["tools"] == [TOOL]


def test_normalize_fills_auto_and_parallel_when_absent():
    """Non-empty tools with no tool_choice/parallel gets auto + True filled in."""
    kwargs = {"model": "grok-4.5", "instructions": "hi", "input": [], "tools": [TOOL]}
    out = normalize_responses_tool_payload(dict(kwargs))
    assert out["tool_choice"] == "auto"
    assert out["parallel_tool_calls"] is True
    assert out["tools"] == [TOOL]


def test_normalize_disable_tools_strips_even_with_tools():
    """disable_tools=True strips all three keys even if a tool list is present."""
    kwargs = {
        "model": "grok-4.5",
        "instructions": "hi",
        "input": [],
        "tools": [TOOL],
        "tool_choice": "auto",
        "parallel_tool_calls": True,
    }
    out = normalize_responses_tool_payload(dict(kwargs), disable_tools=True)
    assert "tools" not in out
    assert "tool_choice" not in out
    assert "parallel_tool_calls" not in out


# ── Builder (_build_api_kwargs) omits tool keys when no tools ───────────────


@pytest.mark.parametrize("tools", [None, [], [TOOL]])
def test_builder_omits_tool_keys_when_no_tools(grok, monkeypatch, tools):
    monkeypatch.setattr(grok.agent, "_responses_tools", lambda: tools)
    payload = grok.agent._build_api_kwargs([{"role": "user", "content": "hello"}])
    if tools:
        assert payload["tool_choice"] == "auto"
        assert payload["parallel_tool_calls"] is True
        assert payload["tools"] == [TOOL]
    else:
        assert "tool_choice" not in payload
        assert "parallel_tool_calls" not in payload
        assert "tools" not in payload


# ── Fallback: run_codex_create_stream_fallback strips tool keys ─────────────


def test_fallback_omits_tool_keys(grok):
    """run_codex_create_stream_fallback normalizes before preflight + create."""
    sent = []

    def respond(request):
        sent.append(json.loads(request.content))
        return httpx.Response(
            200,
            headers={"content-type": "text/event-stream"},
            content=b'data: {"type":"response.completed","response":{"id":"r","output":[]}}\n\n',
        )

    payload = {
        "model": "grok-4.5",
        "instructions": "hi",
        "input": [{"role": "user", "content": "hello"}],
        "store": False,
    }
    with OpenAI(
        api_key="offline", base_url="https://api.x.ai/v1", max_retries=0, http_client=httpx.Client(transport=httpx.MockTransport(respond))
    ) as client:
        grok.agent._run_codex_create_stream_fallback(payload, client=client)
    (body,) = sent
    assert body["store"] is False and body["stream"] is True
    assert "tools" not in body
    assert "tool_choice" not in body
    assert "parallel_tool_calls" not in body


# ── Text recovery omits tool keys ───────────────────────────────────────────


def test_text_recovery_omits_tool_keys(grok, monkeypatch):
    """Text-only recovery (no tools) omits tool keys from all requests."""
    monkeypatch.setattr(grok.agent, "tools", [])
    monkeypatch.setattr(grok.agent, "_responses_tools", lambda: [])

    def stall():
        grok.clock.now += 181
        yield recovery.completed()

    grok.scripts.extend([stall, lambda: iter([recovery.completed()])])
    assert grok.agent.run_conversation("hello")["final_response"] == "Done."
    assert len(grok.requests) == 2
    for request in grok.requests:
        assert "tool_choice" not in request
        assert "parallel_tool_calls" not in request
        assert "tools" not in request


# ── Post-tool recovery: disable_tools=True strips everything, no replay ─────


def test_post_tool_recovery_omits_and_no_replay(grok, monkeypatch):
    """After committed tool batch + timeout, recovery strips all tool keys;
    committed tool results stay in input; tools are not replayed."""
    calls = []

    def tool():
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

    def execute(message, messages, *args):
        calls.append(message.tool_calls[0].id)
        messages.append({"role": "tool", "tool_call_id": "call_1", "content": "saved result"})

    def stalled():
        grok.clock.now += 181
        yield recovery.completed()

    monkeypatch.setattr(grok.agent, "_execute_tool_calls", execute)
    grok.scripts.extend([tool, stalled, lambda: iter([recovery.completed()])])
    result = grok.agent.run_conversation("write once")
    assert calls == ["call_1"]
    assert len(grok.requests) == 3
    # Committed tool result stays in input on recovery
    assert any(item.get("output") == "saved result" for item in grok.requests[2]["input"])
    # All tool keys stripped on recovery
    assert "tools" not in grok.requests[2]
    assert "tool_choice" not in grok.requests[2]
    assert "parallel_tool_calls" not in grok.requests[2]
    assert result["final_response"] == "Done."


# ── Log sanitization ────────────────────────────────────────────────────────


def test_api_request_shape_log_sanitization(grok, caplog):
    """api_request_shape log contains counts/bools only — no tool names, schemas, or secrets."""
    caplog.set_level(logging.INFO, logger="agent.codex_adapter")

    def respond(request):
        body = json.loads(request.content)
        # Verify the body itself has no tool keys
        assert "tools" not in body
        assert "tool_choice" not in body
        assert "parallel_tool_calls" not in body
        return httpx.Response(
            200,
            headers={"content-type": "text/event-stream"},
            content=b'data: {"type":"response.completed","response":{"id":"r","output":[]}}\n\n',
        )

    with OpenAI(
        api_key="offline", base_url="https://api.x.ai/v1", max_retries=0, http_client=httpx.Client(transport=httpx.MockTransport(respond))
    ) as client:
        grok.agent._run_codex_stream(
            {
                "model": "grok-4.5",
                "instructions": "hi",
                "input": [{"role": "user", "content": "hello"}],
                "store": False,
            },
            client=client,
        )

    log_text = caplog.text
    assert "api_request_shape" in log_text
    assert "provider=codex_responses" in log_text
    assert "api_mode=codex_responses" in log_text
    assert "tool_count=0" in log_text
    assert "has_tools=False" in log_text
    assert "has_tool_choice=False" in log_text
    assert "has_parallel_tool_calls=False" in log_text
    # No tool names, schemas, or secrets in the log
    assert "write_file" not in log_text
    assert "parameters" not in log_text
    assert "offline" not in log_text  # api_key should not appear


def test_api_request_shape_log_with_tools(grok, caplog):
    """api_request_shape log with tools present shows counts/bools, not schema details."""
    caplog.set_level(logging.INFO, logger="agent.codex_adapter")

    def respond(request):
        body = json.loads(request.content)
        assert body["tools"] == [TOOL]
        assert body["tool_choice"] == "auto"
        assert body["parallel_tool_calls"] is True
        return httpx.Response(
            200,
            headers={"content-type": "text/event-stream"},
            content=b'data: {"type":"response.completed","response":{"id":"r","output":[]}}\n\n',
        )

    with OpenAI(
        api_key="offline", base_url="https://api.x.ai/v1", max_retries=0, http_client=httpx.Client(transport=httpx.MockTransport(respond))
    ) as client:
        grok.agent._run_codex_stream(
            {
                "model": "grok-4.5",
                "instructions": "hi",
                "input": [{"role": "user", "content": "hello"}],
                "tools": [TOOL],
                "tool_choice": "auto",
                "parallel_tool_calls": True,
                "store": False,
            },
            client=client,
        )

    log_text = caplog.text
    assert "api_request_shape" in log_text
    assert "tool_count=1" in log_text
    assert "has_tools=True" in log_text
    assert "has_tool_choice=True" in log_text
    assert "has_parallel_tool_calls=True" in log_text
    # No tool names or schema details in the log
    assert "write_file" not in log_text
    assert "parameters" not in log_text


# ── preflight_codex_api_kwargs direct tests ──────────────────────────────


def test_preflight_strips_tool_keys_when_no_tools():
    """preflight strips tool_choice/parallel_tool_calls when tools is missing/empty."""
    base = {
        "model": "grok-4.5",
        "instructions": "hi",
        "input": [{"role": "user", "content": "hello"}],
    }

    # tools missing + tool_choice set → stripped
    out = preflight_codex_api_kwargs({**base, "tool_choice": "auto", "parallel_tool_calls": True})
    assert "tools" not in out
    assert "tool_choice" not in out
    assert "parallel_tool_calls" not in out

    # tools=[] + tool_choice=none (P0.11 regression) → all stripped
    out = preflight_codex_api_kwargs({**base, "tools": [], "tool_choice": "none", "parallel_tool_calls": False})
    assert "tools" not in out
    assert "tool_choice" not in out
    assert "parallel_tool_calls" not in out


def test_preflight_keeps_tool_keys_with_tools():
    """preflight keeps/fills tool keys when tools is non-empty."""
    base = {
        "model": "grok-4.5",
        "instructions": "hi",
        "input": [{"role": "user", "content": "hello"}],
    }

    # Non-empty tools + no tool_choice → auto filled
    out = preflight_codex_api_kwargs({**base, "tools": [TOOL]})
    assert out["tool_choice"] == "auto"
    assert out["parallel_tool_calls"] is True
    assert out["tools"] == [NORMALIZED_TOOL]

    # Non-empty tools + explicit tool_choice=required → preserved
    out = preflight_codex_api_kwargs({**base, "tools": [TOOL], "tool_choice": "required", "parallel_tool_calls": False})
    assert out["tool_choice"] == "required"
    assert out["parallel_tool_calls"] is False
    assert out["tools"] == [NORMALIZED_TOOL]


# ── _run_codex_stream with exact P0.11 payload ──────────────────────────


def test_stream_p011_regression_none_with_empty_tools(grok):
    """Exact P0.11 payload: tools=[], tool_choice=none, parallel_tool_calls=false → all stripped."""
    sent = []

    def respond(request):
        sent.append(json.loads(request.content))
        return httpx.Response(
            200,
            headers={"content-type": "text/event-stream"},
            content=b'data: {"type":"response.completed","response":{"id":"r","output":[]}}\n\n',
        )

    payload = {
        "model": "grok-4.5",
        "instructions": "hi",
        "input": [{"role": "user", "content": "hello"}],
        "store": False,
        "tools": [],
        "tool_choice": "none",
        "parallel_tool_calls": False,
    }
    with OpenAI(
        api_key="offline", base_url="https://api.x.ai/v1", max_retries=0, http_client=httpx.Client(transport=httpx.MockTransport(respond))
    ) as client:
        grok.agent._run_codex_stream(payload, client=client)

    (body,) = sent
    assert "tools" not in body
    assert "tool_choice" not in body
    assert "parallel_tool_calls" not in body


# ── Parametrized normalize combinations ──────────────────────────────────


@pytest.mark.parametrize(
    "tools,tool_choice,parallel,expected_tools,expected_choice,expected_parallel",
    [
        (None, None, None, None, None, None),
        ([], None, None, None, None, None),
        ([], "none", False, None, None, None),
        ([], "auto", True, None, None, None),
        ([TOOL], None, None, [TOOL], "auto", True),
        ([TOOL], "required", False, [TOOL], "required", False),
        ([TOOL], "auto", True, [TOOL], "auto", True),
    ],
)
def test_normalize_all_combinations(tools, tool_choice, parallel, expected_tools, expected_choice, expected_parallel):
    """All combinations of tools/tool_choice/parallel_tool_calls through normalize."""
    kwargs = {"model": "grok-4.5", "instructions": "hi", "input": []}
    if tools is not None:
        kwargs["tools"] = tools
    if tool_choice is not None:
        kwargs["tool_choice"] = tool_choice
    if parallel is not None:
        kwargs["parallel_tool_calls"] = parallel

    out = normalize_responses_tool_payload(dict(kwargs))

    if expected_tools is None:
        assert "tools" not in out
        assert "tool_choice" not in out
        assert "parallel_tool_calls" not in out
    else:
        assert out["tools"] == expected_tools
        assert out["tool_choice"] == expected_choice
        assert out["parallel_tool_calls"] == expected_parallel
