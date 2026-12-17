"""Cache safety tests for _xai_runtime_cache in hermes_cli/auth_xai.py.

Covers XAI-015 through XAI-022 from the P2 test plan extension.

All tests use mocked credentials and mocked provider responses only — no live
network, no live credentials, no live refresh requests.
"""

import threading
import time

import pytest

from hermes_cli import auth, auth_xai
from hermes_cli.auth import AuthError


def _jwt(exp: int) -> str:
    import base64
    import json

    def enc(obj):
        raw = json.dumps(obj, separators=(",", ":")).encode()
        return base64.urlsafe_b64encode(raw).decode().rstrip("=")

    return f"{enc({'alg': 'none'})}.{enc({'exp': exp})}.sig"


class FakeResponse:
    def __init__(self, status_code=200, payload=None, text=""):
        self.status_code = status_code
        self._payload = payload or {}
        self.text = text

    def json(self):
        return self._payload


@pytest.fixture
def isolated_store(tmp_path, monkeypatch):
    """Point auth store at a temp file so tests never touch ~/.hermes."""
    auth_file = tmp_path / "auth.json"
    monkeypatch.setattr(auth, "_auth_file_path", lambda: auth_file)
    return auth_file


@pytest.fixture(autouse=True)
def clear_xai_cache():
    """Clear the module-level xAI runtime cache before and after each test."""
    auth_xai._xai_runtime_cache = None
    yield
    auth_xai._xai_runtime_cache = None


# ---------------------------------------------------------------------------
# XAI-015 — force_refresh=True bypasses cache even within TTL
# ---------------------------------------------------------------------------
def test_force_refresh_bypasses_cache_within_ttl(isolated_store, monkeypatch):
    access = _jwt(int(time.time()) + 7200)
    auth_xai._save_xai_oauth_tokens(
        {"access_token": access, "refresh_token": "refresh-1"},
        discovery={"token_endpoint": "https://auth.x.ai/oauth2/token"},
        set_active=False,
    )
    auth_xai._xai_runtime_cache = None
    creds1 = auth_xai.resolve_xai_oauth_runtime_credentials(use_cache=True)
    assert creds1["api_key"] == access

    refresh_called = {"count": 0}

    def fake_refresh(*a, **k):
        refresh_called["count"] += 1
        return {"access_token": "new", "refresh_token": "new-rt", "last_refresh": "now"}

    monkeypatch.setattr(auth_xai, "refresh_xai_oauth_pure", fake_refresh)
    auth_xai.resolve_xai_oauth_runtime_credentials(force_refresh=True, use_cache=True)
    assert refresh_called["count"] == 1  # cache bypassed, refresh attempted


# ---------------------------------------------------------------------------
# XAI-016 — Cache TTL expiry forces re-read from auth store
# ---------------------------------------------------------------------------
def test_cache_ttl_expiry_forces_re_read(isolated_store, monkeypatch):
    auth_xai.XAI_RUNTIME_CACHE_TTL_SECONDS = 0.0  # immediate expiry
    access = _jwt(int(time.time()) + 7200)
    auth_xai._save_xai_oauth_tokens(
        {"access_token": access, "refresh_token": "refresh-1"},
        discovery={"token_endpoint": "https://auth.x.ai/oauth2/token"},
        set_active=False,
    )
    auth_xai._xai_runtime_cache = None
    creds1 = auth_xai.resolve_xai_oauth_runtime_credentials(use_cache=True)
    assert creds1["api_key"] == access

    # TTL = 0 means cache is immediately expired on next call
    creds2 = auth_xai.resolve_xai_oauth_runtime_credentials(use_cache=True)
    assert creds2["api_key"] == access  # same token, re-read from store
    auth_xai.XAI_RUNTIME_CACHE_TTL_SECONDS = 30.0


