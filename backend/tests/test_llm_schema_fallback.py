"""strict json_schema 不被供应商支持时必须降级,而不是让整篇抽取失败。

实测本项目网关(http://192.168.3.77:13000)对 response_format=json_schema 直接返回
400 "This response_format type is unavailable now"。默认开关为关,但「文档级字段」
那条路径一直发送 strict schema,一旦模板配了文档级字段就会整篇硬失败。
此处按与 `thinking` 相同的兼容降级约定:被拒 → 改 json_object 重试一次。
"""

from __future__ import annotations

import asyncio
import copy
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, ".")

import app.clients.llm_client as mod  # noqa: E402
from app.clients.llm_client import LLMClient  # noqa: E402
from app.core.config import Settings  # noqa: E402

SCHEMA = {"name": "knowledge_extract", "strict": True, "schema": {"type": "object", "properties": {}}}


class _FakeResponse:
    def __init__(self, status_code: int, json_data: dict, headers: dict | None = None):
        self.status_code = status_code
        self._json = json_data
        self.headers = headers or {}
        self.text = json.dumps(json_data)

    def json(self) -> dict:
        return self._json


class SchemaFallbackTest(unittest.IsolatedAsyncioTestCase):
    def _client(self, root: Path, model: str = "fake-model") -> LLMClient:
        return LLMClient(
            Settings(
                data_dir=root,
                upload_dir=root / "uploads",
                parsed_dir=root / "parsed",
                sqlite_path=root / "sqlite" / "test.db",
                llm_model=model,
                llm_api_url="http://gw.test",
            ),
            None,
        )

    @staticmethod
    def _install_fake(mod, fake) -> None:
        """同 test_llm_client_retry：必须同步 _shared_client_trust，否则
        _client() 会因 trust 残留不一致 aclose 掉假传输层并重建真连接。"""
        mod._shared_client = fake
        mod._shared_client_trust = True

    async def test_rejected_schema_downgrades_and_returns_content(self):
        with tempfile.TemporaryDirectory() as tmp:
            client = self._client(Path(tmp))
            sent: list[dict] = []

            class FakeTransport:
                async def aclose(self): pass
                async def post(self, url, json, headers):
                    sent.append(copy.deepcopy(json))  # payload 会被原地修改,必须快照
                    if json.get("response_format", {}).get("type") == "json_schema":
                        return _FakeResponse(
                            400,
                            {"error": {"message": "This response_format type is unavailable now"}},
                        )
                    return _FakeResponse(
                        200,
                        {"choices": [{"message": {"content": '{"ok": 1}'}, "finish_reason": "stop"}], "usage": {}},
                    )

            self._install_fake(mod, FakeTransport())
            try:
                content = await client._chat("hi", json_mode=True, json_schema=SCHEMA)
            finally:
                mod._shared_client = None

            self.assertEqual(content, '{"ok": 1}')
            self.assertEqual(len(sent), 2, "strict 被拒后应改用 json_object 重试一次")
            self.assertEqual(sent[0]["response_format"]["type"], "json_schema")
            self.assertEqual(sent[1]["response_format"]["type"], "json_object")

    async def test_gateway_502_is_retried_until_success(self):
        """网关抖动(502)应被重试跨过,而不是让整篇抽取任务失败。"""
        with tempfile.TemporaryDirectory() as tmp:
            client = self._client(Path(tmp))
            calls = {"n": 0}

            class FakeTransport:
                async def aclose(self): pass
                async def post(self, url, json, headers):
                    calls["n"] += 1
                    if calls["n"] <= 2:
                        return _FakeResponse(502, {"error": "bad gateway"})
                    return _FakeResponse(
                        200,
                        {"choices": [{"message": {"content": "ok"}, "finish_reason": "stop"}], "usage": {}},
                    )

            self._install_fake(mod, FakeTransport())
            try:
                original = asyncio.sleep
                slept: list[float] = []

                async def fake_sleep(sec):
                    slept.append(sec)
                    await original(0)

                asyncio.sleep = fake_sleep  # type: ignore[assignment]
                try:
                    content = await client._chat("hi")
                finally:
                    asyncio.sleep = original  # type: ignore[assignment]
            finally:
                mod._shared_client = None

            self.assertEqual(content, "ok")
            self.assertEqual(calls["n"], 3, "两次 502 后第三次应成功")
            self.assertGreaterEqual(len(slept), 2)
            self.assertTrue(all(s >= 2 for s in slept), f"退避过短: {slept}")

    async def test_5xx_honours_retry_after(self):
        with tempfile.TemporaryDirectory() as tmp:
            client = self._client(Path(tmp))
            calls = {"n": 0}

            class FakeTransport:
                async def aclose(self): pass
                async def post(self, url, json, headers):
                    calls["n"] += 1
                    if calls["n"] == 1:
                        return _FakeResponse(503, {"error": "unavailable"}, headers={"retry-after": "7"})
                    return _FakeResponse(
                        200,
                        {"choices": [{"message": {"content": "ok"}, "finish_reason": "stop"}], "usage": {}},
                    )

            self._install_fake(mod, FakeTransport())
            try:
                original = asyncio.sleep
                slept: list[float] = []

                async def fake_sleep(sec):
                    slept.append(sec)
                    await original(0)

                asyncio.sleep = fake_sleep  # type: ignore[assignment]
                try:
                    await client._chat("hi")
                finally:
                    asyncio.sleep = original  # type: ignore[assignment]
            finally:
                mod._shared_client = None

            self.assertEqual(calls["n"], 2)
            self.assertIn(7.0, slept, f"未尊重 Retry-After: {slept}")

    async def test_unrelated_4xx_still_raises(self):
        """非降级可救的 4xx 仍按原语义抛 LLMProviderError(不做无谓重试)。"""
        with tempfile.TemporaryDirectory() as tmp:
            client = self._client(Path(tmp))
            calls = {"n": 0}

            class FakeTransport:
                async def aclose(self): pass
                async def post(self, url, json, headers):
                    calls["n"] += 1
                    return _FakeResponse(400, {"error": {"message": "invalid api key"}})

            self._install_fake(mod, FakeTransport())
            try:
                from app.clients.llm_client import LLMProviderError

                with self.assertRaises(LLMProviderError):
                    await client._chat("hi", json_mode=True)
            finally:
                mod._shared_client = None

            self.assertEqual(calls["n"], 1)


if __name__ == "__main__":
    unittest.main()
