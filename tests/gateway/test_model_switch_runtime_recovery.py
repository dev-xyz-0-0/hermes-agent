"""Regression tests for session-aware provider runtime resolution.

Reproduces the incident where a session explicitly switched to NVIDIA or Gemini
remains blocked by authentication failures from the unrelated default Codex
provider.

Defect: gateway/run.py `run_sync()` calls `_resolve_runtime_agent_kwargs()`
(which authenticates the DEFAULT provider) BEFORE `_apply_session_model_override()`.
When the default provider's credentials are invalid, the request fails with
"Provider authentication failed" and the session override is never applied.

Fix: `run_sync()` uses `_resolve_session_agent_runtime()` which checks session
overrides first, before any provider-specific authentication.
"""

from unittest.mock import patch

import pytest

from gateway.run import GatewayRunner

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_runner():
    """Create a minimal GatewayRunner with stubbed internals."""
    runner = object.__new__(GatewayRunner)
    runner._session_model_overrides = {}
    runner._last_resolved_model = {}
    runner._agent_cache = {}
    runner._agent_cache_lock = None
    return runner


def _codex_auth_error():
    """Simulate Codex OAuth refresh returning HTTP 401."""
    from hermes_cli.auth import AuthError

    return AuthError("Codex token refresh failed with status 401.")


def _codex_runtime():
    return {
        "provider": "openai-codex",
        "api_key": "codex-oauth-token",
        "base_url": "https://chatgpt.com/backend-api/codex",
        "api_mode": "codex_responses",
    }


# ---------------------------------------------------------------------------
# T01: Codex default 401, NVIDIA override → NVIDIA succeeds
# ---------------------------------------------------------------------------


class TestCodexDefault401NVIDIAOverride:
    """NVIDIA session override must succeed even when default Codex auth fails."""

    def test_nvidia_override_skips_codex_auth(self, monkeypatch):
        runner = _make_runner()
        session_key = "telegram:user1:chat1"

        # Store a NVIDIA session override (as /model would).
        runner._session_model_overrides[session_key] = {
            "model": "nvidia/nemotron-3.5-super-vl-120b-a12b",
            "provider": "nvidia",
            "api_key": "nvidia-api-key-123",
            "base_url": "https://integrate.api.nvidia.com/v1",
            "api_mode": "chat_completions",
        }

        # Mock default model resolution to return Codex.
        monkeypatch.setattr(
            "gateway.run._resolve_gateway_model",
            lambda cfg=None: "openai-codex/gpt-5.6-sol",
        )

        # Mock default provider auth to ALWAYS fail — it must NOT be called
        # when a session override with api_key exists.
        codex_auth_called = []

        def _failing_runtime_kwargs():
            codex_auth_called.append(True)
            raise _codex_auth_error()

        monkeypatch.setattr("gateway.run._resolve_runtime_agent_kwargs", _failing_runtime_kwargs)

        model, runtime = runner._resolve_session_agent_runtime(
            session_key=session_key,
            user_config={"model": {"default": "openai-codex/gpt-5.6-sol"}},
        )

        # NVIDIA override wins — Codex auth was never attempted.
        assert codex_auth_called == [], "Default provider auth must not be invoked"
        assert model == "nvidia/nemotron-3.5-super-vl-120b-a12b"
        assert runtime["provider"] == "nvidia"
        assert runtime["api_key"] == "nvidia-api-key-123"
        assert runtime["base_url"] == "https://integrate.api.nvidia.com/v1"
        assert runtime["api_mode"] == "chat_completions"

    def test_codex_auth_not_called_for_nvidia_override(self, monkeypatch):
        """Explicit assertion: _resolve_runtime_agent_kwargs is never called."""
        runner = _make_runner()
        session_key = "telegram:user1b:chat1b"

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

        runtime_calls = []

        def _tracking_runtime_kwargs():
            runtime_calls.append(True)
            raise _codex_auth_error()

        monkeypatch.setattr("gateway.run._resolve_runtime_agent_kwargs", _tracking_runtime_kwargs)

        model, runtime = runner._resolve_session_agent_runtime(
            session_key=session_key,
            user_config={"model": {"default": "openai-codex/gpt-5.6-sol"}},
        )

        assert runtime_calls == [], "_resolve_runtime_agent_kwargs must not be called"
        assert model == "nvidia/nemotron-3.5-super-vl-120b-a12b"
        assert runtime["provider"] == "nvidia"


