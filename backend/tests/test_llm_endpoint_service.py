"""LLM 端点协议适配：Base URL + API 格式 → 真实端点，以及三协议的请求/响应。

这些用例钉住页面依赖的行为：用户只填 Base URL 时也能命中供应商真实端点，
旧版「完整端点」写法保持可用；响应解析区分三协议并能识别截断。
"""

import unittest

from app.clients.llm_client import LLMClient
from app.core.config import Settings
from app.services.llm_endpoint_service import (
    LLMEndpoint,
    auth_headers,
    build_endpoint,
    build_request,
    models_endpoint,
    normalize_format,
    parse_response,
)


class EndpointBuildingTest(unittest.TestCase):
    def test_base_url_gets_api_root_and_tail(self):
        self.assertEqual(
            build_endpoint(LLMEndpoint(base_url="http://192.168.3.77:13000", api_format="openai")),
            "http://192.168.3.77:13000/v1/chat/completions",
        )
        self.assertEqual(
            build_endpoint(LLMEndpoint(base_url="http://192.168.3.77:13000/v1", api_format="openai")),
            "http://192.168.3.77:13000/v1/chat/completions",
        )
        self.assertEqual(
            build_endpoint(LLMEndpoint(base_url="https://api.anthropic.com", api_format="anthropic")),
            "https://api.anthropic.com/v1/messages",
        )
        self.assertEqual(
            build_endpoint(LLMEndpoint(base_url="https://api.openai.com/v1/", api_format="responses")),
            "https://api.openai.com/v1/responses",
        )

    def test_non_v1_version_root_is_respected(self):
        # API 根自带版本段（Ark coding plan / 智谱 v4 / DashScope 兼容模式）时不再插入 /v1
        self.assertEqual(
            build_endpoint(LLMEndpoint(base_url="https://ark.cn-beijing.volces.com/api/coding/v3", api_format="openai")),
            "https://ark.cn-beijing.volces.com/api/coding/v3/chat/completions",
        )
        self.assertEqual(
            build_endpoint(LLMEndpoint(base_url="https://open.bigmodel.cn/api/paas/v4", api_format="openai")),
            "https://open.bigmodel.cn/api/paas/v4/chat/completions",
        )
        self.assertEqual(
            build_endpoint(LLMEndpoint(base_url="https://dashscope.aliyuncs.com/compatible-mode/v1", api_format="openai")),
            "https://dashscope.aliyuncs.com/compatible-mode/v1/chat/completions",
        )

    def test_legacy_full_endpoint_is_left_intact(self):
        for url in (
            "https://ark.cn-beijing.volces.com/api/coding/v3/chat/completions",
            "https://api.deepseek.com/chat/completions",
        ):
            self.assertEqual(build_endpoint(LLMEndpoint(base_url=url, api_format="openai")), url)

    def test_empty_base_url_rejected(self):
        with self.assertRaises(ValueError):
            build_endpoint(LLMEndpoint(base_url="", api_format="openai"))

    def test_models_endpoint_uses_same_root(self):
        self.assertEqual(
            models_endpoint(LLMEndpoint(base_url="http://host:13000", api_format="openai")),
            "http://host:13000/v1/models",
        )

    def test_unknown_format_falls_back_to_default(self):
        self.assertEqual(normalize_format("nope"), "openai")
        self.assertEqual(normalize_format(None), "openai")
        self.assertEqual(normalize_format(" Anthropic "), "anthropic")


class AuthHeaderTest(unittest.TestCase):
    def test_openai_uses_bearer(self):
        headers = auth_headers(LLMEndpoint(base_url="http://h", api_key="sk-x", api_format="openai"))
        self.assertEqual(headers["Authorization"], "Bearer sk-x")

    def test_anthropic_uses_x_api_key(self):
        headers = auth_headers(LLMEndpoint(base_url="https://api.anthropic.com", api_key="sk-y", api_format="anthropic"))
        self.assertEqual(headers["x-api-key"], "sk-y")
        self.assertIn("anthropic-version", headers)
        self.assertNotIn("Authorization", headers)

    def test_blank_key_sends_no_auth(self):
        headers = auth_headers(LLMEndpoint(base_url="http://h", api_key="", api_format="openai"))
        self.assertNotIn("Authorization", headers)


class ClientConfigTest(unittest.TestCase):
    def test_api_url_reports_missing_base_url(self):
        with self.assertRaises(ValueError):
            LLMClient(Settings(llm_api_url=None), None).api_url()

    def test_api_url_builds_from_base_url(self):
        client = LLMClient(
            Settings(llm_api_url="http://host:13000", llm_api_format="openai", llm_api_key="sk-e"),
            None,
        )
        self.assertEqual(client.api_url(), "http://host:13000/v1/chat/completions")

    def test_sys_config_overrides_env(self):
        class SysConfig:
            def get_config(self, key, default=""):
                return {"llm_api_url": "http://page-host:9", "llm_api_key": "sk-page"}.get(key, default)

        client = LLMClient(Settings(llm_api_url="http://env-host", llm_api_format="openai"), SysConfig())
        endpoint = client.endpoint()
        self.assertEqual(endpoint.base_url, "http://page-host:9")
        self.assertEqual(endpoint.api_key, "sk-page")
        self.assertEqual(client.api_url(), "http://page-host:9/v1/chat/completions")


