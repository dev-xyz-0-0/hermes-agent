"""Error formatting, redaction, and request diagnostic helpers for Hermes Agent.

Separated from ``agent/error_classifier.py`` (retry/failover classification)
and ``run_agent.py`` (agent conversation loop). Never imports ``run_agent``.
"""

import copy
import json
import logging
import re
import time
from dataclasses import asdict
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Dict, Optional

from agent.usage_pricing import normalize_usage

logger = logging.getLogger(__name__)


def summarize_api_error(error: Exception) -> str:
    """Extract a human-readable one-liner from an API error.

    Handles Cloudflare HTML error pages (502, 503, etc.) by pulling the
    <title> tag instead of dumping raw HTML. Falls back to a truncated
    str(error) for everything else.
    """
    raw = str(error)

    # Cloudflare / proxy HTML pages: grab the <title> for a clean summary
    if "<!DOCTYPE" in raw or "<html" in raw:
        m = re.search(r"<title[^>]*>([^<]+)</title>", raw, re.IGNORECASE)
        title = m.group(1).strip() if m else "HTML error page (title not found)"
        # Also grab Cloudflare Ray ID if present
        ray = re.search(r"Cloudflare Ray ID:\s*<strong[^>]*>([^<]+)</strong>", raw)
        ray_id = ray.group(1).strip() if ray else None
        status_code = getattr(error, "status_code", None)
        parts = []
        if status_code:
            parts.append(f"HTTP {status_code}")
        parts.append(title)
        if ray_id:
            parts.append(f"Ray {ray_id}")
        return " — ".join(parts)

    # JSON body errors from OpenAI/Anthropic SDKs
    body = getattr(error, "body", None)
    if isinstance(body, dict):
        msg = body.get("error", {}).get("message") if isinstance(body.get("error"), dict) else body.get("message")
        if msg:
            status_code = getattr(error, "status_code", None)
            prefix = f"HTTP {status_code}: " if status_code else ""
            return f"{prefix}{msg[:300]}"

    # Fallback: truncate the raw string but give more room than 200 chars
    status_code = getattr(error, "status_code", None)
    prefix = f"HTTP {status_code}: " if status_code else ""
    return f"{prefix}{raw[:500]}"


def mask_api_key_for_logs(key: Optional[str]) -> Optional[str]:
    """Mask an API key for safe diagnostic logging."""
    if not key:
        return None
    if len(key) <= 12:
        return "***"
    return f"{key[:8]}...{key[-4:]}"


def clean_error_message(error_msg: str) -> str:
    """Clean up error messages for user display, removing HTML, redacting keys, and truncating."""
    if not error_msg:
        return "Unknown error"

    # Remove HTML content (common with CloudFlare and gateway error pages)
    if error_msg.strip().startswith("<!DOCTYPE html") or "<html" in error_msg:
        return "Service temporarily unavailable (HTML error page returned)"

    # Remove newlines and excessive whitespace
    cleaned = " ".join(error_msg.split())

    # Redact API keys (sk- prefixed tokens: Anthropic, OpenAI, OpenRouter, etc.)
    cleaned = re.sub(r"sk-[A-Za-z0-9_-]{8,}", "sk-***-REDACTED", cleaned)

    # Redact Bearer authorization tokens (generic tokens not starting with sk-)
    cleaned = re.sub(r"Bearer\s+[A-Za-z0-9._-]{8,}", "Bearer ***REDACTED", cleaned, flags=re.IGNORECASE)

    # Redact Authorization headers
    cleaned = re.sub(r"Authorization:\s*[A-Za-z0-9._-]{8,}", "Authorization: ***REDACTED", cleaned, flags=re.IGNORECASE)

    # Redact credentials embedded in URLs (user:pass@host or api_key@host)
    cleaned = re.sub(r"://[^:/\s]+:[^@/\s]+@", "://***REDACTED:***REDACTED@", cleaned)

    # Redact API keys / tokens in query parameters
    cleaned = re.sub(r"[?&](api_key|token|access_token|secret)=[A-Za-z0-9._-]+", r" =***REDACTED", cleaned, flags=re.IGNORECASE)

    # Truncate if too long
    if len(cleaned) > 150:
        cleaned = cleaned[:150] + "..."

    return cleaned


