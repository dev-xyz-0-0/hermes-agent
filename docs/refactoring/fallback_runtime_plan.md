# Phase 8: Provider Fallback Runtime Plan (`agent/fallback_runtime.py`)

## Ownership & Dependency Analysis
- **Authoritative Owner:** `AIAgent` owns `self._fallback_chain`, `self._fallback_index`, `self._fallback_activated`, `self._primary_runtime`, `self.model`, `self.provider`, `self.base_url`, `self.api_mode`, `self.api_key`, `self.client`, `self._client_kwargs`, `self._anthropic_*`, `self._use_prompt_caching`, and `self.context_compressor`.
- **No Reverse Imports:** `agent/fallback_runtime.py` must not import `run_agent`.
- **Runtime-Injected Dependencies:**
  - `is_direct_openai_url_fn` (`self._is_direct_openai_url`)
  - `create_openai_client_fn` (`self._create_openai_client`)
  - `emit_status_fn` (`self._emit_status`)
  - `resolve_provider_client` (imported at invocation time from `agent.auxiliary_client`)
  - `build_anthropic_client`, `resolve_anthropic_token`, `_is_oauth_token` (imported at invocation time from `agent.anthropic_adapter`)
  - `get_model_context_length` (imported at invocation time from `agent.model_metadata`)

## Extraction Candidates & Classification
| Symbol | Classification | Target | Notes |
|---|---|---|---|
| `_has_pending_fallback` | A. Pure eligibility check | `agent/fallback_runtime.py` (`has_pending_fallback`) | Checks `index < len(chain)`. |
| `_try_activate_fallback` | C. Stateful provider activation | `agent/fallback_runtime.py` (`try_activate_fallback`) | Advances `_fallback_index`, resolves client, updates provider/model/client/compressor state via explicit callbacks/state dict. |
| `_restore_primary_runtime` | D. Provider restoration | `agent/fallback_runtime.py` (`restore_primary_runtime`) | Restores primary runtime snapshot from `_primary_runtime`, rebuilds primary client, restores compressor, resets fallback flags. |
