"""Trajectory saving utilities and static helpers.

_convert_to_trajectory_format stays as an AIAgent method (batch_runner.py
calls agent._convert_to_trajectory_format). Only the static helpers and
the file-write logic live here.
"""

import json
import logging
import re
from datetime import datetime
from typing import Any, Callable, Dict, List, Optional

logger = logging.getLogger(__name__)


def convert_scratchpad_to_think(content: str) -> str:
    """Convert <REASONING_SCRATCHPAD> tags to <think> tags."""
    if not content or "<REASONING_SCRATCHPAD>" not in content:
        return content
    return content.replace("<REASONING_SCRATCHPAD>", "<think>").replace("</REASONING_SCRATCHPAD>", "</think>")


def has_incomplete_scratchpad(content: str) -> bool:
    """Check if content has an opening <REASONING_SCRATCHPAD> without a closing tag."""
    if not content:
        return False
    return "<REASONING_SCRATCHPAD>" in content and "</REASONING_SCRATCHPAD>" not in content


def save_trajectory(trajectory: List[Dict[str, Any]], model: str,
                    completed: bool, filename: str = None):
    """Append a trajectory entry to a JSONL file.

    Args:
        trajectory: The ShareGPT-format conversation list.
        model: Model name for metadata.
        completed: Whether the conversation completed successfully.
        filename: Override output filename. Defaults to trajectory_samples.jsonl
                  or failed_trajectories.jsonl based on ``completed``.
    """
    if filename is None:
        filename = "trajectory_samples.jsonl" if completed else "failed_trajectories.jsonl"

    entry = {
        "conversations": trajectory,
        "timestamp": datetime.now().isoformat(),
        "model": model,
        "completed": completed,
    }

    try:
        with open(filename, "a", encoding="utf-8") as f:
            f.write(json.dumps(entry, ensure_ascii=False) + "\n")
        logger.info("Trajectory saved to %s", filename)
    except Exception as e:
        logger.warning("Failed to save trajectory: %s", e)


def clean_session_content(content: str) -> str:
    """Convert REASONING_SCRATCHPAD to think tags and clean up whitespace."""
    if not content:
        return content
    content = convert_scratchpad_to_think(content)
    content = re.sub(r"\n+(<think>)", r"\n\1", content)
    content = re.sub(r"(</think>)\n+", r"\1\n", content)
    return content.strip()


def get_messages_up_to_last_assistant(messages: List[Dict]) -> List[Dict]:
    """Get messages up to (but not including) the last assistant turn."""
    if not messages:
        return []

    last_assistant_idx = None
    for i in range(len(messages) - 1, -1, -1):
        if messages[i].get("role") == "assistant":
            last_assistant_idx = i
            break

    if last_assistant_idx is None:
        return messages.copy()

    return messages[:last_assistant_idx]


def format_tools_for_system_message(tools: Optional[List[Dict[str, Any]]]) -> str:
    """Format tool definitions for the system message in the trajectory format."""
    if not tools:
        return "[]"

    formatted_tools = []
    for tool in tools:
        func = tool["function"]
        formatted_tool = {
            "name": func["name"],
            "description": func.get("description", ""),
            "parameters": func.get("parameters", {}),
            "required": None,
        }
        formatted_tools.append(formatted_tool)

    return json.dumps(formatted_tools, ensure_ascii=False)


