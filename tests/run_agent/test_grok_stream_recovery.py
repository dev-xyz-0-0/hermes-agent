"""Offline xAI Responses integration with a virtual monotonic clock."""

from contextlib import nullcontext
from types import SimpleNamespace as NS
from unittest.mock import Mock

import pytest

import run_agent


@pytest.fixture
def grok(monkeypatch):
    monkeypatch.setattr("agent.model_metadata.fetch_model_metadata", lambda *a, **kw: {})
    for scope in ("", "XAI_"):
        for key in ("FIRST", "STALE", "READ", "TOTAL", "RECOVERY"):
            monkeypatch.delenv(f"HERMES_{scope}STREAM_{key}_TIMEOUT", raising=False)
    agent = run_agent.AIAgent(
        model="grok-4.5",
        provider="xai-oauth",
        api_mode="codex_responses",
        api_key="offline",
        base_url="https://api.x.ai/v1",
        quiet_mode=True,
        skip_context_files=True,
        skip_memory=True,
    )
    clock = NS(now=1000)
    monkeypatch.setattr(run_agent, "time", Mock(wraps=run_agent.time, monotonic=lambda: clock.now))
    requests = []
    scripts = []
    clients = []

    def client(**options):
        clients.append(options)

        def create(**kwargs):
            requests.append(kwargs)
            return scripts.pop(0)()

        return NS(responses=NS(create=create, stream=lambda **kw: nullcontext(create(**kw))))

    monkeypatch.setattr(agent, "_create_request_openai_client", client)
    monkeypatch.setattr(agent, "_close_request_openai_client", lambda *a, **kw: None)
    return NS(agent=agent, clock=clock, requests=requests, scripts=scripts, clients=clients)


def completed(text="Done.", output=None):
    return NS(
        type="response.completed",
        response=NS(
            status="completed",
            output=output or [],
            output_text=text,
            usage=None,
        ),
    )


def test_incident_pause(grok):
    def incident():
        grok.clock.now += 6
        yield NS(type="response.reasoning.delta", delta="thinking")
        grok.clock.now += 129
        yield NS(type="response.output_text.delta", delta="Done.")
        yield completed()

    grok.scripts.append(incident)
    grok.agent._model_input_estimate = 97506
    response = grok.agent._interruptible_streaming_api_call(dict(model="grok-4.5", instructions="test", input=[], store=False))
    assert response.output_text == "Done."
    assert len(grok.requests) == 1


@pytest.mark.parametrize("provider", ["xai", "xai-oauth"])
def test_policy_and_precedence(grok, provider, monkeypatch, caplog):
    from agent.streaming import stream_timeouts

    assert stream_timeouts(provider) == (180, 300, 300, 900, 1200)
    assert stream_timeouts("openai-codex") == (120, 90, 60, 300, 600)
    keys = ("FIRST", "STALE", "READ", "TOTAL", "RECOVERY")
    for n, key in enumerate(keys, 1):
        monkeypatch.setenv(f"HERMES_STREAM_{key}_TIMEOUT", str(n))
    assert stream_timeouts(provider) == (1, 2, 3, 4, 5)
    for n, key in enumerate(keys, 10):
        monkeypatch.setenv(f"HERMES_XAI_STREAM_{key}_TIMEOUT", str(n))
    assert stream_timeouts(provider) == (10, 11, 12, 13, 14)
    assert stream_timeouts("openai-codex") == (1, 2, 3, 4, 5)
    grok.agent.provider = provider
    grok.scripts.append(lambda: iter([completed()]))
    assert grok.agent.run_conversation("hello")["final_response"] == "Done."
    assert grok.requests[0]["timeout"].read == 12
    for key, value in zip(keys, ("0", "-1", "inf", "nan", "bad"), strict=True):
        monkeypatch.setenv(f"HERMES_XAI_STREAM_{key}_TIMEOUT", value)
    monkeypatch.setenv("HERMES_STREAM_FIRST_TIMEOUT", "")
    assert stream_timeouts(provider) == (180, 2, 3, 4, 5)
    assert "Ignoring invalid HERMES_XAI_STREAM_FIRST_TIMEOUT" in caplog.text


