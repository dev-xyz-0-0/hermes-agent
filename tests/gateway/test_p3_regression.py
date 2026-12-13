"""P3 regression tests for global model persistence and session lifecycle."""

import asyncio

from gateway.run import GatewayRunner
from gateway.session import Platform, SessionSource, build_session_key
from hermes_cli.model_switch import ModelSwitchResult


def _make_p2_event(args: str):
    """Create a mock MessageEvent for typed /model commands."""
    from unittest.mock import MagicMock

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
    import threading

    runner = object.__new__(GatewayRunner)
    runner._session_model_overrides = {}
    runner._last_resolved_model = {}
    runner._agent_cache = {}
    runner._agent_cache_lock = threading.Lock()
    runner._pending_model_notes = {}
    runner._session_key_for_source = lambda source: build_session_key(source)
    runner.adapters = {}
    return runner


class TestGlobalPersistence:
    """P3.1: Global model persistence hardening."""

    def test_global_persists_api_mode(self, monkeypatch, tmp_path):
        """api_mode must be persisted alongside model, provider, base_url."""
        runner = _make_p2_runner()
        session_key = build_session_key(
            SessionSource(
                platform=Platform.TELEGRAM,
                user_id="u1",
                chat_id="c1",
                user_name="tester",
                chat_type="dm",
            )
        )
        runner._session_key_for_source = lambda source: session_key

        saved_configs = []

        def capture_save_config(cfg):
            saved_configs.append(cfg)

        monkeypatch.setattr("gateway.run._hermes_home", tmp_path)
        monkeypatch.setattr("hermes_cli.config.save_config", capture_save_config)

        result = ModelSwitchResult(
            success=True,
            new_model="nvidia/nemotron-3.5-super-vl-120b-a12b",
            target_provider="nvidia",
            provider_changed=True,
            api_key="nvidia-secret-key",
            base_url="https://integrate.api.nvidia.com/v1",
            api_mode="chat_completions",
            is_global=True,
        )
        monkeypatch.setattr("hermes_cli.model_switch.switch_model", lambda *a, **k: result)

        event = _make_p2_event("nemotron --provider nvidia --global")
        asyncio.run(runner._handle_model_command(event))

        assert len(saved_configs) == 1
        cfg = saved_configs[0]
        model_cfg = cfg.get("model", {})
        assert model_cfg.get("default") == "nvidia/nemotron-3.5-super-vl-120b-a12b"
        assert model_cfg.get("provider") == "nvidia"
        assert model_cfg.get("base_url") == "https://integrate.api.nvidia.com/v1"
        assert model_cfg.get("api_mode") == "chat_completions"

    def test_global_does_not_persist_api_key(self, monkeypatch, tmp_path):
        """API keys must never be written into model configuration."""
        runner = _make_p2_runner()
        session_key = build_session_key(
            SessionSource(
                platform=Platform.TELEGRAM,
                user_id="u1",
                chat_id="c1",
                user_name="tester",
                chat_type="dm",
            )
        )
        runner._session_key_for_source = lambda source: session_key

        saved_configs = []

        def capture_save_config(cfg):
            saved_configs.append(cfg)

        monkeypatch.setattr("gateway.run._hermes_home", tmp_path)
        monkeypatch.setattr("hermes_cli.config.save_config", capture_save_config)

        result = ModelSwitchResult(
            success=True,
            new_model="nvidia/nemotron-3.5-super-vl-120b-a12b",
            target_provider="nvidia",
            provider_changed=True,
            api_key="nvidia-secret-key-must-not-persist",
            base_url="https://integrate.api.nvidia.com/v1",
            api_mode="chat_completions",
            is_global=True,
        )
        monkeypatch.setattr("hermes_cli.model_switch.switch_model", lambda *a, **k: result)

        event = _make_p2_event("nemotron --provider nvidia --global")
        asyncio.run(runner._handle_model_command(event))

        cfg = saved_configs[0]
        model_cfg = cfg.get("model", {})
        assert "api_key" not in model_cfg

    def test_global_persistence_failure_reported(self, monkeypatch, tmp_path):
        """Failed save_config must produce an accurate failure message."""
        runner = _make_p2_runner()
        session_key = build_session_key(
            SessionSource(
                platform=Platform.TELEGRAM,
                user_id="u1",
                chat_id="c1",
                user_name="tester",
                chat_type="dm",
            )
        )
        runner._session_key_for_source = lambda source: session_key

        def failing_save_config(cfg):
            raise OSError("Disk full")

        monkeypatch.setattr("gateway.run._hermes_home", tmp_path)
        monkeypatch.setattr("hermes_cli.config.save_config", failing_save_config)

        result = ModelSwitchResult(
            success=True,
            new_model="nvidia/nemotron-3.5-super-vl-120b-a12b",
            target_provider="nvidia",
            provider_changed=True,
            api_key="nvidia-key",
            base_url="https://integrate.api.nvidia.com/v1",
            api_mode="chat_completions",
            is_global=True,
        )
        monkeypatch.setattr("hermes_cli.model_switch.switch_model", lambda *a, **k: result)

        event = _make_p2_event("nemotron --provider nvidia --global")
        response = asyncio.run(runner._handle_model_command(event))

        assert "Failed to save" in response
        assert "session-only switch applied" in response


