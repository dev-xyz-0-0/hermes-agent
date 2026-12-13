"""P4 regression tests: provider credential isolation and OAuth lifecycle.

Covers the incident scenario where a session explicitly switched to a healthy
provider (NVIDIA / Gemini / Codex / Anthropic / Nous) must not be blocked by
authentication failures from the unrelated default Codex provider.

Scenarios:
- P4.2: A non-empty but expired OAuth access token (Codex / xAI / Anthropic / Nous)
  still runs the established refresh lifecycle; the default provider is never authenticated.
- P4.1: Re-resolved runtime fields are provider-consistent — no Codex pool /
  key leaking into a NVIDIA override, and vice versa.
- P4.4: Authentication failures identify the correct provider (not the default).
- P4.3: After a failed fallback, switching to a healthy provider succeeds.
"""

import pytest

from gateway.run import GatewayRunner
from hermes_cli.auth import AuthError


def _make_runner():
    runner = object.__new__(GatewayRunner)
    runner._session_model_overrides = {}
    runner._last_resolved_model = {}
    runner._agent_cache = {}
    runner._agent_cache_lock = None
    return runner


def _codex_auth_error():
    return AuthError(
        "Codex token refresh failed with status 401.",
        provider="openai-codex",
        code="codex_refresh_failed",
    )


def _default_codex_config():
    return {"model": {"default": "openai-codex/gpt-5.6-sol"}}


def _failing_default_auth():
    """Return a callable that raises the default-Codex auth error and records calls."""
    calls = []

    def _fn():
        calls.append(True)
        raise _codex_auth_error()

    _fn.calls = calls  # type: ignore[attr-defined]
    return _fn


# ---------------------------------------------------------------------------
# P4.2 — OAuth refresh lifecycle for expired non-empty tokens
# ---------------------------------------------------------------------------


