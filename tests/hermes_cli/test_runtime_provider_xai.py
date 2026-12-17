"""Tests for resolve_runtime_provider() with xai-oauth.

Covers RUNTIME-001 through RUNTIME-004 from test-plan.md.

All tests use mocked credentials and mocked provider responses only.
"""

import base64
import json
import time

import pytest

from hermes_cli import auth, auth_xai
from hermes_cli.auth import AuthError
from hermes_cli.runtime_provider import resolve_runtime_provider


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


@pytest.fixture(autouse=True)
def clear_xai_cache():
    """Clear the module-level xAI runtime cache before each test to avoid
    cross-test contamination (the cache is shared across the process)."""
    auth_xai._xai_runtime_cache = None
    yield
    auth_xai._xai_runtime_cache = None


# ---------------------------------------------------------------------------
# RUNTIME-001 — xai-oauth runtime resolution returns credentials on success
# ---------------------------------------------------------------------------
def test_runtime_resolution_returns_credentials_on_success(isolated_store):
    access = _jwt(int(time.time()) + 7200)
    auth_xai._save_xai_oauth_tokens(
        {"access_token": access, "refresh_token": "refresh-1"},
        discovery={"token_endpoint": "https://auth.x.ai/oauth2/token"},
        set_active=False,
    )

    creds = resolve_runtime_provider(requested="xai-oauth")
    assert creds["provider"] == "xai-oauth"
    assert creds["api_key"] == access
    assert creds["base_url"] == "https://api.x.ai/v1"


# ---------------------------------------------------------------------------
# RUNTIME-002 — xai-oauth runtime resolution raises AuthError when credentials missing
# ---------------------------------------------------------------------------
def test_runtime_resolution_raises_when_credentials_missing(isolated_store):
    # No xai-oauth tokens stored at all
    with pytest.raises(AuthError) as exc:
        resolve_runtime_provider(requested="xai-oauth")
    assert exc.value.provider == "xai-oauth"


# ---------------------------------------------------------------------------
# RUNTIME-003 — xai-oauth auto-detected but credentials fail -> fall through
# ---------------------------------------------------------------------------
def test_runtime_resolution_auto_falls_through_when_credentials_fail(isolated_store, monkeypatch):
    # xai-oauth is the active provider with an expiring token; refresh fails.
    # requested="auto" should fall through to openrouter, not raise.
    #
    # resolve_provider("auto") calls get_auth_status("xai-oauth") which calls
    # resolve_xai_oauth_runtime_credentials(refresh_if_expiring=False) — this
    # caches the result.  We set the TTL to 0 so the cache is immediately
    # expired when the xai-oauth path at line 724 calls it again with
    # refresh_if_expiring=True, forcing an actual refresh attempt that fails.
    monkeypatch.setattr(auth_xai, "XAI_RUNTIME_CACHE_TTL_SECONDS", 0.0)

    access = _jwt(int(time.time()) + 10)  # expiring (within 60s skew)
    auth_xai._save_xai_oauth_tokens(
        {"access_token": access, "refresh_token": "refresh-1"},
        discovery={"token_endpoint": "https://auth.x.ai/oauth2/token"},
        set_active=True,  # makes xai-oauth the active_provider
    )
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-or-test-12345")

    def fake_refresh(*a, **k):
        raise AuthError(
            "refresh failed",
            provider="xai-oauth",
            code="xai_refresh_failed",
            relogin_required=True,
        )

    monkeypatch.setattr(auth_xai, "refresh_xai_oauth_pure", fake_refresh)

    creds = resolve_runtime_provider(requested="auto")
    # Should fall through to openrouter, not return xai-oauth
    assert creds["provider"] == "openrouter"


# ---------------------------------------------------------------------------
# RUNTIME-004 — xai-oauth explicitly requested but credentials fail -> re-raised
# ---------------------------------------------------------------------------
def test_runtime_resolution_explicit_re_raises_when_credentials_fail(isolated_store):
    # No valid xai-oauth tokens; requested="xai-oauth" should raise
    with pytest.raises(AuthError):
        resolve_runtime_provider(requested="xai-oauth")
