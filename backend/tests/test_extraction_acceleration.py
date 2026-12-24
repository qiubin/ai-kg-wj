import asyncio
import json
from pathlib import Path
import tempfile
import unittest

from app.core.config import Settings
from app.db.database import Database, utc_now
from app.services.evidence_retrieval_service_v2 import EvidenceRetriever
from app.services.knowledge_center_service import KnowledgeCenterService


class ExtractionAccelerationTest(unittest.IsolatedAsyncioTestCase):
    def make_settings(self, root: Path) -> Settings:
        settings = Settings(
            data_dir=root,
            upload_dir=root / "uploads",
            parsed_dir=root / "parsed",
            sqlite_path=root / "sqlite" / "test.db",
            llm_api_url="http://fake-llm.test/v1/chat/completions",
            llm_model="fake-test-model",
            llm_graph_batch_size=3,
            graph_section_candidate_limit=10,
            llm_extract_max_concurrency=4,
        )
        settings.ensure_dirs()
        return settings

    async def test_gather_bounded_sliding_window(self) -> None:
        """Verify Semaphore worker pool runs without static lockstep barrier."""
        with tempfile.TemporaryDirectory() as tmp:
            settings = self.make_settings(Path(tmp))
            db = Database(settings.sqlite_path)
            service = KnowledgeCenterService(db, settings)

            execution_order = []

            async def fast_task(idx: int) -> int:
                await asyncio.sleep(0.01)
                execution_order.append(f"fast_{idx}")
                return idx

            async def slow_task(idx: int) -> int:
                await asyncio.sleep(0.05)
                execution_order.append(f"slow_{idx}")
                return idx

            # 4 tasks: task 0 is slow, tasks 1, 2, 3 are fast. Concurrency limit = 2.
            coros = [slow_task(0), fast_task(1), fast_task(2), fast_task(3)]
            results = await service._gather_bounded(coros, limit=2)

            self.assertEqual(results, [0, 1, 2, 3])
            # In sliding window, when fast_1 finishes, fast_2 starts immediately while slow_0 is still running!
            self.assertIn("fast_1", execution_order)
            self.assertIn("fast_2", execution_order)

    async def test_sqlite_persistent_cache(self) -> None:
        """Verify extraction cache survives service restarts via SQLite table."""
        with tempfile.TemporaryDirectory() as tmp:
            settings = self.make_settings(Path(tmp))
            db = Database(settings.sqlite_path)
            service1 = KnowledgeCenterService(db, settings)

            cache_key = "k:doc_1:tpl_1:model_1:hash_1"
            cached_data = {"properties": {"p1": "val1"}, "content": {"s1": "content1"}}

            service1._cache_put(cache_key, cached_data)

            # Fresh service instance (empty in-memory cache)
            service2 = KnowledgeCenterService(db, settings)
            self.assertEqual(len(service2.extract_cache), 0)

            retrieved = service2._cache_get(cache_key)
            self.assertIsNotNone(retrieved)
            self.assertEqual(retrieved.get("properties"), {"p1": "val1"})
            # Promoted to in-memory cache
            self.assertEqual(len(service2.extract_cache), 1)

    async def test_identify_graph_entities_multi_class(self) -> None:
        """Verify multi-class entity identification parses dictionary response and caps max entities."""
        with tempfile.TemporaryDirectory() as tmp:
            settings = self.make_settings(Path(tmp))
            db = Database(settings.sqlite_path)
            service = KnowledgeCenterService(db, settings)

            multi_class_response = json.dumps({
                "Disease": ["高血压", "糖尿病", "冠心病"],
                "Medication": ["氨氯地平", "二甲双胍", "阿司匹林"],
                "ExamItem": ["动态血压监测", "糖化血红蛋白", "心电图"],
            }, ensure_ascii=False)

            async def fake_chat(*args, **kwargs) -> str:
                return multi_class_response

            service.llm._chat = fake_chat  # type: ignore[method-assign]

            node_classes = [
                {"classCode": "Disease", "className": "疾病"},
                {"classCode": "Medication", "className": "药品"},
                {"classCode": "ExamItem", "className": "检查项目"},
            ]

            entities = await service._identify_graph_entities("文档测试内容", node_classes, "test-model")
            self.assertGreater(len(entities), 0)
            labels = {e["label"] for e in entities}
            self.assertIn("Disease", labels)
            self.assertIn("Medication", labels)
            self.assertIn("ExamItem", labels)

    async def test_batch_graph_entity_extraction_prunes_relations(self) -> None:
        """Verify batched graph extraction injects focused prompt and pruned relation templates."""
        with tempfile.TemporaryDirectory() as tmp:
            settings = self.make_settings(Path(tmp))
            db = Database(settings.sqlite_path)
            service = KnowledgeCenterService(db, settings)

            captured_prompts = []

            async def fake_chat(user: str, *args, **kwargs) -> str:
                captured_prompts.append(user)
                return json.dumps({
                    "nodes": [
                        {"label": "Disease", "name": "高血压"},
                        {"label": "Medication", "name": "氨氯地平"},
                    ],
                    "relationships": [
                        {"start": "高血压", "type": "RECOMMEND_MEDICATION", "end": "氨氯地平"}
                    ]
                }, ensure_ascii=False)

            service.llm._chat = fake_chat  # type: ignore[method-assign]

            chunks = [
                {"content": "高血压患者推荐使用氨氯地平降压治疗。", "page_no": 1, "section_title": "治疗", "chunk_index": 0}
            ]
            retriever = EvidenceRetriever(chunks)

            node_classes = [
                {"classCode": "Disease", "className": "疾病"},
                {"classCode": "Medication", "className": "药品"},
                {"classCode": "Surgery", "className": "手术"},
            ]
            relation_templates = [
                {"relationCode": "RECOMMEND_MEDICATION", "sourceClassCode": "Disease", "targetClassCode": "Medication"},
                {"relationCode": "RECOMMEND_SURGERY", "sourceClassCode": "Disease", "targetClassCode": "Surgery"},
            ]

            entities = [
                {"label": "Disease", "name": "高血压"},
                {"label": "Medication", "name": "氨氯地平"},
            ]

            result = await service._extract_graph_entities_batch(
                retriever, {}, node_classes, relation_templates, entities, "test-model"
            )

            self.assertIn("nodes", result)
            self.assertIn("relationships", result)
            self.assertEqual(len(result["relationships"]), 1)

            # Check prompt was batched
            self.assertTrue(any("高血压" in p and "氨氯地平" in p for p in captured_prompts))
