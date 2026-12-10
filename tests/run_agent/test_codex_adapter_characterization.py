"""Characterization tests for Codex tool conversion and call identity (Phase 1.0)."""

import re

from run_agent import AIAgent


def _make_bare_agent(tools=None):
    agent = AIAgent.__new__(AIAgent)
    agent.tools = tools or []
    return agent


class TestResponsesToolsCharacterization:
    def test_uses_self_tools_when_argument_is_none(self):
        tools = [
            {
                "type": "function",
                "function": {
                    "name": "read_file",
                    "description": "Read a file",
                    "parameters": {"type": "object", "properties": {"path": {"type": "string"}}},
                },
            }
        ]
        agent = _make_bare_agent(tools=tools)
        assert agent._responses_tools() == [
            {
                "type": "function",
                "name": "read_file",
                "description": "Read a file",
                "strict": False,
                "parameters": {"type": "object", "properties": {"path": {"type": "string"}}},
            }
        ]

    def test_explicit_tools_overrides_self_tools_and_preserves_order(self):
        agent = _make_bare_agent(
            tools=[{"type": "function", "function": {"name": "ignored_tool"}}]
        )
        explicit = [
            {"type": "function", "function": {"name": "first"}},
            {"type": "function", "function": {"name": "second", "description": "Second tool"}},
        ]
        result = agent._responses_tools(explicit)
        assert [t["name"] for t in result] == ["first", "second"]
        assert result[0] == {
            "type": "function",
            "name": "first",
            "description": "",
            "strict": False,
            "parameters": {"type": "object", "properties": {}},
        }
        assert result[1]["description"] == "Second tool"

    def test_returns_none_for_empty_or_all_invalid_tools(self):
        agent = _make_bare_agent(tools=[])
        assert agent._responses_tools() is None
        assert agent._responses_tools([]) is None
        assert (
            agent._responses_tools(
                [
                    "not-a-dict",
                    {"type": "function", "function": {}},
                    {"type": "function", "function": {"name": "   "}},
                    {"type": "function", "function": {"name": 123}},
                ]
            )
            is None
        )


class TestDeterministicCallIdCharacterization:
    def test_deterministic_format_and_sensitivity(self):
        cid1 = AIAgent._deterministic_call_id("terminal", '{"cmd": "ls"}', 0)
        cid2 = AIAgent._deterministic_call_id("terminal", '{"cmd": "ls"}', 0)
        cid_diff_idx = AIAgent._deterministic_call_id("terminal", '{"cmd": "ls"}', 1)
        cid_diff_args = AIAgent._deterministic_call_id("terminal", '{"cmd": "pwd"}', 0)
        cid_diff_name = AIAgent._deterministic_call_id("read_file", '{"cmd": "ls"}', 0)

        assert cid1 == cid2
        assert re.fullmatch(r"call_[0-9a-f]{12}", cid1)
        assert len({cid1, cid_diff_idx, cid_diff_args, cid_diff_name}) == 4

    def test_handles_surrogates_without_raising(self):
        cid = AIAgent._deterministic_call_id("tool", "\ud800bad", 2)
        assert re.fullmatch(r"call_[0-9a-f]{12}", cid)


class TestSplitResponsesToolIdCharacterization:
    def test_none_non_string_and_blank(self):
        assert AIAgent._split_responses_tool_id(None) == (None, None)
        assert AIAgent._split_responses_tool_id(123) == (None, None)
        assert AIAgent._split_responses_tool_id("") == (None, None)
        assert AIAgent._split_responses_tool_id("   ") == (None, None)

    def test_pipe_delimited_variants(self):
        assert AIAgent._split_responses_tool_id("call_1|fc_1") == ("call_1", "fc_1")
        assert AIAgent._split_responses_tool_id(" call_1 | fc_1 ") == ("call_1", "fc_1")
        assert AIAgent._split_responses_tool_id("|fc_1") == (None, "fc_1")
        assert AIAgent._split_responses_tool_id("call_1|") == ("call_1", None)
        assert AIAgent._split_responses_tool_id("|") == (None, None)

    def test_single_id_variants(self):
        assert AIAgent._split_responses_tool_id("fc_abc") == (None, "fc_abc")
        assert AIAgent._split_responses_tool_id("call_abc") == ("call_abc", None)
        assert AIAgent._split_responses_tool_id("custom_id") == ("custom_id", None)


