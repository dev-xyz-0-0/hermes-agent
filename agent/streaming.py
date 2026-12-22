"""Streaming exception, runtime protocol, and execution helpers (Phases 9 & 11B).

No reverse imports from run_agent.py; AIAgent retains ownership of all
persistent agent state, locks, clients, and callbacks.
"""

import logging
import math
import os
import threading
import time
import uuid
from types import SimpleNamespace
from typing import Any, Callable, NamedTuple, Protocol

logger = logging.getLogger(__name__)
XAI_PROVIDERS = frozenset({"xai", "xai-oauth"})


class StreamTimeouts(NamedTuple):
    first: float
    stale: float
    read: float
    total: float
    recovery: float


_DEFAULT = StreamTimeouts(120, 90, 60, 300, 600)
_XAI = StreamTimeouts(180, 300, 300, 900, 1200)


def stream_timeouts(provider: str) -> StreamTimeouts:
    """Valid xAI setting > valid global setting > provider default."""
    xai = provider in XAI_PROVIDERS

    def resolve(field, default):
        for prefix in ("HERMES_XAI", "HERMES") if xai else ("HERMES",):
            key = f"{prefix}_STREAM_{field.upper()}_TIMEOUT"
            raw = os.getenv(key)
            if raw is None:
                continue
            try:
                value = float(raw)
                if math.isfinite(value) and value > 0:
                    return value
            except ValueError:
                pass
            logger.warning("Ignoring invalid %s (expected finite positive seconds)", key)
        return default

    defaults = _XAI if xai else _DEFAULT
    return StreamTimeouts(*(resolve(k, v) for k, v in defaults._asdict().items()))


class ModelStreamTimeout(TimeoutError):
    def __init__(self, reason: str, partial: bool, text: str = ""):
        self.text = text
        super().__init__(reason)
        self.partial = partial


class StreamingRuntime(Protocol):
    """Narrow structural interface for AIAgent streaming execution.

    Lifetime: per-call / per-attempt only; never stored persistently.
    Ownership: AIAgent retains exclusive ownership of all mutable attributes.
    """

    api_mode: str
    model: str
    provider: str
    _interrupt_requested: bool
    stream_delta_callback: Any
    _anthropic_client: Any
    _anthropic_api_key: Any
    _model_wait: dict
    _reasoning_deltas_fired: bool

    def _touch_activity(self, label: str) -> None: ...
    def _api_timeout_seconds(self) -> float: ...
    def _create_request_openai_client(self, *, reason: str, **kwargs: Any) -> Any: ...
    def _close_request_openai_client(self, client: Any, *, reason: str) -> None: ...
    def _replace_primary_openai_client(self, *, reason: str) -> None: ...
    def _fire_reasoning_delta(self, text: str) -> None: ...
    def _fire_tool_gen_started(self, tool_name: str) -> None: ...
    def _fire_stream_delta(self, text: str) -> None: ...
    def _has_stream_consumers(self) -> bool: ...
    def _run_codex_stream(self, api_kwargs: dict, **kwargs: Any) -> Any: ...
    def _try_refresh_anthropic_client_credentials(self) -> None: ...
    def _emit_status(self, message: str) -> None: ...
    def _safe_print(self, message: str) -> None: ...
    def _interruptible_api_call(self, api_kwargs: dict) -> Any: ...
    def _run_stream_attempt(self, api_kwargs: dict, **kwargs: Any) -> Any: ...
    def _anthropic_messages_create(self, api_kwargs: dict) -> Any: ...


def interruptible_streaming_api_call(
    api_kwargs: dict,
    *,
    api_mode: str,
    on_first_delta: Callable | None = None,
    recovery_deadline: Any = None,
    attempt: int = 1,
    set_codex_stream_options_fn: Callable[[dict], None],
    interruptible_api_call_fn: Callable[[dict], Any],
    run_stream_attempt_fn: Callable[..., Any],
) -> Any:
    """Dispatch streaming API call for codex_responses vs other api_modes."""
    if api_mode == "codex_responses":
        set_codex_stream_options_fn(
            {
                "on_first_delta": on_first_delta,
                "recovery_deadline": recovery_deadline,
                "attempt": attempt,
            }
        )
        try:
            return interruptible_api_call_fn(api_kwargs)
        finally:
            set_codex_stream_options_fn({})

    return run_stream_attempt_fn(
        api_kwargs,
        on_first_delta=on_first_delta,
        recovery_deadline=recovery_deadline,
        attempt=attempt,
    )