def convert_to_trajectory_format(
    messages: List[Dict[str, Any]],
    user_query: str,
    completed: bool,
    *,
    tools: Optional[List[Dict[str, Any]]] = None,
    format_tools_fn: Optional[Callable[[], str]] = None,
) -> List[Dict[str, Any]]:
    """Convert internal message format to trajectory format for saving."""
    trajectory = []
    tools_str = format_tools_fn() if format_tools_fn is not None else format_tools_for_system_message(tools)

    system_msg = (
        "You are a function calling AI model. You are provided with function signatures within <tools> </tools> XML tags. "
        "You may call one or more functions to assist with the user query. If available tools are not relevant in assisting "
        "with user query, just respond in natural conversational language. Don't make assumptions about what values to plug "
        "into functions. After calling & executing the functions, you will be provided with function results within "
        "<tool_response> </tool_response> XML tags. Here are the available tools:\n"
        f"<tools>\n{tools_str}\n</tools>\n"
        "For each function call return a JSON object, with the following pydantic model json schema for each:\n"
        "{'title': 'FunctionCall', 'type': 'object', 'properties': {'name': {'title': 'Name', 'type': 'string'}, "
        "'arguments': {'title': 'Arguments', 'type': 'object'}}, 'required': ['name', 'arguments']}\n"
        "Each function call should be enclosed within <tool_call> </tool_call> XML tags.\n"
        "Example:\n<tool_call>\n{'name': <function-name>,'arguments': <args-dict>}\n</tool_call>"
    )

    trajectory.append({"from": "system", "value": system_msg})
    trajectory.append({"from": "human", "value": user_query})

    i = 1
    while i < len(messages):
        msg = messages[i]

        if msg["role"] == "assistant":
            if "tool_calls" in msg and msg["tool_calls"]:
                content = ""
                if msg.get("reasoning") and msg["reasoning"].strip():
                    content = f"<think>\n{msg['reasoning']}\n</think>\n"
                if msg.get("content") and msg["content"].strip():
                    content += convert_scratchpad_to_think(msg["content"]) + "\n"

                for tool_call in msg["tool_calls"]:
                    if not tool_call or not isinstance(tool_call, dict):
                        continue
                    try:
                        arguments = (
                            json.loads(tool_call["function"]["arguments"])
                            if isinstance(tool_call["function"]["arguments"], str)
                            else tool_call["function"]["arguments"]
                        )
                    except json.JSONDecodeError:
                        logging.warning(
                            f"Unexpected invalid JSON in trajectory conversion: {tool_call['function']['arguments'][:100]}"
                        )
                        arguments = {}

                    tool_call_json = {
                        "name": tool_call["function"]["name"],
                        "arguments": arguments,
                    }
                    content += f"<tool_call>\n{json.dumps(tool_call_json, ensure_ascii=False)}\n</tool_call>\n"

                if "<think>" not in content:
                    content = "<think>\n</think>\n" + content

                trajectory.append({"from": "gpt", "value": content.rstrip()})

                tool_responses = []
                j = i + 1
                while j < len(messages) and messages[j]["role"] == "tool":
                    tool_msg = messages[j]
                    tool_response = "<tool_response>\n"
                    tool_content = tool_msg["content"]
                    try:
                        if tool_content.strip().startswith(("{", "[")):
                            tool_content = json.loads(tool_content)
                    except (json.JSONDecodeError, AttributeError):
                        pass

                    tool_index = len(tool_responses)
                    tool_name = (
                        msg["tool_calls"][tool_index]["function"]["name"]
                        if tool_index < len(msg["tool_calls"])
                        else "unknown"
                    )
                    tool_response += json.dumps(
                        {
                            "tool_call_id": tool_msg.get("tool_call_id", ""),
                            "name": tool_name,
                            "content": tool_content,
                        },
                        ensure_ascii=False,
                    )
                    tool_response += "\n</tool_response>"
                    tool_responses.append(tool_response)
                    j += 1

                if tool_responses:
                    trajectory.append({"from": "tool", "value": "\n".join(tool_responses)})
                    i = j - 1
            else:
                content = ""
                if msg.get("reasoning") and msg["reasoning"].strip():
                    content = f"<think>\n{msg['reasoning']}\n</think>\n"
                raw_content = msg["content"] or ""
                content += convert_scratchpad_to_think(raw_content)
                if "<think>" not in content:
                    content = "<think>\n</think>\n" + content
                trajectory.append({"from": "gpt", "value": content.strip()})

        elif msg["role"] == "user":
            trajectory.append({"from": "human", "value": msg["content"]})

        i += 1

    return trajectory