class TestDeriveResponsesFunctionCallIdCharacterization:
    def test_prefers_fc_response_item_id(self):
        agent = _make_bare_agent()
        assert agent._derive_responses_function_call_id("call_123", " fc_existing ") == "fc_existing"

    def test_uses_fc_call_id_or_converts_call_prefix(self):
        agent = _make_bare_agent()
        assert agent._derive_responses_function_call_id("fc_direct") == "fc_direct"
        assert agent._derive_responses_function_call_id("call_abc123") == "fc_abc123"
        assert agent._derive_responses_function_call_id("call_abc123", "non_fc_id") == "fc_abc123"

    def test_sanitizes_and_truncates_non_prefixed_ids(self):
        agent = _make_bare_agent()
        assert agent._derive_responses_function_call_id("id!@#with$chars") == "fc_idwithchars"
        long_id = "x" * 60
        derived = agent._derive_responses_function_call_id(long_id)
        assert derived == "fc_" + ("x" * 48)

    def test_empty_inputs_fall_back_to_sha1_fc_id(self):
        agent = _make_bare_agent()
        # Non-empty response_item_id used as deterministic seed when call_id sanitizes to empty
        d1 = agent._derive_responses_function_call_id("!!!", "seed_1")
        d2 = agent._derive_responses_function_call_id("!!!", "seed_1")
        assert d1 == d2
        assert re.fullmatch(r"fc_[0-9a-f]{24}", d1)

        # Completely empty inputs still produce valid fc_<24 hex>
        d_empty = agent._derive_responses_function_call_id("", None)
        assert re.fullmatch(r"fc_[0-9a-f]{24}", d_empty)


class TestCodexAdapterExtractionParity:
    def test_extracted_functions_match_aiagent_delegates(self):
        from agent.codex_adapter import (
            derive_responses_function_call_id,
            deterministic_call_id,
            responses_tools,
            split_responses_tool_id,
        )

        tools = [
            {"type": "function", "function": {"name": "a", "description": "A"}},
            {"type": "function", "function": {"name": " "}},
            {"type": "function", "function": {"name": "b", "parameters": {"type": "object"}}},
        ]
        agent = _make_bare_agent(tools=tools)

        assert responses_tools(tools) == agent._responses_tools()
        assert responses_tools(None) is None
        assert deterministic_call_id("fn", '{"x": 1}', 3) == AIAgent._deterministic_call_id("fn", '{"x": 1}', 3)
        assert split_responses_tool_id("call_1|fc_2") == AIAgent._split_responses_tool_id("call_1|fc_2")
        assert derive_responses_function_call_id("call_9", None) == agent._derive_responses_function_call_id("call_9", None)

    def test_codex_adapter_has_no_run_agent_import(self):
        import sys
        import agent.codex_adapter as mod

        assert "run_agent" not in mod.__dict__
        assert mod.__name__ in sys.modules


class TestResponseTextExtractionCharacterization:
    def test_extract_responses_message_text_preserves_order_and_ignores_malformed(self):
        from types import SimpleNamespace
        from agent.codex_adapter import extract_responses_message_text

        agent = _make_bare_agent()
        item = SimpleNamespace(
            content=[
                SimpleNamespace(type="output_text", text="  Hello "),
                SimpleNamespace(type="refusal", text="skip"),
                SimpleNamespace(type="text", text="world  "),
                SimpleNamespace(type="output_text", text=123),
                SimpleNamespace(type="output_text", text=""),
            ]
        )
        assert agent._extract_responses_message_text(item) == "Hello world"
        assert extract_responses_message_text(item) == "Hello world"
        assert agent._extract_responses_message_text(SimpleNamespace(content=None)) == ""
        assert agent._extract_responses_message_text(object()) == ""

    def test_extract_responses_reasoning_text_summary_and_fallback(self):
        from types import SimpleNamespace
        from agent.codex_adapter import extract_responses_reasoning_text

        agent = _make_bare_agent()
        summary_item = SimpleNamespace(
            summary=[SimpleNamespace(text=" step 1 "), SimpleNamespace(text=None), SimpleNamespace(text="step 2")],
            text="fallback text",
        )
        assert agent._extract_responses_reasoning_text(summary_item) == "step 1 \nstep 2"
        assert extract_responses_reasoning_text(summary_item) == "step 1 \nstep 2"

        fallback_item = SimpleNamespace(summary=[], text="  only text  ")
        assert agent._extract_responses_reasoning_text(fallback_item) == "only text"

        empty_item = SimpleNamespace(summary=None, text=42)
        assert agent._extract_responses_reasoning_text(empty_item) == ""


