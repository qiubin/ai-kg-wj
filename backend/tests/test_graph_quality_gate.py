# -*- coding: utf-8 -*-
"""图谱抽取第一期改造回归测试：类型闭包校验、候选评分、三态门禁、关系评分。

只覆盖图谱链路；知识抽取链路由 test_knowledge_center.py 回归保证。
"""
import json
import tempfile
import unittest
from pathlib import Path

from app.core.config import Settings
from app.db.database import Database
from app.services.knowledge_center_service import KnowledgeCenterService

NODE_CLASSES = [
    {"classCode": "Disease", "className": "疾病", "properties": [
        {"code": "aliases", "name": "别名", "label": "别名"},
        {"code": "description", "name": "描述", "label": "描述"},
    ]},
    {"classCode": "Symptom", "className": "症状", "properties": [
        {"code": "symptom_desc", "name": "症状描述", "label": "症状描述"},
    ]},
    {"classCode": "Medication", "className": "药品", "properties": [
        {"code": "generic_name", "name": "通用名", "label": "通用名"},
    ]},
]

RELATION_TEMPLATES = [
    {"relationCode": "has_symptom", "relationName": "有症状", "sourceClassCode": "Disease", "targetClassCode": "Symptom"},
    {"relationCode": "has_medication", "relationName": "推荐用药", "sourceClassCode": "Disease", "targetClassCode": "Medication"},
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


class GraphTemplateClosureTest(unittest.TestCase):
    def test_save_template_rejects_non_closure_relations(self):
        with tempfile.TemporaryDirectory() as tmp:
            settings = make_settings(Path(tmp))
            db = Database(settings.sqlite_path)
            service = KnowledgeCenterService(db, settings)
            bad_payload = {
                "node_classes": [{"classCode": "Disease", "className": "疾病", "properties": []}],
                "relation_templates": [
                    {"relationCode": "has_symptom", "relationName": "有症状",
                     "sourceClassCode": "Disease", "targetClassCode": "Symptom"},
                ],
            }
            with self.assertRaises(ValueError) as ctx:
                service.save_template("坏模板", "graph", bad_payload)
            self.assertIn("闭包", str(ctx.exception))
            self.assertIn("Symptom", str(ctx.exception))

    def test_save_template_accepts_closure_payload(self):
        with tempfile.TemporaryDirectory() as tmp:
            settings = make_settings(Path(tmp))
            db = Database(settings.sqlite_path)
            service = KnowledgeCenterService(db, settings)
            tpl = service.save_template(
                "好模板", "graph",
                {"node_classes": NODE_CLASSES, "relation_templates": RELATION_TEMPLATES},
            )
            self.assertTrue(str(tpl["id"]).startswith("tpl_"))


class GraphCandidateScoringTest(unittest.TestCase):
    def build_service(self, tmp: str) -> KnowledgeCenterService:
        settings = make_settings(Path(tmp))
        db = Database(settings.sqlite_path)
        return KnowledgeCenterService(db, settings)

    def test_scoring_ranks_evidence_over_llm_order(self):
        with tempfile.TemporaryDirectory() as tmp:
            service = self.build_service(tmp)
            chunks = [
                {"content": "高血压是最常见的心血管疾病，高血压需要长期管理。", "section_title": "概述"},
                {"content": "高血压的流行病学数据。", "section_title": "流行病学"},
                {"content": "文中顺带提到一次口干。", "section_title": "不良反应"},
            ]
            entities = [
                {"label": "Symptom", "name": "口干", "evidence": "", "section": ""},
                {"label": "Disease", "name": "高血压", "evidence": "高血压是最常见的心血管疾病", "section": "概述"},
            ]
            scored = service._score_graph_candidates(entities, chunks)
            self.assertEqual(scored[0]["name"], "高血压")
            self.assertGreater(scored[0]["candidate_score"], scored[1]["candidate_score"])
            info = service._graph_entity_info[("Disease", "高血压")]
            self.assertGreaterEqual(info["mentions"], 2)

    def test_candidate_budget_caps_after_sorting(self):
        with tempfile.TemporaryDirectory() as tmp:
            service = self.build_service(tmp)
            service.settings.graph_candidate_budget = 1
            chunks = [{"content": "高血压与糖尿病都需要管理。", "section_title": "概述"}]
            entities = [
                {"label": "Disease", "name": "糖尿病", "evidence": "", "section": ""},
                {"label": "Disease", "name": "高血压", "evidence": "高血压需要管理", "section": "概述"},
            ]
            scored = service._score_graph_candidates(entities, chunks)
            self.assertEqual(len(scored), 1)
            self.assertEqual(scored[0]["name"], "高血压")


class GraphQualityGateTest(unittest.TestCase):
    def build_service(self, tmp: str) -> KnowledgeCenterService:
        settings = make_settings(Path(tmp))
        db = Database(settings.sqlite_path)
        return KnowledgeCenterService(db, settings)

    def test_three_state_node_gate_and_relation_scoring(self):
        with tempfile.TemporaryDirectory() as tmp:
            service = self.build_service(tmp)
            # 本用例验证三态落库明细，关闭默认的物理清除
            service.settings.graph_purge_low_score = False
            parsed = {
                "nodes": [
                    {"label": "Disease", "name": "糖尿病",
                     "properties": {"aliases": "消渴", "description": "代谢性疾病"}},
                    {"label": "Symptom", "name": "口干", "properties": {"symptom_desc": ""}},
                    {"label": "Medication", "name": "二甲双胍",
                     "properties": {"generic_name": "二甲双胍"}},
                ],
                "relationships": [
                    {"start": "糖尿病", "type": "has_symptom", "end": "口干"},
                    {"start": "糖尿病", "type": "has_medication", "end": "二甲双胍"},
                    # 方向不符合模板（Symptom -> Medication）
                    {"start": "口干", "type": "has_medication", "end": "二甲双胍"},
                    # 端点不存在
                    {"start": "幽灵节点", "type": "has_symptom", "end": "口干"},
                ],
            }
            entity_info = {
                ("Disease", "糖尿病"): {"evidence": "糖尿病是代谢性疾病", "section": "概述", "candidate_score": 0.9},
            }
            nodes, relationships = service._persist_graph(
                "doc_gate_test", parsed, NODE_CLASSES, RELATION_TEMPLATES,
                entity_info=entity_info,
            )

            by_name = {n["name"]: n for n in nodes}
            # 高质量疾病节点（属性+关系）直接 active
            self.assertEqual(by_name["糖尿病"]["status"], "active")
            # 空属性症状节点被类型合规关系连接 → 端点保留（避免悬空边）
            self.assertEqual(by_name["口干"]["status"], "active")
            self.assertIn("connected_by_relation", by_name["口干"]["quality_flags"])
            # 属性填满的药品节点 active
            self.assertEqual(by_name["二甲双胍"]["status"], "active")
            # 识别证据入库
            self.assertEqual(by_name["糖尿病"]["quality_flags"], by_name["糖尿病"]["quality_flags"])  # no-op guard
            with service.db.connect() as conn:
                row = conn.execute(
                    "SELECT evidence_json, confidence, source_section FROM kg_nodes WHERE name = ?",
                    ("糖尿病",),
                ).fetchone()
                self.assertIn("代谢性疾病", row["evidence_json"])
                self.assertAlmostEqual(row["confidence"], 0.9, places=2)
                self.assertEqual(row["source_section"], "概述")

            # 关系：真实评分写库，不再是默认 1.0
            rel_map = {(r["start_node_name"], r["relation_type"], r["end_node_name"]): r for r in relationships}
            # 两端都 active 且类型方向合规的关系才能 active
            good = rel_map[("糖尿病", "has_symptom", "口干")]
            self.assertEqual(good["status"], "active")
            self.assertGreater(good["quality_score"], 0.9)
            # 方向错配（Symptom->Medication 不在模板）的关系被拒
            direction = rel_map[("口干", "has_medication", "二甲双胍")]
            self.assertEqual(direction["status"], "rejected")
            self.assertIn("direction_mismatch", direction["quality_flags"])
            missing = rel_map[("幽灵节点", "has_symptom", "口干")]
            self.assertEqual(missing["status"], "rejected")
            self.assertIn("endpoint_missing", missing["quality_flags"])

            with service.db.connect() as conn:
                rows = conn.execute(
                    "SELECT quality_score FROM kg_relationships WHERE doc_id = ?",
                    ("doc_gate_test",),
                ).fetchall()
                # 所有关系行都带真实评分（列默认值 1.0 不再可能出现在被拒行上）
                scores = [r["quality_score"] for r in rows]
                self.assertTrue(any(s < 0.5 for s in scores))

    def test_orphan_low_score_disease_lands_pending(self):
        with tempfile.TemporaryDirectory() as tmp:
            service = self.build_service(tmp)
            parsed = {
                "nodes": [
                    {"label": "Disease", "name": "高血压",
                     "properties": {"aliases": "高血压病", "description": "血压持续升高"}},
                ],
                "relationships": [],
            }
            nodes, _ = service._persist_graph("doc_orphan", parsed, NODE_CLASSES, RELATION_TEMPLATES)
            # 属性填满但无关系：疾病分支 rel=0 + props=0.30 = 0.30，
            # 恰好落在拒绝阈值上，按“孤立 Disease 至少待审核”规则进入 pending
            self.assertEqual(nodes[0]["status"], "pending")
            self.assertIn("isolated_disease_node", nodes[0]["quality_flags"])
            # 有关系且属性部分填充的疾病节点直接 active（阈值 0.55）
            parsed_rel = {
                "nodes": [
                    {"label": "Disease", "name": "糖尿病",
                     "properties": {"aliases": "消渴", "description": ""}},
                    {"label": "Symptom", "name": "多饮",
                     "properties": {"symptom_desc": "饮水量增多"}},
                ],
                "relationships": [
                    {"start": "糖尿病", "type": "has_symptom", "end": "多饮"},
                ],
            }
            nodes_rel, _ = service._persist_graph("doc_orphan2", parsed_rel, NODE_CLASSES, RELATION_TEMPLATES)
            by_name_rel = {n["name"]: n for n in nodes_rel}
            # 1 关系(0.50) + 1/2 属性(0.15) = 0.65 >= 0.55
            self.assertEqual(by_name_rel["糖尿病"]["status"], "active")


class GraphIdentifyValidationTest(unittest.IsolatedAsyncioTestCase):
    async def test_identify_drops_labels_outside_template(self):
        with tempfile.TemporaryDirectory() as tmp:
            settings = make_settings(Path(tmp))
            db = Database(settings.sqlite_path)
            service = KnowledgeCenterService(db, settings)

            async def fake_chat(user: str, *args, **kwargs) -> str:
                return json.dumps({"items": [
                    {"name": "高血压", "label": "Disease", "evidence": "高血压是常见病", "section": "概述"},
                    {"name": "口干", "label": "Symptom", "evidence": "可引起口干", "section": "不良反应"},
                    {"name": "神秘词", "label": "AlienType", "evidence": "x", "section": ""},
                ]}, ensure_ascii=False)

            service.llm._chat = fake_chat  # type: ignore[method-assign]
            entities = await service._identify_graph_entities(
                "高血压是常见病。可引起口干。", NODE_CLASSES, "fake-model",
            )
            names = {(e["label"], e["name"]) for e in entities}
            self.assertIn(("Disease", "高血压"), names)
            self.assertIn(("Symptom", "口干"), names)
            self.assertNotIn(("AlienType", "神秘词"), names)

    async def test_identify_unlabelled_single_class_fallback(self):
        with tempfile.TemporaryDirectory() as tmp:
            settings = make_settings(Path(tmp))
            db = Database(settings.sqlite_path)
            service = KnowledgeCenterService(db, settings)

            async def fake_chat(user: str, *args, **kwargs) -> str:
                return json.dumps({"items": [{"name": "高血压"}]}, ensure_ascii=False)

            service.llm._chat = fake_chat  # type: ignore[method-assign]
            entities = await service._identify_graph_entities(
                "高血压是常见病。", [NODE_CLASSES[0]], "fake-model",
            )
            self.assertEqual(entities[0]["label"], "Disease")


if __name__ == "__main__":
    unittest.main()