def interruptible_api_call(
    runtime: StreamingRuntime,
    api_kwargs: dict,
) -> Any:
    """Run a non-streaming (or codex_responses) API call in a background thread
    so the main conversation loop can detect interrupts without waiting for the
    full HTTP round-trip.
    """
    if runtime.api_mode == "codex_responses":
        return runtime._run_stream_attempt(
            api_kwargs,
            **getattr(runtime, "_codex_stream_options", {}),
        )

    result: dict[str, Any] = {"response": None, "error": None}
    request_client_holder: dict[str, Any] = {"client": None}

    def _call() -> None:
        try:
            if runtime.api_mode == "anthropic_messages":
                result["response"] = runtime._anthropic_messages_create(api_kwargs)
            else:
                request_client_holder["client"] = runtime._create_request_openai_client(reason="chat_completion_request")
                result["response"] = request_client_holder["client"].chat.completions.create(**api_kwargs)
        except Exception as e:
            result["error"] = e
        finally:
            request_client = request_client_holder.get("client")
            if request_client is not None:
                runtime._close_request_openai_client(request_client, reason="request_complete")

    t = threading.Thread(target=_call, daemon=True)
    t.start()
    while t.is_alive():
        t.join(timeout=0.3)
        if runtime._interrupt_requested:
            try:
                if runtime.api_mode == "anthropic_messages":
                    from agent.anthropic_adapter import build_anthropic_client

                    runtime._anthropic_client.close()
                    runtime._anthropic_client = build_anthropic_client(
                        runtime._anthropic_api_key,
                        getattr(runtime, "_anthropic_base_url", None),
                    )
                else:
                    request_client = request_client_holder.get("client")
                    if request_client is not None:
                        runtime._close_request_openai_client(request_client, reason="interrupt_abort")
            except Exception:
                pass
            raise InterruptedError("Agent interrupted during API call")
    if result["error"] is not None:
        raise result["error"]
    return result["response"]