class TestChatMessagesToResponsesInputCharacterization:
    def test_ordering_system_skip_and_malformed_messages(self):
        agent = _make_bare_agent()
        messages = [
            "not-a-dict",
            {"role": "system", "content": "sys"},
            {"role": "user", "content": None},
            {"role": "user", "content": 123},
            {"role": "unknown", "content": "ignored"},
            {
                "role": "assistant",
                "content": "  ",
                "tool_calls": [
                    "bad-tc",
                    {"function": {"name": " "}},
                    {"id": "fc_from_item", "function": {"name": "t1", "arguments": {"a": 1}}},
                    {"function": {"name": "t2", "arguments": ""}},
                ],
            },
            {"role": "tool", "tool_call_id": None, "content": "orphan"},
            {"role": "tool", "tool_call_id": "fc_only_raw", "content": None},
        ]

        items = agent._chat_messages_to_responses_input(messages)
        expected_t2_id = AIAgent._deterministic_call_id("t2", "", 3)
        assert items == [
            {"role": "user", "content": ""},
            {"role": "user", "content": "123"},
            {
                "type": "function_call",
                "call_id": "call_from_item",
                "name": "t1",
                "arguments": '{"a": 1}',
            },
            {
                "type": "function_call",
                "call_id": expected_t2_id,
                "name": "t2",
                "arguments": "{}",
            },
            {
                "type": "function_call_output",
                "call_id": "fc_only_raw",
                "output": "",
            },
        ]

    def test_preserves_polymorphic_id_helper_dispatch(self, monkeypatch):
        agent = _make_bare_agent()
        monkeypatch.setattr(agent, "_split_responses_tool_id", lambda raw: ("split_call", None))
        monkeypatch.setattr(agent, "_deterministic_call_id", lambda fn, args, idx: f"custom_{fn}_{idx}")

        items = agent._chat_messages_to_responses_input(
            [
                {
                    "role": "assistant",
                    "content": "",
                    "tool_calls": [
                        {"id": "raw_1", "function": {"name": "alpha", "arguments": "{}"}},
                    ],
                },
                {"role": "tool", "tool_call_id": "raw_1", "content": "ok"},
            ]
        )
        assert items[0]["call_id"] == "split_call"
        assert items[1]["call_id"] == "split_call"

        monkeypatch.setattr(agent, "_split_responses_tool_id", lambda raw: (None, None))
        items2 = agent._chat_messages_to_responses_input(
            [
                {
                    "role": "assistant",
                    "content": "",
                    "tool_calls": [
                        {"id": "raw_2", "function": {"name": "beta", "arguments": "{}"}},
                    ],
                }
            ]
        )
        assert items2[0]["call_id"] == "custom_beta_0"


