"""Characterization tests for Anthropic vision & content preprocessing (Phase 2.0)."""

import base64
import json
from unittest.mock import patch

from run_agent import AIAgent


def _make_bare_agent(provider="", base_url=""):
    agent = AIAgent.__new__(AIAgent)
    agent.provider = provider
    agent.base_url = base_url
    agent._anthropic_image_fallback_cache = {}
    return agent


class TestContentHasImagePartsCharacterization:
    def test_detects_image_url_and_input_image(self):
        assert AIAgent._content_has_image_parts("plain text") is False
        assert AIAgent._content_has_image_parts([]) is False
        assert AIAgent._content_has_image_parts([{"type": "text", "text": "hi"}]) is False
        assert AIAgent._content_has_image_parts([{"type": "image_url", "image_url": {"url": "x"}}]) is True
        assert AIAgent._content_has_image_parts([{"type": "input_image", "image_url": "x"}]) is True


class TestMaterializeDataUrlCharacterization:
    def test_materializes_png_and_defaults_unknown_to_jpg(self):
        payload = base64.b64encode(b"fake-img-bytes").decode("ascii")
        url_png = f"data:image/png;base64,{payload}"
        path_str, path = AIAgent._materialize_data_url_for_vision(url_png)
        try:
            assert path is not None and path.exists()
            assert path_str == str(path)
            assert path.suffix == ".png"
            assert path.read_bytes() == b"fake-img-bytes"
        finally:
            if path and path.exists():
                path.unlink()

        url_other = f"data:application/octet-stream;base64,{payload}"
        _, path2 = AIAgent._materialize_data_url_for_vision(url_other)
        try:
            assert path2 is not None and path2.suffix == ".jpg"
        finally:
            if path2 and path2.exists():
                path2.unlink()


class TestDescribeImageForAnthropicFallbackCharacterization:
    def test_data_url_materialized_analyzed_cached_and_cleaned_up(self):
        agent = _make_bare_agent()
        payload = base64.b64encode(b"img").decode("ascii")
        data_url = f"data:image/webp;base64,{payload}"
        seen_paths = []

        async def fake_vision(image_url, user_prompt):
            seen_paths.append(image_url)
            return json.dumps({"analysis": "A blue square"})

        with patch("tools.vision_tools.vision_analyze_tool", side_effect=fake_vision):
            note1 = agent._describe_image_for_anthropic_fallback(data_url, "user")
            note2 = agent._describe_image_for_anthropic_fallback(data_url, "user")

        assert note1 == note2
        assert "[The user attached an image. Here's what it contains:\nA blue square]" in note1
        assert "vision_analyze with image_url:" not in note1
        assert len(seen_paths) == 1
        # Temp file was cleaned up
        from pathlib import Path
        assert not Path(seen_paths[0]).exists()

    def test_vision_failure_returns_fallback_note_and_cleans_up(self):
        agent = _make_bare_agent()
        payload = base64.b64encode(b"img").decode("ascii")
        data_url = f"data:image/png;base64,{payload}"

        async def boom(**kwargs):
            raise RuntimeError("vision down")

        with patch("tools.vision_tools.vision_analyze_tool", side_effect=boom):
            note = agent._describe_image_for_anthropic_fallback(data_url, "tool")

        assert "[The tool result attached an image. Here's what it contains:\nImage analysis failed: vision down]" == note


class TestPreprocessAndPrepareAnthropicMessagesCharacterization:
    def test_text_only_messages_returned_without_copy(self):
        agent = _make_bare_agent()
        msgs = [{"role": "user", "content": "hello"}]
        assert agent._prepare_anthropic_messages_for_api(msgs) is msgs

    def test_multimodal_messages_deep_copied_and_preprocessed(self, monkeypatch):
        agent = _make_bare_agent()
        monkeypatch.setattr(agent, "_describe_image_for_anthropic_fallback", lambda url, role: f"[desc:{role}:{url}]")

        orig = [
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": "look"},
                    {"type": "image_url", "image_url": {"url": "https://ex.com/a.png"}},
                    {"type": "input_image", "image_url": ""},
                ],
            }
        ]
        prepared = agent._prepare_anthropic_messages_for_api(orig)
        assert prepared is not orig
        assert isinstance(orig[0]["content"], list)
        assert prepared[0]["content"] == (
            "[desc:user:https://ex.com/a.png]\n\n"
            "[An image was attached but no image source was available.]\n\n"
            "look"
        )


class TestAnthropicPreserveDotsCharacterization:
    def test_provider_and_base_url_matching(self):
        assert _make_bare_agent(provider="Alibaba")._anthropic_preserve_dots() is True
        assert _make_bare_agent(provider="opencode-go")._anthropic_preserve_dots() is True
        assert _make_bare_agent(base_url="https://dashscope.aliyuncs.com/v1")._anthropic_preserve_dots() is True
        assert _make_bare_agent(base_url="https://opencode.ai/zen/go")._anthropic_preserve_dots() is True
        assert _make_bare_agent(provider="anthropic", base_url="https://api.anthropic.com")._anthropic_preserve_dots() is False
