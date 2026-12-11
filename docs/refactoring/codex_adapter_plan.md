# Codex Adapter Extraction Plan (Phase 1.0)

**Date:** 2026-12-10  
**Target Module:** `agent/codex_adapter.py`  
**Source Module:** `run_agent.py`  
**Reference Pattern:** `agent/anthropic_adapter.py` (pure/injected module-level functions, `SimpleNamespace` normalization, zero imports of `run_agent`)

---

## 1. Classification Legend

- **A** — Pure deterministic function (no `self` state, no `run_agent` globals, no patchable dependencies).
- **B** — Function requiring runtime dependency injection (accepts explicit args/callbacks for `self` state, `DEFAULT_AGENT_IDENTITY`, or patchable helpers).
- **C** — Stateful `AIAgent` method (reads/mutates `AIAgent` client/auth/session state directly).
- **D** — Streaming or synchronization-sensitive method (cancellation events, progress callbacks, `_interrupt_requested`, stream retry/fallback loops).

---

## 2. Codex Symbol Inventory & Dependency Analysis

| Symbol (in `run_agent.py`) | Signature | Class | `AIAgent` State Deps | Module Globals / Imports | Patch Targets / Internal Calls | External Callers | Existing Coverage | Mutable State / Side Effects |
|---|---|---|---|---|---|---|---|---|
| `_responses_tools` | `(self, tools: Optional[List[Dict[str, Any]]] = None) -> Optional[List[Dict[str, Any]]]` | **B** | `self.tools` (when `tools is None`) | None | None | None outside `run_agent.py` (`_build_api_kwargs`, `flush_memories`) | Indirect only | Pure (no mutation) |
| `_deterministic_call_id` | `@staticmethod (fn_name: str, arguments: str, index: int = 0) -> str` | **A** | None | `hashlib` | None | None outside `run_agent.py` (`_chat_messages_to_responses_input`, `_normalize_codex_response`, `_build_assistant_message`) | Indirect only | Pure |
| `_split_responses_tool_id` | `@staticmethod (raw_id: Any) -> tuple[Optional[str], Optional[str]]` | **A** | None | None | None | None outside `run_agent.py` (`_chat_messages_to_responses_input`, `_normalize_codex_response`, `_build_assistant_message`) | Indirect only | Pure |
| `_derive_responses_function_call_id` | `(self, call_id: str, response_item_id: Optional[str] = None) -> str` | **A** | None (`self` unused) | `re`, `uuid`, `hashlib` | None | None outside `run_agent.py` (`_normalize_codex_response`, `_build_assistant_message`) | Indirect only | Pure (except `uuid.uuid4()` fallback when both inputs empty) |
| `_chat_messages_to_responses_input` | `(self, messages: List[Dict[str, Any]]) -> List[Dict[str, Any]]` | **B** | None (`self` only used for helper calls) | `json` | `self._split_responses_tool_id`, `self._deterministic_call_id` | Tests (`test_run_agent_codex_responses.py`) | Direct + E2E | Pure |
| `_preflight_codex_input_items` | `(self, raw_items: Any) -> List[Dict[str, Any]]` | **A** | None (`self` unused) | `json` | None | Indirect via `_preflight_codex_api_kwargs` | Indirect | Pure (raises `ValueError` on malformed input) |
| `_preflight_codex_api_kwargs` | `(self, api_kwargs: Any, *, allow_stream: bool = False) -> Dict[str, Any]` | **B** | None (`self` only used for `_preflight_codex_input_items`) | `DEFAULT_AGENT_IDENTITY` | `self._preflight_codex_input_items` | Tests (`test_run_agent_codex_responses.py`) | Direct | Pure (raises `ValueError` on malformed input) |
| `_extract_responses_message_text` | `(self, item: Any) -> str` | **A** | None (`self` unused) | None | None | None outside `run_agent.py` (`_normalize_codex_response`) | Indirect | Pure |
| `_extract_responses_reasoning_text` | `(self, item: Any) -> str` | **A** | None (`self` unused) | None | None | None outside `run_agent.py` (`_normalize_codex_response`) | Indirect | Pure |
| `_normalize_codex_response` | `(self, response: Any) -> tuple[Any, str]` | **B** | None (`self` only used for helper calls) | `json`, `logger`, `SimpleNamespace` | `_extract_responses_message_text`, `_extract_responses_reasoning_text`, `_split_responses_tool_id`, `_deterministic_call_id`, `_derive_responses_function_call_id` | Tests (`test_run_agent_codex_responses.py`) | Direct + E2E | Mutates `response.output` when synthesizing from `output_text` |
| `_is_codex_none_output_parser_error` | `@staticmethod (exc: Exception) -> bool` | **A** | None | None | None | None outside `run_agent.py` (`_run_codex_stream`) | Indirect | Pure |
| `_backfill_codex_stream_response` | `(self, response: Any, collected_output_items: list, collected_text_parts: list, *, has_tool_calls: bool, source: str) -> Any` | **B** | `self._client_log_context()` | `logger`, `SimpleNamespace` | `self._client_log_context` | None outside `run_agent.py` (`_run_codex_stream`, `_run_codex_create_stream_fallback`) | Indirect | Mutates `response.output` / `response.output_text` |
| `_run_codex_stream` | `(self, api_kwargs: dict, client: Any = None, on_first_delta: callable = None, *, cancelled=None, progress=None, on_text=None, recovery=False)` | **D** | `self._interrupt_requested`, `self._reasoning_deltas_fired`, `self._codex_streamed_text_parts` | `httpx`, `logger`, `SimpleNamespace` | `_ensure_primary_openai_client`, `_fire_stream_delta`, `_fire_reasoning_delta`, `_client_log_context`, `_is_codex_none_output_parser_error`, `_backfill_codex_stream_response`, `_run_codex_create_stream_fallback` | Tests (`test_run_agent_codex_responses.py`) | Direct + E2E | Mutates `_reasoning_deltas_fired`, `_codex_streamed_text_parts`, invokes stream callbacks |
| `_run_codex_create_stream_fallback` | `(self, api_kwargs: dict, client: Any = None, *, cancelled=None, progress=None)` | **D** | None directly | None | `_ensure_primary_openai_client`, `_preflight_codex_api_kwargs`, `_backfill_codex_stream_response` | Tests (`test_run_agent_codex_responses.py`) | Direct | Calls `client.responses.create(stream=True)` and closes stream |
| `_looks_like_codex_intermediate_ack` | `(self, user_message: str, assistant_content: str, messages: List[Dict[str, Any]]) -> bool` | **B** | None (`self` only used for `_strip_think_blocks`) | `re` | `self._strip_think_blocks` | `run_conversation` | E2E (`test_run_agent_codex_responses.py`) | Pure |
| `_try_refresh_codex_client_credentials` | `(self, *, force: bool = True) -> bool` | **C** | `self.api_mode`, `self.provider`, `self.api_key`, `self.base_url`, `self._client_kwargs` | `hermes_cli.auth.resolve_codex_runtime_credentials`, `logger` | `self._replace_primary_openai_client` | Tests (`test_run_agent_codex_responses.py`) | Direct + E2E | Refreshes auth credentials and rebuilds OpenAI client |

