"""Characterization tests for error formatting and request diagnostics (Phase 3.0)."""

import json
from types import SimpleNamespace

from run_agent import AIAgent


def _make_bare_agent(tmp_path=None):
    agent = AIAgent.__new__(AIAgent)
    agent.provider = "openrouter"
    agent.api_mode = "chat_completions"
    agent.base_url = "https://openrouter.ai/api/v1"
    agent.session_id = "sess_test"
    agent.log_prefix = ""
    agent.verbose_logging = False
    agent.client = SimpleNamespace(api_key="sk-or-v1-1234567890abcdef")
    agent.logs_dir = tmp_path
    agent._vprint = lambda *a, **kw: None
    return agent


class TestErrorFormattingCharacterization:
    def test_summarize_api_error_cloudflare_json_and_fallback(self):
        html_err = RuntimeError(
            "<!DOCTYPE html><html><head><title>502 Bad Gateway</title></head>"
            "Cloudflare Ray ID: <strong>abc123</strong></html>"
        )
        html_err.status_code = 502
        assert AIAgent._summarize_api_error(html_err) == "HTTP 502 — 502 Bad Gateway — Ray abc123"

        json_err = RuntimeError("raw")
        json_err.status_code = 429
        json_err.body = {"error": {"message": "Rate limit exceeded"}}
        assert AIAgent._summarize_api_error(json_err) == "HTTP 429: Rate limit exceeded"

        plain_err = RuntimeError("plain failure")
        assert AIAgent._summarize_api_error(plain_err) == "plain failure"

    def test_mask_api_key_and_clean_error_message_redaction(self):
        agent = _make_bare_agent()
        assert agent._mask_api_key_for_logs(None) is None
        assert agent._mask_api_key_for_logs("shortkey") == "***"
        assert agent._mask_api_key_for_logs("sk-ant-1234567890abcd") == "sk-ant-1...abcd"

        assert agent._clean_error_message("") == "Unknown error"
        assert agent._clean_error_message("<html>oops</html>") == "Service temporarily unavailable (HTML error page returned)"
        redacted = agent._clean_error_message(
            "Failed with sk-1234567890abcdef and Bearer tok_1234567890 at https://u:secret@ex.com?api_key=abc123"
        )
        assert "1234567890abcdef" not in redacted
        assert "tok_1234567890" not in redacted
        assert "secret" not in redacted
        assert "abc123" not in redacted

    def test_extract_api_error_context_body_and_headers(self):
        err = RuntimeError("rate limited")
        err.body = {"error": {"code": "rate_limit", "message": "Try again", "reset_at": 1700000000}}
        ctx = AIAgent._extract_api_error_context(err)
        assert ctx == {"reason": "rate_limit", "message": "Try again", "reset_at": 1700000000}


class TestRequestDiagnosticsCharacterization:
    def test_usage_summary_for_api_request_hook(self):
        agent = _make_bare_agent()
        assert agent._usage_summary_for_api_request_hook(None) is None
        assert agent._usage_summary_for_api_request_hook(SimpleNamespace(usage=None)) is None

        resp = SimpleNamespace(usage=SimpleNamespace(prompt_tokens=10, completion_tokens=5, total_tokens=15))
        summary = agent._usage_summary_for_api_request_hook(resp)
        assert summary is not None
        assert summary["prompt_tokens"] == 10
        assert summary["total_tokens"] == 15
        assert "raw_usage" not in summary

    def test_dump_api_request_debug_redacts_key_and_writes_file(self, tmp_path):
        agent = _make_bare_agent(tmp_path=tmp_path)
        err = RuntimeError("bad request")
        err.status_code = 400
        dump_path = agent._dump_api_request_debug(
            {"model": "gpt-4o", "timeout": 30, "extra": None},
            reason="http_400",
            error=err,
        )
        assert dump_path is not None and dump_path.exists()
        payload = json.loads(dump_path.read_text(encoding="utf-8"))
        assert payload["reason"] == "http_400"
        assert payload["request"]["headers"]["Authorization"] == "Bearer sk-or-v1...cdef"
        assert "timeout" not in payload["request"]["body"]
        assert "extra" not in payload["request"]["body"]
        assert payload["error"]["status_code"] == 400