def test_text_only_recovery_no_retrieval(grok, caplog):
    waits = []

    def first():
        waits.append(grok.agent._model_wait)
        yield NS(type="response.created", response=NS(id="resp_1"))
        yield NS(type="response.reasoning.delta", delta="start")
        grok.clock.now += 301
        yield NS(type="response.output_text.delta", delta="late")

    def second():
        waits.append(grok.agent._model_wait)
        yield NS(type="response.reasoning.delta", delta="start")
        yield NS(type="response.output_text.delta", delta="Done.")
        yield completed()

    caplog.set_level("INFO", logger="run_agent")
    grok.scripts.extend([first, second])
    reasoning = []
    grok.agent.reasoning_callback = reasoning.append
    visible = []
    grok.agent.stream_delta_callback = visible.append
    result = grok.agent.run_conversation("hello")
    assert result["final_response"] == "Done."
    assert visible == ["Done."]
    assert reasoning == ["start"]
    assert len(grok.requests) == 2
    assert all(r["store"] is False and r["stream"] is True for r in grok.requests)
    assert grok.requests[0]["input"] == grok.requests[1]["input"]
    assert [c["max_retries"] for c in grok.clients] == [0, 0]
    assert waits[0]["response_id"] == "resp_1"
    assert waits[0]["request_id"] is None
    assert waits[1]["response_id"] is None
    assert waits[1]["attempt"] == 2
    assert "response_id=resp_1" in caplog.text
    assert "last_event=response.reasoning.delta" in caplog.text
    assert "timeout_owner=watchdog" in caplog.text
    assert "model_recovery provider=xai-oauth outcome=completed" in caplog.text


@pytest.mark.parametrize("repeat", [None, "function_call", "custom_tool_call"])
def test_committed_tool_not_replayed(grok, monkeypatch, repeat):
    calls = []

    def tool(kind="function_call"):
        yield completed("", [NS(type=kind, call_id="call_1", id="fc_1", status="completed", name="write_file", arguments="{}")])

    def execute(message, messages, *args):
        calls.append(message.tool_calls[0].id)
        messages.append({"role": "tool", "tool_call_id": "call_1", "content": "saved result"})

    def stalled():
        grok.clock.now += 181
        yield completed()

    monkeypatch.setattr(grok.agent, "_execute_tool_calls", execute)
    grok.scripts.extend([tool, stalled, lambda: tool(repeat) if repeat else iter([completed()])])
    result = grok.agent.run_conversation("write once")
    assert calls == ["call_1"]
    assert len(grok.requests) == 3
    assert grok.requests[1]["input"] == grok.requests[2]["input"]
    assert any(item.get("output") == "saved result" for item in grok.requests[2]["input"])
    assert "tool_choice" not in grok.requests[2]
    assert "tools" not in grok.requests[2]
    assert "parallel_tool_calls" not in grok.requests[2]
    if repeat:
        assert result["original_failure"] == "model_timeout"
        assert result["recovery_failure"] == result["terminal_error"] == "unknown"
        assert "invalid response" in result["final_response"]
    else:
        assert result["final_response"] == "Done."


@pytest.mark.parametrize(
    "scenario,reason",
    [
        ("first", "first response deadline"),
        ("idle", "stream idle deadline"),
        ("total", "attempt deadline"),
    ],
)
def test_deadlines(grok, scenario, reason, caplog):
    def stalled():
        if scenario == "first":
            grok.clock.now += 180
        elif scenario == "idle":
            for delta in ("a", "b", "", "b", "  ", "a"):
                yield NS(type="response.reasoning.delta", delta=delta)
                grok.clock.now += 61
        else:
            for i in range(5):
                yield NS(type="response.reasoning.delta", delta=str(i))
                grok.clock.now += 180
        yield completed()

    grok.scripts.extend([stalled, stalled])
    result = grok.agent.run_conversation("hello")
    assert result["original_failure"] == "model_timeout"
    assert result["recovery_failure"] == result["terminal_error"] == "timeout"
    assert len(grok.requests) == 2
    assert reason in caplog.text
    if scenario == "total":
        # 900s spent on the first response leaves only 300s on the second.
        assert "recovery deadline" in result["final_response"]


def test_partial_never_replayed(grok):
    def partial():
        yield NS(type="response.output_text.delta", delta="Only once")
        grok.clock.now += 300
        yield NS(type="response.output_text.delta", delta="Too late")

    visible = []
    grok.agent.stream_delta_callback = visible.append
    grok.scripts.append(partial)
    result = grok.agent.run_conversation("hello")
    assert result["terminal_error"] == "model_timeout"
    assert visible == ["Only once"]
    assert result["messages"][-1]["content"] == "Only once"
    assert len(grok.requests) == 1


