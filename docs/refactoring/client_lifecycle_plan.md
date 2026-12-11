# Phase 7: Client Lifecycle Management Plan (`agent/client_lifecycle.py`)

## Ownership & Dependency Analysis
- **Authoritative Owner:** `AIAgent` owns `self.client`, `self._client_kwargs`, `self._openai_client_lock()`, `self.api_key`, `self.base_url`, and `self.provider` / `self.api_mode`.
- **No Reverse Imports:** `agent/client_lifecycle.py` must not import `run_agent`.
- **Runtime-Injected Dependencies:**
  - `replace_client_fn` (`self._replace_primary_openai_client`)
  - `create_client_fn` (`self._create_openai_client`)
  - `close_client_fn` (`self._close_openai_client`)
  - `is_closed_fn` (`self._is_openai_client_closed`)
  - `client_log_context_fn` (`self._client_log_context`)
  - `resolve_codex_creds_fn` / `resolve_nous_creds_fn` (resolved at invocation time from `hermes_cli.auth`)

## Extraction Candidates & Classification
| Symbol | Classification | Target | Notes |
|---|---|---|---|
| `_cleanup_dead_connections` | C. Resource cleanup | `agent/client_lifecycle.py` (`cleanup_dead_connections`) | Probes httpx pool sockets; force-closes dead sockets and calls `replace_client_fn`. |
| `_replace_primary_openai_client` | D. Client replacement | `agent/client_lifecycle.py` (`replace_primary_openai_client`) | Acquires `lock`, builds new client, swaps `set_client_fn(new_client)`, closes `old_client`. |
| `_ensure_primary_openai_client` | D. Client replacement | `agent/client_lifecycle.py` (`ensure_primary_openai_client`) | Checks `client is not None and not is_closed_fn(client)`, else replaces via `replace_client_fn`. |
| `_try_refresh_codex_client_credentials` | E. Credential refresh | `agent/client_lifecycle.py` (`try_refresh_codex_client_credentials`) | Resolves Codex credentials, updates `api_key`/`base_url`/`_client_kwargs`, replaces client. |
| `_try_refresh_nous_client_credentials` | E. Credential refresh | `agent/client_lifecycle.py` (`try_refresh_nous_client_credentials`) | Resolves Nous credentials, updates `api_key`/`base_url`/`_client_kwargs`, replaces client. |
| `_create_openai_client` / `_close_openai_client` / `_is_openai_client_closed` | B/C. Supporting helpers | Remain on `AIAgent` (injected as callables) | Preserves `run_agent.OpenAI` monkeypatching and `AIAgent.__new__` compatibility. |
