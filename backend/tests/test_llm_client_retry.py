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

    async def test_transient_then_success_returns_content(self):
        with tempfile.TemporaryDirectory() as tmp:
            client = self.make_client(Path(tmp))
            calls = {"n": 0}

            class FakeTransport:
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

            mod._shared_client = FakeTransport()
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

            mod._shared_client = FakeTransport()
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
                async def post(self, url, json, headers):
                    calls["n"] += 1
                    return _FakeResponse(status_code=400, json_data={}, headers={}, text="bad request")

            import app.clients.llm_client as mod

            mod._shared_client = FakeTransport()
            try:
                with self.assertRaises(LLMProviderError):
                    await client._chat("hi")
                self.assertEqual(calls["n"], 1)  # no retry for 4xx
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
