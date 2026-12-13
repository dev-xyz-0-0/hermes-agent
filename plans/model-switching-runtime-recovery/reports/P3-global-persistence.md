# P3 Report — Global Model Persistence and Interactive Scope Selection

## Summary

P3 completes global model persistence hardening and adds interactive global scope
selection to the Telegram model picker. All changes are in `gateway/run.py` and
`gateway/platforms/telegram.py`. No changes to `run_agent.py`, context compression,
or Holographic memory.

## P3.1 — Harden Global Model Persistence

### Changes to `_handle_model_command()` persistence block

**File:** `gateway/run.py`, lines ~4313-4329

**Before:**
```python
if persist_global:
    try:
        if config_path.exists():
            with open(config_path, encoding="utf-8") as f:
                cfg = yaml.safe_load(f) or {}
        else:
            cfg = {}
        model_cfg = cfg.setdefault("model", {})
        model_cfg["default"] = result.new_model
        model_cfg["provider"] = result.target_provider
        if result.base_url:
            model_cfg["base_url"] = result.base_url
        from hermes_cli.config import save_config
        save_config(cfg)
    except Exception as e:
        logger.warning("Failed to persist model switch: %s", e)
# Message always showed "Saved to config.yaml" even if save failed
```

**After:**
```python
_global_save_ok = False
if persist_global:
    try:
        cfg = _load_gateway_config()
        model_cfg = cfg.setdefault("model", {})
        model_cfg["default"] = result.new_model
        model_cfg["provider"] = result.target_provider
        if result.base_url:
            model_cfg["base_url"] = result.base_url
        if result.api_mode:
            model_cfg["api_mode"] = result.api_mode
        # Never persist API keys or OAuth tokens into model config.
        from hermes_cli.config import save_config
        save_config(cfg)
        _global_save_ok = True
    except Exception as e:
        logger.warning("Failed to persist model switch: %s", e)
# Message reflects actual save result
if persist_global:
    if _global_save_ok:
        lines.append("Saved to config.yaml (`--global`)")
    else:
        lines.append("⚠️ Failed to save to config.yaml — session-only switch applied.")
else:
    lines.append("_(session only -- add `--global` to persist)_")
```

### Key fixes

| Issue | Before | After |
|-------|--------|-------|
| `api_mode` not persisted | Missing | Persisted alongside model/provider/base_url |
| Raw `open()` for config read | `open(config_path)` | `_load_gateway_config()` (consistent with rest of gateway) |
| Save failure hidden | Always showed "Saved" | Shows "Failed to save — session-only applied" on error |
| API key persistence | Not persisted (implicit) | Never persists API keys (explicitly documented) |

### Rationale

- `api_mode` is a critical provider-specific field. Without persisting it, a global
  switch to a provider with a different `api_mode` (e.g., Codex → `codex_responses`,
  NVIDIA → `chat_completions`) could reuse the wrong mode after restart.
- `_load_gateway_config()` is the standard gateway config loader; using it ensures
  consistency and proper error handling for missing/malformed config files.
- Save failures must be visible to users; the session-only switch still succeeds,
  so the model is switched for the current session even if global persistence fails.

## P3.2 — Interactive Global Scope Selection

### Changes

**File:** `gateway/run.py`, `_on_model_selected()` closure
- Added `is_global: bool = False` parameter (default preserves backward compatibility)
- `_switch_model()` called with `is_global=is_global` instead of hardcoded `False`

**File:** `gateway/platforms/telegram.py`
- New `_build_scope_keyboard()` method — builds scope selection UI:
  - [Use for this session] → `ms:session`
  - [Make global default] → `ms:global`
  - [Cancel] → `mx`
- Modified `mm:` callback handler — after model selection, shows scope dialog
  instead of immediately switching; stores `pending_model_id` and
  `pending_provider_slug` in picker state
- New `ms:` callback handler — executes the pending switch with `is_global`
  based on scope (`session` → `False`, `global` → `True`)

### Scope selection flow

```
User: /model
  → Picker shows providers → User picks provider
  → Picker shows models → User picks model
  → Scope dialog: [Use for this session] [Make global default] [Cancel]
    → User picks "Use for this session" → Switch executes (is_global=False)
    → User picks "Make global default" → Switch executes (is_global=True)
    → User picks "Cancel" → No changes, state cleaned up
```

### Security properties

