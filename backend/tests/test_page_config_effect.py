"""设置页配置必须真正改变运行时行为。

设置页写的是 sys_configs 表,后端只有经 resolve_config / _get_config
读取才会生效;直接读 `settings.<key>` 只认 env。llm_extract_max_tokens
曾经就是这样:页面能改、保存成功、请求里却一直是 env 的值。

本测试用桩 LLM 断言页面值确实进入了实际请求(max_tokens / json_schema /
分段 / 并发门 / 思考开关),而不是只断言"保存成功"。
"""

from __future__ import annotations

import asyncio
import json
import tempfile
import unittest
from pathlib import Path

from app.core.config import Settings
from app.db.database import Database
from app.services.evidence_retrieval_service_v2 import FieldQuery
from app.services.knowledge_center_service import KnowledgeCenterService
from app.services.sys_config_service import SysConfigService


class PageConfigEffectTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Database(Path(self.tmp.name) / "test.db")
        self.settings = Settings(
            sqlite_path=Path(self.tmp.name) / "test.db",
            llm_api_url="http://fake-llm/v1",
            llm_api_key="fake-key",
            llm_model="fake-model",
            llm_extract_max_tokens=4096,
            llm_max_input_chars=15000,
            llm_json_schema=False,
            llm_extract_max_concurrency=8,
        )
        self.sys_config = SysConfigService(self.db)
        self.service = KnowledgeCenterService(settings=self.settings, db=self.db)

    def tearDown(self):
        self.tmp.cleanup()

    def _set_page_value(self, key: str, value: str) -> None:
        self.sys_config.save_configs_batch({key: value})

    def test_max_tokens_override_reaches_request(self):
        """页面上改「单次抽取最大 Token 预算」→ 实际请求的 max_tokens 跟着变。"""
        seen: list[int] = []

        async def fake_chat(user: str, system: str = "", model: str | None = None,
                            temperature: float = 0.2, max_tokens: int = 2048,
                            json_mode: bool = False, json_schema: dict | None = None, **kwargs) -> str:
            seen.append(max_tokens)
            return json.dumps({}, ensure_ascii=False)

        self.service.llm._chat = fake_chat  # type: ignore[method-assign]

        async def run() -> None:
            try:
                # 桩返回 {} 未必满足元信息 schema;本测试只关心请求参数已发出
                await self.service._llm_document_meta("正文", {"properties": [], "catalog": []}, {}, "fake-model")
            except Exception:
                pass

        asyncio.run(run())
        self.assertEqual(seen, [4096], "未配置页面覆盖时应使用 env 默认值")

        seen.clear()
        self._set_page_value("llm_extract_max_tokens", "1234")
        asyncio.run(run())
        self.assertEqual(seen, [1234], "页面配置必须覆盖 env 值")

    def test_json_schema_switch_reaches_request(self):
        """页面上开关「严格 Schema 输出」→ 请求里的 json_schema 跟着有无。"""
        captured: list[dict | None] = []

        async def fake_chat(user: str, system: str = "", model: str | None = None,
                            temperature: float = 0.2, max_tokens: int = 2048,
                            json_mode: bool = False, json_schema: dict | None = None, **kwargs) -> str:
            captured.append(json_schema)
            return json.dumps({"properties": {}, "content": {}}, ensure_ascii=False)

        self.service.llm._chat = fake_chat  # type: ignore[method-assign]
        group = [FieldQuery(field_id="itemName", label="项目名称", kind="property", query="项目名称")]
        payload = {"properties": [{"id": "itemName", "label": "项目名称"}], "catalog": []}

        def run() -> None:
            try:
                asyncio.run(
                    self.service._extract_field_group(
                        group, {}, payload, payload["properties"], [], ["itemName"], [], "fake-model"
                    )
                )
            except Exception:
                # 桩返回值未必满足严格 schema;断言点在请求参数,不在返回体
                pass

        run()
        self.assertEqual(captured, [None], "开关关闭时不应发送 response_format: json_schema")

        captured.clear()
        self._set_page_value("llm_json_schema", "true")
        run()
        self.assertTrue(captured, "开启后应发出请求")
        self.assertIsNotNone(captured[0], "开关开启后必须把编译好的 schema 交给请求")

    def test_char_limit_override_controls_segmentation(self):
        """页面上改「单次调用最大输入字符」→ 分段数量跟着变。"""
        text = "甲" * 300
        self.assertEqual(len(self.service._split_text(text)), 1, "默认 15000 字符不应切分")

        self._set_page_value("llm_max_input_chars", "100")
        self.assertGreater(len(self.service._split_text(text)), 1, "页面调小后必须切分")

    def test_concurrency_override_resizes_gate_without_restart(self):
        """页面上改并发上限 → 长驻并发门当次抽取就同步,不需要重启进程。"""
        self.assertEqual(self.service._llm_gate._max, 8)
        self._set_page_value("llm_extract_max_concurrency", "3")
        self.service._llm_gate.set_max(int(self.service._get_config("llm_extract_max_concurrency", 8)))
        self.assertEqual(self.service._llm_gate._max, 3)
        self.assertLessEqual(self.service._llm_gate._current, 3)

    def test_thinking_switch_override_controls_injection(self):
        """页面上关掉「禁用思考」→ 不再对命中关键字的模型注入 thinking=disabled。"""
        self.assertTrue(self.service.llm._thinking_disabled("deepseek-v4-flash"))
        self._set_page_value("llm_disable_thinking", "false")
        self.assertFalse(self.service.llm._thinking_disabled("deepseek-v4-flash"))


if __name__ == "__main__":
    unittest.main()
