"""Automatic context window compression for long conversations.

Self-contained class with its own OpenAI client for summarization.
Uses auxiliary model (cheap/fast) to summarize middle turns while
protecting head and tail context.

Improvements over v1:
  - Structured summary template (Goal, Progress, Decisions, Files, Next Steps)
  - Iterative summary updates (preserves info across multiple compactions)
  - Token-budget tail protection instead of fixed message count
  - Tool output pruning before LLM summarization (cheap pre-pass)
  - Scaled summary budget (proportional to compressed content)
  - Richer tool call/result detail in summarizer input
"""

import hashlib
import logging
import os
import re
import secrets
import threading
import time
from collections import OrderedDict
from contextvars import copy_context
from dataclasses import dataclass
from http import HTTPStatus
from types import SimpleNamespace
from typing import Any, Dict, List, Optional

from agent.auxiliary_client import (
    AuxiliaryRequestProgress,
    SummaryRoute,
    _normalize_aux_provider,
    call_llm,
    pin_summary_route,
    resolve_checked_client,
    resolve_provider_client,
    resolve_task_route,
)
from agent.model_metadata import (
    estimate_messages_tokens_rough,
    get_model_context_length,
)
from agent.rolling_summary import render_checkpoint_text

logger = logging.getLogger(__name__)

SUMMARY_PREFIX = (
    "[CONTEXT COMPACTION] Earlier turns in this conversation were compacted "
    "to save context space. The summary below describes work that was "
    "already completed, and the current session state may still reflect "
    "that work (for example, files may already be changed). Use the summary "
    "and the current state to continue from where things left off, and "
    "avoid repeating work:"
)
LEGACY_SUMMARY_PREFIX = "[CONTEXT SUMMARY]:"

# Minimum tokens for the summary output
_MIN_SUMMARY_TOKENS = 2000
# Proportion of compressed content to allocate for summary
_SUMMARY_RATIO = 0.20
# Absolute ceiling for summary tokens (even on very large context windows)
_SUMMARY_TOKENS_CEILING = 12_000

# Placeholder used when pruning old tool results
_PRUNED_TOOL_PLACEHOLDER = "[Old tool output cleared to save context space]"

_SUMMARY_FAILURE_COOLDOWN_SECONDS = 600

# Initial recovery-target ratio: recovery_target = effective_threshold * 0.90
RECOVERY_TARGET_RATIO = 0.90

# Recovery tail retention ratio: preferred tail = max_available * RECOVERY_TAIL_RATIO.
# The maximum available allocation is NOT automatically the preferred retention target.
# A second recovery pass can pass a smaller ratio to be more aggressive.
RECOVERY_TAIL_RATIO = 0.50

# Per-message serialization overhead (role tags, JSON punctuation, provider
# tokenization variance) not captured by char-based rough estimators.
_SERIALIZATION_OVERHEAD_PER_MESSAGE = 5


@dataclass
class CompressionBudget:
    """Request-local compression budget breakdown.

    All fields are token counts except boolean/string diagnostics.
    """

    configured_threshold: int
    effective_threshold: int
    provider_input_cap: Optional[int] = None
    recovery_target: int = 0
    fixed_request_overhead: int = 0
    system_prompt_tokens: int = 0
    tool_schema_tokens: int = 0
    ephemeral_injection_tokens: int = 0
    prefill_message_tokens: int = 0
    serialization_overhead_tokens: int = 0
    available_history_budget: int = 0
    protected_head_tokens: int = 0
    summary_allocation_tokens: int = 0
    tail_budget: int = 0
    max_available_tail: int = 0
    tail_retention_ratio: float = RECOVERY_TAIL_RATIO
    infeasible: bool = False
    infeasibility_reason: Optional[str] = None
    estimated_reclaimed_tokens: int = 0
    remaining_budget: int = 0


class SummaryValidationError(RuntimeError):
    def __init__(self, classification: str):
        super().__init__(classification.replace("_", " "))
        self.classification = classification


def _summary_http_status(error: Any) -> Optional[int]:
    status = getattr(error, "status_code", None) or getattr(getattr(error, "response", None), "status_code", None)
    if re.fullmatch(r"[45]\d{2}", str(status)):
        return int(status)
    match = re.search(r"\b(401|402|403|429|502|503|504)\b", str(error))
    return int(match.group()) if match else None


def classify_summary_failure(error: Any) -> str:
    """Prefer an explicit provider status over ambiguous transport wording."""
    if isinstance(error, SummaryValidationError):
        return error.classification
    status = _summary_http_status(error)
    if status in (502, 503, 504):
        return "provider_unavailable"
    if status in (401, 402, 403):
        return "authentication_or_quota"
    if status == 429:
        return "overload"
    text = str(error or "").lower()
    if not text:
        return "empty_output"
    if any(term in text for term in ("unavailable", "bad gateway", "gateway timeout")):
        return "provider_unavailable"
    if "too many requests" in text:
        return "overload"
    if any(term in text for term in ("unauthorized", "forbidden", "api key", "invalid_api_key", "authentication", "quota", "billing")):
        return "authentication_or_quota"
    if "context" in text and any(term in text for term in ("length", "window", "overflow", "too long")):
        return "context_overflow"
    if any(term in text for term in ("timeout", "timed out", "deadline")):
        return "timeout"
    if any(term in text for term in ("overload", "capacity", "529", "rate limit")):
        return "overload"
    if any(term in text for term in ("network", "connection", "dns", "socket")):
        return "network"
    if any(term in text for term in ("truncated", "max_tokens", "length limit")):
        return "truncated_output"
    return "unknown"


# Shared by recreated agents within a process. No token or client references.
_ROUTE_LOCK = threading.Lock()
_ROUTE_SALT = secrets.token_bytes(32)
_ROUTE_FAILURES = OrderedDict()
_ROUTE_ERRORS = {"authentication_or_quota", "overload", "provider_unavailable"}


def _route_key(session, route):
    secret = str(getattr(route.client, "api_key", "") or "")
    # Include the endpoint in the opaque identity as custom URLs can carry secrets.
    identity = (route.endpoint + "\0" + secret).encode()
    generation = hashlib.blake2b(identity, key=_ROUTE_SALT, digest_size=16).digest()
    return session, route.provider, route.model, generation


def _cooling(session, route):
    with _ROUTE_LOCK:
        return _ROUTE_FAILURES.get(_route_key(session, route), 0) > time.monotonic()


def _safe_label(value):
    if isinstance(value, str) and re.fullmatch(r"[a-zA-Z0-9_./:-]{1,128}", value) and "://" not in value:
        return value
    return "unknown"