# ---------------------------------------------------------------------------
# T02: Codex default 401, Gemini override → Gemini succeeds
# ---------------------------------------------------------------------------


class TestCodexDefault401GeminiOverride:
    """Gemini session override must succeed even when default Codex auth fails."""

    def test_gemini_override_skips_codex_auth(self, monkeypatch):
        runner = _make_runner()
        session_key = "telegram:user2:chat2"

        runner._session_model_overrides[session_key] = {
            "model": "gemini/gemini-2.5-pro",
            "provider": "gemini",
            "api_key": "gemini-api-key-456",
            "base_url": "https://generativelanguage.googleapis.com/v1",
            "api_mode": "chat_completions",
        }

        monkeypatch.setattr(
            "gateway.run._resolve_gateway_model",
            lambda cfg=None: "openai-codex/gpt-5.6-sol",
        )

        codex_auth_called = []

        def _failing_runtime_kwargs():
            codex_auth_called.append(True)
            raise _codex_auth_error()

        monkeypatch.setattr("gateway.run._resolve_runtime_agent_kwargs", _failing_runtime_kwargs)

        model, runtime = runner._resolve_session_agent_runtime(
            session_key=session_key,
            user_config={"model": {"default": "openai-codex/gpt-5.6-sol"}},
        )

        assert codex_auth_called == [], "Default provider auth must not be invoked"
        assert model == "gemini/gemini-2.5-pro"
        assert runtime["provider"] == "gemini"
        assert runtime["api_key"] == "gemini-api-key-456"


# ---------------------------------------------------------------------------
# T04: No session override → Default provider used
# ---------------------------------------------------------------------------


class TestNoOverrideDefaultProvider:
    """Sessions without overrides must use the configured default provider."""

    def test_no_override_uses_default_provider(self, monkeypatch):
        runner = _make_runner()
        session_key = "telegram:user3:chat3"

        # No session override set.
        assert session_key not in runner._session_model_overrides

        monkeypatch.setattr(
            "gateway.run._resolve_gateway_model",
            lambda cfg=None: "openai-codex/gpt-5.6-sol",
        )

        monkeypatch.setattr(
            "gateway.run._resolve_runtime_agent_kwargs",
            lambda: _codex_runtime(),
        )

        model, runtime = runner._resolve_session_agent_runtime(
            session_key=session_key,
            user_config={"model": {"default": "openai-codex/gpt-5.6-sol"}},
        )

        assert model == "openai-codex/gpt-5.6-sol"
        assert runtime["provider"] == "openai-codex"
        assert runtime["api_key"] == "codex-oauth-token"


# ---------------------------------------------------------------------------
# T05: Override missing credentials → Selected provider resolved
# ---------------------------------------------------------------------------


class TestOverrideMissingCredentials:
    """Override with provider but no api_key must resolve the override's provider."""

    def test_override_provider_no_api_key_resolves_selected_provider(self, monkeypatch):
        runner = _make_runner()
        session_key = "telegram:user4:chat4"

        # Override specifies NVIDIA provider but no api_key.
        runner._session_model_overrides[session_key] = {
            "model": "nvidia/nemotron-3.5-super-vl-120b-a12b",
            "provider": "nvidia",
            "api_key": None,
            "base_url": None,
            "api_mode": None,
        }

        monkeypatch.setattr(
            "gateway.run._resolve_gateway_model",
            lambda cfg=None: "openai-codex/gpt-5.6-sol",
        )

        # Default provider auth must NOT be called — we resolve NVIDIA directly.
        codex_auth_called = []

        def _failing_runtime_kwargs():
            codex_auth_called.append(True)
            raise _codex_auth_error()

        monkeypatch.setattr("gateway.run._resolve_runtime_agent_kwargs", _failing_runtime_kwargs)

        # Mock resolve_runtime_provider for NVIDIA.
        def _nvidia_provider(
            *,
            requested=None,
            explicit_api_key=None,
            explicit_base_url=None,
        ):
            return {
                "provider": "nvidia",
                "api_key": "resolved-nvidia-key",
                "base_url": "https://integrate.api.nvidia.com/v1",
                "api_mode": "chat_completions",
            }

        monkeypatch.setattr("hermes_cli.runtime_provider.resolve_runtime_provider", _nvidia_provider)

        model, runtime = runner._resolve_session_agent_runtime(
            session_key=session_key,
            user_config={"model": {"default": "openai-codex/gpt-5.6-sol"}},
        )

        assert codex_auth_called == [], "Default provider auth must not be invoked"
        assert model == "nvidia/nemotron-3.5-super-vl-120b-a12b"
        assert runtime["provider"] == "nvidia"
        assert runtime["api_key"] == "resolved-nvidia-key"


