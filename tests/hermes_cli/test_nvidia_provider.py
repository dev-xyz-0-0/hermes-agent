"""End-to-end wiring tests for the NVIDIA NIM provider."""

from types import SimpleNamespace

from hermes_cli.main import _MODEL_EXTENDED_PROVIDERS
from hermes_cli.model_switch import list_authenticated_providers


def _stub_models_dev(monkeypatch):
    monkeypatch.setattr(
        "agent.models_dev.fetch_models_dev",
        lambda: {
            "nvidia": {
                "env": ["NVIDIA_API_KEY"],
                "api": "https://integrate.api.nvidia.com/v1",
                "name": "NVIDIA",
            }
        },
    )
    monkeypatch.setattr(
        "agent.models_dev.get_provider_info",
        lambda provider: SimpleNamespace(name="NVIDIA") if provider == "nvidia" else None,
    )


def test_interactive_provider_menu_includes_nvidia():
    assert any(provider == "nvidia" for provider, _label in _MODEL_EXTENDED_PROVIDERS)


def test_gateway_provider_picker_includes_authenticated_nvidia(monkeypatch):
    _stub_models_dev(monkeypatch)
    monkeypatch.setenv("NVIDIA_API_KEY", "nvapi-test-key")
    monkeypatch.setattr("hermes_cli.config.load_config", lambda: {"model": {}})

    providers = list_authenticated_providers(current_provider="nvidia")

    nvidia = next(provider for provider in providers if provider["slug"] == "nvidia")
    assert nvidia["is_current"] is True
    assert nvidia["total_models"] == 5
    assert nvidia["models"][0] == "nvidia/nemotron-3-super-120b-a12b"