class ContextCompressor:
    """Compresses conversation context when approaching the model's context limit.

    Algorithm:
      1. Prune old tool results (cheap, no LLM call)
      2. Protect head messages (system prompt + first exchange)
      3. Protect tail messages by token budget (most recent ~20K tokens)
      4. Summarize middle turns with structured LLM prompt
      5. On subsequent compactions, iteratively update the previous summary
    """

    def __init__(
        self,
        model: str,
        threshold_percent: float = 0.50,
        protect_first_n: int = 3,
        protect_last_n: int = 20,
        summary_target_ratio: float = 0.20,
        quiet_mode: bool = False,
        summary_model_override: str = None,
        base_url: str = "",
        api_key: str = "",
        config_context_length: int | None = None,
        provider: str = "",
        adaptive_enabled: bool = False,
        adaptive_prune_at: float = 0.50,
        adaptive_compress_at: float = 0.70,
        adaptive_emergency_at: float = 0.90,
        adaptive_recovery_target: float = 0.50,
        adaptive_cooldown_seconds: float = 60.0,
        adaptive_hysteresis: float = 0.05,
        rolling_manager: Any = None,
    ):
        self.model = model
        self.base_url = base_url
        self.api_key = api_key
        self.provider = provider
        self.threshold_percent = threshold_percent
        self.protect_first_n = protect_first_n
        self.protect_last_n = protect_last_n
        self.summary_target_ratio = max(0.10, min(summary_target_ratio, 0.80))
        self.quiet_mode = quiet_mode

        # Adaptive compression policy (opt-in; default preserves legacy behavior)
        self.adaptive_enabled = bool(adaptive_enabled)
        _bands = sorted([adaptive_prune_at, adaptive_compress_at, adaptive_emergency_at])
        self.adaptive_prune_at = float(_bands[0])
        self.adaptive_compress_at = float(_bands[1])
        self.adaptive_emergency_at = float(_bands[2])
        self.adaptive_recovery_target = max(0.0, min(1.0, float(adaptive_recovery_target)))
        self.adaptive_cooldown_seconds = max(0.0, float(adaptive_cooldown_seconds))
        self.adaptive_hysteresis = max(0.0, min(0.5, float(adaptive_hysteresis)))
        self._last_compression_time: float = 0.0
        self._last_utilization: Optional[float] = None
        self._adaptive_band: str = "normal"
        self.rolling_manager = rolling_manager

        self.context_length = get_model_context_length(
            model,
            base_url=base_url,
            api_key=api_key,
            config_context_length=config_context_length,
            provider=provider,
        )
        self.compression_count = 0
        self.summary_model = summary_model_override or ""

        # Stores the previous compaction summary for iterative updates
        self._previous_summary: Optional[str] = None
        self._local_scope = object()
        self._attempt_lock = threading.Lock()
        self._attempt_generation = 0
        self.refresh_model_limits()

        if not quiet_mode:
            logger.info(
                "Context compressor initialized: model=%s context_length=%d "
                "threshold=%d (%.0f%%) target_ratio=%.0f%% tail_budget=%d "
                "provider=%s base_url=%s",
                model,
                self.context_length,
                self.threshold_tokens,
                threshold_percent * 100,
                self.summary_target_ratio * 100,
                self.tail_token_budget,
                provider or "none",
                base_url or "none",
            )

    def refresh_model_limits(self, context_length: int | None = None) -> None:
        """Recompute budgets for the active runtime, retaining committed history."""
        if self._attempt_generation:
            self.invalidate_pending_attempts()
        if context_length is not None:
            self.context_length = context_length
        self._request_budget = None
        self.estimated_reclaimed_tokens = 0
        self._context_probed = False  # True after a step-down from context error

        self.last_prompt_tokens = 0
        self.last_completion_tokens = 0
        self.last_total_tokens = 0
        self.last_prompt_tokens_source = "unavailable"
        self.last_prompt_tokens_observed_at: float | None = None

        # Request-local compression diagnostics (reset each compress() call).
        self.effective_threshold_tokens: Optional[int] = None
        self.compression_trigger_source: Optional[str] = None
        self.pre_compression_tokens: Optional[int] = None
        self.post_compression_tokens: Optional[int] = None
        self.request_budget_valid: Optional[bool] = None
        self.provider_preflight_cap: Optional[int] = None
        self.recovery_target_tokens: Optional[int] = None
        self.fixed_request_overhead_tokens: Optional[int] = None
        self.available_history_budget: Optional[int] = None
        self.protected_head_tokens: Optional[int] = None
        self.summary_allocation_tokens: Optional[int] = None
        self.tail_budget_from_budget: int = 0
        self.infeasibility_reason: Optional[str] = None

        self._summary_failure_cooldown_until: float = 0.0
        self.last_summary_failure: Optional[str] = None
        self.last_compaction_outcome: str = "not_attempted"
        self.summary_completion_metadata_available: Optional[bool] = None
        self._reset_route_diagnostics()
        self.primary_attempt_status = "unavailable"
        self.stall_detection_outcome = "unavailable"
        self.fallback_attempted = False
        self.fallback_provider: Optional[str] = None
        self.fallback_model: Optional[str] = None
        self.logical_attempt_count = 0
        self.commit_fence_state = "unavailable"
        self.compression_cancellation_state = "inactive"
        self.last_fallback_outcome = "unavailable"
        self.transcript_outcome = "unchanged"

        self.threshold_tokens = int(self.context_length * self.threshold_percent)
        self.tail_token_budget = int(self.threshold_tokens * self.summary_target_ratio)
        self.max_summary_tokens = min(int(self.context_length * 0.05), _SUMMARY_TOKENS_CEILING)

    def invalidate_pending_attempts(self) -> None:
        """Prevent in-flight summary results from committing after a reset."""
        if not hasattr(self, "_attempt_lock"):
            self._attempt_lock = threading.Lock()
            self._attempt_generation = 0
        with self._attempt_lock:
            self._attempt_generation += 1
            if getattr(self, "commit_fence_state", None) in {"active", "pending"}:
                self.commit_fence_state = "revoked"
                self.primary_attempt_status = "cancelled"
                self.compression_cancellation_state = "cancelled"
                self.last_compaction_outcome = "cancelled"
                if self.fallback_attempted:
                    self.last_fallback_outcome = "cancelled"

    def _begin_attempt(self) -> int:
        with self._attempt_lock:
            self._attempt_generation += 1
            return self._attempt_generation

    def _attempt_is_current(self, attempt: int) -> bool:
        with self._attempt_lock:
            return attempt == self._attempt_generation

    def _owned_update(self, attempt: int, *, retire: bool = False, **values: Any) -> bool:
        """Apply attempt-owned state atomically if *attempt* still owns it."""
        with self._attempt_lock:
            if attempt != self._attempt_generation:
                return False
            if retire:
                # Retire ownership in the same critical section as diagnostics.
                # Detached workers may still be returning from the provider.
                self._attempt_generation += 1
            for name, value in values.items():
                setattr(self, name, value)
            return True

    def _attempt_update(self, attempt: Optional[int], **values: Any) -> bool:
        """Compatibility update for direct, uncoordinated summary calls."""
        if attempt is not None:
            return self._owned_update(attempt, **values)
        for name, value in values.items():
            setattr(self, name, value)
        return True

    def _reset_route_diagnostics(self):
        for phase in ("primary", "fallback", "overflow"):
            for field in (
                "provider",
                "model",
                "failure_classification",
                "failure_http_status",
                "failure_detail",
                "auth_source",
                "transport",
                "duration_ms",
            ):
                setattr(self, f"{phase}_{field}", None)
        self._route_failure = False

    def _record_route(self, generation, session, phase, progress, run):
        route = progress.summary_route
        if route is None and not progress.requested_provider:
            return
        status = _summary_http_status(run.error) if run.error else None
        failure = "timeout" if run.stalled else classify_summary_failure(run.error) if run.error else None
        detail = {
            401: "authentication_failed",
            402: "payment_required",
            403: "access_denied",
            429: "rate_limited",
            502: "provider_unavailable",
            503: "provider_unavailable",
            504: "provider_unavailable",
        }.get(status, failure)
        if getattr(run.error, "code", None) in ("insufficient_quota", "quota_exceeded"):
            detail = "quota_exhausted"
        duration = int((time.monotonic() - progress.started_at) * 1000)
        fields = dict(
            provider=_safe_label(route.provider if route else progress.requested_provider),
            model=_safe_label(route.model if route else progress.requested_model),
            failure_classification=failure,
            failure_http_status=status,
            failure_detail=detail,
            auth_source=route.auth_source if route else "unavailable",
            transport=route.transport if route else "unavailable",
            duration_ms=duration,
        )
        with self._attempt_lock:
            if generation != self._attempt_generation:
                return
            for name, value in fields.items():
                setattr(self, f"{phase}_{name}", value)
            self._route_failure = failure in _ROUTE_ERRORS or failure == "route_cooldown"
            if route and failure in _ROUTE_ERRORS:
                with _ROUTE_LOCK:
                    key = _route_key(session, route)
                    _ROUTE_FAILURES[key] = time.monotonic() + _SUMMARY_FAILURE_COOLDOWN_SECONDS
                    _ROUTE_FAILURES.move_to_end(key)
                    if len(_ROUTE_FAILURES) > 4096:
                        _ROUTE_FAILURES.popitem(last=False)
        logger.info(
            "Compression %s outcome=%s provider=%s model=%s auth=%s transport=%s classification=%s http_status=%s detail=%s duration_ms=%d",
            phase,
            "skipped" if failure == "route_cooldown" else "failed" if failure else "generated",
            fields["provider"],
            fields["model"],
            fields["auth_source"],
            fields["transport"],
            failure,
            status,
            detail,
            duration,
        )

    def _begin_logical_attempt(self, *, manual: bool = False) -> int:
        with self._attempt_lock:
            self._attempt_generation += 1
            generation = self._attempt_generation
            self.compression_trigger_source = "manual" if manual else None
            self.provider_preflight_cap = None
            self._reset_route_diagnostics()
            self.primary_attempt_status = "running"
            self.last_compaction_outcome = "summary_running"
            self.stall_detection_outcome = "pending"
            self.fallback_attempted = False
            self.fallback_provider = None
            self.fallback_model = None
            self.logical_attempt_count = 1
            self.commit_fence_state = "pending"
            self.compression_cancellation_state = "active"
            self.last_fallback_outcome = "not_attempted"
            self.transcript_outcome = "preserved"
            return generation

    @property
    def minimum_messages_to_compress(self) -> int:
        """History length for full count-based retention when below threshold."""
        return self.protect_first_n + self.protect_last_n + 2

    def _claim_recovery(self, attempt: int, *, new_generation: bool) -> Optional[int]:
        """Atomically claim the sole recovery permit."""
        with self._attempt_lock:
            if attempt != self._attempt_generation or self.logical_attempt_count >= 2:
                return None
            self.logical_attempt_count += 1
            if new_generation:
                self._attempt_generation += 1
            return self._attempt_generation

    def _revoke_attempt(self, attempt: int) -> Optional[int]:
        """Revoke a stalled worker before releasing its provider request."""
        with self._attempt_lock:
            if attempt != self._attempt_generation:
                return None
            self._attempt_generation += 1
            return self._attempt_generation

    def update_from_response(self, usage: Dict[str, Any]):
        """Update tracked token usage from API response."""
        self.last_prompt_tokens = usage.get("prompt_tokens", 0)
        self.last_completion_tokens = usage.get("completion_tokens", 0)
        self.last_total_tokens = usage.get("total_tokens", 0)
        if self.last_prompt_tokens > 0:
            self.last_prompt_tokens_source = "provider_usage"
            self.last_prompt_tokens_observed_at = time.time()
        else:
            self.last_prompt_tokens_source = "unavailable"
            self.last_prompt_tokens_observed_at = None

    def should_compress(self, prompt_tokens: int = None) -> bool:
        tokens = prompt_tokens if prompt_tokens is not None else self.last_prompt_tokens
        if tokens is None:
            return False
        should, band, _r = self._should_compress_adaptive(tokens)
        if band == "prune":
            return False
        return should

    def should_compress_preflight(self, messages: List[Dict[str, Any]]) -> bool:
        rough_estimate = estimate_messages_tokens_rough(messages)
        should, band, _r = self._should_compress_adaptive(rough_estimate)
        if band == "prune":
            return False
        return should

    def get_status(self) -> Dict[str, Any]:
        """Get current compression status for display/logging."""
        return {
            "last_prompt_tokens": self.last_prompt_tokens,
            "threshold_tokens": self.threshold_tokens,
            "context_length": self.context_length,
            "usage_percent": min(100, (self.last_prompt_tokens / self.context_length * 100)) if self.context_length else 0,
            "compression_count": self.compression_count,
        }

    # --- Adaptive compression policy (P1.2) ---

    def _compute_utilization(self, tokens: int) -> float:
        """Return context utilization as a fraction of the effective threshold."""
        if not self.threshold_tokens or self.threshold_tokens <= 0:
            return 0.0
        return tokens / float(self.threshold_tokens)

    def _get_utilization_band(self, utilization: float) -> str:
        """Classify utilization into adaptive bands: normal, prune, compress, emergency, blocked."""
        if not self.adaptive_enabled:
            return "normal"
        if utilization >= 1.0:
            return "blocked"
        if utilization >= self.adaptive_emergency_at:
            return "emergency"
        if utilization >= self.adaptive_compress_at:
            return "compress"
        if utilization >= self.adaptive_prune_at:
            return "prune"
        return "normal"

    def _is_in_cooldown(self) -> bool:
        """Return True if the adaptive cooldown period is still active."""
        if self.adaptive_cooldown_seconds <= 0:
            return False
        return (time.monotonic() - self._last_compression_time) < self.adaptive_cooldown_seconds

    def _should_compress_adaptive(self, tokens: int) -> tuple:
        """Evaluate adaptive compression policy for a given token count.

        Returns (should_compress: bool, band: str, reason: str).
        """
        if not self.adaptive_enabled:
            self._adaptive_band = "normal"
            return (tokens >= self.threshold_tokens, "normal", "legacy_threshold")
        utilization = self._compute_utilization(tokens)
        self._last_utilization = utilization
        band = self._get_utilization_band(utilization)
        self._adaptive_band = band
        if band == "blocked":
            return (False, band, "oversized_request")
        if band == "emergency":
            return (True, band, "emergency_recovery")
        if band == "compress":
            if self._is_in_cooldown():
                return (False, band, "cooldown_active")
            return (True, band, "proactive_compression")
        if band == "prune":
            if self._is_in_cooldown():
                return (False, band, "cooldown_active")
            return (True, band, "deterministic_pruning")
        return (False, band, "below_threshold")

    def get_adaptive_status(self) -> dict:
        """Return adaptive compression policy status for diagnostics."""
        return {
            "enabled": self.adaptive_enabled,
            "prune_at": self.adaptive_prune_at,
            "compress_at": self.adaptive_compress_at,
            "emergency_at": self.adaptive_emergency_at,
            "recovery_target": self.adaptive_recovery_target,
            "cooldown_seconds": self.adaptive_cooldown_seconds,
            "hysteresis": self.adaptive_hysteresis,
            "current_band": self._adaptive_band,
            "last_utilization": self._last_utilization,
            "last_compression_time": self._last_compression_time,
            "in_cooldown": self._is_in_cooldown(),
        }

    # ------------------------------------------------------------------
    # Tool output pruning (cheap pre-pass, no LLM call)
    # ------------------------------------------------------------------

    def _prune_old_tool_results(
        self,
        messages: List[Dict[str, Any]],
        protect_tail_count: int,
    ) -> tuple[List[Dict[str, Any]], int]:
        """Replace old tool result contents with a short placeholder.

        Walks backward from the end, protecting the most recent
        ``protect_tail_count`` messages. Older tool results get their
        content replaced with a placeholder string.

        Returns (pruned_messages, pruned_count).
        """
        if not messages:
            return messages, 0

        result = [m.copy() for m in messages]
        pruned = 0
        prune_boundary = len(result) - protect_tail_count

        for i in range(prune_boundary):
            msg = result[i]
            if msg.get("role") != "tool":
                continue
            content = msg.get("content", "")
            if not content or content == _PRUNED_TOOL_PLACEHOLDER:
                continue
            # Only prune if the content is substantial (>200 chars)
            if len(content) > 200:
                result[i] = {**msg, "content": _PRUNED_TOOL_PLACEHOLDER}
                pruned += 1

        return result, pruned

    def _prune_tool_results_by_token_budget(
        self,
        messages: List[Dict[str, Any]],
        *,
        max_tool_result_tokens: int,
        protect_tail_tokens: int = 0,
        unresolved_tool_call_ids: Optional[set] = None,
    ) -> tuple[List[Dict[str, Any]], int, int]:
        """Prune old tool-result contents to fit a token budget.

        Unlike the count-based ``_prune_old_tool_results``, this enforces an
        aggregate token ceiling across all retained tool results while
        preserving:

        * the most recent results up to ``protect_tail_tokens``,
        * any tool result whose ``tool_call_id`` is in
          ``unresolved_tool_call_ids`` (an outstanding call with no result yet
          must never lose its result placeholder pairing),
        * tool-call/result pairing (only the *content* of a result is replaced
          with a placeholder; the ``tool`` message and its id remain).

        Returns (pruned_messages, reclaimed_tokens, pruned_count).
        """
        if not messages:
            return messages, 0, 0

        unresolved = unresolved_tool_call_ids or set()
        result = [m.copy() for m in messages]
        pruned = 0
        reclaimed = 0

        # Estimate per-message tool-result tokens. We walk backward so the
        # most recent results are considered first for retention.
        n = len(result)
        # tokens[i] = token estimate of result content at index i (0 if not a tool result)
        tokens = [0] * n
        for i, msg in enumerate(result):
            if msg.get("role") == "tool":
                content = msg.get("content", "") or ""
                if content and content != _PRUNED_TOOL_PLACEHOLDER:
                    tokens[i] = estimate_messages_tokens_rough([msg])

        # First pass: decide which results to keep.
        # Keep = unresolved results + recent results within protect_tail_tokens,
        # bounded by the overall budget.
        keep = [False] * n
        tail_budget_remaining = protect_tail_tokens
        budget_remaining = max_tool_result_tokens

        # Walk backward: most recent first.
        for i in range(n - 1, -1, -1):
            if tokens[i] == 0:
                continue
            tc_id = result[i].get("tool_call_id", "")
            is_unresolved = tc_id in unresolved
            if is_unresolved:
                # Always keep unresolved results (pairing integrity).
                keep[i] = True
                budget_remaining -= tokens[i]
                continue
            if tail_budget_remaining > 0 and tokens[i] <= tail_budget_remaining:
                keep[i] = True
                tail_budget_remaining -= tokens[i]
                budget_remaining -= tokens[i]
                continue
            # Not kept by tail protection; may be kept if within overall budget.
            # We tentatively mark; final pass enforces the aggregate budget.

        # Second pass (still backward): fill remaining budget with oldest-kept
        # candidates that fit, most recent first.
        for i in range(n - 1, -1, -1):
            if keep[i] or tokens[i] == 0:
                continue
            if tokens[i] <= budget_remaining:
                keep[i] = True
                budget_remaining -= tokens[i]

        # Third pass: prune anything not kept.
        for i in range(n):
            if tokens[i] == 0 or keep[i]:
                continue
            content = result[i].get("content", "") or ""
            if content == _PRUNED_TOOL_PLACEHOLDER:
                continue
            result[i] = {**result[i], "content": _PRUNED_TOOL_PLACEHOLDER}
            reclaimed += tokens[i]
            pruned += 1

        return result, reclaimed, pruned

    # ------------------------------------------------------------------
    # Summarization
    # ------------------------------------------------------------------

    def _compute_summary_budget(self, turns_to_summarize: List[Dict[str, Any]]) -> int:
        """Scale summary token budget with the amount of content being compressed.

        The maximum scales with the model's context window (5% of context,
        capped at ``_SUMMARY_TOKENS_CEILING``) so large-context models get
        richer summaries instead of being hard-capped at 8K tokens.
        """
        content_tokens = estimate_messages_tokens_rough(turns_to_summarize)
        budget = int(content_tokens * _SUMMARY_RATIO)
        return max(_MIN_SUMMARY_TOKENS, min(budget, self.max_summary_tokens))

    def _serialize_for_summary(self, turns: List[Dict[str, Any]]) -> str:
        """Serialize conversation turns into labeled text for the summarizer.

        Includes tool call arguments and result content (up to 3000 chars
        per message) so the summarizer can preserve specific details like
        file paths, commands, and outputs.
        """
        parts = []
        for msg in turns:
            role = msg.get("role", "unknown")
            content = msg.get("content") or ""

            # Tool results: keep more content than before (3000 chars)
            if role == "tool":
                tool_id = msg.get("tool_call_id", "")
                if len(content) > 3000:
                    content = content[:2000] + "\n...[truncated]...\n" + content[-800:]
                parts.append(f"[TOOL RESULT {tool_id}]: {content}")
                continue

            # Assistant messages: include tool call names AND arguments
            if role == "assistant":
                if len(content) > 3000:
                    content = content[:2000] + "\n...[truncated]...\n" + content[-800:]
                tool_calls = msg.get("tool_calls", [])
                if tool_calls:
                    tc_parts = []
                    for tc in tool_calls:
                        if isinstance(tc, dict):
                            fn = tc.get("function", {})
                            name = fn.get("name", "?")
                            args = fn.get("arguments", "")
                            # Truncate long arguments but keep enough for context
                            if len(args) > 500:
                                args = args[:400] + "..."
                            tc_parts.append(f"  {name}({args})")
                        else:
                            fn = getattr(tc, "function", None)
                            name = getattr(fn, "name", "?") if fn else "?"
                            tc_parts.append(f"  {name}(...)")
                    content += "\n[Tool calls:\n" + "\n".join(tc_parts) + "\n]"
                parts.append(f"[ASSISTANT]: {content}")
                continue

            # User and other roles
            if len(content) > 3000:
                content = content[:2000] + "\n...[truncated]...\n" + content[-800:]
            parts.append(f"[{role.upper()}]: {content}")

        return "\n\n".join(parts)

    def _generate_summary(
        self,
        turns_to_summarize: List[Dict[str, Any]],
        *,
        bypass_cooldown: bool = False,
        attempt: Optional[int] = None,
        progress: Optional[AuxiliaryRequestProgress] = None,
        defer_failure: bool = False,
    ) -> Optional[str]:
        """Generate a structured summary of conversation turns.

        Uses a structured template (Goal, Progress, Decisions, Files, Next Steps)
        inspired by Pi-mono and OpenCode. When a previous summary exists,
        generates an iterative update instead of summarizing from scratch.

        A monitored failure is re-raised for the recovery coordinator.
        Direct callers receive None and must preserve the transcript.
        """
        now = time.monotonic()
        if not bypass_cooldown and now < self._summary_failure_cooldown_until:
            if defer_failure:
                raise SummaryValidationError("summary_cooldown")
            self._attempt_update(attempt, last_compaction_outcome="summary_cooldown")
            logger.debug(
                "Skipping context summary during cooldown (%.0fs remaining)",
                self._summary_failure_cooldown_until - now,
            )
            return None

        summary_budget = self._compute_summary_budget(turns_to_summarize)
        content_to_summarize = self._serialize_for_summary(turns_to_summarize)

        if self._previous_summary:
            # Iterative update: preserve existing info, add new progress
            prompt = f"""You are updating a context compaction summary. A previous compaction produced the summary below. New conversation turns have occurred since then and need to be incorporated.

PREVIOUS SUMMARY:
{self._previous_summary}

NEW TURNS TO INCORPORATE:
{content_to_summarize}

Update the summary using this exact structure. PRESERVE all existing information that is still relevant. ADD new progress. Move items from "In Progress" to "Done" when completed. Remove information only if it is clearly obsolete.

## Goal
[What the user is trying to accomplish — preserve from previous summary, update if goal evolved]

## Constraints & Preferences
[User preferences, coding style, constraints, important decisions — accumulate across compactions]

## Progress
### Done
[Completed work — include specific file paths, commands run, results obtained]
### In Progress
[Work currently underway]
### Blocked
[Any blockers or issues encountered]

## Key Decisions
[Important technical decisions and why they were made]

## Relevant Files
[Files read, modified, or created — with brief note on each. Accumulate across compactions.]

## Next Steps
[What needs to happen next to continue the work]

## Critical Context
[Any specific values, error messages, configuration details, or data that would be lost without explicit preservation]

Target ~{summary_budget} tokens. Be specific — include file paths, command outputs, error messages, and concrete values rather than vague descriptions.

Write only the summary body. Do not include any preamble or prefix."""
        else:
            # First compaction: summarize from scratch
            prompt = f"""Create a structured handoff summary for a later assistant that will continue this conversation after earlier turns are compacted.

TURNS TO SUMMARIZE:
{content_to_summarize}

Use this exact structure:

## Goal
[What the user is trying to accomplish]

## Constraints & Preferences
[User preferences, coding style, constraints, important decisions]

## Progress
### Done
[Completed work — include specific file paths, commands run, results obtained]
### In Progress
[Work currently underway]
### Blocked
[Any blockers or issues encountered]

## Key Decisions
[Important technical decisions and why they were made]

## Relevant Files
[Files read, modified, or created — with brief note on each]

## Next Steps
[What needs to happen next to continue the work]

## Critical Context
[Any specific values, error messages, configuration details, or data that would be lost without explicit preservation]

Target ~{summary_budget} tokens. Be specific — include file paths, command outputs, error messages, and concrete values rather than vague descriptions. The goal is to prevent the next assistant from repeating work or losing important details.

Write only the summary body. Do not include any preamble or prefix."""

        call_kwargs = {
            "task": "compression",
            "messages": [{"role": "user", "content": prompt}],
            "max_tokens": summary_budget * 2,
        }
        if self.summary_model:
            call_kwargs["model"] = self.summary_model
        try:
            if progress is not None:
                progress.request_tokens = estimate_messages_tokens_rough(call_kwargs["messages"])
                progress.output_tokens = call_kwargs["max_tokens"]
            response = call_llm(**call_kwargs, progress=progress)
            if attempt is not None and not self._attempt_is_current(attempt):
                return None
            choice = response.choices[0]
            finish_reason = getattr(choice, "finish_reason", None)
            response_status = getattr(response, "status", None)
            incomplete = getattr(response, "incomplete_details", None)
            metadata_available = bool(finish_reason is not None or response_status is not None or incomplete is not None)
            incomplete_reason = incomplete.get("reason") if isinstance(incomplete, dict) else getattr(incomplete, "reason", None)
            if (
                str(finish_reason or "").lower()
                in {
                    "length",
                    "max_tokens",
                    "max_output_tokens",
                    "incomplete",
                    "content_filter",
                }
                or str(response_status or "").lower() == "incomplete"
                or str(incomplete_reason or "").lower() in {"max_tokens", "max_output_tokens"}
            ):
                if defer_failure:
                    raise SummaryValidationError("truncated_output")
                self._attempt_update(
                    attempt,
                    summary_completion_metadata_available=metadata_available,
                    last_summary_failure="truncated_output",
                    last_compaction_outcome="summary_failed",
                    _summary_failure_cooldown_until=time.monotonic() + _SUMMARY_FAILURE_COOLDOWN_SECONDS,
                )
                return None
            content = response.choices[0].message.content
            # Handle cases where content is not a string (e.g., dict from llama.cpp)
            if not isinstance(content, str):
                content = str(content) if content else ""
            summary = content.strip()
            if not summary:
                if defer_failure:
                    raise SummaryValidationError("empty_output")
                self._attempt_update(
                    attempt,
                    summary_completion_metadata_available=metadata_available,
                    last_summary_failure="empty_output",
                    last_compaction_outcome="summary_failed",
                    _summary_failure_cooldown_until=time.monotonic() + _SUMMARY_FAILURE_COOLDOWN_SECONDS,
                )
                return None
            # Managed calls must not clear a cooldown before validation and commit.
            updates = {"summary_completion_metadata_available": metadata_available}
            if not defer_failure:
                updates.update(_summary_failure_cooldown_until=0.0, last_summary_failure=None, last_compaction_outcome="summary_generated")
            if not self._attempt_update(attempt, **updates):
                return None
            return self._with_summary_prefix(summary)
        except Exception as e:
            if attempt is not None and not self._attempt_is_current(attempt):
                return None
            if defer_failure and isinstance(e, SummaryValidationError) and e.classification == "route_cooldown":
                raise
            # Provider errors can embed the full prompt, URL and authorization
            # headers. Log only bounded diagnostic fields, never the raw exception.
            status = _summary_http_status(e)
            classification = classify_summary_failure(e)
            try:
                reason = HTTPStatus(status).phrase
            except ValueError:
                reason = "unspecified"
            origin = e.__traceback__
            while origin.tb_next:
                origin = origin.tb_next
            logger.warning(
                "Summary generation failed: type=%s classification=%s http_status=%s reason=%s deferred=%s origin=%s:%d",
                type(e).__name__,
                classification,
                status,
                reason,
                defer_failure,
                origin.tb_frame.f_code.co_name,
                origin.tb_lineno,
            )
            if defer_failure:
                raise
            self._attempt_update(
                attempt,
                _summary_failure_cooldown_until=time.monotonic() + _SUMMARY_FAILURE_COOLDOWN_SECONDS,
                last_summary_failure=classification,
                last_compaction_outcome="summary_failed",
            )
            return None

    @staticmethod
    def _with_summary_prefix(summary: str) -> str:
        """Normalize summary text to the current compaction handoff format."""
        text = (summary or "").strip()
        for prefix in (LEGACY_SUMMARY_PREFIX, SUMMARY_PREFIX):
            if text.startswith(prefix):
                text = text[len(prefix) :].lstrip()
                break
        return f"{SUMMARY_PREFIX}\n{text}" if text else SUMMARY_PREFIX

    # ------------------------------------------------------------------
    # Tool-call / tool-result pair integrity helpers
    # ------------------------------------------------------------------

    @staticmethod
    def _get_tool_call_id(tc) -> str:
        """Extract the call ID from a tool_call entry (dict or SimpleNamespace)."""
        if isinstance(tc, dict):
            return tc.get("id", "")
        return getattr(tc, "id", "") or ""

    def _sanitize_tool_pairs(self, messages: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """Fix orphaned tool_call / tool_result pairs after compression.

        Two failure modes:
        1. A tool *result* references a call_id whose assistant tool_call was
           removed (summarized/truncated).  The API rejects this with
           "No tool call found for function call output with call_id ...".
        2. An assistant message has tool_calls whose results were dropped.
           The API rejects this because every tool_call must be followed by
           a tool result with the matching call_id.

        This method removes orphaned results and inserts stub results for
        orphaned calls so the message list is always well-formed.
        """
        surviving_call_ids: set = set()
        for msg in messages:
            if msg.get("role") == "assistant":
                for tc in msg.get("tool_calls") or []:
                    cid = self._get_tool_call_id(tc)
                    if cid:
                        surviving_call_ids.add(cid)

        result_call_ids: set = set()
        for msg in messages:
            if msg.get("role") == "tool":
                cid = msg.get("tool_call_id")
                if cid:
                    result_call_ids.add(cid)

        # 1. Remove tool results whose call_id has no matching assistant tool_call
        orphaned_results = result_call_ids - surviving_call_ids
        if orphaned_results:
            messages = [m for m in messages if not (m.get("role") == "tool" and m.get("tool_call_id") in orphaned_results)]
            if not self.quiet_mode:
                logger.info("Compression sanitizer: removed %d orphaned tool result(s)", len(orphaned_results))

        # 2. Add stub results for assistant tool_calls whose results were dropped
        missing_results = surviving_call_ids - result_call_ids
        if missing_results:
            patched: List[Dict[str, Any]] = []
            for msg in messages:
                patched.append(msg)
                if msg.get("role") == "assistant":
                    for tc in msg.get("tool_calls") or []:
                        cid = self._get_tool_call_id(tc)
                        if cid in missing_results:
                            patched.append(
                                {
                                    "role": "tool",
                                    "content": "[Result from earlier conversation — see context summary above]",
                                    "tool_call_id": cid,
                                }
                            )
            messages = patched
            if not self.quiet_mode:
                logger.info("Compression sanitizer: added %d stub tool result(s)", len(missing_results))

        return messages

    def _align_boundary_forward(self, messages: List[Dict[str, Any]], idx: int) -> int:
        """Push a compress-start boundary forward past any orphan tool results.

        If ``messages[idx]`` is a tool result, slide forward until we hit a
        non-tool message so we don't start the summarised region mid-group.
        """
        while idx < len(messages) and messages[idx].get("role") == "tool":
            idx += 1
        return idx

    def _align_boundary_backward(self, messages: List[Dict[str, Any]], idx: int) -> int:
        """Pull a compress-end boundary backward to avoid splitting a
        tool_call / result group.

        If the boundary falls in the middle of a tool-result group (i.e.
        there are consecutive tool messages before ``idx``), walk backward
        past all of them to find the parent assistant message.  If found,
        move the boundary before the assistant so the entire
        assistant + tool_results group is included in the summarised region
        rather than being split (which causes silent data loss when
        ``_sanitize_tool_pairs`` removes the orphaned tail results).
        """
        if idx <= 0 or idx >= len(messages):
            return idx
        # Walk backward past consecutive tool results
        check = idx - 1
        while check >= 0 and messages[check].get("role") == "tool":
            check -= 1
        # If we landed on the parent assistant with tool_calls, pull the
        # boundary before it so the whole group gets summarised together.
        if check >= 0 and messages[check].get("role") == "assistant" and messages[check].get("tool_calls"):
            idx = check
        return idx

    # ------------------------------------------------------------------
    # Tail protection by token budget
    # ------------------------------------------------------------------

    def _find_tail_cut_by_tokens(
        self,
        messages: List[Dict[str, Any]],
        head_end: int,
        token_budget: int | None = None,
        recovery_mode: bool = False,
    ) -> int:
        """Keep a contiguous recent suffix. Charge each tool group as a unit."""
        if token_budget is None:
            token_budget = self.tail_token_budget
        cut = len(messages)
        remaining = token_budget
        while cut > head_end:
            start = cut - 1
            if messages[start].get("role") == "tool":
                start = max(head_end, self._align_boundary_backward(messages, start))
            cost = estimate_messages_tokens_rough(messages[start:cut])
            if cost > remaining:
                break
            remaining -= cost
            cut = start

        if cut == head_end and head_end < len(messages):
            # All remaining turns fit. Prefer the requested recent count
            # where possible, leaving a whole segment for summarization.
            cut = head_end + 1 if recovery_mode else max(head_end + 1, len(messages) - self.protect_last_n)
            cut = self._align_boundary_forward(messages, min(cut, len(messages)))
        return cut

    # ------------------------------------------------------------------
    # Request-local compression budget
    # ------------------------------------------------------------------

    def _compute_request_budget(
        self,
        effective_threshold: int,
        *,
        system_prompt_tokens: int = 0,
        tool_schema_tokens: int = 0,
        ephemeral_injection_tokens: int = 0,
        prefill_message_tokens: int = 0,
        serialization_overhead_tokens: int = 0,
        provider_input_cap: Optional[int] = None,
        tail_retention_ratio: float = RECOVERY_TAIL_RATIO,
    ) -> CompressionBudget:
        """Compute the request-local compression budget.

        Distinguishes the compression trigger threshold (effective_threshold,
        already min(configured, provider_cap)) from the recovery target
        (effective_threshold * RECOVERY_TARGET_RATIO).  The recovery target
        is what compressed history must fit within.

        fixed_request_overhead = system_prompt + tool_schemas +
            ephemeral_injections + prefill_messages + serialization_overhead

        available_history_budget = recovery_target - fixed_request_overhead

        Returns a CompressionBudget with infeasible=True when the fixed
        overhead already exceeds the recovery target, so callers can avoid
        repeatedly invoking the summarizer on an impossible request.
        """
        recovery_target = int(effective_threshold * RECOVERY_TARGET_RATIO)

        fixed_request_overhead = (
            system_prompt_tokens + tool_schema_tokens + ephemeral_injection_tokens + prefill_message_tokens + serialization_overhead_tokens
        )

        available_history_budget = recovery_target - fixed_request_overhead

        budget = CompressionBudget(
            configured_threshold=self.threshold_tokens,
            effective_threshold=effective_threshold,
            provider_input_cap=provider_input_cap,
            recovery_target=recovery_target,
            fixed_request_overhead=fixed_request_overhead,
            system_prompt_tokens=system_prompt_tokens,
            tool_schema_tokens=tool_schema_tokens,
            ephemeral_injection_tokens=ephemeral_injection_tokens,
            prefill_message_tokens=prefill_message_tokens,
            serialization_overhead_tokens=serialization_overhead_tokens,
            available_history_budget=available_history_budget,
            tail_retention_ratio=tail_retention_ratio,
        )

        if available_history_budget <= 0:
            budget.infeasible = True
            budget.infeasibility_reason = (
                "fixed_request_overhead="
                + str(fixed_request_overhead)
                + " exceeds recovery_target="
                + str(recovery_target)
                + " (effective_threshold="
                + str(effective_threshold)
                + ")"
            )
            logger.warning("Compression budget infeasible: %s", budget.infeasibility_reason)
            return budget

        summary_allocation = min(
            self.max_summary_tokens,
            max(_MIN_SUMMARY_TOKENS, available_history_budget // 4),
        )
        budget.summary_allocation_tokens = summary_allocation

        # Maximum available tail after summary allocation (before head subtraction).
        max_available_tail = available_history_budget - summary_allocation
        budget.max_available_tail = max(0, max_available_tail)

        # Preferred tail retention target: a fraction of max available, not the full max.
        preferred_tail = int(max_available_tail * tail_retention_ratio)

        # Never protect more tail than the legacy budget (ensures recovery is
        # never less aggressive than normal compression).
        budget.tail_budget = min(preferred_tail, self.tail_token_budget, max_available_tail)
        budget.tail_budget = max(0, budget.tail_budget)

        budget.protected_head_tokens = 0

        tail_budget = budget.tail_budget
        tail_budget = min(tail_budget, max(0, available_history_budget - _MIN_SUMMARY_TOKENS))
        budget.tail_budget = tail_budget

        budget.remaining_budget = budget.tail_budget
        return budget

    # ------------------------------------------------------------------
    # Main compression entry point
    # ------------------------------------------------------------------

    @staticmethod
    def _control_cancelled(control) -> bool:
        if control is None:
            return False
        try:
            return bool(control.is_cancelled())
        except Exception:
            return True

    @staticmethod
    def _control_publish(control, generation: int, cancel, expected=None):
        if control is None:
            if expected is not None:
                expected.active = False
            return SimpleNamespace(generation=generation, active=True)
        try:
            return control.publish(generation, cancel, expected=expected)
        except Exception:
            return None

    @staticmethod
    def _control_valid(control, fence, generation: int) -> bool:
        if fence is None:
            return False
        if control is None:
            return fence.active and fence.generation == generation
        try:
            return bool(control.valid(fence, generation))
        except Exception:
            return False

    @staticmethod
    def _control_clear(control, fence, generation: int) -> None:
        if fence is None:
            return
        if control is None:
            fence.active = False
            return
        try:
            control.clear(fence, getattr(fence, "generation", generation))
        except Exception:
            pass

    def _run_monitored_summary(
        self,
        turns: List[Dict[str, Any]],
        *,
        generation: int,
        manual: bool,
        stall_timeout: float,
        control,
        fence,
        route: Optional[dict] = None,
        detect_stall: bool = True,
        progress: Optional[AuxiliaryRequestProgress] = None,
    ) -> SimpleNamespace:
        progress = progress or AuxiliaryRequestProgress()
        progress.started_at = time.monotonic()
        result = {"summary": None, "error": None}

        def worker() -> None:
            try:
                if route:
                    with pin_summary_route(route):
                        result["summary"] = self._generate_summary(
                            turns,
                            bypass_cooldown=manual,
                            attempt=generation,
                            progress=progress,
                            defer_failure=True,
                        )
                else:
                    result["summary"] = self._generate_summary(
                        turns,
                        bypass_cooldown=manual,
                        attempt=generation,
                        progress=progress,
                        defer_failure=True,
                    )
            except BaseException as exc:
                result["error"] = exc

        # A copied context prevents a pin or other request-local state from
        # leaking to the detached worker or a concurrent compression.
        context = copy_context()
        thread = threading.Thread(
            target=lambda: context.run(worker),
            daemon=True,
            name=f"context-summary-{generation}",
        )
        thread.start()
        while thread.is_alive():
            if (
                not self._attempt_is_current(generation)
                or self._control_cancelled(control)
                or not self._control_valid(control, fence, generation)
            ):
                progress.cancel()
                return SimpleNamespace(summary=None, error=None, stalled=False, cancelled=True)
            if detect_stall and progress.supported is True and time.monotonic() - progress.last_progress >= max(0.01, stall_timeout):
                revoked_generation = self._revoke_attempt(generation)
                progress.cancel()
                return SimpleNamespace(
                    summary=None,
                    error=None,
                    stalled=True,
                    cancelled=False,
                    generation=revoked_generation,
                )
            progress.wait(min(0.1, max(0.01, stall_timeout)))
        return SimpleNamespace(
            summary=result["summary"],
            error=result["error"],
            stalled=False,
            cancelled=False,
        )

    def _select_fallback_route(
        self, routes, primary_provider, primary_model, *, primary_client=None, session=None, manual=False, request_tokens=0, output_tokens=0
    ):
        """Preflight candidates locally and pin the very client that passed."""
        primary_provider = _normalize_aux_provider(primary_provider)
        primary_url = str(getattr(primary_client, "base_url", "") or "").rstrip("/")
        primary_key = getattr(primary_client, "api_key", None)
        if primary_client is None and primary_provider == _normalize_aux_provider(self.provider):
            primary_url = (self.base_url or "").rstrip("/")
            primary_key = self.api_key
        secondary = None
        if isinstance(routes, dict):
            routes = [routes]
        for index, candidate in enumerate(routes or ()):

            def skip(reason, index=index):
                logger.info("Compression fallback skipped index=%d reason=%s", index, reason)

            if not isinstance(candidate, dict) or not candidate.get("provider") or not candidate.get("model"):
                skip("invalid_configuration")
                continue
            provider = _normalize_aux_provider(str(candidate["provider"]))
            model = str(candidate["model"]).strip()
            if not model or provider == "auto":
                skip("ambiguous_route")
                continue
            base_url = str(candidate.get("base_url") or "").strip() or None
            api_key = str(candidate.get("api_key") or "").strip() or None
            key_env = str(candidate.get("api_key_env") or "").strip()
            if key_env and not api_key:
                api_key = os.getenv(key_env, "").strip()
                if not api_key:
                    skip("missing_configured_key")
                    continue
            try:
                client, resolved_model = resolve_checked_client(
                    provider,
                    model,
                    base_url,
                    api_key,
                    resolver=resolve_provider_client,
                )
                if client is None:
                    skip("credentials_or_endpoint_unavailable")
                    continue
                route = SummaryRoute.from_client(provider, resolved_model or model, client, api_key)
            except Exception:
                skip("resolution_failed")
                continue
            same_provider = provider == primary_provider
            same_endpoint = bool(primary_url and route.endpoint == primary_url)
            key = getattr(client, "api_key", None) or api_key
            if client is primary_client or (primary_key and primary_key == key and key != "no-key-required"):
                skip("same_credential")
            elif (same_endpoint or same_provider) and route.model == primary_model and not (key and primary_key and key != primary_key):
                skip("same_route")
            elif not manual and _cooling(session, route):
                skip("cooldown")
            elif not route.supports_text:
                skip("unsupported_modality")
            elif candidate.get("api_mode") not in (None, "", route.transport):
                skip("unsupported_transport")
            elif (
                (route.context_limit and request_tokens + output_tokens > route.context_limit)
                or (route.input_limit and request_tokens > route.input_limit)
                or (route.output_limit and output_tokens > route.output_limit)
            ):
                skip("insufficient_capacity")
            else:
                pinned = {"provider": provider, "model": route.model, "resolved": route}
                if not same_provider and not same_endpoint:
                    if secondary:
                        secondary["resolved"].close()
                    return pinned
                if secondary is None:
                    secondary = pinned
                    continue
                skip("lower_priority")
            route.close()
        return secondary

    def _finalize_failure(self, generation: int, classification: str, outcome: str) -> None:
        self._owned_update(
            generation,
            retire=True,
            primary_attempt_status="failed",
            commit_fence_state="failed",
            last_summary_failure=classification,
            last_compaction_outcome=outcome,
            _summary_failure_cooldown_until=(0.0 if self._route_failure else time.monotonic() + _SUMMARY_FAILURE_COOLDOWN_SECONDS),
            transcript_outcome="preserved",
            compression_cancellation_state="inactive",
        )

    def compress(
        self,
        messages: List[Dict[str, Any]],
        current_tokens: int = None,
        *,
        manual: bool = False,
        ownership_check=None,
        fallback_routes=None,
        session_id=None,
        attempt_control=None,
        stall_timeout: float = 30.0,
        effective_threshold_tokens: int | None = None,
        system_prompt_tokens: int = 0,
        tool_schema_tokens: int = 0,
        ephemeral_injection_tokens: int = 0,
        prefill_message_tokens: int = 0,
        serialization_overhead_tokens: int = 0,
        provider_input_cap: int | None = None,
        recovery_tail_ratio: float | None = None,
        candidate_tokens=None,
    ) -> List[Dict[str, Any]]:
        """Compress conversation messages by summarizing middle turns.

        Algorithm:
          1. Prune old tool results (cheap pre-pass, no LLM call)
          2. Protect head messages (system prompt + first exchange)
          3. Find tail boundary by token budget (~20K tokens of recent context)
          4. Summarize middle turns with structured LLM prompt
          5. On re-compression, iteratively update the previous summary

        After compression, orphaned tool_call / tool_result pairs are cleaned
        up so the API never receives mismatched IDs.
        """
        # Validate the request-local threshold override before mutating state.
        effective_threshold = self.threshold_tokens
        # Request-local recovery budget is only active when an explicit override
        # (effective_threshold_tokens or provider_input_cap) is supplied.  Without
        # an override, legacy tail-selection behaviour is preserved.
        recovery_mode = effective_threshold_tokens is not None or provider_input_cap is not None
        if effective_threshold_tokens is not None:
            if type(effective_threshold_tokens) is not int or effective_threshold_tokens <= 0:
                raise ValueError("effective_threshold_tokens must be a positive integer")
            effective_threshold = min(self.threshold_tokens, effective_threshold_tokens)
        if provider_input_cap is not None:
            effective_threshold = min(effective_threshold, provider_input_cap)

        original_messages = messages
        attempt = self._begin_logical_attempt(manual=manual)

        # Compute the request-local compression budget (recovery mode only).
        # The budget is a local, attempt-local CompressionBudget so an older
        # attempt cannot read a newer attempt's budget.  self._request_budget is
        # retained only as a generation-guarded diagnostic snapshot; all
        # downstream planning uses the local `budget`.
        budget = None
        if recovery_mode:
            budget = self._compute_request_budget(
                effective_threshold,
                system_prompt_tokens=system_prompt_tokens,
                tool_schema_tokens=tool_schema_tokens,
                ephemeral_injection_tokens=ephemeral_injection_tokens,
                prefill_message_tokens=prefill_message_tokens,
                serialization_overhead_tokens=serialization_overhead_tokens,
                provider_input_cap=provider_input_cap,
                tail_retention_ratio=recovery_tail_ratio if recovery_tail_ratio is not None else RECOVERY_TAIL_RATIO,
            )
            # Publish diagnostics under this attempt's generation ownership.
            self._owned_update(
                attempt,
                recovery_target_tokens=budget.recovery_target,
                fixed_request_overhead_tokens=budget.fixed_request_overhead,
                available_history_budget=budget.available_history_budget,
                protected_head_tokens=budget.protected_head_tokens,
                summary_allocation_tokens=budget.summary_allocation_tokens,
                tail_budget_from_budget=budget.tail_budget,
                infeasibility_reason=budget.infeasibility_reason,
                _request_budget=budget,
            )

            if budget.infeasible:
                self._owned_update(
                    attempt,
                    last_compaction_outcome="budget_infeasible",
                    primary_attempt_status="skipped",
                    stall_detection_outcome="not_attempted",
                    commit_fence_state="unavailable",
                    compression_cancellation_state="inactive",
                    transcript_outcome="preserved",
                )
                return original_messages
        else:
            self._owned_update(
                attempt,
                recovery_target_tokens=None,
                fixed_request_overhead_tokens=None,
                available_history_budget=None,
                protected_head_tokens=None,
                summary_allocation_tokens=None,
                tail_budget_from_budget=0,
                infeasibility_reason=None,
                _request_budget=None,
            )
        n_messages = len(messages)
        overhead = (
            system_prompt_tokens + tool_schema_tokens + ephemeral_injection_tokens + prefill_message_tokens + serialization_overhead_tokens
        )
        # The caller may report history alone or an already assembled request.
        display_tokens = max(
            current_tokens or self.last_prompt_tokens,
            estimate_messages_tokens_rough(messages) + overhead,
        )

        # Track request-local compression diagnostics for observability.
        self._owned_update(
            attempt,
            effective_threshold_tokens=effective_threshold,
            pre_compression_tokens=display_tokens,
            post_compression_tokens=None,
            request_budget_valid=None,
        )

        # If below the effective compression threshold, preserve the transcript unchanged.
        if not manual and display_tokens < effective_threshold:
            self._owned_update(
                attempt,
                last_compaction_outcome="insufficient_messages" if n_messages < self.minimum_messages_to_compress else "below_threshold",
                primary_attempt_status="skipped",
                stall_detection_outcome="not_attempted",
                commit_fence_state="unavailable",
                compression_cancellation_state="inactive",
                transcript_outcome="preserved",
            )
            return original_messages

        # Phase 1: Prune old tool results (cheap, no LLM call)
        messages, pruned_count = self._prune_old_tool_results(
            messages,
            protect_tail_count=self.protect_last_n * 3,
        )
        if pruned_count and not self.quiet_mode:
            logger.info("Pre-compression: pruned %d old tool result(s)", pruned_count)

        # Phase 2: Determine boundaries
        latest_user = next((i for i in reversed(range(n_messages)) if messages[i].get("role") == "user"), None)
        compress_start = self._align_boundary_forward(messages, min(self.protect_first_n, n_messages))
        # Even the first exchange can contain the entire oversized tool
        # response. Keep system instructions and the active user request.
        available = budget.available_history_budget if budget else effective_threshold - overhead
        reserve = budget.summary_allocation_tokens if budget else self.max_summary_tokens
        history_limit = min(available, display_tokens - overhead) - reserve
        head_tokens = estimate_messages_tokens_rough(messages[:compress_start])
        user_tokens = (
            estimate_messages_tokens_rough([messages[latest_user]]) if latest_user is not None and latest_user >= compress_start else 0
        )
        if head_tokens + user_tokens >= history_limit or all(i == latest_user for i in range(compress_start, n_messages)):
            compress_start = 0
            while compress_start < n_messages and (messages[compress_start].get("role") == "system" or compress_start == latest_user):
                compress_start += 1
            head_tokens = estimate_messages_tokens_rough(messages[:compress_start])

        # Reserve space for the aligned head and summary before retaining
        # recent turns. A manual request can be far below the trigger.
        max_tail = max(0, history_limit - head_tokens)
        if manual:
            max_tail = min(max_tail, int(estimate_messages_tokens_rough(messages) * self.summary_target_ratio))
        tail_budget = max_tail if max_tail < self.tail_token_budget else None
        if budget is not None:
            budget.protected_head_tokens = head_tokens
            budget.tail_budget = min(budget.tail_budget, max_tail)
            tail_budget = budget.tail_budget
            self._owned_update(
                attempt,
                protected_head_tokens=head_tokens,
                tail_budget_from_budget=tail_budget,
                _request_budget=budget,
            )
        compress_end = self._find_tail_cut_by_tokens(messages, compress_start, token_budget=tail_budget, recovery_mode=recovery_mode)

        # A large result can move the suffix past the latest user turn.
        # Keep that turn verbatim outside the generated summary.
        turns_to_summarize = [messages[i] for i in range(compress_start, compress_end) if i != latest_user]
        if not turns_to_summarize:
            self._owned_update(
                attempt,
                last_compaction_outcome="no_compressible_middle",
                primary_attempt_status="skipped",
                stall_detection_outcome="not_attempted",
                commit_fence_state="unavailable",
                compression_cancellation_state="inactive",
                transcript_outcome="preserved",
            )
            return original_messages

        if not self.quiet_mode:
            logger.info(
                "Context compression triggered (%d tokens, %d effective threshold; configured=%d trigger=%s)",
                display_tokens,
                effective_threshold,
                self.threshold_tokens,
                self.compression_trigger_source or "unknown",
            )
            logger.info(
                "Model context limit: %d tokens (%.0f%% = %d)",
                self.context_length,
                self.threshold_percent * 100,
                self.threshold_tokens,
            )
            tail_msgs = n_messages - compress_end
            logger.info(
                "Summarizing turns %d-%d (%d turns), protecting %d head + %d tail messages",
                compress_start + 1,
                compress_end,
                len(turns_to_summarize),
                compress_start,
                tail_msgs,
            )

        # Phase 3: Generate structured summary under a published commit fence.
        session = session_id or self._local_scope

        def guard(route):
            if not manual and _cooling(session, route):
                raise SummaryValidationError("route_cooldown")

        primary_progress = AuxiliaryRequestProgress()
        primary_progress.route_guard = guard
        primary_fence = self._control_publish(
            attempt_control,
            attempt,
            primary_progress.cancel,
        )
        if primary_fence is None:
            cancelled = self._control_cancelled(attempt_control)
            self._owned_update(
                attempt,
                retire=True,
                last_compaction_outcome="cancelled" if cancelled else "fence_unavailable",
                primary_attempt_status="cancelled" if cancelled else "failed",
                commit_fence_state="revoked" if cancelled else "unavailable",
                compression_cancellation_state="cancelled" if cancelled else "inactive",
            )
            return original_messages
        if not self._owned_update(attempt, commit_fence_state="active"):
            self._control_clear(attempt_control, primary_fence, attempt)
            return original_messages

        # _run_monitored_summary owns its request progress bridge; publish a
        # cancellation closure that is rebound to that bridge by the control.
        run = self._run_monitored_summary(
            turns_to_summarize,
            generation=attempt,
            manual=manual,
            stall_timeout=stall_timeout,
            control=attempt_control,
            fence=primary_fence,
            progress=primary_progress,
        )
        summary = run.summary
        active_fence = primary_fence
        if not run.stalled:
            self._owned_update(
                attempt,
                stall_detection_outcome=(
                    "no_stall"
                    if primary_progress.supported is True
                    else "unsupported"
                    if primary_progress.supported is False
                    else "not_observed"
                ),
            )

        def cancel_attempt():
            if self.fallback_attempted:
                self._owned_update(attempt, last_fallback_outcome="cancelled")
            self._owned_update(
                attempt,
                retire=True,
                primary_attempt_status="cancelled",
                commit_fence_state="revoked",
                compression_cancellation_state="cancelled",
                last_compaction_outcome="cancelled",
                transcript_outcome="preserved",
            )
            self._control_clear(attempt_control, active_fence, attempt)
            return original_messages

        def owns_result():
            if self._control_cancelled(attempt_control) or not self._control_valid(attempt_control, active_fence, attempt):
                return False
            try:
                return ownership_check is None or bool(ownership_check())
            except Exception:
                return False

        primary_generation = attempt
        if run.cancelled or not owns_result():
            if run.stalled and run.generation is not None:
                attempt = run.generation
            return cancel_attempt()

        self._record_route(run.generation if run.stalled else attempt, session, "primary", primary_progress, run)
        if run.stalled or run.error is not None:
            if run.stalled:
                if run.generation is None:
                    self._control_clear(attempt_control, active_fence, attempt)
                    return original_messages
                attempt = run.generation
                self._owned_update(
                    attempt,
                    primary_attempt_status="stalled",
                    stall_detection_outcome="confirmed_stall",
                    commit_fence_state="revoked",
                )
                classification = "timeout"
            else:
                classification = classify_summary_failure(run.error)
            if not self._attempt_is_current(attempt) or self._control_cancelled(attempt_control):
                return cancel_attempt()
            if classification == "summary_cooldown":
                self._owned_update(
                    attempt,
                    retire=True,
                    primary_attempt_status="skipped",
                    commit_fence_state="unavailable",
                    last_compaction_outcome="summary_cooldown",
                    transcript_outcome="preserved",
                    compression_cancellation_state="inactive",
                )
                self._control_clear(attempt_control, active_fence, attempt)
                return original_messages

            # Overflow keeps its same-route retry. Every other failure shares
            # the stall path's single permit and pinned fallback request.
            overflow = classification == "context_overflow"
            route = None
            if not overflow:
                if fallback_routes:
                    try:
                        if primary_progress.summary_route:
                            provider = primary_progress.summary_route.provider
                            model = primary_progress.summary_route.model
                        else:
                            provider, model = resolve_task_route("compression", model=self.summary_model or None)
                        route = self._select_fallback_route(
                            fallback_routes,
                            provider,
                            model or self.summary_model or self.model,
                            primary_client=primary_progress.summary_client,
                            session=session,
                            manual=manual,
                            request_tokens=primary_progress.request_tokens,
                            output_tokens=primary_progress.output_tokens,
                        )
                    except Exception as exc:
                        logger.warning("Summary route resolution failed: type=%s", type(exc).__name__)
                if route is None:
                    if classification == "route_cooldown":
                        self._owned_update(
                            attempt,
                            retire=True,
                            primary_attempt_status="skipped",
                            commit_fence_state="unavailable",
                            last_compaction_outcome="summary_cooldown",
                            transcript_outcome="preserved",
                            compression_cancellation_state="inactive",
                        )
                        self._control_clear(attempt_control, active_fence, attempt)
                        return original_messages
                    outcome = "fallback_unavailable" if run.stalled else "summary_failed"
                    self._finalize_failure(attempt, classification, outcome)
                    self._control_clear(attempt_control, active_fence, attempt)
                    return original_messages

            def release_unused_route():
                if route and route.get("resolved"):
                    route["resolved"].close()

            if not self._control_valid(attempt_control, active_fence, primary_generation):
                release_unused_route()
                return cancel_attempt()
            generation = self._claim_recovery(attempt, new_generation=not run.stalled)
            if generation is None:
                release_unused_route()
                self._finalize_failure(attempt, classification, "summary_failed")
                self._control_clear(attempt_control, active_fence, attempt)
                return original_messages
            attempt = generation
            progress = AuxiliaryRequestProgress()
            fence = self._control_publish(attempt_control, attempt, progress.cancel, expected=active_fence)
            if fence is None:
                release_unused_route()
                if self._control_cancelled(attempt_control):
                    return cancel_attempt()
                self._finalize_failure(attempt, classification, "overflow_recovery_failed" if overflow else "fallback_fence_unavailable")
                self._control_clear(attempt_control, active_fence, attempt)
                return original_messages
            active_fence = fence
            if not owns_result() or not self._attempt_is_current(attempt):
                release_unused_route()
                return cancel_attempt()
            if overflow:
                self._owned_update(
                    attempt, last_compaction_outcome="overflow_recovery_attempted", primary_attempt_status="overflow_recovery"
                )
            else:
                self._owned_update(
                    attempt,
                    primary_attempt_status=("skipped" if classification == "route_cooldown" else "stalled" if run.stalled else "failed"),
                    fallback_attempted=True,
                    fallback_provider=route["provider"],
                    fallback_model=route["model"],
                    last_fallback_outcome="running",
                    commit_fence_state="active",
                )
            run = self._run_monitored_summary(
                turns_to_summarize,
                generation=attempt,
                manual=True,
                stall_timeout=stall_timeout,
                control=attempt_control,
                fence=active_fence,
                route=route,
                progress=progress,
            )
            summary = run.summary
            if run.cancelled:
                return cancel_attempt()
            self._record_route(
                run.generation if run.stalled else attempt,
                session,
                "overflow" if overflow else "fallback",
                progress,
                run,
            )
            if run.stalled or run.error is not None:
                if run.stalled:
                    attempt = run.generation or attempt
                failure = "timeout" if run.stalled else classify_summary_failure(run.error)
                state = "stalled" if run.stalled else "failed"
                if not overflow:
                    self._owned_update(attempt, last_fallback_outcome=state)
                self._finalize_failure(attempt, failure, ("overflow_recovery_" if overflow else "fallback_") + state)
                self._control_clear(attempt_control, active_fence, attempt)
                return original_messages

        if not summary or not self._attempt_is_current(attempt):
            return cancel_attempt()

        # Commit iterative state only after validation and ownership checks.
        summary_body = summary
        if summary_body.startswith(SUMMARY_PREFIX):
            summary_body = summary_body[len(SUMMARY_PREFIX) :].lstrip()
        if self.rolling_manager is not None:
            previous = self.rolling_manager.load()
            checkpoint = self.rolling_manager.apply_summary(
                summary, previous=previous, new_turns=turns_to_summarize
            )
            if checkpoint is not None:
                self.rolling_manager.save(checkpoint)
                summary = render_checkpoint_text(checkpoint)
        # Phase 4: Assemble compressed message list
        compressed = []
        for i in range(compress_start):
            msg = messages[i].copy()
            if i == 0 and msg.get("role") == "system" and self.compression_count == 0:
                msg["content"] = (
                    (msg.get("content") or "")
                    + "\n\n[Note: Some earlier conversation turns have been compacted into a handoff summary to preserve context space. The current session state may still reflect earlier work, so build on that summary and state rather than re-doing work.]"
                )
            compressed.append(msg)

        if latest_user is not None and compress_start <= latest_user < compress_end:
            compressed.append(messages[latest_user].copy())

        _merge_summary_into_tail = False
        if summary:
            last_head_role = compressed[-1].get("role", "user") if compressed else "user"
            first_tail_role = messages[compress_end].get("role", "user") if compress_end < n_messages else "user"
            # Pick a role that avoids consecutive same-role with both neighbors.
            # Priority: avoid colliding with head (already committed), then tail.
            if last_head_role in ("assistant", "tool"):
                summary_role = "user"
            else:
                summary_role = "assistant"
            # If the chosen role collides with the tail AND flipping wouldn't
            # collide with the head, flip it.
            if compress_end < n_messages and summary_role == first_tail_role:
                flipped = "assistant" if summary_role == "user" else "user"
                if flipped != last_head_role:
                    summary_role = flipped
                else:
                    # Both roles would create consecutive same-role messages
                    # (e.g. head=assistant, tail=user — neither role works).
                    # Merge the summary into the first tail message instead
                    # of inserting a standalone message that breaks alternation.
                    _merge_summary_into_tail = compress_end != latest_user and isinstance(messages[compress_end].get("content"), str)
            if not _merge_summary_into_tail:
                compressed.append({"role": summary_role, "content": summary})
        for i in range(compress_end, n_messages):
            msg = messages[i].copy()
            if _merge_summary_into_tail and i == compress_end:
                original = msg.get("content") or ""
                msg["content"] = summary + "\n\n" + original
                _merge_summary_into_tail = False
            compressed.append(msg)

        compressed = self._sanitize_tool_pairs(compressed)

        # Check all provider-visible buckets before publishing iterative state.
        post_tokens = estimate_messages_tokens_rough(compressed) + overhead
        if candidate_tokens is not None:
            if not owns_result():
                return cancel_attempt()
            try:
                post_tokens = candidate_tokens(compressed)
            except Exception as exc:
                logger.warning("Compression request rebuild failed (%s)", type(exc).__name__)
                self._finalize_failure(attempt, "request_rebuild", "request_rebuild_failed")
                self._control_clear(attempt_control, active_fence, attempt)
                return original_messages
        target = budget.recovery_target if budget is not None else effective_threshold
        # Standalone primary planning retains its two-pass semantics. A
        # rebuilt request or fallback must fit the target before publication.
        budget_limit = target if candidate_tokens is not None or attempt != primary_generation else effective_threshold
        # Only local estimates share a basis. Rebuilding can introduce prompt
        # material that was unavailable when the history was measured.
        limit = budget_limit if candidate_tokens is not None else min(budget_limit, display_tokens)
        if not owns_result():
            return cancel_attempt()
        with self._attempt_lock:
            can_commit = (
                attempt == self._attempt_generation
                and self.commit_fence_state == "active"
                and self._control_valid(attempt_control, active_fence, attempt)
            )
            if can_commit:
                self.post_compression_tokens = post_tokens
                self.request_budget_valid = post_tokens < min(target, limit)
                if budget is not None:
                    budget.remaining_budget = max(0, target - post_tokens)
            if can_commit and post_tokens < limit:
                successful = progress if self.logical_attempt_count > 1 else primary_progress
                if successful.summary_route:
                    with _ROUTE_LOCK:
                        _ROUTE_FAILURES.pop(_route_key(session, successful.summary_route), None)
                self._previous_summary = summary_body
                self.compression_count += 1
                self.last_compaction_outcome = "compacted"
                self._last_compression_time = time.monotonic()
                if self.fallback_attempted:
                    self.last_fallback_outcome = "succeeded"
                else:
                    self.primary_attempt_status = "succeeded"
                self.commit_fence_state = "committed"
                self.compression_cancellation_state = "inactive"
                self.transcript_outcome = "committed"
                self.last_summary_failure = None
                self._summary_failure_cooldown_until = 0.0
                self.estimated_reclaimed_tokens = max(0, display_tokens - post_tokens)
                if budget is not None:
                    budget.estimated_reclaimed_tokens = self.estimated_reclaimed_tokens
        if not can_commit:
            return cancel_attempt()
        if post_tokens >= limit:
            logger.warning(
                "Compression candidate rejected provider=%s model=%s request_tokens=%d budget_limit=%d acceptance_limit=%d",
                _safe_label(self.provider),
                _safe_label(self.model),
                post_tokens,
                budget_limit,
                limit,
            )
            if self.fallback_attempted:
                self._owned_update(attempt, last_fallback_outcome="failed")
            self._finalize_failure(attempt, "context_overflow", "request_budget_exceeded")
        self._control_clear(attempt_control, active_fence, attempt)
        if post_tokens >= limit:
            return original_messages

        if not self.quiet_mode:
            saved_estimate = self.estimated_reclaimed_tokens
            logger.info(
                "Compressed: %d -> %d messages (~%d tokens saved)",
                n_messages,
                len(compressed),
                saved_estimate,
            )
            logger.info("Compression #%d complete", self.compression_count)

        return compressed