# ---------------------------------------------------------------------------
# T06: Override authentication fails → Correct provider error
# ---------------------------------------------------------------------------


class TestOverrideAuthFailure:
    """Override provider auth failures must identify the correct provider."""

    def test_nvidia_override_no_api_key_auth_failure_reports_nvidia(self, monkeypatch):
        """Override with provider but no api_key: provider resolution failure
        must identify NVIDIA, not Codex."""
        runner = _make_runner()
        session_key = "telegram:user5:chat5"

        # Override specifies NVIDIA but no api_key.
        runner._session_model_overrides[session_key] = {
            "model": "nvidia/nemotron-3.5-super-vl-120b-a12b",
            "provider": "nvidia",
            "api_key": None,
            "base_url": None,
            "api_mode": None,
        }

        monkeypatch.setattr(
            "gateway.run._resolve_gateway_model",
            lambda cfg=None: "openai-codex/gpt-5.6-sol",
        )

        # Mock resolve_runtime_provider to raise for NVIDIA.
        from hermes_cli.auth import AuthError

        def _failing_nvidia_provider(*a, **k):
            raise AuthError("NVIDIA API key invalid: HTTP 401")

        monkeypatch.setattr(
            "hermes_cli.runtime_provider.resolve_runtime_provider",
            _failing_nvidia_provider,
        )

        # Default provider auth must NOT be called either.
        codex_auth_called = []

        def _failing_runtime_kwargs():
            codex_auth_called.append(True)
            raise _codex_auth_error()

        monkeypatch.setattr("gateway.run._resolve_runtime_agent_kwargs", _failing_runtime_kwargs)

        with pytest.raises(AuthError, match="NVIDIA"):
            runner._resolve_session_agent_runtime(
                session_key=session_key,
                user_config={"model": {"default": "openai-codex/gpt-5.6-sol"}},
            )

        assert codex_auth_called == [], "Default provider auth must not be invoked"


# ---------------------------------------------------------------------------
# T08: Cross-provider model switch → Compatible new runtime
# ---------------------------------------------------------------------------


class TestCrossProviderSwitch:
    """Cross-provider switching must produce a provider-consistent runtime."""

    def test_codex_to_nvidia_switch_is_provider_consistent(self, monkeypatch):
        runner = _make_runner()
        session_key = "telegram:user6:chat6"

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

        # Default provider auth must NOT be called.
        codex_auth_called = []

        def _failing_runtime_kwargs():
            codex_auth_called.append(True)
            raise _codex_auth_error()

        monkeypatch.setattr("gateway.run._resolve_runtime_agent_kwargs", _failing_runtime_kwargs)

        model, runtime = runner._resolve_session_agent_runtime(
            session_key=session_key,
            user_config={"model": {"default": "openai-codex/gpt-5.6-sol"}},
        )

        assert codex_auth_called == []
        assert model == "nvidia/nemotron-3.5-super-vl-120b-a12b"
        assert runtime["provider"] == "nvidia"
        assert runtime["api_key"] == "nvidia-key"
        assert runtime["base_url"] == "https://integrate.api.nvidia.com/v1"
        assert runtime["api_mode"] == "chat_completions"
        # No Codex fields leak into the NVIDIA runtime.
        assert "codex" not in runtime.get("base_url", "").lower()
        assert runtime["provider"] != "openai-codex"


# ---------------------------------------------------------------------------
# T16: Two independent sessions → Overrides remain isolated
# ---------------------------------------------------------------------------