class TestOAuthOverrideRefreshesExpiredToken:
    """A non-empty cached OAuth access token is not proof it is still valid."""

    def test_codex_override_expired_token_is_refreshed(self, monkeypatch):
        runner = _make_runner()
        session_key = "telegram:user1:chat1"

        # Session override points at Codex with a non-empty but expired token.
        runner._session_model_overrides[session_key] = {
            "model": "openai-codex/gpt-5.6-sol",
            "provider": "openai-codex",
            "api_key": "expired-codex-access-token",
            "base_url": "https://chatgpt.com/backend-api/codex",
            "api_mode": "codex_responses",
        }

        monkeypatch.setattr(
            "gateway.run._resolve_gateway_model",
            lambda cfg=None: "openai-codex/gpt-5.6-sol",
        )

        failing_auth = _failing_default_auth()
        monkeypatch.setattr("gateway.run._resolve_runtime_agent_kwargs", failing_auth)

        # Mock the provider resolver to simulate the refresh returning a fresh token.
        captured = {}

        def _codex_provider(*, requested=None, explicit_api_key=None, explicit_base_url=None):
            captured["requested"] = requested
            return {
                "provider": "openai-codex",
                "api_key": "refreshed-codex-access-token",
                "base_url": "https://chatgpt.com/backend-api/codex",
                "api_mode": "codex_responses",
            }

        monkeypatch.setattr("hermes_cli.runtime_provider.resolve_runtime_provider", _codex_provider)

        model, runtime = runner._resolve_session_agent_runtime(
            session_key=session_key,
            user_config=_default_codex_config(),
        )

        assert failing_auth.calls == [], "Default provider auth must not be invoked"
        assert captured["requested"] == "openai-codex", "Override's OAuth provider must be resolved directly"
        assert model == "openai-codex/gpt-5.6-sol"
        assert runtime["provider"] == "openai-codex"
        # The refreshed token is used, not the cached expired one.
        assert runtime["api_key"] == "refreshed-codex-access-token"
        assert runtime["api_key"] != "expired-codex-access-token"
        assert runtime["base_url"] == "https://chatgpt.com/backend-api/codex"
        assert runtime["api_mode"] == "codex_responses"

    def test_xai_oauth_override_independent_of_codex(self, monkeypatch):
        """xAI OAuth override is resolved independently of the default Codex provider."""
        runner = _make_runner()
        session_key = "telegram:user2:chat2"

        runner._session_model_overrides[session_key] = {
            "model": "grok-4.5",
            "provider": "xai-oauth",
            "api_key": "expired-xai-access-token",
            "base_url": "https://api.x.ai/v1",
            "api_mode": "codex_responses",
        }

        monkeypatch.setattr(
            "gateway.run._resolve_gateway_model",
            lambda cfg=None: "openai-codex/gpt-5.6-sol",
        )

        failing_auth = _failing_default_auth()
        monkeypatch.setattr("gateway.run._resolve_runtime_agent_kwargs", failing_auth)

        captured = {}

        def _xai_provider(*, requested=None, explicit_api_key=None, explicit_base_url=None):
            captured["requested"] = requested
            return {
                "provider": "xai-oauth",
                "api_key": "refreshed-xai-access-token",
                "base_url": "https://api.x.ai/v1",
                "api_mode": "codex_responses",
            }

        monkeypatch.setattr("hermes_cli.runtime_provider.resolve_runtime_provider", _xai_provider)

        model, runtime = runner._resolve_session_agent_runtime(
            session_key=session_key,
            user_config=_default_codex_config(),
        )

        assert failing_auth.calls == [], "Default provider auth must not be invoked"
        assert captured["requested"] == "xai-oauth"
        assert runtime["provider"] == "xai-oauth"
        assert runtime["api_key"] == "refreshed-xai-access-token"

    def test_anthropic_oauth_override_independent_of_codex(self, monkeypatch):
        """Anthropic OAuth override is resolved independently of the default Codex provider."""
        runner = _make_runner()
        session_key = "telegram:user5:chat5"

        runner._session_model_overrides[session_key] = {
            "model": "claude-3-5-sonnet",
            "provider": "anthropic",
            "api_key": "expired-anthropic-access-token",
            "base_url": "https://api.anthropic.com",
            "api_mode": "anthropic_messages",
        }

        monkeypatch.setattr(
            "gateway.run._resolve_gateway_model",
            lambda cfg=None: "openai-codex/gpt-5.6-sol",
        )

        failing_auth = _failing_default_auth()
        monkeypatch.setattr("gateway.run._resolve_runtime_agent_kwargs", failing_auth)

        captured = {}

        def _anthropic_provider(*, requested=None, explicit_api_key=None, explicit_base_url=None):
            captured["requested"] = requested
            return {
                "provider": "anthropic",
                "api_key": "refreshed-anthropic-access-token",
                "base_url": "https://api.anthropic.com",
                "api_mode": "anthropic_messages",
            }

        monkeypatch.setattr("hermes_cli.runtime_provider.resolve_runtime_provider", _anthropic_provider)

        model, runtime = runner._resolve_session_agent_runtime(
            session_key=session_key,
            user_config=_default_codex_config(),
        )

        assert failing_auth.calls == [], "Default provider auth must not be invoked"
        assert captured["requested"] == "anthropic"
        assert runtime["provider"] == "anthropic"
        assert runtime["api_key"] == "refreshed-anthropic-access-token"

    def test_nous_oauth_override_independent_of_codex(self, monkeypatch):
        """Nous OAuth override is resolved independently of the default Codex provider."""
        runner = _make_runner()
        session_key = "telegram:user6:chat6"

        runner._session_model_overrides[session_key] = {
            "model": "nous/hermes",
            "provider": "nous",
            "api_key": "expired-nous-access-token",
            "base_url": "https://api.nous.com/v1",
            "api_mode": "chat_completions",
        }

        monkeypatch.setattr(
            "gateway.run._resolve_gateway_model",
            lambda cfg=None: "openai-codex/gpt-5.6-sol",
        )

        failing_auth = _failing_default_auth()
        monkeypatch.setattr("gateway.run._resolve_runtime_agent_kwargs", failing_auth)

        captured = {}

        def _nous_provider(*, requested=None, explicit_api_key=None, explicit_base_url=None):
            captured["requested"] = requested
            return {
                "provider": "nous",
                "api_key": "refreshed-nous-access-token",
                "base_url": "https://api.nous.com/v1",
                "api_mode": "chat_completions",
            }

        monkeypatch.setattr("hermes_cli.runtime_provider.resolve_runtime_provider", _nous_provider)

        model, runtime = runner._resolve_session_agent_runtime(
            session_key=session_key,
            user_config=_default_codex_config(),
        )

        assert failing_auth.calls == [], "Default provider auth must not be invoked"
        assert captured["requested"] == "nous"
        assert runtime["provider"] == "nous"
        assert runtime["api_key"] == "refreshed-nous-access-token"


# ---------------------------------------------------------------------------
# P4.2 — OAuth refresh failure identifies the correct provider
# ---------------------------------------------------------------------------