# ---------------------------------------------------------------------------
# XAI-017 — _save_xai_oauth_tokens invalidates _xai_runtime_cache (FIX)
# ---------------------------------------------------------------------------
def test_save_tokens_invalidates_cache(isolated_store):
    old_access = _jwt(int(time.time()) + 7200)
    new_access = _jwt(int(time.time()) + 7200)
    auth_xai._save_xai_oauth_tokens(
        {"access_token": old_access, "refresh_token": "refresh-1"},
        discovery={"token_endpoint": "https://auth.x.ai/oauth2/token"},
        set_active=False,
    )
    auth_xai._xai_runtime_cache = None
    creds1 = auth_xai.resolve_xai_oauth_runtime_credentials(use_cache=True)
    assert creds1["api_key"] == old_access

    # Save new tokens — cache still holds old result (no invalidation)
    auth_xai._save_xai_oauth_tokens(
        {"access_token": new_access, "refresh_token": "refresh-2"},
        discovery={"token_endpoint": "https://auth.x.ai/oauth2/token"},
        set_active=False,
    )
    # Cache invalidated: returns new access token from freshly persisted store
    creds2 = auth_xai.resolve_xai_oauth_runtime_credentials(use_cache=True)
    assert creds2["api_key"] == new_access, "Cache must be invalidated after _save_xai_oauth_tokens writes new tokens"


# ---------------------------------------------------------------------------
# XAI-018 — Cache invalidated on write to a different auth store
# ---------------------------------------------------------------------------
def test_cache_invalidated_on_different_auth_store_write(isolated_store, tmp_path, monkeypatch):
    access_a = _jwt(int(time.time()) + 7200)
    auth_xai._save_xai_oauth_tokens(
        {"access_token": access_a, "refresh_token": "refresh-1"},
        discovery={"token_endpoint": "https://auth.x.ai/oauth2/token"},
        set_active=False,
    )
    auth_xai._xai_runtime_cache = None
    creds_a = auth_xai.resolve_xai_oauth_runtime_credentials(use_cache=True)
    assert creds_a["api_key"] == access_a

    # Second store (different tmp_path) — monkeypatch auth file path
    auth_file_b = tmp_path / "auth_b.json"
    monkeypatch.setattr(auth, "_auth_file_path", lambda: auth_file_b)
    access_b = _jwt(int(time.time()) + 7200)
    auth_xai._save_xai_oauth_tokens(
        {"access_token": access_b, "refresh_token": "refresh-2"},
        discovery={"token_endpoint": "https://auth.x.ai/oauth2/token"},
        set_active=False,
    )

    # Cache invalidated by save to store B — store B is read fresh
    creds_b = auth_xai.resolve_xai_oauth_runtime_credentials(use_cache=True)
    assert creds_b["api_key"] == access_b  # store B read after cache invalidation


# ---------------------------------------------------------------------------
# XAI-019 — Non-expiring token returned from cache even after TTL expiry
# ---------------------------------------------------------------------------
def test_non_expiring_token_from_cache_after_ttl(isolated_store, monkeypatch):
    auth_xai.XAI_RUNTIME_CACHE_TTL_SECONDS = 0.0  # immediate expiry
    access = _jwt(int(time.time()) + 7200)  # far future — not expiring
    auth_xai._save_xai_oauth_tokens(
        {"access_token": access, "refresh_token": "refresh-1"},
        discovery={"token_endpoint": "https://auth.x.ai/oauth2/token"},
        set_active=False,
    )
    auth_xai._xai_runtime_cache = None
    creds1 = auth_xai.resolve_xai_oauth_runtime_credentials(use_cache=True)
    assert creds1["api_key"] == access

    # Second call: TTL expired but token not expiring → no refresh
    refresh_called = {"count": 0}

    def fake_refresh(*a, **k):
        refresh_called["count"] += 1
        return {"access_token": "new", "refresh_token": "new-rt"}

    monkeypatch.setattr(auth_xai, "refresh_xai_oauth_pure", fake_refresh)
    creds2 = auth_xai.resolve_xai_oauth_runtime_credentials(use_cache=True)
    assert creds2["api_key"] == access
    assert refresh_called["count"] == 0  # no refresh for non-expiring token
    auth_xai.XAI_RUNTIME_CACHE_TTL_SECONDS = 30.0


