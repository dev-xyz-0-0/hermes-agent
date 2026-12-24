"""Tests for P1.2 — Adaptive compression policy (utilization bands).

Covers:
- Utilization band classification (normal, prune, compress, emergency, blocked)
- Hysteresis and cooldown behavior
- Legacy mode preserved when adaptive_enabled=False
- Band ordering validation (prune < compress < emergency)
- should_compress / should_compress_preflight adaptive behavior
- get_adaptive_status diagnostics

No live provider calls. No writes to ~/.hermes.
"""

import time
from unittest.mock import patch


from agent.context_compressor import ContextCompressor

# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


def _make_compressor(
    context_length=500_000,
    threshold_percent=0.50,
    adaptive_enabled=False,
    adaptive_prune_at=0.50,
    adaptive_compress_at=0.70,
    adaptive_emergency_at=0.90,
    adaptive_recovery_target=0.50,
    adaptive_cooldown_seconds=60.0,
    adaptive_hysteresis=0.05,
    quiet_mode=True,
):
    with patch(
        "agent.context_compressor.get_model_context_length",
        return_value=context_length,
    ):
        return ContextCompressor(
            model="test-model",
            threshold_percent=threshold_percent,
            adaptive_enabled=adaptive_enabled,
            adaptive_prune_at=adaptive_prune_at,
            adaptive_compress_at=adaptive_compress_at,
            adaptive_emergency_at=adaptive_emergency_at,
            adaptive_recovery_target=adaptive_recovery_target,
            adaptive_cooldown_seconds=adaptive_cooldown_seconds,
            adaptive_hysteresis=adaptive_hysteresis,
            quiet_mode=quiet_mode,
        )


# ---------------------------------------------------------------------------
# Band ordering validation
# ---------------------------------------------------------------------------


class TestBandOrdering:
    def test_bands_are_sorted_prune_compress_emergency(self):
        c = _make_compressor(
            adaptive_prune_at=0.90,
            adaptive_compress_at=0.50,
            adaptive_emergency_at=0.70,
        )
        assert c.adaptive_prune_at == 0.50
        assert c.adaptive_compress_at == 0.70
        assert c.adaptive_emergency_at == 0.90

    def test_recovery_target_clamped_to_0_1(self):
        c = _make_compressor(adaptive_recovery_target=1.5)
        assert c.adaptive_recovery_target == 1.0
        c = _make_compressor(adaptive_recovery_target=-0.5)
        assert c.adaptive_recovery_target == 0.0


# ---------------------------------------------------------------------------
# Utilization computation
# ---------------------------------------------------------------------------


class TestUtilization:
    def test_utilization_below_threshold(self):
        c = _make_compressor(adaptive_enabled=True)
        assert c._compute_utilization(100_000) == 0.4  # 100k / 250k threshold

    def test_utilization_at_threshold(self):
        c = _make_compressor(adaptive_enabled=True)
        assert c._compute_utilization(250_000) == 1.0

    def test_utilization_above_threshold(self):
        c = _make_compressor(adaptive_enabled=True)
        assert c._compute_utilization(400_000) == 1.6

    def test_utilization_zero_threshold(self):
        c = _make_compressor(context_length=0, adaptive_enabled=True)
        assert c._compute_utilization(100) == 0.0


# ---------------------------------------------------------------------------
# Band classification
# ---------------------------------------------------------------------------


class TestBandClassification:
    def test_normal_below_prune_at(self):
        c = _make_compressor(adaptive_enabled=True)
        assert c._get_utilization_band(0.30) == "normal"

    def test_prune_at_prune_at(self):
        c = _make_compressor(adaptive_enabled=True)
        assert c._get_utilization_band(0.50) == "prune"

    def test_prune_between_prune_and_compress(self):
        c = _make_compressor(adaptive_enabled=True)
        assert c._get_utilization_band(0.60) == "prune"

    def test_compress_at_compress_at(self):
        c = _make_compressor(adaptive_enabled=True)
        assert c._get_utilization_band(0.70) == "compress"

    def test_compress_between_compress_and_emergency(self):
        c = _make_compressor(adaptive_enabled=True)
        assert c._get_utilization_band(0.80) == "compress"

    def test_emergency_at_emergency_at(self):
        c = _make_compressor(adaptive_enabled=True)
        assert c._get_utilization_band(0.90) == "emergency"

    def test_emergency_between_emergency_and_limit(self):
        c = _make_compressor(adaptive_enabled=True)
        assert c._get_utilization_band(0.95) == "emergency"

    def test_blocked_at_or_above_limit(self):
        c = _make_compressor(adaptive_enabled=True)
        assert c._get_utilization_band(1.0) == "blocked"
        assert c._get_utilization_band(1.5) == "blocked"

    def test_disabled_always_normal(self):
        c = _make_compressor(adaptive_enabled=False)
        assert c._get_utilization_band(0.99) == "normal"


# ---------------------------------------------------------------------------
# Cooldown
# ---------------------------------------------------------------------------


class TestCooldown:
    def test_no_cooldown_when_zero_seconds(self):
        c = _make_compressor(adaptive_enabled=True, adaptive_cooldown_seconds=0.0)
        assert c._is_in_cooldown() is False

    def test_cooldown_active_after_compression(self):
        c = _make_compressor(adaptive_enabled=True, adaptive_cooldown_seconds=60.0)
        c._last_compression_time = time.monotonic()
        assert c._is_in_cooldown() is True

    def test_cooldown_expired(self):
        c = _make_compressor(adaptive_enabled=True, adaptive_cooldown_seconds=0.1)
        c._last_compression_time = time.monotonic() - 1.0
        assert c._is_in_cooldown() is False


