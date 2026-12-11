"""Provider client lifecycle helpers extracted from run_agent.py (Phase 7).

No reverse imports from run_agent.py; all AIAgent state and patchable
dependencies are passed explicitly at invocation time.
"""

import logging
import os
from typing import Any, Callable

logger = logging.getLogger(__name__)


def replace_primary_openai_client(
    *,
    reason: str,
    lock: Any,
    get_client_fn: Callable[[], Any],
    set_client_fn: Callable[[Any], None],
    create_client_fn: Callable[..., Any],
    close_client_fn: Callable[..., None],
    client_kwargs: dict,
    log_context_fn: Callable[[], str],
) -> bool:
    """Rebuild the primary shared OpenAI client and close the previous one."""
    with lock:
        old_client = get_client_fn()
        try:
            new_client = create_client_fn(client_kwargs, reason=reason, shared=True)
        except Exception as exc:
            logger.warning(
                "Failed to rebuild shared OpenAI client (%s) %s error=%s",
                reason,
                log_context_fn(),
                exc,
            )
            return False
        set_client_fn(new_client)
    close_client_fn(old_client, reason=f"replace:{reason}", shared=True)
    return True


def ensure_primary_openai_client(
    *,
    reason: str,
    lock: Any,
    get_client_fn: Callable[[], Any],
    is_closed_fn: Callable[[Any], bool],
    replace_client_fn: Callable[..., bool],
    log_context_fn: Callable[[], str],
) -> Any:
    """Return an open primary OpenAI client, recreating it if closed."""
    with lock:
        client = get_client_fn()
        if client is not None and not is_closed_fn(client):
            return client

    logger.warning(
        "Detected closed shared OpenAI client; recreating before use (%s) %s",
        reason,
        log_context_fn(),
    )
    if not replace_client_fn(reason=f"recreate_closed:{reason}"):
        raise RuntimeError("Failed to recreate closed OpenAI client")
    with lock:
        return get_client_fn()


def cleanup_dead_connections(
    *,
    client: Any,
    replace_client_fn: Callable[..., bool],
) -> bool:
    """Detect and clean up dead TCP connections on the primary client."""
    if client is None:
        return False
    try:
        http_client = getattr(client, "_client", None)
        if http_client is None:
            return False
        transport = getattr(http_client, "_transport", None)
        if transport is None:
            return False
        pool = getattr(transport, "_pool", None)
        if pool is None:
            return False
        connections = (
            getattr(pool, "_connections", None)
            or getattr(pool, "_pool", None)
            or []
        )
        dead_count = 0
        for conn in list(connections):
            stream = (
                getattr(conn, "_network_stream", None)
                or getattr(conn, "_stream", None)
            )
            if stream is None:
                continue
            sock = getattr(stream, "_sock", None)
            if sock is None:
                sock = getattr(stream, "stream", None)
                if sock is not None:
                    sock = getattr(sock, "_sock", None)
            if sock is None:
                continue
            import socket as _socket

            try:
                sock.setblocking(False)
                data = sock.recv(1, _socket.MSG_PEEK | _socket.MSG_DONTWAIT)
                if data == b"":
                    dead_count += 1
            except BlockingIOError:
                pass
            except OSError:
                dead_count += 1
            finally:
                try:
                    sock.setblocking(True)
                except OSError:
                    pass
        if dead_count > 0:
            logger.warning(
                "Found %d dead connection(s) in client pool — rebuilding client",
                dead_count,
            )
            replace_client_fn(reason="dead_connection_cleanup")
            return True
    except Exception as exc:
        logger.debug("Dead connection check error: %s", exc)
    return False


def try_refresh_codex_client_credentials(
    *,
    force: bool,
    api_mode: str,
    provider: str,
    client_kwargs: dict,
    update_credentials_fn: Callable[[str, str], None],
    replace_client_fn: Callable[..., bool],
) -> bool:
    """Refresh Codex OAuth credentials and rebuild the primary client."""
    if api_mode != "codex_responses" or provider != "openai-codex":
        return False

    try:
        from hermes_cli.auth import resolve_codex_runtime_credentials

        creds = resolve_codex_runtime_credentials(force_refresh=force)
    except Exception as exc:
        logger.debug("Codex credential refresh failed: %s", exc)
        return False

    api_key = creds.get("api_key")
    base_url = creds.get("base_url")
    if not isinstance(api_key, str) or not api_key.strip():
        return False
    if not isinstance(base_url, str) or not base_url.strip():
        return False

    clean_key = api_key.strip()
    clean_url = base_url.strip().rstrip("/")
    update_credentials_fn(clean_key, clean_url)
    client_kwargs["api_key"] = clean_key
    client_kwargs["base_url"] = clean_url

    if not replace_client_fn(reason="codex_credential_refresh"):
        return False

    return True


def try_refresh_nous_client_credentials(
    *,
    force: bool,
    api_mode: str,
    provider: str,
    client_kwargs: dict,
    update_credentials_fn: Callable[[str, str], None],
    replace_client_fn: Callable[..., bool],
) -> bool:
    """Refresh Nous credentials and rebuild the primary client."""
    if api_mode != "chat_completions" or provider != "nous":
        return False

    try:
        from hermes_cli.auth import resolve_nous_runtime_credentials

        creds = resolve_nous_runtime_credentials(
            min_key_ttl_seconds=max(60, int(os.getenv("HERMES_NOUS_MIN_KEY_TTL_SECONDS", "1800"))),
            timeout_seconds=float(os.getenv("HERMES_NOUS_TIMEOUT_SECONDS", "15")),
            force_mint=force,
        )
    except Exception as exc:
        logger.debug("Nous credential refresh failed: %s", exc)
        return False

    api_key = creds.get("api_key")
    base_url = creds.get("base_url")
    if not isinstance(api_key, str) or not api_key.strip():
        return False
    if not isinstance(base_url, str) or not base_url.strip():
        return False

    clean_key = api_key.strip()
    clean_url = base_url.strip().rstrip("/")
    update_credentials_fn(clean_key, clean_url)
    client_kwargs["api_key"] = clean_key
    client_kwargs["base_url"] = clean_url
    # Nous requests should not inherit OpenRouter-only attribution headers.
    client_kwargs.pop("default_headers", None)

    if not replace_client_fn(reason="nous_credential_refresh"):
        return False

    return True
