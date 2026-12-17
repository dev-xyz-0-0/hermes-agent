"""Unit tests for xAI OAuth refresh, persistence, and error classification.

Covers XAI-001 through XAI-014 from test-plan.md.

All tests use mocked credentials and mocked provider responses only — no live
network, no live credentials, no live refresh requests.
"""

import base64
import json
import time

import pytest

from hermes_cli import auth, auth_xai
from hermes_cli.auth import AuthError


def _jwt(exp: int) -> str:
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


# ---------------------------------------------------------------------------
# XAI-001 — _read_xai_oauth_tokens raises when access_token is missing
# ---------------------------------------------------------------------------
def test_read_tokens_missing_access_token(isolated_store):
    auth_xai._save_xai_oauth_tokens(
        {"refresh_token": "refresh-1"},
        discovery={"token_endpoint": "https://auth.x.ai/oauth2/token"},
        set_active=False,
    )
    with pytest.raises(AuthError) as exc:
        auth_xai._read_xai_oauth_tokens()
    assert exc.value.code == "xai_auth_missing_access_token"
    assert exc.value.relogin_required is True


# ---------------------------------------------------------------------------
# XAI-002 — _read_xai_oauth_tokens raises when refresh_token is missing
# ---------------------------------------------------------------------------
def test_read_tokens_missing_refresh_token(isolated_store):
    auth_xai._save_xai_oauth_tokens(
        {"access_token": _jwt(int(time.time()) + 7200)},
        discovery={"token_endpoint": "https://auth.x.ai/oauth2/token"},
        set_active=False,
    )
    with pytest.raises(AuthError) as exc:
        auth_xai._read_xai_oauth_tokens()
    assert exc.value.code == "xai_auth_missing_refresh_token"
    assert exc.value.relogin_required is True


# ---------------------------------------------------------------------------
# XAI-003 — _save_xai_oauth_tokens(set_active=False) does NOT change active_provider
# ---------------------------------------------------------------------------
def test_save_tokens_set_active_false_preserves_active_provider(isolated_store):
    auth_file = isolated_store
    auth_file.write_text(json.dumps({"version": 1, "active_provider": "nous", "providers": {}}))

    auth_xai._save_xai_oauth_tokens(
        {"access_token": "at", "refresh_token": "rt"},
        set_active=False,
    )

    assert auth.get_active_provider() == "nous"


# ---------------------------------------------------------------------------
# XAI-004 — _save_xai_oauth_tokens(set_active=True) sets active_provider to xai-oauth
# ---------------------------------------------------------------------------
def test_save_tokens_set_active_true_sets_active_provider(isolated_store):
    auth_file = isolated_store
    auth_file.write_text(json.dumps({"version": 1, "active_provider": "nous", "providers": {}}))

    auth_xai._save_xai_oauth_tokens(
        {"access_token": "at", "refresh_token": "rt"},
        set_active=True,
    )

    assert auth.get_active_provider() == "xai-oauth"


# ---------------------------------------------------------------------------
# XAI-005 — refresh_xai_oauth_pure: HTTP 400 + invalid_grant => terminal
# ---------------------------------------------------------------------------
def test_refresh_400_invalid_grant_is_terminal(monkeypatch):
    class Client:
        def __init__(self, *a, **k):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def post(self, *a, **k):
            return FakeResponse(status_code=400, payload={"error": "invalid_grant"})

    monkeypatch.setattr(auth_xai.httpx, "Client", Client)
    with pytest.raises(AuthError) as exc:
        auth_xai.refresh_xai_oauth_pure(
            "access-1",
            "refresh-1",
            token_endpoint="https://auth.x.ai/oauth2/token",
        )
    assert exc.value.code == "xai_refresh_failed"
    assert exc.value.relogin_required is True


# ---------------------------------------------------------------------------
# XAI-006 — refresh_xai_oauth_pure: HTTP 401 + refresh_token_reused => terminal
# ---------------------------------------------------------------------------
def test_refresh_401_refresh_token_reused_is_terminal(monkeypatch):
    class Client:
        def __init__(self, *a, **k):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def post(self, *a, **k):
            return FakeResponse(status_code=401, payload={"error": "refresh_token_reused"})

    monkeypatch.setattr(auth_xai.httpx, "Client", Client)
    with pytest.raises(AuthError) as exc:
        auth_xai.refresh_xai_oauth_pure(
            "access-1",
            "refresh-1",
            token_endpoint="https://auth.x.ai/oauth2/token",
        )
    assert exc.value.code == "xai_refresh_failed"
    assert exc.value.relogin_required is True


# ---------------------------------------------------------------------------
# XAI-007 — refresh_xai_oauth_pure: HTTP 403 => xai_oauth_tier_denied, non-terminal
# ---------------------------------------------------------------------------
def test_refresh_403_tier_denied_is_non_terminal(monkeypatch):
    class Client:
        def __init__(self, *a, **k):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def post(self, *a, **k):
            return FakeResponse(status_code=403)

    monkeypatch.setattr(auth_xai.httpx, "Client", Client)
    with pytest.raises(AuthError) as exc:
        auth_xai.refresh_xai_oauth_pure(
            "access-1",
            "refresh-1",
            token_endpoint="https://auth.x.ai/oauth2/token",
        )
    assert exc.value.code == "xai_oauth_tier_denied"
    assert exc.value.relogin_required is False