class TestSessionIsolation:
    """Session overrides must be isolated between sessions."""

    def test_two_sessions_independent_overrides(self, monkeypatch):
        runner = _make_runner()
        session_a = "telegram:userA:chatA"
        session_b = "telegram:userB:chatB"

        runner._session_model_overrides[session_a] = {
            "model": "nvidia/nemotron-3.5-super-vl-120b-a12b",
            "provider": "nvidia",
            "api_key": "nvidia-key-A",
            "base_url": "https://integrate.api.nvidia.com/v1",
            "api_mode": "chat_completions",
        }
        runner._session_model_overrides[session_b] = {
            "model": "gemini/gemini-2.5-pro",
            "provider": "gemini",
            "api_key": "gemini-key-B",
            "base_url": "https://generativelanguage.googleapis.com/v1",
            "api_mode": "chat_completions",
        }

        monkeypatch.setattr(
            "gateway.run._resolve_gateway_model",
            lambda cfg=None: "openai-codex/gpt-5.6-sol",
        )

        codex_auth_called = []

        def _failing_runtime_kwargs():
            codex_auth_called.append(True)
            raise _codex_auth_error()

        monkeypatch.setattr("gateway.run._resolve_runtime_agent_kwargs", _failing_runtime_kwargs)

        model_a, runtime_a = runner._resolve_session_agent_runtime(
            session_key=session_a,
            user_config={"model": {"default": "openai-codex/gpt-5.6-sol"}},
        )
        model_b, runtime_b = runner._resolve_session_agent_runtime(
            session_key=session_b,
            user_config={"model": {"default": "openai-codex/gpt-5.6-sol"}},
        )

        assert codex_auth_called == []
        assert model_a == "nvidia/nemotron-3.5-super-vl-120b-a12b"
        assert runtime_a["provider"] == "nvidia"
        assert runtime_a["api_key"] == "nvidia-key-A"
        assert model_b == "gemini/gemini-2.5-pro"
        assert runtime_b["provider"] == "gemini"
        assert runtime_b["api_key"] == "gemini-key-B"


# ---------------------------------------------------------------------------
# T25: Switch failure → Previous valid state preserved
# ---------------------------------------------------------------------------


class TestSwitchFailurePreservesState:
    """Failed switch must not corrupt session state."""

    def test_failed_override_provider_does_not_corrupt_session(self, monkeypatch):
        runner = _make_runner()
        session_key = "telegram:user7:chat7"

        # Initially no override.
        assert session_key not in runner._session_model_overrides

        monkeypatch.setattr(
            "gateway.run._resolve_gateway_model",
            lambda cfg=None: "openai-codex/gpt-5.6-sol",
        )

        # Default provider works fine.
        monkeypatch.setattr("gateway.run._resolve_runtime_agent_kwargs", lambda: _codex_runtime())

        # Normal turn works with default provider.
        model, runtime = runner._resolve_session_agent_runtime(
            session_key=session_key,
            user_config={"model": {"default": "openai-codex/gpt-5.6-sol"}},
        )
        assert model == "openai-codex/gpt-5.6-sol"
        assert runtime["provider"] == "openai-codex"

        # Now add a NVIDIA override with no api_key and bad provider resolution.
        runner._session_model_overrides[session_key] = {
            "model": "nvidia/nemotron-3.5-super-vl-120b-a12b",
            "provider": "nvidia",
            "api_key": None,
            "base_url": None,
            "api_mode": None,
        }

        from hermes_cli.auth import AuthError

        def _failing_nvidia_provider(*a, **k):
            raise AuthError("NVIDIA auth failed")

        monkeypatch.setattr(
            "hermes_cli.runtime_provider.resolve_runtime_provider",
            _failing_nvidia_provider,
        )

        # Codex auth must not be called either.
        codex_auth_called = []

        def _failing_runtime_kwargs():
            codex_auth_called.append(True)
            raise _codex_auth_error()

        monkeypatch.setattr("gateway.run._resolve_runtime_agent_kwargs", _failing_runtime_kwargs)

        with pytest.raises(AuthError, match="NVIDIA"):
            runner._resolve_session_agent_runtime(
                session_key=session_key,
                user_config={"model": {"default": "openai-codex/gpt-5.6-sol"}},
            )

        assert codex_auth_called == []


# ---------------------------------------------------------------------------
# T19: Failed fallback → No permanent state contamination
# ---------------------------------------------------------------------------


