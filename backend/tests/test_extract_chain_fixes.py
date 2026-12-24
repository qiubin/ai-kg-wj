# -*- coding: utf-8 -*-
"""抽取链路修复回归测试（2026-11）。

覆盖：
1. graph 缓存对象 pop 就地污染——二次命中不丢 entity_info；
2. reference_range 透传到验证边属性；
3. 非法 direction/polarity（非枚举）被丢弃；
4. dict terms 写路径失效 ExamBasisDict 类级缓存；
5. _merge_small_fragments 邻居下标修复——小片段并入正确的下一个对象。
"""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app.api import dict as dict_api
from app.api.dict import TermIn
from app.core.config import Settings
from app.db.database import Database
from app.services.chunk_service import ChunkDraft, ChunkService
from app.services.exam_basis_dict import CATEGORY as EXAM_BASIS_CATEGORY, ExamBasisDict
from app.services.knowledge_center_service import KnowledgeCenterService

RELATION = {
    "relationCode": "DISEASE_HAS_LAB_BASIS", "relationName": "检验依据",
    "sourceClassCode": "Disease", "targetClassCode": "LabBasis",
}
NODE_CLASSES = [
    {"classCode": "Disease", "className": "疾病", "properties": []},
    {"classCode": "LabBasis", "className": "检验所见", "properties": []},
]


def make_settings(root: Path) -> Settings:
    settings = Settings(
        data_dir=root,
        upload_dir=root / "uploads",
        parsed_dir=root / "parsed",
        sqlite_path=root / "sqlite" / "test.db",
        llm_api_url="http://fake-llm.test/v1/chat/completions",
        llm_model="fake-test-model",
    )
    settings.ensure_dirs()
    return settings


def build_service(tmp: str) -> KnowledgeCenterService:
    settings = make_settings(Path(tmp))
    db = Database(settings.sqlite_path)
    return KnowledgeCenterService(db, settings)


class GraphCacheEntityInfoTest(unittest.IsolatedAsyncioTestCase):
    async def test_second_cache_hit_keeps_entity_info(self):
        with tempfile.TemporaryDirectory() as tmp:
            service = build_service(tmp)
            captured = []

            def fake_persist(_doc_id, parsed, _classes, _templates,
                             entity_info=None, pack_categories=None):
                captured.append(dict(entity_info))
                return [], []

            async def fake_extract(*_a, **_k):
                return {
                    "nodes": [{"label": "Disease", "name": "高血压"}],
                    "edges": [],
                    "_entity_info_cache": {"Disease\u0000高血压": {"section": "诊断"}},
                }

            with patch.object(service, "_persist_graph", fake_persist), \
                 patch.object(service, "_llm_extract_graph", fake_extract):
                payload = {"node_classes": NODE_CLASSES, "relation_templates": [RELATION]}
                await service._extract_graph_with_llm(
                    "doc1", "标题", "正文", payload, "tpl", "hash", "model"
                )
                # 第二次同 key：命中缓存（同一对象引用），pop 不得污染缓存
                await service._extract_graph_with_llm(
                    "doc1", "标题", "正文", payload, "tpl", "hash", "model"
                )
            self.assertEqual(len(captured), 2)
            self.assertTrue(captured[0])
            self.assertEqual(captured[1], {("Disease", "高血压"): {"section": "诊断"}})


class RelationVerifyPropertyTest(unittest.IsolatedAsyncioTestCase):
    def _run(self, service, properties):
        async def fake_chat(prompt, **_kwargs):
            return json.dumps({"items": [{
                "index": 1, "confirmed": True, "evidence": "依据原文",
                "properties": properties,
            }]})
        service.llm._chat = fake_chat
        return service

    async def test_reference_range_passes_through(self):
        with tempfile.TemporaryDirectory() as tmp:
            service = self._run(build_service(tmp), {
                "reference_range": "3.9-5.9 mmol/L", "direction": "high",
            })
            verified = await service._verify_relation_candidates([{
                "start": "糖尿病", "type": "DISEASE_HAS_LAB_BASIS", "end": "血糖",
                "src_label": "Disease", "tgt_label": "LabBasis",
            }], [RELATION], "fake-model")
            props = verified[0]["properties"]
            self.assertEqual(props["reference_range"], "3.9-5.9 mmol/L")
            self.assertEqual(props["direction"], "HIGH")

    async def test_invalid_direction_and_polarity_dropped(self):
        with tempfile.TemporaryDirectory() as tmp:
            service = self._run(build_service(tmp), {
                "direction": "升高", "polarity": "阳性", "evidence_text": "原文",
            })
            verified = await service._verify_relation_candidates([{
                "start": "糖尿病", "type": "DISEASE_HAS_LAB_BASIS", "end": "血糖",
                "src_label": "Disease", "tgt_label": "LabBasis",
            }], [RELATION], "fake-model")
            props = verified[0]["properties"]
            self.assertNotIn("direction", props)
            self.assertNotIn("polarity", props)
            self.assertEqual(props["evidence_text"], "原文")


class ExamBasisDictInvalidateTest(unittest.TestCase):
    def tearDown(self):
        ExamBasisDict.invalidate()

    def test_create_term_invalidates_cache(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = Database(make_settings(Path(tmp)).sqlite_path)
            from app.services.exam_basis_dict import seed_into_mirror
            seed_into_mirror(db)  # 建表 + CSV 种子
            ExamBasisDict.invalidate()
            self.assertIsNone(ExamBasisDict.lookup(db, "新征象"))
            dict_api.create_term(TermIn(
                term="新征象", code="NEW_SIGN", synonyms=["新所见"],
                category=EXAM_BASIS_CATEGORY,
            ), db)
            # 写路径必须已失效类级缓存，闸门/归名无需重启即生效
            self.assertEqual(
                ExamBasisDict.lookup(db, "新所见"), ("NEW_SIGN", "新征象")
            )


class MergeSmallFragmentsTest(unittest.TestCase):
    def test_fragment_merges_into_correct_next_chunk(self):
        service = ChunkService(Settings())
        # 前一个块是标题（不并入标题），片段应并入紧随其后的原文邻居
        # （旧实现 next_index=len(merged)+1 用合并后长度估算，会错位）。
        heading = "第一章 概述"
        long_b = "这是另一个足够长的正文段落，" * 8
        chunks = [
            ChunkDraft(content=heading, page_no=1, section_title=None),
            ChunkDraft(content="0万人", page_no=1, section_title=None),  # 小片段
            ChunkDraft(content=long_b, page_no=1, section_title=None),
        ]
        merged = service._merge_small_fragments(chunks)
        self.assertEqual(len(merged), 2)
        self.assertEqual(merged[0].content, heading)
        self.assertTrue(merged[1].content.startswith("0万人"))
        self.assertIn(long_b, merged[1].content)


if __name__ == "__main__":
    unittest.main()
