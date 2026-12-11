# Anthropic Vision & Content Preprocessing Extraction Plan (Phase 2.0)

**Date:** 2026-12-11  
**Target Module:** `agent/anthropic_adapter.py`  
**Source Module:** `run_agent.py`

---

## 1. Symbol Inventory & Dependency Analysis

| Symbol (in `run_agent.py`) | Signature | `AIAgent` State Deps | Internal / Runtime Calls | Side Effects / Ownership |
|---|---|---|---|---|
| `_content_has_image_parts` | `@staticmethod (content: Any) -> bool` | None | None | Pure |
| `_materialize_data_url_for_vision` | `@staticmethod (image_url: str) -> tuple[str, Optional[Path]]` | None | `tempfile.NamedTemporaryFile`, `base64.b64decode` | Creates temp file with `delete=False`; caller owns `unlink()` |
| `_describe_image_for_anthropic_fallback` | `(self, image_url: str, role: str) -> str` | `self._anthropic_image_fallback_cache` | `self._materialize_data_url_for_vision`, `tools.vision_tools.vision_analyze_tool`, `asyncio.run` | Caches result in `cache` dict; unlinks temp file in `finally:` |
| `_preprocess_anthropic_content` | `(self, content: Any, role: str) -> Any` | None | `self._content_has_image_parts`, `self._describe_image_for_anthropic_fallback` | Pure (returns original `content` if no image parts) |
| `_prepare_anthropic_messages_for_api` | `(self, api_messages: list) -> list` | None | `self._content_has_image_parts`, `self._preprocess_anthropic_content`, `copy.deepcopy` | Returns `api_messages` unchanged if no images; otherwise deep-copies |
| `_anthropic_preserve_dots` | `(self) -> bool` | `self.provider`, `self.base_url` | None | Pure |

---

## 2. Extraction Strategy

- **No reverse imports:** `agent/anthropic_adapter.py` must never import `run_agent`.
- **Extracted functions in `agent/anthropic_adapter.py`:**
  - `content_has_image_parts(content: Any) -> bool`
  - `materialize_data_url_for_vision(image_url: str) -> tuple[str, Optional[Path]]`
  - `describe_image_for_anthropic_fallback(image_url: str, role: str, *, cache: Optional[Dict[str, str]] = None, materialize_fn: Optional[Callable[[str], tuple[str, Optional[Path]]]] = None) -> str`
  - `preprocess_anthropic_content(content: Any, role: str, *, has_image_parts_fn: Optional[Callable[[Any], bool]] = None, describe_image_fn: Optional[Callable[[str, str], str]] = None) -> Any`
  - `prepare_anthropic_messages_for_api(api_messages: list, *, has_image_parts_fn: Optional[Callable[[Any], bool]] = None, preprocess_content_fn: Optional[Callable[[Any, str], Any]] = None) -> list`
  - `anthropic_preserve_dots(provider: Optional[str] = None, base_url: Optional[str] = None) -> bool`
- **Compatibility delegates on `AIAgent`:**
  - All 6 methods remain on `AIAgent` with exact signatures and `@staticmethod` bindings, passing `self._*` callables so subclass overrides and `monkeypatch` interception continue to work at invocation time.