- Session-only remains the safe default (typed `/model` without `--global`)
- Global changes require explicit user action (button press)
- Cancel (`mx`) leaves session and global configuration unchanged
- Expired/stale callbacks rejected (picker state check + `pending_model_id` check)
- Ordinary chat messages never interpreted as configuration mutations
- Callback authorization: only the chat that opened the picker can interact with it
  (Telegram callbacks originate from the same chat_id)

## P3.3 — Session Lifecycle Verification

### Verified behaviors

| Scenario | Behavior | Verified by |
|----------|----------|-------------|
| Session-only switch → `/new` | Override cleared, global default restored | `test_new_clears_session_override_restores_global` |
| Session-only switch → global config | `save_config` NOT called | `test_session_only_switch_does_not_mutate_global` |
| Global switch → `/new` | New default used | Existing `test_session_model_reset.py` |
| Global config survives restart | Persisted to config.yaml | Existing `test_model_switch_persistence.py` |
| Sessions isolated | Per-session `_session_model_overrides` | Existing tests + T16 |

## P3.4 — Regression Tests

### New test file: `tests/gateway/test_p3_regression.py` (5 tests)

| Test | Scenario | Result |
|------|----------|--------|
| `test_global_persists_api_mode` | api_mode included in persisted config | PASS |
| `test_global_does_not_persist_api_key` | API keys excluded from config | PASS |
| `test_global_persistence_failure_reported` | Failure message on save error | PASS |
| `test_new_clears_session_override_restores_global` | /new clears override | PASS |
| `test_session_only_switch_does_not_mutate_global` | Session-only doesn't call save_config | PASS |

### Combined test results

| Suite | Result |
|-------|--------|
| test_model_switch_runtime_recovery.py | 17/17 PASS |
| test_p3_regression.py | 5/5 PASS |
| test_model_switch_persistence.py | 9/9 PASS |
| test_agent_cache.py | 13/13 PASS |
| test_session_model_reset.py | 3/3 PASS |
| test_empty_model_recovery.py | 9/9 PASS |
| **Combined** | **56/56 PASS** |
| Full gateway suite | 2360 passed, 1 pre-existing (emoji rendering, unrelated) |
| Ruff on changed files | Clean |

## Files Changed

| File | Change Type | Lines Changed |
|------|-------------|---------------|
| `gateway/run.py` | Production | ~30 lines (persistence block + is_global param) |
| `gateway/platforms/telegram.py` | Production | ~40 lines (scope dialog + ms: callbacks + keyboard) |
| `tests/gateway/test_p3_regression.py` | Test | New file, ~230 lines |

## Compatibility Assessment

- **Providers:** All providers supported — persistence stores model, provider,
  base_url, api_mode generically; no provider-specific logic
- **Existing commands:** `/model`, `/model --global`, `/model --provider` unchanged
- **Interactive picker:** Scope selection added; existing callback prefixes
  (mp:, mm:, mg:, mb:, mx:) unchanged; new ms: prefix added
- **Session lifecycle:** `/new` behavior unchanged; overrides cleared on reset
- **No changes to:** `run_agent.py`, context compression, Holographic memory,
  `hermes_cli/runtime_provider.py`, `agent/credential_pool.py`

## Remaining Limitations

- Interactive scope selection is currently implemented only for the Telegram
  adapter. Discord and other platforms with pickers use the typed `/model`
  command path which already supports `--global`.
- Global persistence writes to config.yaml but does not trigger a gateway
  restart; the new default takes effect on the next `/new` or new session.
- No automatic validation that the persisted provider has valid credentials
  at persist time (intentional — avoids paid inference for validation).

## P3 GO / CONDITIONAL GO / NO-GO Assessment: GO

All P3 acceptance criteria met:
- ✅ Global switching persists model, provider, base_url, AND api_mode
- ✅ API keys and OAuth tokens never persisted
- ✅ Save failures reported accurately; session-only switch still succeeds
- ✅ Interactive scope selection requires explicit user action
- ✅ Session-only remains the default
- ✅ Cancel leaves configuration unchanged
- ✅ Stale/expired callbacks rejected safely
- ✅ /new clears session overrides; global survives restart
- ✅ All 5 new P3 tests pass; 56/56 combined gateway model-switch tests pass
- ✅ Ruff clean on changed files
- ✅ No regressions in full gateway suite (2360 passed, 1 pre-existing unrelated failure)

## Ready for P4

Provider credential isolation and recovery (OAuth refresh classification,
fallback isolation, diagnostics enhancement).