# ---------------------------------------------------------------------------
# XAI-008 — refresh_xai_oauth_pure: HTTP 200 returns new tokens
# ---------------------------------------------------------------------------
def test_refresh_200_returns_new_tokens(monkeypatch):
    class Client:
        def __init__(self, *a, **k):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def post(self, *a, **k):
            return FakeResponse(
                payload={
                    "access_token": "access-2",
                    "refresh_token": "refresh-2",
                    "token_type": "Bearer",
                }
            )

    monkeypatch.setattr(auth_xai.httpx, "Client", Client)
    result = auth_xai.refresh_xai_oauth_pure(
        "access-1",
        "refresh-1",
        token_endpoint="https://auth.x.ai/oauth2/token",
    )
    assert result["access_token"] == "access-2"
    assert result["refresh_token"] == "refresh-2"


# ---------------------------------------------------------------------------
# XAI-009 — resolve_xai_oauth_runtime_credentials refreshes when token is expiring
# ---------------------------------------------------------------------------
def test_resolve_runtime_refreshes_expiring_token(isolated_store, monkeypatch):
    old = _jwt(int(time.time()) + 10)
    new = _jwt(int(time.time()) + 7200)
    auth_xai._save_xai_oauth_tokens(
        {"access_token": old, "refresh_token": "refresh-1"},
        discovery={"token_endpoint": "https://auth.x.ai/oauth2/token"},
        set_active=False,
    )

    monkeypatch.setattr(
        auth_xai,
        "refresh_xai_oauth_pure",
        lambda *a, **k: {
            "access_token": new,
            "refresh_token": "refresh-2",
            "token_type": "Bearer",
            "id_token": "",
            "expires_in": 21600,
            "last_refresh": "2026-10-03T00:00:00Z",
        },
    )

    creds = auth_xai.resolve_xai_oauth_runtime_credentials(refresh_skew_seconds=60)
    assert creds["api_key"] == new
    assert auth_xai._read_xai_oauth_tokens()["tokens"]["refresh_token"] == "refresh-2"


# ---------------------------------------------------------------------------
# XAI-010 — resolve_xai_oauth_runtime_credentials skips refresh when not expiring
# ---------------------------------------------------------------------------
def test_resolve_runtime_skips_refresh_when_not_expiring(isolated_store, monkeypatch):
    access = _jwt(int(time.time()) + 7200)
    auth_xai._save_xai_oauth_tokens(
        {"access_token": access, "refresh_token": "refresh-1"},
        discovery={"token_endpoint": "https://auth.x.ai/oauth2/token"},
        set_active=False,
    )

    called = {"count": 0}

    def fake_refresh(*a, **k):
        called["count"] += 1
        return {"access_token": "new", "refresh_token": "new-rt"}

    monkeypatch.setattr(auth_xai, "refresh_xai_oauth_pure", fake_refresh)

    creds = auth_xai.resolve_xai_oauth_runtime_credentials(refresh_skew_seconds=60)
    assert called["count"] == 0
    assert creds["api_key"] == access


# ---------------------------------------------------------------------------
# XAI-011 — _is_terminal_xai_oauth_refresh_error returns True for xai_refresh_failed
# ---------------------------------------------------------------------------
def test_is_terminal_xai_refresh_failed():
    exc = AuthError("msg", provider="xai-oauth", code="xai_refresh_failed", relogin_required=True)
    assert auth._is_terminal_xai_oauth_refresh_error(exc) is True


# ---------------------------------------------------------------------------
# XAI-012 — _is_terminal_xai_oauth_refresh_error returns True for xai_auth_missing_refresh_token
# ---------------------------------------------------------------------------
def test_is_terminal_xai_auth_missing_refresh_token():
    exc = AuthError(
        "msg",
        provider="xai-oauth",
        code="xai_auth_missing_refresh_token",
        relogin_required=True,
    )
    assert auth._is_terminal_xai_oauth_refresh_error(exc) is True


# ---------------------------------------------------------------------------
# XAI-013 — _is_terminal_xai_oauth_refresh_error returns False for xai_oauth_tier_denied
# ---------------------------------------------------------------------------
def test_is_terminal_xai_tier_denied_is_not_terminal():
    exc = AuthError(
        "msg",
        provider="xai-oauth",
        code="xai_oauth_tier_denied",
        relogin_required=False,
    )
    assert auth._is_terminal_xai_oauth_refresh_error(exc) is False


# ---------------------------------------------------------------------------
# XAI-014 — _is_terminal_xai_oauth_refresh_error returns False for non-xai-oauth provider
# ---------------------------------------------------------------------------
def test_is_terminal_xai_non_xai_provider_is_not_terminal():
    exc = AuthError("msg", provider="anthropic", code="xai_refresh_failed", relogin_required=True)
    assert auth._is_terminal_xai_oauth_refresh_error(exc) is False
