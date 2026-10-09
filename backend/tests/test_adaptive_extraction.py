import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

from app.core.config import Settings
from app.db.database import Database
from app.services.evidence_retrieval_service_v2 import EvidenceRetriever
from app.services.knowledge_center_service import KnowledgeCenterService


class TestAdaptiveExtraction(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "test.db"
        self.settings = Settings(
            sqlite_path=self.db_path,
            llm_api_url="http://fake-llm/v1",
            llm_api_key="fake-key",
            llm_model="fake-model",
            llm_entity_identify_mode="auto",
            llm_min_evidence_coverage=0.6,
            llm_min_quality_score=0.6,
        )
        self.db = Database(self.db_path)
        self.service = KnowledgeCenterService(settings=self.settings, db=self.db)

    def tearDown(self):
        self.tmp.cleanup()

    def test_detect_document_layout_single_entity_focus(self):
        """A guideline with clinical facet headings is classified as single_entity_focus."""
        chunks = [
            {"section_title": "1. 概述与定义", "content": "高血压是以体循环动脉压升高为主要特征的临床综合征。", "chunk_index": 0},
            {"section_title": "2. 流行病学特征", "content": "我国成年人高血压患病率持续上升。", "chunk_index": 1},
            {"section_title": "3. 临床表现与诊断", "content": "非同日3次测量血压收缩压≥140mmHg。", "chunk_index": 2},
            {"section_title": "4. 治疗原则与用药", "content": "包括生活方式干预和药物治疗。", "chunk_index": 3},
            {"section_title": "5. 并发症与预后", "content": "长期高血压可导致脑卒中、冠心病。", "chunk_index": 4},
        ]
        layout_info = self.service._detect_document_layout(chunks, "")
        self.assertEqual(layout_info["layout"], "single_entity_focus")
        self.assertGreater(layout_info["facet_ratio"], 0.5)

    def test_detect_document_layout_multi_entity_catalog(self):
        """A lab manual with parallel item headings is classified as multi_entity_catalog."""
        chunks = [
            {"section_title": "1. 谷丙转氨酶 (ALT)", "content": "主要存在于肝细胞胞浆中，参考区间 0-40 U/L。", "chunk_index": 0},
            {"section_title": "2. 谷草转氨酶 (AST)", "content": "主要存在于心肌与肝细胞线粒体中，参考区间 0-35 U/L。", "chunk_index": 1},
            {"section_title": "3. 总胆红素 (TBIL)", "content": "用于评估黄疸程度，参考区间 3.4-17.1 umol/L。", "chunk_index": 2},
            {"section_title": "4. 碱性磷酸酶 (ALP)", "content": "主要分布于肝脏和骨骼，参考区间 45-125 U/L。", "chunk_index": 3},
        ]
        layout_info = self.service._detect_document_layout(chunks, "")
        self.assertEqual(layout_info["layout"], "multi_entity_catalog")
        self.assertLess(layout_info["facet_ratio"], 0.45)
        self.assertEqual(len(layout_info["section_entities"]), 4)

    def test_identify_entities_auto_asks_all_even_for_single_focus(self):
        """Auto mode always asks for ALL entities (one guideline = multiple
        knowledge items); the core-only prompt requires explicit config."""
        captured_prompts = []

        async def fake_chat(user: str, system: str = "", model: str | None = None, temperature: float = 0.2, max_tokens: int = 2048, json_mode: bool = False, json_schema: dict | None = None, **kwargs) -> str:
            captured_prompts.append((system, user))
            return json.dumps({"items": [{"name": "高血压"}]}, ensure_ascii=False)

        self.service.llm._chat = fake_chat  # type: ignore[method-assign]
        chunks = [{"section_title": "1. 概述", "content": "中国高血压防治指南", "chunk_index": 0}]
        retriever = EvidenceRetriever(chunks)
        spec = {"properties": [{"id": "diseaseName", "label": "疾病名称"}]}

        entities = asyncio.run(
            self.service._identify_entities(
                retriever, spec, "diseaseName", "fake-model",
                doc_layout="single_entity_focus",
            )
        )
        self.assertEqual(len(entities), 1)
        self.assertEqual(entities[0]["name"], "高血压")
        # auto 默认列全量实体（多条知识条目），不再随布局退回 core-only
        self.assertTrue(any("全部实体名称" in s for s, u in captured_prompts))
        self.assertFalse(any("主要对象进行详细阐述的核心实体" in s for s, u in captured_prompts))

    def test_identify_entities_adaptive_multi_catalog(self):
        """In auto mode on a multi_entity_catalog doc, identify_entities asks for all entities with hints."""
        captured_prompts = []

        async def fake_chat(user: str, system: str = "", model: str | None = None, temperature: float = 0.2, max_tokens: int = 2048, json_mode: bool = False, json_schema: dict | None = None, **kwargs) -> str:
            captured_prompts.append((system, user))
            return json.dumps({"items": [{"name": "谷丙转氨酶"}, {"name": "谷草转氨酶"}]}, ensure_ascii=False)

        self.service.llm._chat = fake_chat  # type: ignore[method-assign]
        chunks = [
            {"section_title": "1. 谷丙转氨酶", "content": "谷丙转氨酶说明", "chunk_index": 0},
            {"section_title": "2. 谷草转氨酶", "content": "谷草转氨酶说明", "chunk_index": 1},
        ]
        retriever = EvidenceRetriever(chunks)
        spec = {"properties": [{"id": "itemName", "label": "项目名称"}]}

        entities = asyncio.run(
            self.service._identify_entities(
                retriever, spec, "itemName", "fake-model",
                doc_layout="multi_entity_catalog",
                section_entities=["谷丙转氨酶", "谷草转氨酶"],
            )
        )
        self.assertEqual(len(entities), 2)
        self.assertEqual(entities[0]["name"], "谷丙转氨酶")
        self.assertEqual(entities[1]["name"], "谷草转氨酶")
        self.assertTrue(any("全部实体名称" in s for s, u in captured_prompts))
        self.assertTrue(any("参考章节实体提示" in u for s, u in captured_prompts))

    def test_section_scoped_extraction_acceleration(self):
        """Entity with dedicated section uses section-scoped retrieval without noisy full-doc scans."""
        chunks = [
            {"section_title": "1. 谷丙转氨酶(ALT)", "content": "谷丙转氨酶(ALT)主要存在于肝细胞浆。正常值0-40U/L。临床意义用于肝炎诊断。", "chunk_index": 0},
            {"section_title": "2. 谷草转氨酶(AST)", "content": "谷草转氨酶(AST)主要存在于线粒体。正常值0-35U/L。心肌梗死时升高。", "chunk_index": 1},
            {"section_title": "3. 碱性磷酸酶(ALP)", "content": "碱性磷酸酶(ALP)在胆道梗阻时明显升高。正常值45-125U/L。", "chunk_index": 2},
        ]
        retriever = EvidenceRetriever(chunks)
        spec = {
            "properties": [
                {"id": "itemName", "label": "项目名称"},
                {"id": "refValue", "label": "参考值"},
            ],
            "catalog": [
                {"id": "clinicalMeaning", "label": "临床意义"},
            ]
        }

        async def fake_segment(source_text, payload, prop_map, sec_map, prop_ids, sec_ids, model, compiled=None):
            # Verify source text only contains the dedicated chunk, not all chunks
            self.assertIn("主要存在于肝细胞浆", source_text)
            self.assertNotIn("心肌梗死时升高", source_text)
            self.assertNotIn("胆道梗阻时明显升高", source_text)
            return {
                "properties": {"refValue": "0-40U/L"},
                "content": {"clinicalMeaning": "用于肝炎诊断"},
            }

        self.service._llm_knowledge_segment = fake_segment  # type: ignore[method-assign]

        result = asyncio.run(
            self.service._extract_entity(
                retriever=retriever,
                spec=spec,
                item_key="itemName",
                entity={"name": "谷丙转氨酶"},
                model="fake-model",
                prop_ids=["itemName", "refValue"],
                prop_labels=["项目名称", "参考值"],
                section_ids=["clinicalMeaning"],
                section_labels=["临床意义"],
                top_k=3,
                doc_layout="multi_entity_catalog",
            )
        )
        self.assertIsNotNone(result)
        self.assertEqual(result["item_key_value"], "谷丙转氨酶")
        self.assertEqual(result["properties"]["refValue"], "0-40U/L")
        self.assertEqual(result["content"]["clinicalMeaning"], "用于肝炎诊断")


if __name__ == "__main__":
    unittest.main()
