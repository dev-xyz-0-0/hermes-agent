from dataclasses import FrozenInstanceError
from types import SimpleNamespace

import pytest

from agent.context_diagnostics import (
    calculate_context_pressure,
    render_context_diagnosis,
    snapshot_agent_context,
)


def _agent(**compressor_overrides):
    values = {
        "context_length": 200_000,
        "threshold_tokens": 100_000,
        "threshold_percent": 0.5,
        "last_prompt_tokens": 97_000,
        "last_prompt_tokens_source": "provider_usage",
        "last_prompt_tokens_observed_at": 1234.5,
        "compression_count": 2,
        "effective_threshold_tokens": None,
        "provider_preflight_cap": None,
        "compression_trigger_source": None,
        "pre_compression_tokens": None,
        "post_compression_tokens": None,
        "request_budget_valid": None,
        "last_compaction_outcome": "unavailable",
    }
    values.update(compressor_overrides)
    return SimpleNamespace(
        model="provider/model",
        session_id="session-a",
        context_compressor=SimpleNamespace(**values),
        _cached_system_prompt="system prompt",
        tools=[{"type": "function", "function": {"name": "read_file"}}],
    )


def test_pressure_known_example():
    pressure = calculate_context_pressure(97_000, 200_000, 100_000)
    assert pressure.window_percent == 48.5
    assert pressure.compaction_percent == 97.0
    assert pressure.remaining_tokens == 3_000
    assert pressure.over_threshold is False


def test_pressure_above_threshold_is_not_clamped():
    pressure = calculate_context_pressure(125_000, 200_000, 100_000)
    assert pressure.window_percent == 62.5
    assert pressure.compaction_percent == 125.0
    assert pressure.remaining_tokens == 0
    assert pressure.over_threshold is True


@pytest.mark.parametrize(
    ("used", "window", "threshold"),
    [(None, 100, 50), (-1, 100, 50), (10, None, 50), (10, 0, 50), (10, 100, 0)],
)
def test_pressure_invalid_inputs_are_unknown(used, window, threshold):
    pressure = calculate_context_pressure(used, window, threshold)
    assert pressure.window_percent is None
    assert pressure.compaction_percent is None
    assert pressure.remaining_tokens is None
    assert pressure.over_threshold is None


def test_provider_measurement_wins_and_is_session_scoped():
    snapshot = snapshot_agent_context(_agent(), messages=[{"role": "user", "content": "x" * 1000}])
    assert snapshot.measurement.used_tokens == 97_000
    assert snapshot.measurement.provenance == "provider_usage"
    assert snapshot.measurement.observed_at == 1234.5
    assert snapshot.measurement.session_key == "session-a"
    assert snapshot.measurement.model_key == "provider/model"


def test_post_compaction_estimate_keeps_estimate_provenance():
    snapshot = snapshot_agent_context(_agent(last_prompt_tokens=30_000, last_prompt_tokens_source="local_estimate"))
    assert snapshot.measurement.used_tokens == 30_000
    assert snapshot.measurement.provenance == "local_estimate"


def test_missing_measurement_falls_back_to_full_request_estimate():
    agent = _agent(
        last_prompt_tokens=0,
        last_prompt_tokens_source="unavailable",
        last_prompt_tokens_observed_at=None,
    )
    messages = [{"role": "user", "content": "x" * 400}]
    snapshot = snapshot_agent_context(agent, messages=messages)
    assert snapshot.measurement.used_tokens > 100
    assert snapshot.measurement.provenance == "local_estimate"
    assert snapshot.measurement.observed_at is None


def test_missing_measurement_without_messages_is_unavailable_not_zero():
    snapshot = snapshot_agent_context(_agent(last_prompt_tokens=0, last_prompt_tokens_source="unavailable"))
    assert snapshot.measurement.used_tokens is None
    assert snapshot.measurement.provenance == "unavailable"
    assert snapshot.pressure.window_percent is None


def test_snapshot_does_not_use_cumulative_session_usage():
    agent = _agent(last_prompt_tokens=0, last_prompt_tokens_source="unavailable")
    agent.session_prompt_tokens = 999_999
    snapshot = snapshot_agent_context(agent)
    assert snapshot.measurement.used_tokens is None


def test_snapshot_is_immutable_and_has_no_side_effects():
    agent = _agent()
    before = dict(vars(agent.context_compressor))
    snapshot = snapshot_agent_context(agent)
    assert vars(agent.context_compressor) == before
    with pytest.raises(FrozenInstanceError):
        snapshot.compression_count = 9