class ProtocolAdapterTest(unittest.TestCase):
    def test_openai_request_uses_bearer_and_response_format(self):
        url, headers, payload = build_request(
            LLMEndpoint(base_url="http://host:13000", api_key="sk-x", api_format="openai"),
            "m", [{"role": "user", "content": "u"}], 0.2, 100, json_mode=True,
        )
        self.assertEqual(url, "http://host:13000/v1/chat/completions")
        self.assertEqual(headers["Authorization"], "Bearer sk-x")
        self.assertEqual(payload["response_format"], {"type": "json_object"})
        self.assertEqual(payload["max_tokens"], 100)

    def test_anthropic_request_splits_system_and_clamps_temperature(self):
        url, headers, payload = build_request(
            LLMEndpoint(base_url="https://api.anthropic.com", api_key="sk-y", api_format="anthropic"),
            "claude",
            [{"role": "system", "content": "sys"}, {"role": "user", "content": "u"}],
            1.8, 100,
        )
        self.assertEqual(url, "https://api.anthropic.com/v1/messages")
        self.assertEqual(headers["x-api-key"], "sk-y")
        self.assertEqual(payload["system"], "sys")
        self.assertEqual([m["role"] for m in payload["messages"]], ["user"])
        self.assertEqual(payload["temperature"], 1.0)

    def test_responses_request_maps_system_to_instructions(self):
        url, _, payload = build_request(
            LLMEndpoint(base_url="https://api.openai.com/v1", api_format="responses"),
            "gpt-5",
            [{"role": "system", "content": "sys"}, {"role": "user", "content": "u"}],
            0.1, 50,
        )
        self.assertEqual(url, "https://api.openai.com/v1/responses")
        self.assertEqual(payload["instructions"], "sys")
        self.assertEqual(payload["max_output_tokens"], 50)
        self.assertEqual([m["role"] for m in payload["input"]], ["user"])

    def test_parse_openai_choice(self):
        r = parse_response("openai", {
            "model": "deepseek-flash",
            "choices": [{"finish_reason": "stop", "message": {"content": "hi"}}],
            "usage": {"total_tokens": 7},
        })
        self.assertEqual((r.content, r.finish, r.total_tokens), ("hi", "stop", 7))

    def test_parse_anthropic_blocks_and_truncation(self):
        r = parse_response("anthropic", {
            "model": "claude", "stop_reason": "end_turn",
            "content": [{"type": "text", "text": "a"}, {"type": "thinking", "text": "x"}, {"type": "text", "text": "b"}],
            "usage": {"input_tokens": 2, "output_tokens": 3},
        })
        self.assertEqual((r.content, r.finish, r.total_tokens), ("ab", "end_turn", 5))
        trunc = parse_response("anthropic", {"content": [{"type": "text", "text": "p"}], "stop_reason": "max_tokens"})
        self.assertEqual(trunc.finish, "length")

    def test_parse_responses_output_and_truncation(self):
        r = parse_response("responses", {
            "model": "gpt-5", "status": "completed",
            "output": [{"type": "message", "content": [{"type": "output_text", "text": "hi"}]}],
            "usage": {"total_tokens": 9},
        })
        self.assertEqual((r.content, r.finish, r.total_tokens), ("hi", "completed", 9))
        trunc = parse_response("responses", {
            "status": "incomplete", "incomplete_details": {"reason": "max_output_tokens"},
            "output": [{"type": "message", "content": [{"type": "output_text", "text": "par"}]}],
        })
        self.assertEqual((trunc.content, trunc.finish), ("par", "length"))

    def test_parse_legacy_answer_payload(self):
        self.assertEqual(parse_response("openai", {"answer": "42"}).content, "42")


class ThinkingPolicyTest(unittest.TestCase):
    def test_matches_configured_hints(self):
        client = LLMClient(
            Settings(llm_disable_thinking=True, llm_thinking_disabled_models="seed-2,deepseek,glm"), None
        )
        self.assertTrue(client._thinking_disabled("glm-5.3-flash"))
        self.assertTrue(client._thinking_disabled("DeepSeek-V4-Flash"))
        self.assertFalse(client._thinking_disabled("gpt-4o"))
        self.assertFalse(client._thinking_disabled("claude-sonnet-4"))

    def test_disabled_by_global_switch(self):
        client = LLMClient(
            Settings(llm_disable_thinking=False, llm_thinking_disabled_models="glm"), None
        )
        self.assertFalse(client._thinking_disabled("glm-5.3-flash"))

    def test_page_config_overrides_hint_list(self):
        class SysConfig:
            def get_config(self, key, default=""):
                return {"llm_thinking_disabled_models": "kimi"}.get(key, default)

        client = LLMClient(
            Settings(llm_disable_thinking=True, llm_thinking_disabled_models="glm"), SysConfig()
        )
        self.assertTrue(client._thinking_disabled("kimi-k2-thinking"))
        self.assertFalse(client._thinking_disabled("glm-5.3-flash"))


if __name__ == "__main__":
    unittest.main()
