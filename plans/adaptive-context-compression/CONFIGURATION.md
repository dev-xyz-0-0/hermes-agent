# Configuration — Adaptive Context Compression

## Configuration schema (compression section)

All settings under `compression.` in config.yaml. Adaptive features are opt-in (disabled by default).

```yaml
compression:
  enabled: true
  threshold: 0.50
  target_ratio: 0.20
  protect_last_n: 20
  summary_model: ""
  summary_provider: "auto"
  summary_base_url: null

  # Adaptive utilization bands (opt-in)
  adaptive:
    enabled: false
    prune_at: 0.50
    compress_at: 0.70
    emergency_at: 0.90
    recovery_target: 0.50
    cooldown_seconds: 60
    hysteresis: 0.05

  # Rolling summary / incremental compression (opt-in)
  rolling_summary:
    enabled: false
    max_summary_tokens: 4000
    min_recent_turns: 5
    max_tail_tokens: 16000

  # Tool-output budgeting (opt-in)
  tool_output:
    enabled: false
    default_max_tokens: 2000
    budgets:
      shell: 2000
      source_code: 4000
      rpc: 2000
      web: 3000
      memory: 1500

  # Artifact externalization (opt-in)
  artifacts:
    enabled: false
    retention_days: 7
    max_session_storage_mb: 100

  # Memory context injection (opt-in)
  memory_context:
    enabled: false
    max_injection_tokens: 2000
    deduplicate: true

  # Deterministic recovery (opt-in)
  recovery:
    deterministic_enabled: false
    summary_idle_timeout: 30
    summary_hard_timeout: 90
    total_timeout: 180
    max_summary_fallbacks: 1
```

## Validation

- `prune_at < compress_at < emergency_at` must hold
- All ratios must be in [0, 1]
- `cooldown_seconds` must be >= 0
- Invalid combinations raise configuration errors at load time

## Config version

`_config_version` must be bumped when new required fields are added to DEFAULT_CONFIG.
