"""Codex / OpenAI Responses API adapter helpers for Hermes Agent.

Provides pure, stateless helpers for Responses API tool schema conversion and
deterministic call-ID handling without importing ``run_agent``.
"""

import hashlib
import json
import logging
import re
import uuid
from types import SimpleNamespace
from typing import Any, Callable, Dict, List, Optional

logger = logging.getLogger(__name__)


def responses_tools(
    tools: Optional[List[Dict[str, Any]]],
) -> Optional[List[Dict[str, Any]]]:
    """Convert chat-completions tool schemas to Responses function-tool schemas."""
    if not tools:
        return None

    converted: List[Dict[str, Any]] = []
    for item in tools:
        fn = item.get("function", {}) if isinstance(item, dict) else {}
        name = fn.get("name")
        if not isinstance(name, str) or not name.strip():
            continue
        converted.append({
            "type": "function",
            "name": name,
            "description": fn.get("description", ""),
            "strict": False,
            "parameters": fn.get("parameters", {"type": "object", "properties": {}}),
        })
    return converted or None


def deterministic_call_id(fn_name: str, arguments: str, index: int = 0) -> str:
    """Generate a deterministic call_id from tool call content.

    Used as a fallback when the API doesn't provide a call_id.
    Deterministic IDs prevent cache invalidation — random UUIDs would
    make every API call's prefix unique, breaking OpenAI's prompt cache.
    """
    seed = f"{fn_name}:{arguments}:{index}"
    digest = hashlib.sha256(seed.encode("utf-8", errors="replace")).hexdigest()[:12]
    return f"call_{digest}"


def split_responses_tool_id(raw_id: Any) -> tuple[Optional[str], Optional[str]]:
    """Split a stored tool id into (call_id, response_item_id)."""
    if not isinstance(raw_id, str):
        return None, None
    value = raw_id.strip()
    if not value:
        return None, None
    if "|" in value:
        call_id, response_item_id = value.split("|", 1)
        call_id = call_id.strip() or None
        response_item_id = response_item_id.strip() or None
        return call_id, response_item_id
    if value.startswith("fc_"):
        return None, value
    return value, None


def derive_responses_function_call_id(
    call_id: str,
    response_item_id: Optional[str] = None,
) -> str:
    """Build a valid Responses `function_call.id` (must start with `fc_`)."""
    if isinstance(response_item_id, str):
        candidate = response_item_id.strip()
        if candidate.startswith("fc_"):
            return candidate

    source = (call_id or "").strip()
    if source.startswith("fc_"):
        return source
    if source.startswith("call_") and len(source) > len("call_"):
        return f"fc_{source[len('call_'):]}"

    sanitized = re.sub(r"[^A-Za-z0-9_-]", "", source)
    if sanitized.startswith("fc_"):
        return sanitized
    if sanitized.startswith("call_") and len(sanitized) > len("call_"):
        return f"fc_{sanitized[len('call_'):]}"
    if sanitized:
        return f"fc_{sanitized[:48]}"

    seed = source or str(response_item_id or "") or uuid.uuid4().hex
    digest = hashlib.sha1(seed.encode("utf-8")).hexdigest()[:24]
    return f"fc_{digest}"


def extract_responses_message_text(item: Any) -> str:
    """Extract assistant text from a Responses message output item."""
    content = getattr(item, "content", None)
    if not isinstance(content, list):
        return ""

    chunks: List[str] = []
    for part in content:
        ptype = getattr(part, "type", None)
        if ptype not in {"output_text", "text"}:
            continue
        text = getattr(part, "text", None)
        if isinstance(text, str) and text:
            chunks.append(text)
    return "".join(chunks).strip()


def extract_responses_reasoning_text(item: Any) -> str:
    """Extract a compact reasoning text from a Responses reasoning item."""
    summary = getattr(item, "summary", None)
    if isinstance(summary, list):
        chunks: List[str] = []
        for part in summary:
            text = getattr(part, "text", None)
            if isinstance(text, str) and text:
                chunks.append(text)
        if chunks:
            return "\n".join(chunks).strip()
    text = getattr(item, "text", None)
    if isinstance(text, str) and text:
        return text.strip()
    return ""