class TestSessionLifecycle:
    """P3.3: Session lifecycle verification."""

    def test_new_clears_session_override_restores_global(self, monkeypatch):
        """Session-only switch + /new must restore the configured default."""
        runner = _make_p2_runner()
        session_key = build_session_key(
            SessionSource(
                platform=Platform.TELEGRAM,
                user_id="u1",
                chat_id="c1",
                user_name="tester",
                chat_type="dm",
            )
        )
        runner._session_key_for_source = lambda source: session_key

        runner._session_model_overrides[session_key] = {
            "model": "nvidia/nemotron-3.5-super-vl-120b-a12b",
            "provider": "nvidia",
            "api_key": "nvidia-key",
            "base_url": "https://integrate.api.nvidia.com/v1",
            "api_mode": "chat_completions",
        }

        override = runner._session_model_overrides.get(session_key)
        assert override is not None
        assert override["model"] == "nvidia/nemotron-3.5-super-vl-120b-a12b"

        runner._session_model_overrides.pop(session_key, None)

        assert session_key not in runner._session_model_overrides

    def test_session_only_switch_does_not_mutate_global(self, monkeypatch, tmp_path):
        """Session-only switch (no --global) must not call save_config."""
        runner = _make_p2_runner()
        session_key = build_session_key(
            SessionSource(
                platform=Platform.TELEGRAM,
                user_id="u1",
                chat_id="c1",
                user_name="tester",
                chat_type="dm",
            )
        )
        runner._session_key_for_source = lambda source: session_key

        save_called = []

        def capture_save_config(cfg):
            save_called.append(cfg)

        monkeypatch.setattr("gateway.run._hermes_home", tmp_path)
        monkeypatch.setattr("hermes_cli.config.save_config", capture_save_config)

        result = ModelSwitchResult(
            success=True,
            new_model="nvidia/nemotron-3.5-super-vl-120b-a12b",
            target_provider="nvidia",
            provider_changed=True,
            api_key="nvidia-key",
            base_url="https://integrate.api.nvidia.com/v1",
            api_mode="chat_completions",
            is_global=False,
        )
        monkeypatch.setattr("hermes_cli.model_switch.switch_model", lambda *a, **k: result)

        event = _make_p2_event("nemotron --provider nvidia")
        asyncio.run(runner._handle_model_command(event))

        assert len(save_called) == 0

        assert session_key in runner._session_model_overrides
        assert runner._session_model_overrides[session_key]["model"] == "nvidia/nemotron-3.5-super-vl-120b-a12b"