class TestNormalizeCodexResponseCharacterization:
    def test_empty_output_raises_and_output_text_synthesizes_in_place(self):
        from types import SimpleNamespace
        import pytest

        agent = _make_bare_agent()
        with pytest.raises(RuntimeError, match="no output items"):
            agent._normalize_codex_response(SimpleNamespace(output=[], output_text="   "))

        resp = SimpleNamespace(output=[], output_text="  hello world  ", status="completed")
        msg, finish = agent._normalize_codex_response(resp)
        assert finish == "stop"
        assert msg.content == "hello world"
        assert len(resp.output) == 1
        assert resp.output[0].type == "message"

    def test_failed_and_cancelled_statuses_raise_runtime_error(self):
        from types import SimpleNamespace
        import pytest

        agent = _make_bare_agent()
        item = SimpleNamespace(type="message", content=[SimpleNamespace(type="output_text", text="x")])

        with pytest.raises(RuntimeError, match="boom"):
            agent._normalize_codex_response(SimpleNamespace(output=[item], status="failed", error={"message": "boom"}))

        with pytest.raises(RuntimeError, match="cancelled"):
            agent._normalize_codex_response(SimpleNamespace(output=[item], status="cancelled", error=None))

    def test_tool_calls_custom_tool_call_and_incomplete_function_call(self):
        from types import SimpleNamespace

        agent = _make_bare_agent()
        resp = SimpleNamespace(
            status="completed",
            output=[
                SimpleNamespace(type="function_call", status="in_progress", name="skip_me", arguments="{}"),
                SimpleNamespace(
                    type="function_call",
                    status="completed",
                    name="fn1",
                    arguments={"k": "v"},
                    call_id=None,
                    id="fc_item1",
                ),
                SimpleNamespace(
                    type="custom_tool_call",
                    name="fn2",
                    input={"x": 2},
                    call_id="call_custom2",
                    id="raw_2",
                ),
            ],
        )
        msg, finish = agent._normalize_codex_response(resp)
        assert finish == "tool_calls"
        assert len(msg.tool_calls) == 2
        assert msg.tool_calls[0].function.name == "fn1"
        assert msg.tool_calls[0].function.arguments == '{"k": "v"}'
        assert msg.tool_calls[0].response_item_id == "fc_item1"
        assert msg.tool_calls[1].call_id == "call_custom2"
        assert msg.tool_calls[1].response_item_id == "fc_custom2"

    def test_preserves_polymorphic_helper_dispatch(self, monkeypatch):
        from types import SimpleNamespace

        agent = _make_bare_agent()
        monkeypatch.setattr(agent, "_extract_responses_message_text", lambda item: "poly-msg")
        monkeypatch.setattr(agent, "_extract_responses_reasoning_text", lambda item: "poly-reason")
        monkeypatch.setattr(agent, "_split_responses_tool_id", lambda raw: ("poly-call", None))
        monkeypatch.setattr(agent, "_derive_responses_function_call_id", lambda cid, rid: f"fc_poly_{cid}")

        resp = SimpleNamespace(
            status="completed",
            output=[
                SimpleNamespace(type="reasoning", encrypted_content="enc", id="rs_1", summary=[SimpleNamespace(text="s")]),
                SimpleNamespace(type="message", content=[]),
                SimpleNamespace(type="function_call", status="completed", name="t", arguments="{}", call_id=None, id="raw"),
            ],
        )
        msg, finish = agent._normalize_codex_response(resp)
        assert finish == "tool_calls"
        assert msg.content == "poly-msg"
        assert msg.reasoning == "poly-reason"
        assert msg.codex_reasoning_items == [
            {"type": "reasoning", "encrypted_content": "enc", "id": "rs_1", "summary": [{"type": "summary_text", "text": "s"}]}
        ]
        assert msg.tool_calls[0].call_id == "poly-call"
        assert msg.tool_calls[0].response_item_id == "fc_poly_poly-call"


