"""Provider fallback activation and primary runtime restoration (Phase 8).

No reverse imports from run_agent.py; all AIAgent state mutations happen
through explicit callbacks/setters passed at invocation time.
"""

import logging
import os
from urllib.parse import urlsplit
from typing import Any, Callable


def has_pending_fallback(fallback_chain: list | None, fallback_index: int) -> bool:
    """Whether a fallback provider is available to switch to."""
    chain = fallback_chain or []
    return fallback_index < len(chain)


def try_activate_fallback(
    *,
    fallback_chain: list,
    get_fallback_index_fn: Callable[[], int],
    set_fallback_index_fn: Callable[[int], None],
    get_model_fn: Callable[[], str],
    apply_runtime_state_fn: Callable[..., None],
    is_direct_openai_url_fn: Callable[[str], bool],
    context_compressor: Any,
    emit_status_fn: Callable[[str], None],
) -> bool:
    """Switch to the next fallback model/provider in the chain."""
    while True:
        idx = get_fallback_index_fn()
        if idx >= len(fallback_chain):
            return False

        fb = fallback_chain[idx]
        set_fallback_index_fn(idx + 1)
        fb_provider = (fb.get("provider") or "").strip().lower()
        fb_model = (fb.get("model") or "").strip()
        if not fb_provider or not fb_model:
            continue

        try:
            from agent.auxiliary_client import _normalize_aux_provider, resolve_checked_client
            from hermes_cli.model_normalize import normalize_model_for_provider

            # Keep the configured OpenAI label for runtime and compressor state.
            if fb_provider != "openai":
                fb_provider = _normalize_aux_provider(fb_provider)
            if fb_provider in {"openai", "openai-api", "openai-codex", "xai", "xai-oauth"}:
                fb_model = normalize_model_for_provider(fb_model, fb_provider)

            fb_base_url_hint = (fb.get("base_url") or "").strip() or None
            fb_api_key_hint = (fb.get("api_key") or "").strip() or None
            if not fb_api_key_hint and fb.get("api_key_env"):
                fb_api_key_hint = os.getenv(fb["api_key_env"], "").strip() or None
            if (
                fb_base_url_hint
                and urlsplit(fb_base_url_hint).hostname in {"ollama.com", "api.ollama.com"}
                and not fb_api_key_hint
            ):
                fb_api_key_hint = os.getenv("OLLAMA_API_KEY") or None
            fb_client, _ = resolve_checked_client(
                fb_provider,
                model=fb_model,
                raw_codex=True,
                base_url=fb_base_url_hint,
                api_key=fb_api_key_hint,
            )
            if fb_client is None:
                logging.warning(
                    "Fallback to %s failed: provider not configured",
                    fb_provider,
                )
                continue

            fb_api_mode = "chat_completions"
            fb_base_url = str(fb_client.base_url)
            if fb_provider in {"openai-codex", "xai", "xai-oauth"}:
                fb_api_mode = "codex_responses"
            elif fb_provider == "anthropic" or fb_base_url.rstrip("/").lower().endswith("/anthropic"):
                fb_api_mode = "anthropic_messages"
            elif is_direct_openai_url_fn(fb_base_url):
                fb_api_mode = "codex_responses"

            old_model = get_model_fn()
            is_native_anthropic = fb_api_mode == "anthropic_messages"
            use_prompt_caching = (
                ("openrouter" in fb_base_url.lower() and "claude" in fb_model.lower())
                or is_native_anthropic
            )

            if is_native_anthropic:
                from agent.anthropic_adapter import (
                    _is_oauth_token,
                    build_anthropic_client,
                    resolve_anthropic_token,
                )

                effective_key = (
                    (fb_client.api_key or resolve_anthropic_token() or "")
                    if fb_provider == "anthropic"
                    else (fb_client.api_key or "")
                )
                anthropic_base_url = getattr(fb_client, "base_url", None)
                apply_runtime_state_fn(
                    model=fb_model,
                    provider=fb_provider,
                    base_url=fb_base_url,
                    api_mode=fb_api_mode,
                    api_key=effective_key,
                    client=None,
                    client_kwargs={},
                    use_prompt_caching=use_prompt_caching,
                    anthropic_api_key=effective_key,
                    anthropic_base_url=anthropic_base_url,
                    anthropic_client=build_anthropic_client(effective_key, anthropic_base_url),
                    is_anthropic_oauth=_is_oauth_token(effective_key),
                )
                effective_api_key = effective_key
            else:
                apply_runtime_state_fn(
                    model=fb_model,
                    provider=fb_provider,
                    base_url=fb_base_url,
                    api_mode=fb_api_mode,
                    api_key=fb_client.api_key,
                    client=fb_client,
                    client_kwargs={
                        "api_key": fb_client.api_key,
                        "base_url": fb_base_url,
                    },
                    use_prompt_caching=use_prompt_caching,
                )
                effective_api_key = fb_client.api_key

            if context_compressor is not None:
                from agent.model_metadata import get_model_context_length

                fb_context_length = get_model_context_length(
                    fb_model,
                    base_url=fb_base_url,
                    api_key=effective_api_key,
                    provider=fb_provider,
                )
                context_compressor.model = fb_model
                context_compressor.base_url = fb_base_url
                context_compressor.api_key = effective_api_key
                context_compressor.provider = fb_provider
                context_compressor.context_length = fb_context_length
                context_compressor.threshold_tokens = int(
                    fb_context_length * context_compressor.threshold_percent
                )

            emit_status_fn(
                f"🔄 Primary model failed — switching to fallback: "
                f"{fb_model} via {fb_provider}"
            )
            logging.info(
                "Fallback activated: %s → %s (%s)",
                old_model,
                fb_model,
                fb_provider,
            )
            return True
        except Exception as e:
            logging.error("Failed to activate fallback %s: %s", fb_model, type(e).__name__)
            continue