**Provider-specific assumptions:**
- Codex Responses API expects `type: "function"` tools with `strict: False`, `store: False`, `function_call` / `function_call_output` input items, `fc_`-prefixed `response_item_id`, `call_`-prefixed `call_id`, and `encrypted_content` reasoning replay items.
- Copilot Responses (`api_mode == "codex_responses"` with non-Codex provider) shares tool/input conversion and normalization, while omitting OpenAI-only fields in `_build_api_kwargs`.

---

## 3. `agent/codex_adapter.py` Design & Compatibility Strategy

- **No reverse imports:** `agent/codex_adapter.py` must never import `run_agent`.
- **Direct pure exports (Phase 1.1+):**
  - `responses_tools(tools: Optional[List[Dict[str, Any]]]) -> Optional[List[Dict[str, Any]]]`
  - `deterministic_call_id(fn_name: str, arguments: str, index: int = 0) -> str`
  - `split_responses_tool_id(raw_id: Any) -> tuple[Optional[str], Optional[str]]`
  - `derive_responses_function_call_id(call_id: str, response_item_id: Optional[str] = None) -> str`
- **Compatibility delegates on `AIAgent`:**
  - Every `AIAgent._*` method remains defined on `AIAgent` with its exact original signature, `staticmethod` status (where applicable), and behavior, delegating to `agent.codex_adapter.*`.
  - When `AIAgent` methods pass patchable helpers (e.g., in Phase 1.2+ for `_chat_messages_to_responses_input` or `_normalize_codex_response`), they pass `self._split_responses_tool_id`, `self._deterministic_call_id`, etc. so `monkeypatch.setattr(agent, ...)` or `monkeypatch.setattr(AIAgent, ...)` continues to intercept calls at invocation time.

---

## 4. Incremental Extraction Status (Phase 1 Complete)

- **Phase 1.1 (Tool Conversion & Call Identity — DONE):** Extracted `responses_tools`, `deterministic_call_id`, `split_responses_tool_id`, `derive_responses_function_call_id`.
- **Phase 1.2 (Response Extraction, Message Conversion & Normalization — DONE):** Extracted `extract_responses_message_text`, `extract_responses_reasoning_text`, `chat_messages_to_responses_input`, `_build_codex_tool_call`, `normalize_codex_response` (with runtime dispatch injection for polymorphic/monkeypatched helpers).
- **Phase 1.3 (Request Preflight — DONE):** Extracted `preflight_codex_input_items`, `preflight_codex_api_kwargs`.
- **Phase 1.4 (Streaming & Fallback — DONE):** Extracted `is_codex_none_output_parser_error`, `backfill_codex_stream_response`, `run_codex_stream`, `run_codex_create_stream_fallback`.
- **Remaining in `run_agent.py` (by design):**
  - `_try_refresh_codex_client_credentials` — tightly coupled to `AIAgent` client lifecycle (`self.api_key`, `self.base_url`, `self._client_kwargs`, `self._replace_primary_openai_client`).
  - `_looks_like_codex_intermediate_ack` — small heuristic in `run_conversation` calling `self._strip_think_blocks`.
  - `_codex_incomplete_retries` / `_codex_stream_options` / `_codex_streamed_text_parts` — `AIAgent` per-turn/stream state.