def chat_messages_to_responses_input(
    messages: List[Dict[str, Any]],
    *,
    split_tool_id: Optional[Callable[[Any], tuple[Optional[str], Optional[str]]]] = None,
    deterministic_id: Optional[Callable[[str, str, int], str]] = None,
) -> List[Dict[str, Any]]:
    """Convert internal chat-style messages to Responses input items."""
    _split = split_tool_id or split_responses_tool_id
    _det_id = deterministic_id or deterministic_call_id
    items: List[Dict[str, Any]] = []

    for msg in messages:
        if not isinstance(msg, dict):
            continue
        role = msg.get("role")
        if role == "system":
            continue

        if role in {"user", "assistant"}:
            content = msg.get("content", "")
            content_text = str(content) if content is not None else ""

            if role == "assistant":
                # Replay encrypted reasoning items from previous turns
                # so the API can maintain coherent reasoning chains.
                codex_reasoning = msg.get("codex_reasoning_items")
                has_codex_reasoning = False
                if isinstance(codex_reasoning, list):
                    for ri in codex_reasoning:
                        if isinstance(ri, dict) and ri.get("encrypted_content"):
                            items.append(ri)
                            has_codex_reasoning = True

                if content_text.strip():
                    items.append({"role": "assistant", "content": content_text})
                elif has_codex_reasoning:
                    # The Responses API requires a following item after each
                    # reasoning item (otherwise: missing_following_item error).
                    # When the assistant produced only reasoning with no visible
                    # content, emit an empty assistant message as the required
                    # following item.
                    items.append({"role": "assistant", "content": ""})

                tool_calls = msg.get("tool_calls")
                if isinstance(tool_calls, list):
                    for tc in tool_calls:
                        if not isinstance(tc, dict):
                            continue
                        fn = tc.get("function", {})
                        fn_name = fn.get("name")
                        if not isinstance(fn_name, str) or not fn_name.strip():
                            continue

                        embedded_call_id, embedded_response_item_id = _split(tc.get("id"))
                        call_id = tc.get("call_id")
                        if not isinstance(call_id, str) or not call_id.strip():
                            call_id = embedded_call_id
                        if not isinstance(call_id, str) or not call_id.strip():
                            if (
                                isinstance(embedded_response_item_id, str)
                                and embedded_response_item_id.startswith("fc_")
                                and len(embedded_response_item_id) > len("fc_")
                            ):
                                call_id = f"call_{embedded_response_item_id[len('fc_'):]}"
                            else:
                                _raw_args = str(fn.get("arguments", "{}"))
                                call_id = _det_id(fn_name, _raw_args, len(items))
                        call_id = call_id.strip()

                        arguments = fn.get("arguments", "{}")
                        if isinstance(arguments, dict):
                            arguments = json.dumps(arguments, ensure_ascii=False)
                        elif not isinstance(arguments, str):
                            arguments = str(arguments)
                        arguments = arguments.strip() or "{}"

                        items.append({
                            "type": "function_call",
                            "call_id": call_id,
                            "name": fn_name,
                            "arguments": arguments,
                        })
                continue

            items.append({"role": role, "content": content_text})
            continue

        if role == "tool":
            raw_tool_call_id = msg.get("tool_call_id")
            call_id, _ = _split(raw_tool_call_id)
            if not isinstance(call_id, str) or not call_id.strip():
                if isinstance(raw_tool_call_id, str) and raw_tool_call_id.strip():
                    call_id = raw_tool_call_id.strip()
            if not isinstance(call_id, str) or not call_id.strip():
                continue
            items.append({
                "type": "function_call_output",
                "call_id": call_id,
                "output": str(msg.get("content", "") or ""),
            })

    return items


def _build_codex_tool_call(
    item: Any,
    *,
    arguments: Any,
    index: int,
    split_tool_id: Callable[[Any], tuple[Optional[str], Optional[str]]],
    deterministic_id: Callable[[str, str, int], str],
    derive_function_call_id: Callable[[str, Optional[str]], str],
) -> SimpleNamespace:
    fn_name = getattr(item, "name", "") or ""
    if not isinstance(arguments, str):
        arguments = json.dumps(arguments, ensure_ascii=False)
    raw_call_id = getattr(item, "call_id", None)
    raw_item_id = getattr(item, "id", None)
    embedded_call_id, _ = split_tool_id(raw_item_id)
    call_id = raw_call_id if isinstance(raw_call_id, str) and raw_call_id.strip() else embedded_call_id
    if not isinstance(call_id, str) or not call_id.strip():
        call_id = deterministic_id(fn_name, arguments, index)
    call_id = call_id.strip()
    response_item_id = raw_item_id if isinstance(raw_item_id, str) else None
    response_item_id = derive_function_call_id(call_id, response_item_id)
    return SimpleNamespace(
        id=call_id,
        call_id=call_id,
        response_item_id=response_item_id,
        type="function",
        function=SimpleNamespace(name=fn_name, arguments=arguments),
    )