def test_distinct_agents_do_not_share_session_identity():
    first = _agent()
    second = _agent(last_prompt_tokens=12_000)
    second.session_id = "session-b"
    assert snapshot_agent_context(first).measurement.session_key == "session-a"
    assert snapshot_agent_context(second).measurement.session_key == "session-b"


# ── New request-local compression diagnostic fields ─────────────────────────


def test_snapshot_includes_request_local_diagnostic_fields():
    agent = _agent(
        effective_threshold_tokens=120000,
        provider_preflight_cap=120000,
        compression_trigger_source="grok_preflight",
        pre_compression_tokens=150000,
        post_compression_tokens=95000,
        request_budget_valid=True,
        last_compaction_outcome="compacted",
    )
    snapshot = snapshot_agent_context(agent)
    assert snapshot.effective_threshold_tokens == 120000
    assert snapshot.provider_preflight_cap == 120000
    assert snapshot.compression_trigger_source == "grok_preflight"
    assert snapshot.pre_compression_tokens == 150000
    assert snapshot.post_compression_tokens == 95000
    assert snapshot.request_budget_valid is True
    assert snapshot.last_compaction_outcome == "compacted"


def test_snapshot_unavailable_when_no_compression_observed():
    """New fields default to unavailable when no compression has been attempted."""
    snapshot = snapshot_agent_context(_agent())
    assert snapshot.effective_threshold_tokens is None
    assert snapshot.provider_preflight_cap is None
    assert snapshot.compression_trigger_source is None
    assert snapshot.pre_compression_tokens is None
    assert snapshot.post_compression_tokens is None
    assert snapshot.request_budget_valid is None
    assert snapshot.last_compaction_outcome == "unavailable"


def test_snapshot_immutable_new_fields():
    agent = _agent(
        effective_threshold_tokens=120000,
        last_compaction_outcome="compacted",
    )
    snapshot = snapshot_agent_context(agent)
    with pytest.raises(FrozenInstanceError):
        snapshot.effective_threshold_tokens = 99999
    with pytest.raises(FrozenInstanceError):
        snapshot.post_compression_tokens = 1


def test_render_includes_new_diagnostic_lines():
    agent = _agent(
        effective_threshold_tokens=120000,
        provider_preflight_cap=120000,
        compression_trigger_source="grok_preflight",
        pre_compression_tokens=150000,
        post_compression_tokens=95000,
        request_budget_valid=True,
        last_compaction_outcome="compacted",
    )
    output = render_context_diagnosis(agent, messages=[{"role": "user", "content": "hello"}])
    assert "Effective threshold: 120,000" in output
    assert "Provider preflight cap: 120,000" in output
    assert "Compression trigger: grok_preflight" in output
    assert "Pre-compression tokens: 150,000" in output
    assert "Post-compression tokens: 95,000" in output
    assert "Request budget valid: yes" in output
    assert "Last compaction outcome: compacted" in output


def test_render_unavailable_fields_show_unavailable():
    agent = _agent()
    output = render_context_diagnosis(agent, messages=[{"role": "user", "content": "hello"}])
    assert "Effective threshold: unavailable" in output
    assert "Provider preflight cap: unavailable" in output
    assert "Compression trigger: unavailable" in output
    assert "Pre-compression tokens: unavailable" in output
    assert "Post-compression tokens: unavailable" in output
    assert "Request budget valid: unavailable" in output


def test_render_request_budget_valid_false():
    agent = _agent(request_budget_valid=False)
    output = render_context_diagnosis(agent, messages=[{"role": "user", "content": "hello"}])
    assert "Request budget valid: no" in output


def test_stale_compressor_attrs_do_not_leak_across_snapshots():
    """Previous compression diagnostics must not appear as current-session data."""
    agent = _agent(
        effective_threshold_tokens=120000,
        provider_preflight_cap=120000,
        compression_trigger_source="grok_preflight",
        pre_compression_tokens=150000,
        post_compression_tokens=95000,
        request_budget_valid=True,
        last_compaction_outcome="compacted",
    )
    # First snapshot captures the stale request-local state
    first = snapshot_agent_context(agent)
    assert first.effective_threshold_tokens == 120000
    assert first.last_compaction_outcome == "compacted"

    # Second agent with no compression observed — must show unavailable
    fresh = _agent()
    second = snapshot_agent_context(fresh)
    assert second.effective_threshold_tokens is None
    assert second.provider_preflight_cap is None
    assert second.compression_trigger_source is None
    assert second.pre_compression_tokens is None
    assert second.post_compression_tokens is None
    assert second.request_budget_valid is None
    assert second.last_compaction_outcome == "unavailable"