# ---------------------------------------------------------------------------
# Adaptive compression evaluation
# ---------------------------------------------------------------------------


class TestShouldCompressAdaptive:
    def test_legacy_mode_uses_threshold(self):
        c = _make_compressor(adaptive_enabled=False)
        # threshold = 500000 * 0.50 = 250000
        should, band, reason = c._should_compress_adaptive(200_000)
        assert should is False
        assert band == "normal"
        assert reason == "legacy_threshold"

        should, band, reason = c._should_compress_adaptive(300_000)
        assert should is True
        assert band == "normal"

    def test_adaptive_normal_band(self):
        c = _make_compressor(adaptive_enabled=True)
        should, band, reason = c._should_compress_adaptive(100_000)  # 0.40 utilization
        assert should is False
        assert band == "normal"
        assert reason == "below_threshold"

    def test_adaptive_prune_band(self):
        c = _make_compressor(adaptive_enabled=True)
        should, band, reason = c._should_compress_adaptive(150_000)  # 0.60 utilization
        assert should is True
        assert band == "prune"
        assert reason == "deterministic_pruning"

    def test_adaptive_compress_band(self):
        c = _make_compressor(adaptive_enabled=True)
        should, band, reason = c._should_compress_adaptive(175_000)  # 0.70 utilization
        assert should is True
        assert band == "compress"
        assert reason == "proactive_compression"

    def test_adaptive_emergency_band(self):
        c = _make_compressor(adaptive_enabled=True)
        should, band, reason = c._should_compress_adaptive(225_000)  # 0.90 utilization
        assert should is True
        assert band == "emergency"
        assert reason == "emergency_recovery"

    def test_adaptive_blocked_band(self):
        c = _make_compressor(adaptive_enabled=True)
        should, band, reason = c._should_compress_adaptive(600_000)  # 1.2 utilization
        assert should is False
        assert band == "blocked"
        assert reason == "oversized_request"

    def test_cooldown_blocks_compress_band(self):
        c = _make_compressor(adaptive_enabled=True, adaptive_cooldown_seconds=60.0)
        c._last_compression_time = time.monotonic()
        should, band, reason = c._should_compress_adaptive(175_000)  # compress band
        assert should is False
        assert band == "compress"
        assert reason == "cooldown_active"

    def test_cooldown_blocks_prune_band(self):
        c = _make_compressor(adaptive_enabled=True, adaptive_cooldown_seconds=60.0)
        c._last_compression_time = time.monotonic()
        should, band, reason = c._should_compress_adaptive(150_000)  # prune band
        assert should is False
        assert band == "prune"
        assert reason == "cooldown_active"


# ---------------------------------------------------------------------------
# should_compress (public API)
# ---------------------------------------------------------------------------


class TestShouldCompressPublic:
    def test_legacy_below_threshold(self):
        c = _make_compressor(adaptive_enabled=False)
        assert c.should_compress(200_000) is False
        assert c.should_compress(250_000) is True

    def test_adaptive_compress_triggers(self):
        c = _make_compressor(adaptive_enabled=True)
        assert c.should_compress(175_000) is True  # compress band
        assert c.should_compress(225_000) is True  # emergency band
        assert c.should_compress(600_000) is False  # blocked band

    def test_adaptive_prune_does_not_trigger_summarization(self):
        c = _make_compressor(adaptive_enabled=True)
        # Prune band triggers deterministic pruning, not LLM summarization
        assert c.should_compress(150_000) is False

    def test_none_tokens_returns_false(self):
        c = _make_compressor(adaptive_enabled=True)
        assert c.should_compress(None) is False


class TestShouldCompressPreflight:
    def test_legacy_preflight(self):
        c = _make_compressor(adaptive_enabled=False)
        with patch(
            "agent.context_compressor.estimate_messages_tokens_rough",
            return_value=200_000,
        ):
            assert c.should_compress_preflight([]) is False
        with patch(
            "agent.context_compressor.estimate_messages_tokens_rough",
            return_value=300_000,
        ):
            assert c.should_compress_preflight([]) is True

    def test_adaptive_preflight_compress(self):
        c = _make_compressor(adaptive_enabled=True)
        with patch(
            "agent.context_compressor.estimate_messages_tokens_rough",
            return_value=175_000,  # compress band
        ):
            assert c.should_compress_preflight([]) is True

    def test_adaptive_preflight_prune_not_trigger(self):
        c = _make_compressor(adaptive_enabled=True)
        with patch(
            "agent.context_compressor.estimate_messages_tokens_rough",
            return_value=150_000,  # prune band
        ):
            assert c.should_compress_preflight([]) is False


# ---------------------------------------------------------------------------
# Adaptive status diagnostics
# ---------------------------------------------------------------------------


class TestAdaptiveStatus:
    def test_disabled_status(self):
        c = _make_compressor(adaptive_enabled=False)
        status = c.get_adaptive_status()
        assert status["enabled"] is False
        assert status["current_band"] == "normal"
        assert status["in_cooldown"] is False

    def test_enabled_status(self):
        c = _make_compressor(adaptive_enabled=True)
        status = c.get_adaptive_status()
        assert status["enabled"] is True
        assert status["prune_at"] == 0.50
        assert status["compress_at"] == 0.70
        assert status["emergency_at"] == 0.90
        assert status["recovery_target"] == 0.50
        assert status["cooldown_seconds"] == 60.0
        assert status["hysteresis"] == 0.05
        assert "current_band" in status
        assert "in_cooldown" in status