def normalize_codex_response(
    response: Any,
    *,
    extract_message_text: Optional[Callable[[Any], str]] = None,
    extract_reasoning_text: Optional[Callable[[Any], str]] = None,
    split_tool_id: Optional[Callable[[Any], tuple[Optional[str], Optional[str]]]] = None,
    deterministic_id: Optional[Callable[[str, str, int], str]] = None,
    derive_function_call_id: Optional[Callable[[str, Optional[str]], str]] = None,
) -> tuple[Any, str]:
    """Normalize a Responses API object to an assistant_message-like object."""
    _extract_msg = extract_message_text or extract_responses_message_text
    _extract_reasoning = extract_reasoning_text or extract_responses_reasoning_text
    _split = split_tool_id or split_responses_tool_id
    _det_id = deterministic_id or deterministic_call_id
    _derive_fc_id = derive_function_call_id or derive_responses_function_call_id

    output = getattr(response, "output", None)
    if not isinstance(output, list) or not output:
        # The Codex backend can return empty output when the answer was
        # delivered entirely via stream events. Check output_text as a
        # last-resort fallback before raising.
        out_text = getattr(response, "output_text", None)
        if isinstance(out_text, str) and out_text.strip():
            logger.debug(
                "Codex response has empty output but output_text is present (%d chars); "
                "synthesizing output item.", len(out_text.strip()),
            )
            output = [SimpleNamespace(
                type="message", role="assistant", status="completed",
                content=[SimpleNamespace(type="output_text", text=out_text.strip())],
            )]
            response.output = output
        else:
            raise RuntimeError("Responses API returned no output items")

    response_status = getattr(response, "status", None)
    if isinstance(response_status, str):
        response_status = response_status.strip().lower()
    else:
        response_status = None

    if response_status in {"failed", "cancelled"}:
        error_obj = getattr(response, "error", None)
        if isinstance(error_obj, dict):
            error_msg = error_obj.get("message") or str(error_obj)
        else:
            error_msg = str(error_obj) if error_obj else f"Responses API returned status '{response_status}'"
        raise RuntimeError(error_msg)

    content_parts: List[str] = []
    reasoning_parts: List[str] = []
    reasoning_items_raw: List[Dict[str, Any]] = []
    tool_calls: List[Any] = []
    has_incomplete_items = response_status in {"queued", "in_progress", "incomplete"}
    saw_commentary_phase = False
    saw_final_answer_phase = False

    for item in output:
        item_type = getattr(item, "type", None)
        item_status = getattr(item, "status", None)
        if isinstance(item_status, str):
            item_status = item_status.strip().lower()
        else:
            item_status = None

        if item_status in {"queued", "in_progress", "incomplete"}:
            has_incomplete_items = True

        if item_type == "message":
            item_phase = getattr(item, "phase", None)
            if isinstance(item_phase, str):
                normalized_phase = item_phase.strip().lower()
                if normalized_phase in {"commentary", "analysis"}:
                    saw_commentary_phase = True
                elif normalized_phase in {"final_answer", "final"}:
                    saw_final_answer_phase = True
            message_text = _extract_msg(item)
            if message_text:
                content_parts.append(message_text)
        elif item_type == "reasoning":
            reasoning_text = _extract_reasoning(item)
            if reasoning_text:
                reasoning_parts.append(reasoning_text)
            # Capture the full reasoning item for multi-turn continuity.
            # encrypted_content is an opaque blob the API needs back on
            # subsequent turns to maintain coherent reasoning chains.
            encrypted = getattr(item, "encrypted_content", None)
            if isinstance(encrypted, str) and encrypted:
                raw_item = {"type": "reasoning", "encrypted_content": encrypted}
                item_id = getattr(item, "id", None)
                if isinstance(item_id, str) and item_id:
                    raw_item["id"] = item_id
                # Capture summary — required by the API when replaying reasoning items
                summary = getattr(item, "summary", None)
                if isinstance(summary, list):
                    raw_summary = []
                    for part in summary:
                        text = getattr(part, "text", None)
                        if isinstance(text, str):
                            raw_summary.append({"type": "summary_text", "text": text})
                    raw_item["summary"] = raw_summary
                reasoning_items_raw.append(raw_item)
        elif item_type == "function_call":
            if item_status in {"queued", "in_progress", "incomplete"}:
                continue
            tool_calls.append(
                _build_codex_tool_call(
                    item,
                    arguments=getattr(item, "arguments", "{}"),
                    index=len(tool_calls),
                    split_tool_id=_split,
                    deterministic_id=_det_id,
                    derive_function_call_id=_derive_fc_id,
                )
            )
        elif item_type == "custom_tool_call":
            tool_calls.append(
                _build_codex_tool_call(
                    item,
                    arguments=getattr(item, "input", "{}"),
                    index=len(tool_calls),
                    split_tool_id=_split,
                    deterministic_id=_det_id,
                    derive_function_call_id=_derive_fc_id,
                )
            )

    final_text = "\n".join([p for p in content_parts if p]).strip()
    if not final_text and hasattr(response, "output_text"):
        out_text = getattr(response, "output_text", "")
        if isinstance(out_text, str):
            final_text = out_text.strip()

    assistant_message = SimpleNamespace(
        content=final_text,
        tool_calls=tool_calls,
        reasoning="\n\n".join(reasoning_parts).strip() if reasoning_parts else None,
        reasoning_content=None,
        reasoning_details=None,
        codex_reasoning_items=reasoning_items_raw or None,
    )

    if tool_calls:
        finish_reason = "tool_calls"
    elif has_incomplete_items or (saw_commentary_phase and not saw_final_answer_phase):
        finish_reason = "incomplete"
    elif reasoning_items_raw and not final_text:
        # Response contains only reasoning (encrypted thinking state) with
        # no visible content or tool calls.  The model is still thinking and
        # needs another turn to produce the actual answer.  Marking this as
        # "stop" would send it into the empty-content retry loop which burns
        # 3 retries then fails — treat it as incomplete instead so the Codex
        # continuation path handles it correctly.
        finish_reason = "incomplete"
    else:
        finish_reason = "stop"
    return assistant_message, finish_reason


