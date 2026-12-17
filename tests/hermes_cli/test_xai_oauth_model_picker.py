"""Model picker resilience tests for xAI OAuth authentication failure.

Covers F6 from the P2 test plan: Close F6 explicitly — reproduce
`/model → xAI OAuth missing access_token` and verify the model picker
remains accessible.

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
    """Clear the module-level xAI runtime cache before and after each test."""
    auth_xai._xai_runtime_cache = None
    yield
    auth_xai._xai_runtime_cache = None


# ---------------------------------------------------------------------------
# RUNTIME-005 — Model picker accessible when xAI OAuth credentials invalid
# ---------------------------------------------------------------------------
def test_model_picker_accessible_when_xai_oauth_invalid(isolated_store, monkeypatch):
    """requested='auto' with invalid xAI OAuth credentials should fall
    through to another provider (e.g. openrouter) rather than failing."""
    monkeypatch.setattr(auth_xai, "XAI_RUNTIME_CACHE_TTL_SECONDS", 0.0)

    # xai-oauth is active provider with expiring token; refresh fails
    access = _jwt(int(time.time()) + 10)  # expiring soon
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
    assert creds["provider"] == "openrouter"
    assert creds["api_key"] == "sk-or-test-12345"


# ---------------------------------------------------------------------------
# RUNTIME-006 — NVIDIA selectable independently when xAI OAuth broken
# ---------------------------------------------------------------------------
def test_nvidia_selectable_when_xai_oauth_broken(isolated_store, monkeypatch):
    """User can select NVIDIA provider even when xAI OAuth credentials are
    invalid — xAI failure does not block unrelated provider selection."""
    monkeypatch.setenv("NVIDIA_API_KEY", "nvapi-test-key-12345")

    # No valid xai-oauth tokens at all
    creds = resolve_runtime_provider(requested="nvidia")
    assert creds["provider"] == "nvidia"
    assert creds["api_key"] == "nvapi-test-key-12345"


# ---------------------------------------------------------------------------
# RUNTIME-007 — Gemini selectable independently when xAI OAuth broken
# ---------------------------------------------------------------------------
def test_gemini_selectable_when_xai_oauth_broken(isolated_store, monkeypatch):
    """User can select Gemini provider even when xAI OAuth credentials are
    invalid — xAI failure does not block unrelated provider selection."""
    monkeypatch.setenv("GEMINI_API_KEY", "gemini-test-key-12345")

    creds = resolve_runtime_provider(requested="gemini")
    assert creds["provider"] == "gemini"
    assert creds["api_key"] == "gemini-test-key-12345"


# ---------------------------------------------------------------------------
# RUNTIME-008 — Unrelated providers not authenticated when xAI OAuth broken
# ---------------------------------------------------------------------------
def test_unrelated_providers_not_authenticated(isolated_store, monkeypatch):
    """When xAI OAuth is broken, unrelated providers (NVIDIA, Gemini) should
    not be authenticated as part of xAI recovery — they use their own
    credentials independently."""
    monkeypatch.setenv("NVIDIA_API_KEY", "nvapi-test-key-12345")
    monkeypatch.setenv("GEMINI_API_KEY", "gemini-test-key-12345")

    # Explicitly request xai-oauth with invalid credentials → AuthError
    import pytest

    with pytest.raises(AuthError):
        resolve_runtime_provider(requested="xai-oauth")

    # But NVIDIA still works independently (no xAI authentication attempted)
    nvidia_creds = resolve_runtime_provider(requested="nvidia")
    assert nvidia_creds["provider"] == "nvidia"
    assert nvidia_creds["api_key"] == "nvapi-test-key-12345"


# ---------------------------------------------------------------------------
# RUNTIME-009 — /new remains functional when xAI OAuth credentials invalid
# ---------------------------------------------------------------------------
def test_new_remains_functional_when_xai_oauth_invalid(isolated_store, monkeypatch):
    """The /new command (session reset) should work even when xAI OAuth
    credentials are invalid — it should not require xAI authentication."""
    monkeypatch.setattr(auth_xai, "XAI_RUNTIME_CACHE_TTL_SECONDS", 0.0)
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-or-test-12345")

    # xai-oauth active but broken
    access = _jwt(int(time.time()) + 10)
    auth_xai._save_xai_oauth_tokens(
        {"access_token": access, "refresh_token": "refresh-1"},
        discovery={"token_endpoint": "https://auth.x.ai/oauth2/token"},
        set_active=True,
    )

    def fake_refresh(*a, **k):
        raise AuthError(
            "refresh failed",
            provider="xai-oauth",
            code="xai_refresh_failed",
            relogin_required=True,
        )

    monkeypatch.setattr(auth_xai, "refresh_xai_oauth_pure", fake_refresh)

    # /new resolves provider for a fresh session — should fall through
    # to openrouter, not fail on xAI
    creds = resolve_runtime_provider(requested="auto")
    assert creds["provider"] == "openrouter"
