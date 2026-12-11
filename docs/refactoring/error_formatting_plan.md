# Error Formatting & Diagnostics Extraction Plan (Phase 3.0)

**Date:** 2026-12-11  
**Target Module:** `agent/error_formatting.py`  
**Source Module:** `run_agent.py`  
**Separation of Concerns:** `agent/error_classifier.py` handles retry/failover classification; `agent/error_formatting.py` handles pure error formatting, redaction, usage summaries, and request-debug diagnostic serialization/persistence.

---

## 1. Symbol Inventory

| Symbol (in `run_agent.py`) | Signature | `AIAgent` State Deps | Runtime / External Deps | Side Effects |
|---|---|---|---|---|
| `_summarize_api_error` | `@staticmethod (error: Exception) -> str` | None | None | Pure |
| `_mask_api_key_for_logs` | `(self, key: Optional[str]) -> Optional[str]` | None | None | Pure |
| `_clean_error_message` | `(self, error_msg: str) -> str` | None | None | Pure |
| `_extract_api_error_context` | `@staticmethod (error: Exception) -> Dict[str, Any]` | None | `time.time()` | Pure |
| `_usage_summary_for_api_request_hook` | `(self, response: Any) -> Optional[Dict[str, Any]]` | `self.provider`, `self.api_mode` | `agent.usage_pricing.normalize_usage` | Pure |
| `_dump_api_request_debug` | `(self, api_kwargs, *, reason, error=None) -> Optional[Path]` | `self.client`, `self.session_id`, `self.base_url`, `self.api_mode`, `self.logs_dir`, `self.log_prefix`, `self.verbose_logging` | `self._mask_api_key_for_logs`, `self._vprint`, `env_var_enabled` | Writes JSON file to `logs_dir`; optional stdout print |

---

## 2. Extraction Subphases

- **P3.1 — Pure error formatting:** `summarize_api_error`, `mask_api_key_for_logs`, `clean_error_message`, `extract_api_error_context`.
- **P3.2 — Request diagnostics:** `usage_summary_for_api_request_hook`, `build_api_request_debug_payload`.
- **P3.3 — Debug persistence:** `dump_api_request_debug` (with `mask_api_key_fn`, `vprint_fn`, `env_var_enabled_fn` injection).
- **Compatibility delegates:** All 6 `AIAgent` methods remain with exact signatures and `@staticmethod` bindings.
