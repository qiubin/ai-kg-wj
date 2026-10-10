"""Regression: retry after a transient failure must succeed, not raise the
first failure (last_exc bug)."""

import asyncio
import json
import sys
import tempfile
import unittest
from pathlib import Path

import httpx

sys.path.insert(0, ".")

from app.core.config import Settings  # noqa: E402
from app.clients.llm_client import (  # noqa: E402
    LLMClient,
    LLMProviderError,
    LLMTransientError,
)


class FakeSysConfig:
    def get_config(self, key):
        return None


class RetryRegressionTest(unittest.IsolatedAsyncioTestCase):
    def make_client(self, root: Path) -> LLMClient:
        settings = Settings(
            data_dir=root,
            upload_dir=root / "uploads",
            parsed_dir=root / "parsed",
            sqlite_path=root / "sqlite" / "test.db",
            llm_model="fake-model",
            llm_api_url="http://fake.test",
        )
        return LLMClient(settings, FakeSysConfig())

    @staticmethod
    def _install_fake(mod, fake) -> None:
        """安装假传输层。必须同步设置 _shared_client_trust：_client() 在
        模块级 trust 残留值与当前网关判定不一致时会 aclose 重建真连接，
        把测试打桩悄悄换掉（表现为 ConnectTimeout×5）；fake 外网 URL
        的 trust 判定恒为 True。"""
        mod._shared_client = fake
        mod._shared_client_trust = True

    async def test_transient_then_success_returns_content(self):
        with tempfile.TemporaryDirectory() as tmp:
            client = self.make_client(Path(tmp))
            calls = {"n": 0}

            class FakeTransport:
                async def aclose(self): pass
                async def post(self, url, json, headers):
                    calls["n"] += 1
                    if calls["n"] == 1:
                        raise httpx.ReadTimeout("first attempt times out")
                    return _FakeResponse(
                        status_code=200,
                        json_data={
                            "choices": [{"message": {"content": '{"ok": 1}'}, "finish_reason": "stop"}],
                            "usage": {"total_tokens": 5},
                        },
                        headers={},
                    )

            import app.clients.llm_client as mod

            self._install_fake(mod, FakeTransport())
            try:
                content = await client._chat("hi", json_mode=True)
                self.assertEqual(content, '{"ok": 1}')
                self.assertEqual(calls["n"], 2)  # retried once, then succeeded
            finally:
                mod._shared_client = None

    async def test_429_then_success_honours_retry_after(self):
        with tempfile.TemporaryDirectory() as tmp:
            client = self.make_client(Path(tmp))
            calls = {"n": 0}
            sleeps: list[float] = []

            class FakeTransport:
                async def aclose(self): pass
                async def post(self, url, json, headers):
                    calls["n"] += 1
                    if calls["n"] == 1:
                        return _FakeResponse(status_code=429, json_data={}, headers={"retry-after": "0.01"})
                    return _FakeResponse(
                        status_code=200,
                        json_data={
                            "choices": [{"message": {"content": "ok"}, "finish_reason": "stop"}],
                            "usage": {},
                        },
                        headers={},
                    )

            import app.clients.llm_client as mod

            self._install_fake(mod, FakeTransport())
            original_sleep = asyncio.sleep
            async def fake_sleep(seconds):
                sleeps.append(seconds)
                await original_sleep(0)

            try:
                asyncio.sleep = fake_sleep  # type: ignore
                content = await client._chat("hi")
                self.assertEqual(content, "ok")
                self.assertEqual(calls["n"], 2)
                self.assertTrue(any(s == 0.01 for s in sleeps), f"retry-after not honoured: {sleeps}")
            finally:
                asyncio.sleep = original_sleep  # type: ignore
                mod._shared_client = None

    async def test_provider_4xx_is_not_retried(self):
        with tempfile.TemporaryDirectory() as tmp:
            client = self.make_client(Path(tmp))
            calls = {"n": 0}

            class FakeTransport:
                async def aclose(self): pass
                async def post(self, url, json, headers):
                    calls["n"] += 1
                    return _FakeResponse(status_code=400, json_data={}, headers={}, text="bad request")

            import app.clients.llm_client as mod

            self._install_fake(mod, FakeTransport())
            try:
                with self.assertRaises(LLMProviderError):
                    await client._chat("hi")
                self.assertEqual(calls["n"], 1)  # no retry for 4xx
            finally:
                mod._shared_client = None


    async def test_thinking_rejected_falls_back_once(self):
        """命中禁用思考关键字但供应商不认该字段时：去掉后重试一次并成功。"""
        with tempfile.TemporaryDirectory() as tmp:
            client = self.make_client(Path(tmp))
            bodies: list[dict] = []

            class FakeTransport:
                async def aclose(self): pass
                async def post(self, url, json, headers):
                    bodies.append(dict(json))  # 每次请求的快照（payload 会被复用/改写）
                    if "thinking" in json:
                        return _FakeResponse(
                            status_code=400, json_data={}, headers={}, text="Unrecognized request argument: thinking"
                        )
                    return _FakeResponse(
                        status_code=200,
                        json_data={
                            "choices": [{"message": {"content": "ok"}, "finish_reason": "stop"}],
                            "usage": {},
                        },
                        headers={},
                    )

            import app.clients.llm_client as mod

            self._install_fake(mod, FakeTransport())
            try:
                content = await client._chat("hi", model="glm-5.3-flash")
                self.assertEqual(content, "ok")
                self.assertEqual(len(bodies), 2)
                self.assertEqual(bodies[0]["thinking"], {"type": "disabled"})
                self.assertNotIn("thinking", bodies[1])
            finally:
                mod._shared_client = None

    async def test_thinking_fallback_does_not_loop(self):
        """去掉 thinking 后仍 4xx：只重试一次，然后按 provider 错误抛出。"""
        with tempfile.TemporaryDirectory() as tmp:
            client = self.make_client(Path(tmp))
            calls = {"n": 0}

            class FakeTransport:
                async def aclose(self): pass
                async def post(self, url, json, headers):
                    calls["n"] += 1
                    return _FakeResponse(status_code=400, json_data={}, headers={}, text="bad request")

            import app.clients.llm_client as mod

            self._install_fake(mod, FakeTransport())
            try:
                with self.assertRaises(LLMProviderError):
                    await client._chat("hi", model="glm-5.3-flash")
                self.assertEqual(calls["n"], 2)
            finally:
                mod._shared_client = None


class _FakeResponse:
    def __init__(self, status_code, json_data, headers, text=""):
        self.status_code = status_code
        self._json = json_data
        self.headers = headers
        self.text = text

    def json(self):
        return self._json

    def raise_for_status(self):
        if self.status_code >= 400:
            raise httpx.HTTPStatusError("error", request=None, response=self)


if __name__ == "__main__":
    unittest.main()