def preflight_codex_input_items(raw_items: Any) -> List[Dict[str, Any]]:
    """Validate and normalize Codex Responses API input items."""
    if not isinstance(raw_items, list):
        raise ValueError("Codex Responses input must be a list of input items.")

    normalized: List[Dict[str, Any]] = []
    for idx, item in enumerate(raw_items):
        if not isinstance(item, dict):
            raise ValueError(f"Codex Responses input[{idx}] must be an object.")

        item_type = item.get("type")
        if item_type == "function_call":
            call_id = item.get("call_id")
            name = item.get("name")
            if not isinstance(call_id, str) or not call_id.strip():
                raise ValueError(f"Codex Responses input[{idx}] function_call is missing call_id.")
            if not isinstance(name, str) or not name.strip():
                raise ValueError(f"Codex Responses input[{idx}] function_call is missing name.")

            arguments = item.get("arguments", "{}")
            if isinstance(arguments, dict):
                arguments = json.dumps(arguments, ensure_ascii=False)
            elif not isinstance(arguments, str):
                arguments = str(arguments)
            arguments = arguments.strip() or "{}"

            normalized.append(
                {
                    "type": "function_call",
                    "call_id": call_id.strip(),
                    "name": name.strip(),
                    "arguments": arguments,
                }
            )
            continue

        if item_type == "function_call_output":
            call_id = item.get("call_id")
            if not isinstance(call_id, str) or not call_id.strip():
                raise ValueError(f"Codex Responses input[{idx}] function_call_output is missing call_id.")
            output = item.get("output", "")
            if output is None:
                output = ""
            if not isinstance(output, str):
                output = str(output)

            normalized.append(
                {
                    "type": "function_call_output",
                    "call_id": call_id.strip(),
                    "output": output,
                }
            )
            continue

        if item_type == "reasoning":
            encrypted = item.get("encrypted_content")
            if isinstance(encrypted, str) and encrypted:
                reasoning_item = {"type": "reasoning", "encrypted_content": encrypted}
                item_id = item.get("id")
                if isinstance(item_id, str) and item_id:
                    reasoning_item["id"] = item_id
                summary = item.get("summary")
                if isinstance(summary, list):
                    reasoning_item["summary"] = summary
                else:
                    reasoning_item["summary"] = []
                normalized.append(reasoning_item)
            continue

        role = item.get("role")
        if role in {"user", "assistant"}:
            content = item.get("content", "")
            if content is None:
                content = ""
            if not isinstance(content, str):
                content = str(content)

            normalized.append({"role": role, "content": content})
            continue

        raise ValueError(
            f"Codex Responses input[{idx}] has unsupported item shape (type={item_type!r}, role={role!r})."
        )

    return normalized


