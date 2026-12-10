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