def test_real_sdk_sse_and_request_ids(grok, monkeypatch):
    import json

    import httpx
    from openai import OpenAI

    requests = []

    def send(request):
        requests.append(request)
        events = [
            {"type": "response.created", "response": {"id": "resp_42"}},
            {"type": "response.reasoning.delta", "delta": "thinking"},
            {"type": "response.output_text.delta", "delta": "Done."},
            {"type": "response.completed", "response": {"id": "resp_42", "output": []}},
        ]
        return httpx.Response(
            200,
            headers={"x-request-id": "http_1", "content-type": "text/event-stream"},
            content="".join(f"data: {json.dumps(event)}\n\n" for event in events).encode(),
        )

    client = OpenAI(
        api_key="offline",
        base_url="https://api.x.ai/v1",
        max_retries=0,
        http_client=httpx.Client(transport=httpx.MockTransport(send)),
    )
    monkeypatch.setattr(grok.agent, "_create_request_openai_client", lambda **kw: client)
    with client:
        response = grok.agent._interruptible_streaming_api_call(dict(model="grok-4.5", instructions="test", input=[], store=False))
    assert response.output_text == "Done."
    assert len(requests) == 1
    assert requests[0].extensions["timeout"]["read"] == 300
    assert json.loads(requests[0].content)["store"] is False
    assert grok.agent._model_wait["request_id"] == "http_1"
    assert grok.agent._model_wait["response_id"] == "resp_42"


def test_worker_still_blocked_at_cancellation(grok):
    import threading

    release = threading.Event()
    closed = threading.Event()
    visible = []
    reasoning = []
    waits = []

    def blocked():
        try:
            waits.append(grok.agent._model_wait)
            yield NS(type="response.created", response=NS(id="resp_cancelled"))
            grok.clock.now += 181
            release.wait(5)
            yield NS(type="response.reasoning.delta", delta="late reasoning")
            yield NS(type="response.output_text.delta", delta="late output")
        finally:
            closed.set()

    def recovered():
        release.set()
        assert closed.wait(2)
        yield NS(type="response.output_text.delta", delta="Done.")
        yield completed()

    grok.scripts.extend([blocked, recovered])
    grok.agent.stream_delta_callback = visible.append
    grok.agent.reasoning_callback = reasoning.append
    try:
        result = grok.agent.run_conversation("hello")
    finally:
        release.set()
    assert result["final_response"] == "Done."
    assert waits[0]["response_id"] == "resp_cancelled"
    assert visible == ["Done."]
    assert reasoning == []


@pytest.mark.parametrize("failure", ["transport", "disconnect", "protocol"])
def test_recovery_budget_and_no_hidden_retries(grok, failure, monkeypatch):
    import httpx

    def fail():
        grok.clock.now += 10
        if failure == "transport":
            raise httpx.ReadTimeout("read")
        if failure == "protocol":
            raise httpx.RemoteProtocolError("disconnected")
        return iter([])

    monkeypatch.setenv("HERMES_XAI_STREAM_RECOVERY_TIMEOUT", "15")
    grok.scripts.extend([fail, fail])
    result = grok.agent.run_conversation("hello")
    assert "recovery deadline" in result["final_response"]
    assert result["original_failure"] == "model_timeout"
    assert result["recovery_failure"] == result["terminal_error"] == "timeout"
    assert len(grok.requests) == 2
    assert all(client["max_retries"] == 0 for client in grok.clients)


def test_no_request_after_overall_deadline(grok, monkeypatch):
    def expired():
        grok.clock.now += 3
        yield completed()

    monkeypatch.setenv("HERMES_XAI_STREAM_RECOVERY_TIMEOUT", "3")
    grok.scripts.append(expired)
    result = grok.agent.run_conversation("hello")
    assert "recovery deadline" in result["final_response"]
    assert len(grok.requests) == 1
    with pytest.raises(run_agent.ModelStreamTimeout, match="recovery deadline"):
        grok.agent._run_stream_attempt({}, recovery_deadline=grok.clock.now, attempt=2)
    assert len(grok.clients) == 1


def test_unrecorded_tool_effect_prevents_replay(grok, monkeypatch):
    calls = []

    def tool():
        yield completed("", [NS(type="function_call", call_id="call_1", id="fc_1", status="completed", name="write_file", arguments="{}")])

    def stalled():
        grok.clock.now += 181
        yield completed()

    monkeypatch.setattr(grok.agent, "_execute_tool_calls", lambda *args: calls.append("write"))
    grok.scripts.extend([tool, stalled])
    result = grok.agent.run_conversation("write once")
    assert calls == ["write"]
    assert result["terminal_error"] == "model_timeout"
    assert len(grok.requests) == 2


@pytest.mark.parametrize("status", ["completed", "failed", "incomplete"])
def test_terminal_status_and_created_id(grok, status):
    def stream():
        yield NS(type="response.created", response=NS(id="resp_initial"))
        yield NS(type="response.output_text.delta", delta="text")
        yield NS(type=f"response.{status}", response=NS(output=[]))

    grok.scripts.append(stream)
    response = grok.agent._interruptible_streaming_api_call(dict(model="grok-4.5", instructions="test", input=[], store=False))
    assert response.status == status
    assert response.id == "resp_initial"
    assert response.output_text == "text"