def preflight_codex_api_kwargs(
    api_kwargs: Any,
    *,
    allow_stream: bool = False,
    preflight_input_items: Optional[Callable[[Any], List[Dict[str, Any]]]] = None,
    default_instructions: Optional[str] = None,
) -> Dict[str, Any]:
    """Validate and normalize Codex Responses API request kwargs."""
    if not isinstance(api_kwargs, dict):
        raise ValueError("Codex Responses request must be a dict.")

    required = {"model", "instructions", "input"}
    missing = [key for key in required if key not in api_kwargs]
    if missing:
        raise ValueError(f"Codex Responses request missing required field(s): {', '.join(sorted(missing))}.")

    model = api_kwargs.get("model")
    if not isinstance(model, str) or not model.strip():
        raise ValueError("Codex Responses request 'model' must be a non-empty string.")
    model = model.strip()

    if default_instructions is None:
        from agent.prompt_builder import DEFAULT_AGENT_IDENTITY

        fallback_instructions = DEFAULT_AGENT_IDENTITY
    else:
        fallback_instructions = default_instructions

    instructions = api_kwargs.get("instructions")
    if instructions is None:
        instructions = ""
    if not isinstance(instructions, str):
        instructions = str(instructions)
    instructions = instructions.strip() or fallback_instructions

    _preflight_items = preflight_input_items or preflight_codex_input_items
    normalized_input = _preflight_items(api_kwargs.get("input"))

    tools = api_kwargs.get("tools")
    normalized_tools = None
    if tools is not None:
        if not isinstance(tools, list):
            raise ValueError("Codex Responses request 'tools' must be a list when provided.")
        normalized_tools = []
        for idx, tool in enumerate(tools):
            if not isinstance(tool, dict):
                raise ValueError(f"Codex Responses tools[{idx}] must be an object.")
            if tool.get("type") != "function":
                raise ValueError(f"Codex Responses tools[{idx}] has unsupported type {tool.get('type')!r}.")

            name = tool.get("name")
            parameters = tool.get("parameters")
            if not isinstance(name, str) or not name.strip():
                raise ValueError(f"Codex Responses tools[{idx}] is missing a valid name.")
            if not isinstance(parameters, dict):
                raise ValueError(f"Codex Responses tools[{idx}] is missing valid parameters.")

            description = tool.get("description", "")
            if description is None:
                description = ""
            if not isinstance(description, str):
                description = str(description)

            strict = tool.get("strict", False)
            if not isinstance(strict, bool):
                strict = bool(strict)

            normalized_tools.append(
                {
                    "type": "function",
                    "name": name.strip(),
                    "description": description,
                    "strict": strict,
                    "parameters": parameters,
                }
            )

    store = api_kwargs.get("store", False)
    if store is not False:
        raise ValueError("Codex Responses contract requires 'store' to be false.")

    allowed_keys = {
        "model", "instructions", "input", "tools", "store",
        "reasoning", "include", "max_output_tokens", "temperature",
        "tool_choice", "parallel_tool_calls", "prompt_cache_key",
    }
    normalized: Dict[str, Any] = {
        "model": model,
        "instructions": instructions,
        "input": normalized_input,
        "store": False,
    }
    if normalized_tools is not None:
        normalized["tools"] = normalized_tools

    # Pass through reasoning config
    reasoning = api_kwargs.get("reasoning")
    if isinstance(reasoning, dict):
        normalized["reasoning"] = reasoning
    include = api_kwargs.get("include")
    if isinstance(include, list):
        normalized["include"] = include

    # Pass through max_output_tokens and temperature
    max_output_tokens = api_kwargs.get("max_output_tokens")
    if isinstance(max_output_tokens, (int, float)) and max_output_tokens > 0:
        normalized["max_output_tokens"] = int(max_output_tokens)
    temperature = api_kwargs.get("temperature")
    if isinstance(temperature, (int, float)):
        normalized["temperature"] = float(temperature)

    # Pass through tool_choice, parallel_tool_calls, prompt_cache_key
    for passthrough_key in ("tool_choice", "parallel_tool_calls", "prompt_cache_key"):
        val = api_kwargs.get(passthrough_key)
        if val is not None:
            normalized[passthrough_key] = val

    extra_headers = api_kwargs.get("extra_headers")
    if extra_headers is not None:
        if not isinstance(extra_headers, dict):
            raise ValueError("Codex Responses request 'extra_headers' must be an object.")
        normalized_headers: Dict[str, str] = {}
        for key, value in extra_headers.items():
            if not isinstance(key, str) or not key.strip():
                raise ValueError("Codex Responses request 'extra_headers' keys must be non-empty strings.")
            if value is None:
                continue
            normalized_headers[key.strip()] = str(value)
        if normalized_headers:
            normalized["extra_headers"] = normalized_headers

    if allow_stream:
        stream = api_kwargs.get("stream")
        if stream is not None and stream is not True:
            raise ValueError("Codex Responses 'stream' must be true when set.")
        if stream is True:
            normalized["stream"] = True
        allowed_keys.add("stream")
    elif "stream" in api_kwargs:
        raise ValueError("Codex Responses stream flag is only allowed in fallback streaming requests.")

    unexpected = sorted(key for key in api_kwargs if key not in allowed_keys)
    if unexpected:
        raise ValueError(
            f"Codex Responses request has unsupported field(s): {', '.join(unexpected)}."
        )

    return normalized