class TestPreflightCodexCharacterization:
    def test_preflight_input_items_normalizes_and_validates(self):
        import pytest

        agent = _make_bare_agent()
        raw = [
            {"type": "function_call", "call_id": " c1 ", "name": " fn ", "arguments": {"x": 1}},
            {"type": "function_call_output", "call_id": " c1 ", "output": None},
            {"type": "reasoning", "encrypted_content": ""},  # skipped
            {"type": "reasoning", "encrypted_content": "enc1", "id": "rs1"},
            {"role": "user", "content": None},
            {"role": "assistant", "content": 42},
        ]
        normalized = agent._preflight_codex_input_items(raw)
        assert normalized == [
            {"type": "function_call", "call_id": "c1", "name": "fn", "arguments": '{"x": 1}'},
            {"type": "function_call_output", "call_id": "c1", "output": ""},
            {"type": "reasoning", "encrypted_content": "enc1", "id": "rs1", "summary": []},
            {"role": "user", "content": ""},
            {"role": "assistant", "content": "42"},
        ]
        # Original input list items are not mutated
        assert raw[0]["call_id"] == " c1 "

        with pytest.raises(ValueError, match="must be a list"):
            agent._preflight_codex_input_items("bad")
        with pytest.raises(ValueError, match="missing call_id"):
            agent._preflight_codex_input_items([{"type": "function_call", "name": "fn"}])
        with pytest.raises(ValueError, match="unsupported item shape"):
            agent._preflight_codex_input_items([{"type": "other", "role": "system"}])

    def test_preflight_api_kwargs_defaults_stream_and_polymorphic_dispatch(self, monkeypatch):
        import pytest
        from run_agent import DEFAULT_AGENT_IDENTITY

        agent = _make_bare_agent()
        out = agent._preflight_codex_api_kwargs(
            {
                "model": " gpt-5.3-codex ",
                "instructions": "   ",
                "input": [{"role": "user", "content": "hi"}],
                "tools": [{"type": "function", "name": " t ", "parameters": {}, "description": None, "strict": 1}],
                "max_output_tokens": 100.9,
                "temperature": 0,
                "stream": True,
            },
            allow_stream=True,
        )
        assert out["model"] == "gpt-5.3-codex"
        assert out["instructions"] == DEFAULT_AGENT_IDENTITY
        assert out["tools"] == [
            {"type": "function", "name": "t", "description": "", "strict": True, "parameters": {}}
        ]
        assert out["max_output_tokens"] == 100
        assert out["temperature"] == 0.0
        assert out["stream"] is True

        with pytest.raises(ValueError, match="stream flag is only allowed"):
            agent._preflight_codex_api_kwargs(
                {"model": "m", "instructions": "i", "input": [], "stream": True},
                allow_stream=False,
            )

        monkeypatch.setattr(agent, "_preflight_codex_input_items", lambda raw: [{"role": "user", "content": "poly"}])
        out2 = agent._preflight_codex_api_kwargs({"model": "m", "instructions": "i", "input": []})
        assert out2["input"] == [{"role": "user", "content": "poly"}]


class TestCodexStreamBackfillCharacterization:
    def test_is_codex_none_output_parser_error_classification(self):
        assert AIAgent._is_codex_none_output_parser_error(TypeError("'NoneType' object is not iterable")) is True
        assert AIAgent._is_codex_none_output_parser_error(TypeError("other type error")) is False
        assert AIAgent._is_codex_none_output_parser_error(RuntimeError("'NoneType' object is not iterable")) is False

    def test_backfill_preserves_response_identity_and_handles_missing_output(self):
        from types import SimpleNamespace

        agent = _make_bare_agent()
        agent.provider = "openai-codex"
        agent.base_url = "https://chatgpt.com/backend-api/codex"
        agent.model = "gpt-5.3-codex"

        # None response creates a new SimpleNamespace
        created = agent._backfill_codex_stream_response(
            None, [], ["hello ", "world"], has_tool_calls=False, source="test"
        )
        assert created.output_text == "hello world"
        assert created.output[0].content[0].text == "hello world"

        # Existing response with output=None is mutated in-place
        existing = SimpleNamespace(status="completed", output=None)
        collected_item = SimpleNamespace(type="message", content=[])
        returned = agent._backfill_codex_stream_response(
            existing, [collected_item], ["ignored"], has_tool_calls=True, source="test"
        )
        assert returned is existing
        assert existing.output == [collected_item]

        # When has_tool_calls=True and no collected items, text deltas are NOT synthesized
        empty_tc = SimpleNamespace(status="completed", output=[])
        agent._backfill_codex_stream_response(
            empty_tc, [], ["commentary"], has_tool_calls=True, source="test"
        )
        assert empty_tc.output == []