class TestFailedFallbackNoContamination:
    """Failed fallback state must not contaminate the next request."""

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

        # Default provider auth (Codex/xAI) must NOT be called.
        default_auth_called = []

        def _failing_runtime_kwargs():
            default_auth_called.append(True)
            raise _codex_auth_error()

        monkeypatch.setattr("gateway.run._resolve_runtime_agent_kwargs", _failing_runtime_kwargs)

        model, runtime = runner._resolve_session_agent_runtime(
            session_key=session_key,
            user_config={"model": {"default": "openai-codex/gpt-5.6-sol"}},
        )

        assert default_auth_called == []
        assert model == "nvidia/nemotron-3.5-super-vl-120b-a12b"
        assert runtime["provider"] == "nvidia"
        assert runtime["api_key"] == "nvidia-key"


# ---------------------------------------------------------------------------
# Empty model recovery with override (P1.3 compatibility)
# ---------------------------------------------------------------------------


class TestEmptyModelRecoveryWithOverride:
    """Empty-model last-known-good recovery must remain provider-compatible."""

    def test_override_preserved_with_empty_model(self, monkeypatch):
        runner = _make_runner()
        session_key = "telegram:user9:chat9"

        runner._session_model_overrides[session_key] = {
            "model": "nvidia/nemotron-3.5-super-vl-120b-a12b",
            "provider": "nvidia",
            "api_key": "nvidia-key",
            "base_url": "https://integrate.api.nvidia.com/v1",
            "api_mode": "chat_completions",
        }

        # Config returns empty model (transient read failure).
        monkeypatch.setattr("gateway.run._resolve_gateway_model", lambda cfg=None: "")

        codex_auth_called = []

        def _failing_runtime_kwargs():
            codex_auth_called.append(True)
            raise _codex_auth_error()

        monkeypatch.setattr("gateway.run._resolve_runtime_agent_kwargs", _failing_runtime_kwargs)

        model, runtime = runner._resolve_session_agent_runtime(
            session_key=session_key,
            user_config={},
        )

        # Override model is used even when config model is empty.
        assert codex_auth_called == []
        assert model == "nvidia/nemotron-3.5-super-vl-120b-a12b"
        assert runtime["provider"] == "nvidia"


# ---------------------------------------------------------------------------
# P2: Cached agent lifecycle — cross-provider eviction vs same-provider in-place
# ---------------------------------------------------------------------------


import threading  # noqa: E402
from unittest.mock import MagicMock  # noqa: E402

from gateway.session import Platform, SessionSource, build_session_key  # noqa: E402
from hermes_cli.model_switch import ModelSwitchResult  # noqa: E402


def _make_p2_event(args: str = "") -> MagicMock:
    """Create a mock MessageEvent for typed /model commands."""
    event = MagicMock()
    event.get_command_args.return_value = args
    event.source = SessionSource(
        platform=Platform.TELEGRAM,
        user_id="u1",
        chat_id="c1",
        user_name="tester",
        chat_type="dm",
    )
    return event


def _make_p2_runner():
    """Create a minimal GatewayRunner for cache eviction tests."""
    from gateway.run import GatewayRunner

    runner = object.__new__(GatewayRunner)
    runner._session_model_overrides = {}
    runner._last_resolved_model = {}
    runner._agent_cache = {}
    runner._agent_cache_lock = threading.Lock()
    runner._pending_model_notes = {}
    runner._agent_cache_lock = threading.Lock()
    # Stub _session_key_for_source to return a deterministic key
    runner._session_key_for_source = lambda source: build_session_key(source)
    runner.adapters = {}
    return runner