def is_codex_none_output_parser_error(exc: Exception) -> bool:
    """Detect OpenAI SDK parser crash when Codex response.output is None."""
    msg = str(exc)
    return (
        isinstance(exc, TypeError)
        and "NoneType" in msg
        and "iterable" in msg
    )


def backfill_codex_stream_response(
    response: Any,
    collected_output_items: list,
    collected_text_parts: list,
    *,
    has_tool_calls: bool,
    source: str,
    log_context_fn: Optional[Callable[[], str]] = None,
) -> Any:
    """Repair Codex final response when SDK/backend returns missing output.

    chatgpt.com/backend-api/codex can stream valid output_item.done or
    output_text.delta events, but the final response may contain
    output=None or output=[].

    This helper normalizes that into a usable Responses-like object.
    """
    if response is None:
        response = SimpleNamespace(
            status="completed",
            output=[],
            output_text="",
        )

    output = getattr(response, "output", None)

    if output is None:
        response.output = []
        output = response.output
        logger.warning(
            "Codex %s response.output was None; normalizing to empty list. %s",
            source,
            log_context_fn() if log_context_fn is not None else "",
        )

    if isinstance(output, list) and not output:
        if collected_output_items:
            response.output = list(collected_output_items)
            logger.debug(
                "Codex %s: backfilled %d output item(s) from stream events",
                source,
                len(collected_output_items),
            )
        elif collected_text_parts and not has_tool_calls:
            assembled = "".join(collected_text_parts)
            response.output = [
                SimpleNamespace(
                    type="message",
                    role="assistant",
                    status="completed",
                    content=[
                        SimpleNamespace(
                            type="output_text",
                            text=assembled,
                        )
                    ],
                )
            ]
            response.output_text = assembled
            logger.debug(
                "Codex %s: synthesized output from %d text delta(s), %d chars",
                source,
                len(collected_text_parts),
                len(assembled),
            )

    return response