# ---------------------------------------------------------------------------
# XAI-020 — use_cache=False bypasses cache entirely
# ---------------------------------------------------------------------------
def test_use_cache_false_bypasses_cache(isolated_store):
    access = _jwt(int(time.time()) + 7200)
    auth_xai._save_xai_oauth_tokens(
        {"access_token": access, "refresh_token": "refresh-1"},
        discovery={"token_endpoint": "https://auth.x.ai/oauth2/token"},
        set_active=False,
    )
    auth_xai._xai_runtime_cache = None
    # Populate cache
    creds1 = auth_xai.resolve_xai_oauth_runtime_credentials(use_cache=True)
    assert creds1["api_key"] == access

    # Change the store directly
    auth_xai._save_xai_oauth_tokens(
        {"access_token": "access-changed", "refresh_token": "refresh-2"},
        discovery={"token_endpoint": "https://auth.x.ai/oauth2/token"},
        set_active=False,
    )
    # use_cache=False should read live from store, ignoring cache
    creds2 = auth_xai.resolve_xai_oauth_runtime_credentials(use_cache=False)
    assert creds2["api_key"] == "access-changed"


# ---------------------------------------------------------------------------
# XAI-021 — Concurrent cache access is thread-safe
# ---------------------------------------------------------------------------
def test_concurrent_cache_access_thread_safe(isolated_store):
    access = _jwt(int(time.time()) + 7200)
    auth_xai._save_xai_oauth_tokens(
        {"access_token": access, "refresh_token": "refresh-1"},
        discovery={"token_endpoint": "https://auth.x.ai/oauth2/token"},
        set_active=False,
    )
    auth_xai._xai_runtime_cache = None

    results = []
    errors = []

    def read_cache():
        try:
            creds = auth_xai.resolve_xai_oauth_runtime_credentials(use_cache=True)
            results.append(creds["api_key"])
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=read_cache) for _ in range(10)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=10)

    assert len(errors) == 0, f"Concurrent cache access raised errors: {errors}"
    assert len(results) == 10
    assert all(r == access for r in results)


# ---------------------------------------------------------------------------
# XAI-022 — HTTP 401 transient error is not cached
# ---------------------------------------------------------------------------
def test_transient_error_not_cached(isolated_store, monkeypatch):
    import time as _time

    access = _jwt(int(_time.time()) + 10)  # expiring soon
    auth_xai._save_xai_oauth_tokens(
        {"access_token": access, "refresh_token": "refresh-1"},
        discovery={"token_endpoint": "https://auth.x.ai/oauth2/token"},
        set_active=False,
    )
    auth_xai._xai_runtime_cache = None

    class Client:
        def __init__(self, *a, **k):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def post(self, *a, **k):
            return FakeResponse(status_code=401, payload={"error": "invalid_request"})

    monkeypatch.setattr(auth_xai.httpx, "Client", Client)
    # First call: transient 401 — error raised, not cached
    with pytest.raises(AuthError) as exc:
        auth_xai.resolve_xai_oauth_runtime_credentials(use_cache=True)
    assert exc.value.code == "xai_refresh_transient"
    assert exc.value.relogin_required is False

    # Error path does not populate cache — next call re-attempts refresh
    refresh_attempts = {"count": 0}

    class CountingClient:
        def __init__(self, *a, **k):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def post(self, *a, **k):
            refresh_attempts["count"] += 1
            return FakeResponse(status_code=401, payload={"error": "invalid_request"})

    monkeypatch.setattr(auth_xai.httpx, "Client", CountingClient)
    with pytest.raises(AuthError):
        auth_xai.resolve_xai_oauth_runtime_credentials(use_cache=True)
    assert refresh_attempts["count"] >= 1