def run_stream_attempt(
    runtime: StreamingRuntime,
    api_kwargs: dict,
    *,
    on_first_delta: Callable | None = None,
    recovery_deadline: Any = None,
    attempt: int = 1,
    time_mod: Any = None,
    logger_obj: Any = None,
) -> Any:
    """Execute a single streaming API attempt with worker thread, timeouts, and retries."""
    _time = time_mod if time_mod is not None else time
    _logger = logger_obj if logger_obj is not None else logging.getLogger("run_agent")

    result: dict[str, Any] = {"response": None, "error": None}
    request_client_holder: dict[str, Any] = {"client": None, "stream": None}
    first_delta_fired = {"done": False}
    deltas_were_sent = {"yes": False}  # Track if any deltas were fired (for fallback)
    cancelled = threading.Event()
    started = _time.monotonic()
    provider = getattr(runtime, "provider", "")
    xai = runtime.api_mode == "codex_responses" and provider in XAI_PROVIDERS
    policy = stream_timeouts(provider if xai else "")
    first_timeout, idle_timeout = policy.first, policy.stale
    total_deadline = started + policy.total
    partial_text = []
    if recovery_deadline is not None:
        total_deadline = min(total_deadline, recovery_deadline)
    last_progress = first_progress = first_text = None
    max_gap = 0.0
    client_options = {"max_retries": 0} if xai or attempt > 1 else {}
    model_wait = runtime._model_wait = {
        "provider": provider,
        "timeouts": policy._asdict(),
        "input_tokens_est": getattr(runtime, "_model_input_estimate", None),
        "last_event": None,
        "response_id": None,
        "request_id": None,
        "started_at": started,
        "attempt": attempt,
        "last_progress": None,
        "deadline": min(total_deadline, started + first_timeout),
    }

    def _progress_deadline():
        previous = last_progress
        return started + first_timeout if previous is None else previous + idle_timeout

    def _progress(event="delta"):
        nonlocal last_progress, first_progress, max_gap
        now = _time.monotonic()
        if cancelled.is_set() or now >= min(total_deadline, _progress_deadline()):
            return False
        if first_progress is None:
            first_progress = now
        if last_progress is not None:
            max_gap = max(max_gap, now - last_progress)
        last_progress = now
        model_wait["last_event"] = event
        model_wait["last_progress"] = now
        model_wait["deadline"] = min(total_deadline, now + idle_timeout)
        runtime._touch_activity("receiving stream response")
        return True

    def _fire_first_delta():
        if not cancelled.is_set() and not first_delta_fired["done"] and on_first_delta:
            first_delta_fired["done"] = True
            try:
                on_first_delta()
            except Exception:
                pass

    def _call_chat_completions():
        """Stream a chat completions response."""
        import httpx as _httpx

        _base_timeout = runtime._api_timeout_seconds()
        _stream_read_timeout = policy.read
        stream_kwargs = {
            **api_kwargs,
            "stream": True,
            "stream_options": {"include_usage": True},
            "timeout": _httpx.Timeout(
                connect=30.0,
                read=_stream_read_timeout,
                write=_base_timeout,
                pool=30.0,
            ),
        }
        request_client_holder["client"] = runtime._create_request_openai_client(reason="chat_completion_stream_request", **client_options)
        if cancelled.is_set():
            return None
        stream = request_client_holder["client"].chat.completions.create(**stream_kwargs)

        headers = getattr(getattr(stream, "response", None), "headers", None)
        if headers:
            model_wait["request_id"] = headers.get("x-request-id")

        content_parts: list = []
        tool_calls_acc: dict = {}
        tool_gen_notified: set = set()
        _last_id_at_idx: dict = {}  # raw_index -> last seen non-empty id
        _active_slot_by_idx: dict = {}  # raw_index -> current slot in tool_calls_acc
        finish_reason = None
        model_name = None
        role = "assistant"
        reasoning_parts: list = []
        usage_obj = None
        runtime._reasoning_deltas_fired = False

        for chunk in stream:
            if cancelled.is_set() or runtime._interrupt_requested:
                return None

            if not chunk.choices:
                if hasattr(chunk, "model") and chunk.model:
                    model_name = chunk.model
                if hasattr(chunk, "usage") and chunk.usage:
                    usage_obj = chunk.usage
                continue

            delta = chunk.choices[0].delta
            if hasattr(chunk, "model") and chunk.model:
                model_name = chunk.model

            reasoning_text = getattr(delta, "reasoning_content", None) or getattr(delta, "reasoning", None)
            meaningful = reasoning_text or getattr(delta, "content", None) or getattr(delta, "tool_calls", None)
            if meaningful and not _progress():
                return None
            if reasoning_text:
                reasoning_parts.append(reasoning_text)
                _fire_first_delta()
                runtime._fire_reasoning_delta(reasoning_text)

            if delta and delta.content:
                content_parts.append(delta.content)
                if not tool_calls_acc:
                    _fire_first_delta()
                    _deliver_text(delta.content)
                else:
                    if runtime.stream_delta_callback:
                        try:
                            runtime.stream_delta_callback(delta.content)
                        except Exception:
                            pass

            if delta and delta.tool_calls:
                for tc_delta in delta.tool_calls:
                    raw_idx = tc_delta.index if tc_delta.index is not None else 0
                    delta_id = tc_delta.id or ""

                    if raw_idx not in _active_slot_by_idx:
                        _active_slot_by_idx[raw_idx] = raw_idx
                    if delta_id and raw_idx in _last_id_at_idx and delta_id != _last_id_at_idx[raw_idx]:
                        new_slot = max(tool_calls_acc, default=-1) + 1
                        _active_slot_by_idx[raw_idx] = new_slot
                    if delta_id:
                        _last_id_at_idx[raw_idx] = delta_id
                    idx = _active_slot_by_idx[raw_idx]

                    if idx not in tool_calls_acc:
                        tool_calls_acc[idx] = {
                            "id": tc_delta.id or "",
                            "type": "function",
                            "function": {"name": "", "arguments": ""},
                            "extra_content": None,
                        }
                    entry = tool_calls_acc[idx]
                    if tc_delta.id:
                        entry["id"] = tc_delta.id
                    if tc_delta.function:
                        if tc_delta.function.name:
                            entry["function"]["name"] += tc_delta.function.name
                        if tc_delta.function.arguments:
                            entry["function"]["arguments"] += tc_delta.function.arguments
                    extra = getattr(tc_delta, "extra_content", None)
                    if extra is None and hasattr(tc_delta, "model_extra"):
                        extra = (tc_delta.model_extra or {}).get("extra_content")
                    if extra is not None:
                        if hasattr(extra, "model_dump"):
                            extra = extra.model_dump()
                        entry["extra_content"] = extra
                    name = entry["function"]["name"]
                    if name and idx not in tool_gen_notified:
                        tool_gen_notified.add(idx)
                        _fire_first_delta()
                        runtime._fire_tool_gen_started(name)

            if chunk.choices[0].finish_reason:
                finish_reason = chunk.choices[0].finish_reason

            if hasattr(chunk, "usage") and chunk.usage:
                usage_obj = chunk.usage

        full_content = "".join(content_parts) or None
        mock_tool_calls = None
        if tool_calls_acc:
            mock_tool_calls = []
            for idx in sorted(tool_calls_acc):
                tc = tool_calls_acc[idx]
                mock_tool_calls.append(
                    SimpleNamespace(
                        id=tc["id"],
                        type=tc["type"],
                        extra_content=tc.get("extra_content"),
                        function=SimpleNamespace(
                            name=tc["function"]["name"],
                            arguments=tc["function"]["arguments"],
                        ),
                    )
                )

        full_reasoning = "".join(reasoning_parts) or None
        mock_message = SimpleNamespace(
            role=role,
            content=full_content,
            tool_calls=mock_tool_calls,
            reasoning_content=full_reasoning,
        )
        mock_choice = SimpleNamespace(
            index=0,
            message=mock_message,
            finish_reason=finish_reason or "stop",
        )
        return SimpleNamespace(
            id="stream-" + str(uuid.uuid4()),
            model=model_name,
            choices=[mock_choice],
            usage=usage_obj,
        )

    def _call_anthropic():
        """Stream an Anthropic Messages API response."""
        has_tool_use = False
        runtime._reasoning_deltas_fired = False

        client = runtime._anthropic_client
        if attempt > 1:
            client = client.with_options(max_retries=0)
        with client.messages.stream(**api_kwargs) as stream:
            request_client_holder["stream"] = stream
            for event in stream:
                if cancelled.is_set() or runtime._interrupt_requested:
                    return None

                event_type = getattr(event, "type", None)

                if event_type == "content_block_start":
                    block = getattr(event, "content_block", None)
                    if block and getattr(block, "type", None) == "tool_use":
                        if not _progress():
                            return None
                        has_tool_use = True
                        tool_name = getattr(block, "name", None)
                        if tool_name:
                            _fire_first_delta()
                            runtime._fire_tool_gen_started(tool_name)

                elif event_type == "content_block_delta":
                    delta = getattr(event, "delta", None)
                    if delta:
                        delta_type = getattr(delta, "type", None)
                        meaningful = any(getattr(delta, field, None) for field in ("text", "thinking", "partial_json"))
                        if meaningful and not _progress():
                            return None
                        if delta_type == "text_delta":
                            text = getattr(delta, "text", "")
                            if text and not has_tool_use:
                                _fire_first_delta()
                                _deliver_text(text)
                        elif delta_type == "thinking_delta":
                            thinking_text = getattr(delta, "thinking", "")
                            if thinking_text:
                                _fire_first_delta()
                                runtime._fire_reasoning_delta(thinking_text)

            return stream.get_final_message()

    def _deliver_text(text):
        nonlocal first_text
        if not cancelled.is_set():
            if first_text is None:
                first_text = _time.monotonic()
            deltas_were_sent["yes"] = deltas_were_sent["yes"] or runtime._has_stream_consumers()
            runtime._fire_stream_delta(text)

    def _call():
        import httpx as _httpx

        try:
            if runtime.api_mode == "codex_responses":
                try:
                    client = runtime._create_request_openai_client(reason="codex_stream_request", **client_options)
                    request_client_holder["client"] = client
                    if not cancelled.is_set():
                        options = {}
                        if xai:
                            api_request = dict(api_kwargs, timeout=_httpx.Timeout(policy.read), store=False)
                            options = {"watchdog": model_wait, "text_parts": partial_text}
                        else:
                            api_request = api_kwargs
                        result["response"] = runtime._run_codex_stream(
                            api_request,
                            client=client,
                            on_first_delta=_fire_first_delta,
                            cancelled=cancelled,
                            progress=_progress,
                            on_text=_deliver_text,
                            recovery=attempt > 1,
                            **options,
                        )
                        if xai and getattr(result["response"], "status", None) == "disconnected":
                            raise ModelStreamTimeout("stream disconnected", deltas_were_sent["yes"])
                except Exception as error:
                    result["error"] = error
                return
            _max_stream_retries = int(os.getenv("HERMES_STREAM_RETRIES", 2))
            for _stream_attempt in range(_max_stream_retries + 1):
                if cancelled.is_set():
                    return
                try:
                    if runtime.api_mode == "anthropic_messages":
                        runtime._try_refresh_anthropic_client_credentials()
                        result["response"] = _call_anthropic()
                    else:
                        result["response"] = _call_chat_completions()
                    return  # success
                except Exception as e:
                    if cancelled.is_set():
                        return
                    if attempt > 1:
                        result["error"] = e
                        return
                    if deltas_were_sent["yes"]:
                        _logger.warning("Streaming failed after partial delivery, not retrying: %s", e)
                        result["error"] = e
                        return

                    _is_timeout = isinstance(e, (_httpx.ReadTimeout, _httpx.ConnectTimeout, _httpx.PoolTimeout))
                    _is_conn_err = isinstance(e, (_httpx.ConnectError, _httpx.RemoteProtocolError, ConnectionError))

                    _is_sse_conn_err = False
                    if not _is_timeout and not _is_conn_err:
                        from openai import APIError as _APIError

                        if isinstance(e, _APIError) and not getattr(e, "status_code", None):
                            _err_lower_sse = str(e).lower()
                            _SSE_CONN_PHRASES = (
                                "connection lost",
                                "connection reset",
                                "connection closed",
                                "connection terminated",
                                "network error",
                                "network connection",
                                "terminated",
                                "peer closed",
                                "broken pipe",
                                "upstream connect error",
                            )
                            _is_sse_conn_err = any(phrase in _err_lower_sse for phrase in _SSE_CONN_PHRASES)

                    if _is_timeout or _is_conn_err or _is_sse_conn_err:
                        if _stream_attempt < _max_stream_retries:
                            _logger.info(
                                "Streaming attempt %s/%s failed (%s: %s), retrying with fresh connection...",
                                _stream_attempt + 1,
                                _max_stream_retries + 1,
                                type(e).__name__,
                                e,
                            )
                            runtime._emit_status(
                                f"⚠️ Connection to provider dropped "
                                f"({type(e).__name__}). Reconnecting… "
                                f"(attempt {_stream_attempt + 2}/{_max_stream_retries + 1})"
                            )
                            stale = request_client_holder.get("client")
                            if stale is not None:
                                runtime._close_request_openai_client(stale, reason="stream_retry_cleanup")
                                request_client_holder["client"] = None
                            try:
                                runtime._replace_primary_openai_client(reason="stream_retry_pool_cleanup")
                            except Exception:
                                pass
                            continue
                        runtime._emit_status(
                            "❌ Connection to provider failed after "
                            f"{_max_stream_retries + 1} attempts. "
                            "The provider may be experiencing issues — "
                            "try again in a moment."
                        )
                        _logger.warning(
                            "Streaming exhausted %s retries on transient error, falling back to non-streaming: %s",
                            _max_stream_retries + 1,
                            e,
                        )
                    else:
                        _err_lower = str(e).lower()
                        _is_stream_unsupported = "stream" in _err_lower and "not supported" in _err_lower
                        if _is_stream_unsupported:
                            runtime._safe_print(
                                "\n⚠  Streaming is not supported for this "
                                "model/provider. Falling back to non-streaming.\n"
                                "   To avoid this delay, set display.streaming: false "
                                "in config.yaml\n"
                            )
                        _logger.info(
                            "Streaming failed before delivery, falling back to non-streaming: %s",
                            e,
                        )

                    try:
                        if cancelled.is_set():
                            return
                        result["response"] = runtime._interruptible_api_call(api_kwargs)
                    except Exception as fallback_err:
                        result["error"] = fallback_err
                    return
        finally:
            request_client = request_client_holder.get("client")
            if request_client is not None:
                runtime._close_request_openai_client(request_client, reason="stream_request_complete")

    def _abort(reason):
        cancelled.set()
        client = request_client_holder.get("client")
        stream = request_client_holder.get("stream")
        if client is None and stream is None:
            return

        def close():
            try:
                if client is not None:
                    runtime._close_request_openai_client(client, reason=reason)
                elif stream is not None:
                    stream.close()
            except Exception:
                _logger.debug("Could not close cancelled model stream", exc_info=True)

        closer = threading.Thread(target=close, daemon=True)
        closer.start()
        remaining = 2.0 if recovery_deadline is None else max(0.0, min(2.0, recovery_deadline - _time.monotonic()))
        closer.join(timeout=remaining)

    runtime._touch_activity("waiting for provider response (streaming)")
    session_id = getattr(runtime, "session_id", None)
    compressor = getattr(runtime, "context_compressor", None)

    def log_timing(outcome, now, timeout_reason=None):
        gap = max_gap if last_progress is None else max(max_gap, now - last_progress)
        _logger.info(
            "model_stream session=%s model=%s attempt=%s input_tokens_est=%s "
            "first_meaningful_event_ms=%s first_token_ms=%s max_inter_event_gap_ms=%s "
            "compression_outcome=%s retry_used=%s outcome=%s timeout_reason=%s "
            "provider=%s policy=%s last_event=%s response_id=%s request_id=%s timeout_owner=%s",
            session_id,
            runtime.model,
            attempt,
            model_wait["input_tokens_est"],
            round((first_progress - started) * 1000) if first_progress is not None else None,
            round((first_text - started) * 1000) if first_text is not None else None,
            round(gap * 1000) if last_progress is not None else None,
            getattr(compressor, "last_compaction_outcome", None),
            attempt > 1,
            outcome,
            timeout_reason,
            provider,
            policy,
            model_wait["last_event"],
            model_wait["response_id"],
            model_wait["request_id"],
            model_wait.get("timeout_owner"),
        )

    finished_at = None

    def _run_worker():
        nonlocal finished_at
        try:
            _call()
        finally:
            finished_at = _time.monotonic()

    if started >= total_deadline:
        raise ModelStreamTimeout("recovery deadline", False)
    worker = threading.Thread(target=_run_worker, daemon=True)
    worker.start()
    while True:
        if runtime._interrupt_requested:
            log_timing("interrupted", _time.monotonic())
            _abort("stream_interrupt")
            raise InterruptedError("Agent interrupted during streaming API call")

        finished = finished_at
        now = _time.monotonic() if finished is None else finished
        progress_deadline = _progress_deadline()
        deadline = min(total_deadline, progress_deadline)
        if now >= deadline:
            reason = (
                "attempt deadline"
                if total_deadline <= progress_deadline
                else "first response deadline"
                if last_progress is None
                else "stream idle deadline"
            )
            cancelled.set()
            if deadline == recovery_deadline:
                reason = "recovery deadline"
            model_wait["timeout_owner"] = "watchdog"
            _logger.warning(
                "Model stream timed out: session=%s model=%s attempt=%s reason=%s request_id=%s response_id=%s",
                session_id,
                runtime.model,
                attempt,
                reason,
                model_wait.get("request_id"),
                model_wait.get("response_id"),
            )
            log_timing("timeout", now, reason)
            _abort("stream_timeout")
            raise ModelStreamTimeout(reason, deltas_were_sent["yes"], "".join(partial_text))
        if finished is not None:
            error = result["error"]
            if xai and error:
                import httpx
                from openai import APIConnectionError, APITimeoutError

                reason = None
                if isinstance(error, ModelStreamTimeout):
                    reason = str(error)
                elif isinstance(error, (httpx.TimeoutException, APITimeoutError)):
                    reason = "HTTP timeout"
                elif isinstance(error, (httpx.TransportError, APIConnectionError, ConnectionError)):
                    reason = "stream disconnected"
                elif partial_text:
                    reason = "partial stream failed"
                if reason:
                    model_wait["timeout_owner"] = "transport"
                    log_timing("timeout", now, reason)
                    raise ModelStreamTimeout(reason, deltas_were_sent["yes"], "".join(partial_text)) from error
            log_timing("error" if result["error"] else "complete", finished)
            break
        worker.join(timeout=min(0.1, deadline - now))
    if result["error"] is not None:
        if attempt > 1 and deltas_were_sent["yes"]:
            raise ModelStreamTimeout("recovery stream failed", partial=True) from result["error"]
        if deltas_were_sent["yes"]:
            _logger.warning(
                "Partial stream delivered before error; returning stub response to prevent duplicate messages: %s",
                result["error"],
            )
            _stub_msg = SimpleNamespace(
                role="assistant",
                content=None,
                tool_calls=None,
                reasoning_content=None,
            )
            return SimpleNamespace(
                id="partial-stream-stub",
                model=getattr(runtime, "model", "unknown"),
                choices=[SimpleNamespace(index=0, message=_stub_msg, finish_reason="stop")],
                usage=None,
            )
        raise result["error"]
    return result["response"]
