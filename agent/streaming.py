"""Streaming exception and dispatch helpers extracted from run_agent.py (Phase 9).

No reverse imports from run_agent.py; live worker threads and shared closure
state remain on AIAgent.
"""

from typing import Any, Callable


class ModelStreamTimeout(TimeoutError):
    def __init__(self, reason: str, partial: bool):
        super().__init__(reason)
        self.partial = partial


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