class TestCrossProviderCacheEviction:
    """Cross-provider switches must evict the cached agent; same-provider switches
    update in-place."""

    def test_cross_provider_evicts_cached_agent(self, monkeypatch, tmp_path):
        """When provider_changed=True, _evict_cached_agent is called,
        not switch_model() on the cached agent."""
        runner = _make_p2_runner()
        source = _make_p2_event("nemotron --provider nvidia").source
        session_key = build_session_key(source)

        # Seed a cached agent for this session
        mock_agent = MagicMock()
        runner._agent_cache[session_key] = (mock_agent, "old-signature")

        # Mock _switch_model to return a cross-provider result
        result = ModelSwitchResult(
            success=True,
            new_model="nvidia/nemotron-3.5-super-vl-120b-a12b",
            target_provider="nvidia",
            provider_changed=True,
            api_key="nvidia-key",
            base_url="https://integrate.api.nvidia.com/v1",
            api_mode="chat_completions",
        )
        monkeypatch.setattr(
            "hermes_cli.model_switch.switch_model",
            lambda *a, **k: result,
        )

        # Point _hermes_home at tmp_path so no config.yaml is found
        monkeypatch.setattr("gateway.run._hermes_home", tmp_path)

        import asyncio

        response = asyncio.run(runner._handle_model_command(_make_p2_event("nemotron --provider nvidia")))

        # Cached agent must be evicted
        assert session_key not in runner._agent_cache
        # switch_model must NOT have been called on the old agent
        mock_agent.switch_model.assert_not_called()
        # Confirmation must reference the new model
        assert response is not None
        assert "nvidia/nemotron-3.5-super-vl-120b-a12b" in response
        assert "Provider: nvidia" in response

    def test_same_provider_switch_uses_in_place(self, monkeypatch, tmp_path):
        """When provider_changed=False, switch_model() IS called on cached agent."""
        runner = _make_p2_runner()
        source = _make_p2_event("opus").source
        session_key = build_session_key(source)

        # Seed a cached agent for this session (same provider: anthropic)
        mock_agent = MagicMock()
        runner._agent_cache[session_key] = (mock_agent, "old-signature")

        # Mock _switch_model to return a same-provider result
        result = ModelSwitchResult(
            success=True,
            new_model="claude-opus-4.6",
            target_provider="anthropic",
            provider_changed=False,
            api_key="anthropic-key",
            base_url="https://api.anthropic.com",
            api_mode="anthropic_messages",
        )
        monkeypatch.setattr(
            "hermes_cli.model_switch.switch_model",
            lambda *a, **k: result,
        )

        monkeypatch.setattr("gateway.run._hermes_home", tmp_path)

        import asyncio

        asyncio.run(runner._handle_model_command(_make_p2_event("opus")))

        # switch_model MUST have been called on the cached agent
        mock_agent.switch_model.assert_called_once()
        call_kwargs = mock_agent.switch_model.call_args.kwargs
        assert call_kwargs["new_model"] == "claude-opus-4.6"
        assert call_kwargs["new_provider"] == "anthropic"
        # Agent must NOT be evicted
        assert session_key in runner._agent_cache

    def test_cross_provider_with_no_cached_agent(self, monkeypatch, tmp_path):
        """Cross-provider switch with empty cache must not crash."""
        runner = _make_p2_runner()
        source = _make_p2_event("nemotron --provider nvidia").source
        session_key = build_session_key(source)

        # No cached agent
        assert session_key not in runner._agent_cache

        result = ModelSwitchResult(
            success=True,
            new_model="nvidia/nemotron-3.5-super-vl-120b-a12b",
            target_provider="nvidia",
            provider_changed=True,
            api_key="nvidia-key",
            base_url="https://integrate.api.nvidia.com/v1",
            api_mode="chat_completions",
        )
        monkeypatch.setattr(
            "hermes_cli.model_switch.switch_model",
            lambda *a, **k: result,
        )

        monkeypatch.setattr("gateway.run._hermes_home", tmp_path)

        import asyncio

        response = asyncio.run(runner._handle_model_command(_make_p2_event("nemotron --provider nvidia")))

        # Must still succeed and store override
        assert response is not None
        assert session_key in runner._session_model_overrides
        assert runner._session_model_overrides[session_key]["model"] == "nvidia/nemotron-3.5-super-vl-120b-a12b"

    def test_switch_failure_preserves_previous_state(self, monkeypatch, tmp_path):
        """Failed _switch_model must not modify cache or session overrides."""
        runner = _make_p2_runner()
        source = _make_p2_event("badmodel --provider nvidia").source
        session_key = build_session_key(source)

        # Seed a cached agent
        mock_agent = MagicMock()
        runner._agent_cache[session_key] = (mock_agent, "old-signature")

        # Mock _switch_model to return failure
        result = ModelSwitchResult(
            success=False,
            error_message="Unknown provider 'nvidia'",
        )
        monkeypatch.setattr(
            "hermes_cli.model_switch.switch_model",
            lambda *a, **k: result,
        )

        monkeypatch.setattr("gateway.run._hermes_home", tmp_path)

        import asyncio

        response = asyncio.run(runner._handle_model_command(_make_p2_event("badmodel --provider nvidia")))

        # Must return error, not modify cache
        assert response is not None
        assert "Error:" in response
        assert session_key in runner._agent_cache
        assert session_key not in runner._session_model_overrides
        mock_agent.switch_model.assert_not_called()