class TestOAuthOverrideRefreshFailureIdentifiesProvider:
    """A failing OAuth refresh must blame the override provider, not the default."""

    def test_codex_refresh_failure_reports_openai_codex(self, monkeypatch):
        runner = _make_runner()
        session_key = "telegram:user3:chat3"

        runner._session_model_overrides[session_key] = {
            "model": "openai-codex/gpt-5.6-sol",
            "provider": "openai-codex",
            "api_key": "expired-codex-access-token",
            "base_url": "https://chatgpt.com/backend-api/codex",
            "api_mode": "codex_responses",
        }

        monkeypatch.setattr(
            "gateway.run._resolve_gateway_model",
            lambda cfg=None: "openai-codex/gpt-5.6-sol",
        )

        failing_auth = _failing_default_auth()
        monkeypatch.setattr("gateway.run._resolve_runtime_agent_kwargs", failing_auth)

        def _refresh_failed(*, requested=None, explicit_api_key=None, explicit_base_url=None):
            raise AuthError(
                "Codex token refresh failed with status 401.",
                provider="openai-codex",
                code="codex_refresh_failed",
                relogin_required=True,
            )

        monkeypatch.setattr("hermes_cli.runtime_provider.resolve_runtime_provider", _refresh_failed)

        with pytest.raises(AuthError) as excinfo:
            runner._resolve_session_agent_runtime(
                session_key=session_key,
                user_config=_default_codex_config(),
            )

        assert failing_auth.calls == []
        assert excinfo.value.provider == "openai-codex"
        assert excinfo.value.code == "codex_refresh_failed"
        assert excinfo.value.relogin_required is True


# ---------------------------------------------------------------------------
# P4.1 — Cross-provider credential isolation
# ---------------------------------------------------------------------------


class TestCrossProviderCredentialIsolation:
    """Runtime fields must belong to the effective provider only."""

    def test_nvidia_override_contains_no_codex_fields(self, monkeypatch):
        """Static-key NVIDIA override keeps the cached NVIDIA bundle only."""
        runner = _make_runner()
        session_key = "telegram:user4:chat4"

        runner._session_model_overrides[session_key] = {
            "model": "nvidia/nemotron-3.5-super-vl-120b-a12b",
            "provider": "nvidia",
            "api_key": "nvidia-api-key-123",
            "base_url": "https://integrate.api.nvidia.com/v1",
            "api_mode": "chat_completions",
        }

        monkeypatch.setattr(
            "gateway.run._resolve_gateway_model",
            lambda cfg=None: "openai-codex/gpt-5.6-sol",
        )

        failing_auth = _failing_default_auth()
        monkeypatch.setattr("gateway.run._resolve_runtime_agent_kwargs", failing_auth)

        provider_resolver_calls = []

        def _tracking_provider(*, requested=None, explicit_api_key=None, explicit_base_url=None):
            provider_resolver_calls.append(requested)
            return {
                "provider": "nvidia",
                "api_key": "resolved-nvidia-key",
                "base_url": "https://integrate.api.nvidia.com/v1",
                "api_mode": "chat_completions",
            }

        monkeypatch.setattr("hermes_cli.runtime_provider.resolve_runtime_provider", _tracking_provider)

        model, runtime = runner._resolve_session_agent_runtime(
            session_key=session_key,
            user_config=_default_codex_config(),
        )

        assert failing_auth.calls == [], "Default provider auth must not be invoked"
        # Fast path for static-key provider: cached bundle returned as-is, no re-resolution.
        assert provider_resolver_calls == []
        assert runtime["provider"] == "nvidia"
        assert runtime["api_key"] == "nvidia-api-key-123"
        assert runtime["base_url"] == "https://integrate.api.nvidia.com/v1"
        assert runtime["api_mode"] == "chat_completions"
        # No Codex credential pool or key leaks into the NVIDIA runtime.
        assert "credential_pool" not in runtime
        assert "openai-codex" not in str(runtime.values())


# ---------------------------------------------------------------------------
# P4.3 — Fallback state isolation
# ---------------------------------------------------------------------------


class TestFailedFallbackNoContamination:
    """After a failed fallback, switching to a healthy provider succeeds."""

    def test_codex_429_xai_402_then_nvidia_switch(self, monkeypatch):
        """Simulate: Codex 429 → xAI fallback 402 → switch to NVIDIA → success."""
        runner = _make_runner()
        session_key = "telegram:user8:chat8"

        # After fallback exhaustion, user switches to NVIDIA for this session.
        runner._session_model_overrides[session_key] = {
            "model": "nvidia/nemotron-3.5-super-vl-120b-a12b",
            "provider": "nvidia",
            "api_key": "nvidia-key",
            "base_url": "https://integrate.api.nvidia.com/v1",
            "api_mode": "chat_completions",
        }

        monkeypatch.setattr(
            "gateway.run._resolve_gateway_model",
            lambda cfg=None: "openai-codex/gpt-5.6-sol",
        )

        # Default provider auth (Codex / xAI) must NOT be called.
        failing_auth = _failing_default_auth()
        monkeypatch.setattr("gateway.run._resolve_runtime_agent_kwargs", failing_auth)

        model, runtime = runner._resolve_session_agent_runtime(
            session_key=session_key,
            user_config=_default_codex_config(),
        )

        assert failing_auth.calls == []
        assert model == "nvidia/nemotron-3.5-super-vl-120b-a12b"
        assert runtime["provider"] == "nvidia"
        assert runtime["api_key"] == "nvidia-key"