def run_codex_stream(
    api_kwargs: dict,
    *,
    active_client: Any,
    on_first_delta: Optional[Callable[[], Any]] = None,
    cancelled: Any = None,
    progress: Any = None,
    on_text: Optional[Callable[[str], Any]] = None,
    recovery: bool = False,
    streamed_text_parts: Optional[list] = None,
    is_interrupted_fn: Optional[Callable[[], bool]] = None,
    fire_stream_delta_fn: Optional[Callable[[str], Any]] = None,
    fire_reasoning_delta_fn: Optional[Callable[[str], Any]] = None,
    log_context_fn: Optional[Callable[[], str]] = None,
    is_parser_error_fn: Optional[Callable[[Exception], bool]] = None,
    backfill_fn: Optional[Callable[..., Any]] = None,
    create_stream_fallback_fn: Optional[Callable[..., Any]] = None,
) -> Any:
    """Execute one streaming Responses API request and return the final response."""
    import httpx as _httpx

    max_stream_retries = 0 if recovery else 1
    has_tool_calls = False
    first_delta_fired = False
    if streamed_text_parts is None:
        streamed_text_parts = []

    _is_parser_error = is_parser_error_fn or is_codex_none_output_parser_error
    _backfill = backfill_fn or backfill_codex_stream_response
    _log_context = log_context_fn or (lambda: "")

    fallback_control = {"cancelled": cancelled, "progress": progress} if cancelled is not None else {}
    for attempt in range(max_stream_retries + 1):
        collected_output_items: list = []

        try:
            with active_client.responses.stream(**api_kwargs) as stream:
                for event in stream:
                    if cancelled is not None and cancelled.is_set():
                        return None
                    if is_interrupted_fn is not None and is_interrupted_fn():
                        break

                    event_type = getattr(event, "type", "")
                    meaningful = (
                        (event_type.endswith(".delta") and getattr(event, "delta", None))
                        or "function_call" in event_type
                        or getattr(getattr(event, "item", None), "type", None) == "function_call"
                    )
                    if meaningful and progress and not progress():
                        return None

                    # Fire callbacks on text content deltas.
                    if "output_text.delta" in event_type or event_type == "response.output_text.delta":
                        delta_text = getattr(event, "delta", "")
                        if delta_text:
                            streamed_text_parts.append(delta_text)

                        if delta_text and not has_tool_calls:
                            if not first_delta_fired:
                                first_delta_fired = True
                                if on_first_delta:
                                    try:
                                        on_first_delta()
                                    except Exception:
                                        pass
                            text_cb = on_text or fire_stream_delta_fn
                            if text_cb is not None:
                                text_cb(delta_text)

                    # Track tool calls to avoid synthesizing final text from
                    # text deltas that may be commentary around a tool call.
                    elif "function_call" in event_type:
                        has_tool_calls = True

                    # Fire reasoning callbacks.
                    elif "reasoning" in event_type and "delta" in event_type:
                        reasoning_text = getattr(event, "delta", "")
                        if reasoning_text and fire_reasoning_delta_fn is not None:
                            fire_reasoning_delta_fn(reasoning_text)

                    # Collect completed output items. This is the key recovery
                    # source when the final SDK response has output=None.
                    elif event_type == "response.output_item.done":
                        done_item = getattr(event, "item", None)
                        if done_item is not None:
                            collected_output_items.append(done_item)

                    # Log terminal non-completed events for diagnostics.
                    elif event_type in ("response.incomplete", "response.failed"):
                        resp_obj = getattr(event, "response", None)
                        status = getattr(resp_obj, "status", None) if resp_obj else None
                        incomplete_details = getattr(resp_obj, "incomplete_details", None) if resp_obj else None
                        logger.warning(
                            "Codex Responses stream received terminal event %s "
                            "(status=%s, incomplete_details=%s, streamed_chars=%d). %s",
                            event_type,
                            status,
                            incomplete_details,
                            sum(len(p) for p in streamed_text_parts),
                            _log_context(),
                        )

                if cancelled is not None and cancelled.is_set():
                    return None
                try:
                    final_response = stream.get_final_response()
                except TypeError as exc:
                    if recovery:
                        raise
                    # OpenAI SDK parser bug/edge case:
                    # Codex backend can leave response.output=None.
                    # The SDK then crashes with:
                    # TypeError: 'NoneType' object is not iterable
                    if _is_parser_error(exc):
                        logger.warning(
                            "Codex stream final parser failed with output=None; "
                            "attempting local stream backfill. collected_items=%d "
                            "streamed_chars=%d %s",
                            len(collected_output_items),
                            sum(len(p) for p in streamed_text_parts),
                            _log_context(),
                        )

                        if collected_output_items or (
                            streamed_text_parts and not has_tool_calls
                        ):
                            final_response = SimpleNamespace(
                                status="completed",
                                output=[],
                                output_text="".join(streamed_text_parts),
                            )
                        else:
                            logger.warning(
                                "Codex stream final parser failed but no stream output "
                                "was available to backfill; using create(stream=True) fallback. %s",
                                _log_context(),
                            )
                            return create_stream_fallback_fn(
                                api_kwargs,
                                client=active_client,
                                **fallback_control,
                            )
                    else:
                        raise

                final_response = _backfill(
                    final_response,
                    collected_output_items,
                    streamed_text_parts,
                    has_tool_calls=has_tool_calls,
                    source="responses.stream",
                )
                return final_response

        except TypeError as exc:
            if recovery:
                raise
            if cancelled is not None and cancelled.is_set():
                return None
            # Important: the SDK can raise the same output=None parser crash
            # during `for event in stream`, before get_final_response() runs.
            if _is_parser_error(exc):
                logger.warning(
                    "Codex stream parser failed during stream iteration with output=None; "
                    "attempting local stream backfill. collected_items=%d "
                    "streamed_chars=%d %s",
                    len(collected_output_items),
                    sum(len(p) for p in streamed_text_parts),
                    _log_context(),
                )

                if collected_output_items or (
                    streamed_text_parts and not has_tool_calls
                ):
                    final_response = SimpleNamespace(
                        status="completed",
                        output=[],
                        output_text="".join(streamed_text_parts),
                    )

                    return _backfill(
                        final_response,
                        collected_output_items,
                        streamed_text_parts,
                        has_tool_calls=has_tool_calls,
                        source="responses.stream.iteration",
                    )

                logger.warning(
                    "Codex stream parser failed during iteration but no stream output "
                    "was available to backfill; using create(stream=True) fallback. %s",
                    _log_context(),
                )
                return create_stream_fallback_fn(
                    api_kwargs,
                    client=active_client,
                    **fallback_control,
                )

            raise

        except (
            _httpx.RemoteProtocolError,
            _httpx.ReadTimeout,
            _httpx.ConnectError,
            ConnectionError,
        ) as exc:
            if recovery:
                raise
            if cancelled is not None and cancelled.is_set():
                return None
            if attempt < max_stream_retries:
                logger.debug(
                    "Codex Responses stream transport failed (attempt %s/%s); retrying. %s error=%s",
                    attempt + 1,
                    max_stream_retries + 1,
                    _log_context(),
                    exc,
                )
                continue

            logger.debug(
                "Codex Responses stream transport failed; falling back to create(stream=True). %s error=%s",
                _log_context(),
                exc,
            )
            return create_stream_fallback_fn(
                api_kwargs, client=active_client, **fallback_control,
            )

        except RuntimeError as exc:
            if recovery:
                raise
            if cancelled is not None and cancelled.is_set():
                return None
            err_text = str(exc)
            missing_completed = "response.completed" in err_text

            if missing_completed and attempt < max_stream_retries:
                logger.debug(
                    "Responses stream closed before completion (attempt %s/%s); retrying. %s",
                    attempt + 1,
                    max_stream_retries + 1,
                    _log_context(),
                )
                continue

            if missing_completed:
                logger.debug(
                    "Responses stream did not emit response.completed; falling back to create(stream=True). %s",
                    _log_context(),
                )
                return create_stream_fallback_fn(
                    api_kwargs, client=active_client, **fallback_control,
                )

            raise


