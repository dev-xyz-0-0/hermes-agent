"""Shared fixtures for tool tests."""

import sys
from types import ModuleType
from unittest.mock import MagicMock

import pytest


@pytest.fixture
def whisper_model(monkeypatch):
    """Provide the optional lazy import and a fresh model cache per test."""
    from tools import transcription_tools

    module = ModuleType("faster_whisper")
    module.WhisperModel = MagicMock()
    monkeypatch.setitem(sys.modules, "faster_whisper", module)
    monkeypatch.setattr(transcription_tools, "_HAS_FASTER_WHISPER", True)
    monkeypatch.setattr(transcription_tools, "_local_model", None)
    monkeypatch.setattr(transcription_tools, "_local_model_name", None)
    return module.WhisperModel