def restore_primary_runtime(
    *,
    fallback_activated: bool,
    primary_runtime: dict,
    create_openai_client_fn: Callable[..., Any],
    apply_restored_state_fn: Callable[..., None],
    context_compressor: Any,
) -> bool:
    """Restore the primary runtime at the start of a new turn."""
    if not fallback_activated:
        return False

    rt = primary_runtime
    try:
        api_mode = rt["api_mode"]
        if api_mode == "anthropic_messages":
            from agent.anthropic_adapter import build_anthropic_client

            apply_restored_state_fn(
                model=rt["model"],
                provider=rt["provider"],
                base_url=rt["base_url"],
                api_mode=api_mode,
                api_key=rt["api_key"],
                client_kwargs=dict(rt["client_kwargs"]),
                use_prompt_caching=rt["use_prompt_caching"],
                client=None,
                anthropic_api_key=rt["anthropic_api_key"],
                anthropic_base_url=rt["anthropic_base_url"],
                anthropic_client=build_anthropic_client(
                    rt["anthropic_api_key"],
                    rt["anthropic_base_url"],
                ),
                is_anthropic_oauth=rt["is_anthropic_oauth"],
            )
        else:
            rebuilt_client = create_openai_client_fn(
                dict(rt["client_kwargs"]),
                reason="restore_primary",
                shared=True,
            )
            apply_restored_state_fn(
                model=rt["model"],
                provider=rt["provider"],
                base_url=rt["base_url"],
                api_mode=api_mode,
                api_key=rt["api_key"],
                client_kwargs=dict(rt["client_kwargs"]),
                use_prompt_caching=rt["use_prompt_caching"],
                client=rebuilt_client,
            )

        cc = context_compressor
        cc.model = rt["compressor_model"]
        cc.base_url = rt["compressor_base_url"]
        cc.api_key = rt["compressor_api_key"]
        cc.provider = rt["compressor_provider"]
        cc.context_length = rt["compressor_context_length"]
        cc.threshold_tokens = rt["compressor_threshold_tokens"]

        logging.info(
            "Primary runtime restored for new turn: %s (%s)",
            rt["model"],
            rt["provider"],
        )
        return True
    except Exception as e:
        logging.warning("Failed to restore primary runtime: %s", e)
        return False