def extract_api_error_context(error: Exception) -> Dict[str, Any]:
    """Extract structured rate-limit details from provider errors."""
    context: Dict[str, Any] = {}

    body = getattr(error, "body", None)
    payload = None
    if isinstance(body, dict):
        payload = body.get("error") if isinstance(body.get("error"), dict) else body
    if isinstance(payload, dict):
        reason = payload.get("code") or payload.get("error")
        if isinstance(reason, str) and reason.strip():
            context["reason"] = reason.strip()
        message = payload.get("message") or payload.get("error_description")
        if isinstance(message, str) and message.strip():
            context["message"] = message.strip()
        for key in ("resets_at", "reset_at"):
            value = payload.get(key)
            if value not in (None, ""):
                context["reset_at"] = value
                break
        retry_after = payload.get("retry_after")
        if retry_after not in (None, "") and "reset_at" not in context:
            try:
                context["reset_at"] = time.time() + float(retry_after)
            except (TypeError, ValueError):
                pass

    response = getattr(error, "response", None)
    headers = getattr(response, "headers", None)
    if headers:
        retry_after = headers.get("retry-after") or headers.get("Retry-After")
        if retry_after and "reset_at" not in context:
            try:
                context["reset_at"] = time.time() + float(retry_after)
            except (TypeError, ValueError):
                pass
        ratelimit_reset = headers.get("x-ratelimit-reset")
        if ratelimit_reset and "reset_at" not in context:
            context["reset_at"] = ratelimit_reset

    if "message" not in context:
        raw_message = str(error).strip()
        if raw_message:
            context["message"] = raw_message[:500]

    if "reset_at" not in context:
        message = context.get("message") or ""
        if isinstance(message, str):
            delay_match = re.search(r"quotaResetDelay[:\s\"]+(\\d+(?:\\.\\d+)?)(ms|s)", message, re.IGNORECASE)
            if delay_match:
                value = float(delay_match.group(1))
                seconds = value / 1000.0 if delay_match.group(2).lower() == "ms" else value
                context["reset_at"] = time.time() + seconds
            else:
                sec_match = re.search(
                    r"retry\s+(?:after\s+)?(\d+(?:\.\d+)?)\s*(?:sec|secs|seconds|s\b)",
                    message,
                    re.IGNORECASE,
                )
                if sec_match:
                    context["reset_at"] = time.time() + float(sec_match.group(1))

    return context


def usage_summary_for_api_request_hook(
    response: Any,
    *,
    provider: str = "",
    api_mode: str = "",
) -> Optional[Dict[str, Any]]:
    """Token buckets for ``post_api_request`` plugins (no raw ``response`` object)."""
    if response is None:
        return None
    raw_usage = getattr(response, "usage", None)
    if not raw_usage:
        return None

    cu = normalize_usage(raw_usage, provider=provider, api_mode=api_mode)
    summary = asdict(cu)
    summary.pop("raw_usage", None)
    summary["prompt_tokens"] = cu.prompt_tokens
    summary["total_tokens"] = cu.total_tokens
    return summary


def dump_api_request_debug(
    api_kwargs: Dict[str, Any],
    *,
    reason: str,
    error: Optional[Exception] = None,
    session_id: Optional[str] = None,
    base_url: str = "",
    api_mode: str = "",
    client: Any = None,
    logs_dir: Optional[Path] = None,
    log_prefix: str = "",
    verbose_logging: bool = False,
    mask_api_key_fn: Optional[Callable[[Optional[str]], Optional[str]]] = None,
    vprint_fn: Optional[Callable[[str], Any]] = None,
    env_var_enabled_fn: Optional[Callable[[str], bool]] = None,
) -> Optional[Path]:
    """Dump a debug-friendly HTTP request record for the active inference API."""
    _mask = mask_api_key_fn or mask_api_key_for_logs
    try:
        body = copy.deepcopy(api_kwargs)
        body.pop("timeout", None)
        body = {k: v for k, v in body.items() if v is not None}

        api_key = None
        try:
            api_key = getattr(client, "api_key", None)
        except Exception as e:
            logger.debug("Could not extract API key for debug dump: %s", e)

        dump_payload: Dict[str, Any] = {
            "timestamp": datetime.now().isoformat(),
            "session_id": session_id,
            "reason": reason,
            "request": {
                "method": "POST",
                "url": f"{base_url.rstrip('/')}{'/responses' if api_mode == 'codex_responses' else '/chat/completions'}",
                "headers": {
                    "Authorization": f"Bearer {_mask(api_key)}",
                    "Content-Type": "application/json",
                },
                "body": body,
            },
        }

        if error is not None:
            error_info: Dict[str, Any] = {
                "type": type(error).__name__,
                "message": str(error),
            }
            for attr_name in ("status_code", "request_id", "code", "param", "type"):
                attr_value = getattr(error, attr_name, None)
                if attr_value is not None:
                    error_info[attr_name] = attr_value

            body_attr = getattr(error, "body", None)
            if body_attr is not None:
                error_info["body"] = body_attr

            response_obj = getattr(error, "response", None)
            if response_obj is not None:
                try:
                    error_info["response_status"] = getattr(response_obj, "status_code", None)
                    error_info["response_text"] = response_obj.text
                except Exception as e:
                    logger.debug("Could not extract error response details: %s", e)

            dump_payload["error"] = error_info

        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
        dump_file = logs_dir / f"request_dump_{session_id}_{timestamp}.json"
        dump_file.write_text(
            json.dumps(dump_payload, ensure_ascii=False, indent=2, default=str),
            encoding="utf-8",
        )

        if vprint_fn is not None:
            vprint_fn(f"{log_prefix}🧾 Request debug dump written to: {dump_file}")

        if env_var_enabled_fn is not None and env_var_enabled_fn("HERMES_DUMP_REQUEST_STDOUT"):
            print(json.dumps(dump_payload, ensure_ascii=False, indent=2, default=str))

        return dump_file
    except Exception as dump_error:
        if verbose_logging:
            logging.warning(f"Failed to dump API request debug payload: {dump_error}")
        return None