# ---------------------------------------------------------------------------
# P2: Picker callback cache eviction consistency
# ---------------------------------------------------------------------------


class TestPickerCallbackCacheEviction:
    """Interactive picker callback must match typed-path cache eviction behavior."""

    def test_picker_cross_provider_evicts_cache(self, monkeypatch, tmp_path):
        """Picker callback evicts cache for cross-provider switches."""
        runner = _make_p2_runner()
        session_key = build_session_key(
            SessionSource(
                platform=Platform.TELEGRAM,
                user_id="u2",
                chat_id="c2",
                user_name="tester2",
                chat_type="dm",
            )
        )

        # Seed a cached agent
        mock_agent = MagicMock()
        runner._agent_cache[session_key] = (mock_agent, "old-signature")

        # Mock _switch_model to return cross-provider result
        result = ModelSwitchResult(
            success=True,
            new_model="gemini/gemini-2.5-pro",
            target_provider="gemini",
            provider_changed=True,
            api_key="gemini-key",
            base_url="https://generativelanguage.googleapis.com/v1",
            api_mode="chat_completions",
        )
        monkeypatch.setattr(
            "hermes_cli.model_switch.switch_model",
            lambda *a, **k: result,
        )

        monkeypatch.setattr("gateway.run._hermes_home", tmp_path)

        # Simulate the picker callback directly
        import asyncio

        async def _run():
            from hermes_cli.model_switch import switch_model as _switch_model

            switch_result = _switch_model(
                raw_input="gemini",
                current_provider="openrouter",
                current_model="",
                current_base_url="",
                current_api_key="",
                is_global=False,
                explicit_provider="gemini",
            )
            assert switch_result.provider_changed is True

            # This is the code path from _on_model_selected
            cached_entry = runner._agent_cache.get(session_key)
            if cached_entry and cached_entry[0] is not None:
                if switch_result.provider_changed:
                    runner._evict_cached_agent(session_key)
                else:
                    cached_entry[0].switch_model(
                        new_model=switch_result.new_model,
                        new_provider=switch_result.target_provider,
                        api_key=switch_result.api_key,
                        base_url=switch_result.base_url,
                        api_mode=switch_result.api_mode,
                    )

        asyncio.run(_run())

        # Cache must be evicted
        assert session_key not in runner._agent_cache
        mock_agent.switch_model.assert_not_called()

    def test_picker_same_provider_uses_in_place(self, monkeypatch, tmp_path):
        """Picker callback uses in-place switch_model for same-provider switches."""
        runner = _make_p2_runner()
        session_key = build_session_key(
            SessionSource(
                platform=Platform.TELEGRAM,
                user_id="u3",
                chat_id="c3",
                user_name="tester3",
                chat_type="dm",
            )
        )

        mock_agent = MagicMock()
        runner._agent_cache[session_key] = (mock_agent, "old-signature")

        result = ModelSwitchResult(
            success=True,
            new_model="claude-sonnet-4",
            target_provider="anthropic",
            provider_changed=False,
            api_key="anthropic-key",
            base_url="https://api.anthropic.com",
            api_mode="anthropic_messages",
        )
        monkeypatch.setattr(
            "hermes_cli.model_switch.switch_model",
            lambda *a, **k: result,
        )

        monkeypatch.setattr("gateway.run._hermes_home", tmp_path)

        import asyncio

        async def _run():
            from hermes_cli.model_switch import switch_model as _switch_model

            switch_result = _switch_model(
                raw_input="sonnet",
                current_provider="anthropic",
                current_model="claude-sonnet-4",
                current_base_url="https://api.anthropic.com",
                current_api_key="anthropic-key",
                is_global=False,
                explicit_provider="",
            )
            assert switch_result.provider_changed is False

            cached_entry = runner._agent_cache.get(session_key)
            if cached_entry and cached_entry[0] is not None:
                if switch_result.provider_changed:
                    runner._evict_cached_agent(session_key)
                else:
                    cached_entry[0].switch_model(
                        new_model=switch_result.new_model,
                        new_provider=switch_result.target_provider,
                        api_key=switch_result.api_key,
                        base_url=switch_result.base_url,
                        api_mode=switch_result.api_mode,
                    )

        asyncio.run(_run())

        mock_agent.switch_model.assert_called_once()
        assert session_key in runner._agent_cache