def run_codex_create_stream_fallback(
    api_kwargs: dict,
    *,
    client: Any = None,
    cancelled: Any = None,
    progress: Any = None,
    ensure_client_fn: Optional[Callable[..., Any]] = None,
    preflight_api_kwargs_fn: Optional[Callable[..., Dict[str, Any]]] = None,
    backfill_fn: Optional[Callable[..., Any]] = None,
) -> Any:
    """Fallback path for stream completion edge cases on Codex-style Responses backends."""
    if cancelled is not None and cancelled.is_set():
        return None
    active_client = client or (
        ensure_client_fn(reason="codex_create_stream_fallback")
        if ensure_client_fn is not None
        else None
    )
    _preflight = preflight_api_kwargs_fn or preflight_codex_api_kwargs
    _backfill = backfill_fn or backfill_codex_stream_response

    fallback_kwargs = dict(api_kwargs)
    fallback_kwargs["stream"] = True
    fallback_kwargs = _preflight(fallback_kwargs, allow_stream=True)
    stream_or_response = active_client.responses.create(**fallback_kwargs)

    # Compatibility shim for mocks or providers that still return a concrete response.
    if hasattr(stream_or_response, "output"):
        return stream_or_response
    if not hasattr(stream_or_response, "__iter__"):
        return stream_or_response

    terminal_response = None
    collected_output_items: list = []
    collected_text_deltas: list = []
    has_tool_calls = False
    try:
        for event in stream_or_response:
            if cancelled is not None and cancelled.is_set():
                return None
            event_type = getattr(event, "type", None)
            if not event_type and isinstance(event, dict):
                event_type = event.get("type")

            # Collect output items and text deltas for backfill
            if event_type == "response.output_item.done":
                done_item = getattr(event, "item", None)
                if done_item is None and isinstance(event, dict):
                    done_item = event.get("item")
                if done_item is not None:
                    collected_output_items.append(done_item)
            elif event_type in ("response.output_text.delta",):
                delta = getattr(event, "delta", "")
                if not delta and isinstance(event, dict):
                    delta = event.get("delta", "")
                if delta:
                    if progress and not progress():
                        return None
                    collected_text_deltas.append(delta)
            elif event_type and "function_call" in event_type:
                if progress and not progress():
                    return None
                has_tool_calls = True

            if event_type not in {"response.completed", "response.incomplete", "response.failed"}:
                continue

            terminal_response = getattr(event, "response", None)
            if terminal_response is None and isinstance(event, dict):
                terminal_response = event.get("response")
            if terminal_response is not None:
                terminal_response = _backfill(
                    terminal_response,
                    collected_output_items,
                    collected_text_deltas,
                    has_tool_calls=has_tool_calls,
                    source="responses.create(stream=True)",
                )
                return terminal_response
    finally:
        close_fn = getattr(stream_or_response, "close", None)
        if callable(close_fn):
            try:
                close_fn()
            except Exception:
                pass

    if terminal_response is not None:
        return terminal_response
    raise RuntimeError("Responses create(stream=True) fallback did not emit a terminal response.")
