# -*- coding: utf-8 -*-
"""图谱第二期机制回归测试：关系候选生成/验证、低分物理清除、关系端点保留。"""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

from app.core.config import Settings
from app.db.database import Database
from app.services.business_sync_service import BusinessSyncService
from app.services.knowledge_center_service import KnowledgeCenterService
from app.templating import SchemaValidator, compile_graph_schema

NODE_CLASSES = [
    {"classCode": "Disease", "className": "疾病", "properties": [
        {"code": "description", "name": "描述", "label": "描述"},
    ]},
    {"classCode": "Medication", "className": "药品", "properties": [
        {"code": "generic_name", "name": "通用名", "label": "通用名"},
    ]},
    {"classCode": "Symptom", "className": "症状", "properties": [
        {"code": "symptom_desc", "name": "症状描述", "label": "症状描述"},
    ]},
]

RELATION_TEMPLATES = [
    {"relationCode": "has_medication", "relationName": "推荐用药",
     "sourceClassCode": "Disease", "targetClassCode": "Medication"},
    {"relationCode": "has_symptom", "relationName": "相关症状",
     "sourceClassCode": "Disease", "targetClassCode": "Symptom"},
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


class RelationCandidateGenerationTest(unittest.TestCase):
    def test_candidates_require_cooccurrence_and_type_closure(self):
        with tempfile.TemporaryDirectory() as tmp:
            service = build_service(tmp)
            nodes = [
                {"label": "Disease", "name": "高血压"},
                {"label": "Medication", "name": "ACEI"},
                {"label": "Symptom", "name": "头晕"},
            ]
            chunks = [
                {"content": "高血压患者推荐使用ACEI降压治疗，这是推荐用药原则。", "section_title": "治疗"},
                {"content": "部分患者会出现头晕。", "section_title": "症状"},
            ]
            candidates = service._generate_relation_candidates(nodes, RELATION_TEMPLATES, chunks)
            triples = {(c["start"], c["type"], c["end"]) for c in candidates}
            # 同块共现 + 类型闭包：只有 高血压->ACEI 成候选
            self.assertEqual(triples, {("高血压", "has_medication", "ACEI")})
            cand = candidates[0]
            # 触发词（推荐用药）命中 → trigger=True，证据来自共现块
            self.assertTrue(cand["trigger"])
            self.assertIn("ACEI", cand["evidence"])

    def test_candidate_cap_limits_output(self):
        with tempfile.TemporaryDirectory() as tmp:
            service = build_service(tmp)
            service.settings.graph_relation_candidate_max = 1
            nodes = [{"label": "Disease", "name": "高血压"},
                     {"label": "Medication", "name": "ACEI"},
                     {"label": "Medication", "name": "CCB"}]
            chunks = [{"content": "高血压推荐使用ACEI和CCB治疗，推荐用药。", "section_title": "治疗"}]
            candidates = service._generate_relation_candidates(nodes, RELATION_TEMPLATES, chunks)
            self.assertEqual(len(candidates), 1)


class RelationCandidateVerifyTest(unittest.IsolatedAsyncioTestCase):
    async def test_template_property_reaches_oracle_relationship_payload(self):
        with tempfile.TemporaryDirectory() as tmp:
            service = build_service(tmp)
            relation = {
                "relationCode": "TREATMENT_PALN_HAS_DRUG", "relationName": "包含药品",
                "sourceClassCode": "TREATMENT_PALN", "targetClassCode": "Drug",
                "rel_properties": [
                    {"code": "usage_note", "name": "用药说明", "type": "textarea"},
                    {"code": "weight", "name": "权重", "type": "number"},
                ],
            }
            nodes = [
                {"label": "TREATMENT_PALN", "name": "方案甲"},
                {"label": "Drug", "name": "药品乙"},
            ]
            classes = [{"classCode": node["label"]} for node in nodes]
            service.save_template("治疗方案", "graph", {"node_classes": classes, "relation_templates": [relation]})

            async def fake_chat(prompt, **_kwargs):
                self.assertIn("usage_note", prompt)
                return json.dumps({"items": [{
                    "index": 1, "confirmed": True, "evidence": "方案甲包含药品乙",
                    "properties": {"usage_note": "原文说明", "weight": 0, "unconfigured": "忽略"},
                }]})

            service.llm._chat = fake_chat
            verified = await service._verify_relation_candidates([{
                "start": "方案甲", "type": relation["relationCode"], "end": "药品乙",
                "src_label": "TREATMENT_PALN", "tgt_label": "Drug",
            }], [relation], "fake-model")
            expected = {"usage_note": "原文说明", "weight": 0}
            self.assertEqual(verified[0]["properties"], expected)
            validator = SchemaValidator(compile_graph_schema(classes, [relation]))
            extracted = {key: value for key, value in verified[0].items()
                         if key in {"start", "type", "end", "evidence", "properties"}}
            self.assertEqual(validator.validate({"nodes": [
                {"label": node["label"], "name": node["name"]} for node in nodes
            ], "relationships": [extracted]}), [])

            _, persisted = service._persist_graph(
                "doc_edge_props", {"nodes": nodes, "relationships": verified}, classes, [relation],
            )
            _, reextracted = service._persist_graph(
                "doc_edge_props", {"nodes": nodes, "relationships": [{**verified[0], "properties": {}}]}, classes, [relation],
            )
            self.assertEqual(reextracted[0]["id"], persisted[0]["id"])
            self.assertEqual(reextracted[0]["properties"], expected)
            with self.assertRaisesRegex(ValueError, "权重"):
                service.update_kg_relationship(persisted[0]["id"], properties={"weight": "数字"})
            service.update_kg_relationship(persisted[0]["id"], properties={**expected, "usage_note": "人工确认"})
            with service.db.connect() as conn:
                row = dict(conn.execute("SELECT * FROM kg_relationships WHERE id = ?", (persisted[0]["id"],)).fetchone())

            cursor = Mock()
            BusinessSyncService(service.db, service.settings)._update_neo_rel(
                cursor, row, 42, 10, 20, ("TREATMENT_PALN", "方案甲", "Drug", "药品乙"), "batch", "operator",
            )
            sql, bindings = cursor.execute.call_args.args
            self.assertIn("UPDATE zycdss.neo4j_relationship", sql)
            self.assertIn("PROPERTIES = :3", sql)
            self.assertEqual(json.loads(bindings[2])["usage_note"], "人工确认")
            self.assertEqual(json.loads(bindings[2])["weight"], 0)

            _, changed = service._persist_graph(
                "doc_edge_props", {"nodes": nodes, "relationships": [
                    {**verified[0], "evidence": "方案甲也包含药品乙，适用条件不同", "properties": {}},
                ]}, classes, [relation],
            )
            self.assertEqual(changed[0]["properties"], {})

    async def test_verify_confirms_and_retypes_within_allowed_codes(self):
        with tempfile.TemporaryDirectory() as tmp:
            service = build_service(tmp)
            candidates = [
                {"start": "高血压", "end": "ACEI", "type": "has_medication",
                 "src_label": "Disease", "tgt_label": "Medication",
                 "evidence": "推荐使用ACEI", "trigger": True, "shared": 1},
                {"start": "高血压", "end": "头晕", "type": "has_symptom",
                 "src_label": "Disease", "tgt_label": "Symptom",
                 "evidence": "会出现头晕", "trigger": False, "shared": 1},
            ]

            async def fake_chat(user: str, *args, **kwargs) -> str:
                return json.dumps({"items": [
                    # 确认第 1 条；模型改型必须落在 (Disease,Medication) 允许集内，
                    # 非法改型会被强制回候选类型
                    {"index": 1, "confirmed": True, "type": "has_symptom"},
                    {"index": 2, "confirmed": False},
                ]}, ensure_ascii=False)

            service.llm._chat = fake_chat  # type: ignore[method-assign]
            verified = await service._verify_relation_candidates(
                candidates, RELATION_TEMPLATES, "fake-model",
            )
            self.assertEqual(len(verified), 1)
            rel = verified[0]
            self.assertEqual((rel["start"], rel["end"]), ("高血压", "ACEI"))
            # has_symptom 不在 Disease->Medication 允许集，被强制回 has_medication
            self.assertEqual(rel["type"], "has_medication")
            self.assertIn("ACEI", rel["evidence"])


class GraphPurgeTest(unittest.TestCase):
    def test_purge_keeps_only_active_rows(self):
        with tempfile.TemporaryDirectory() as tmp:
            service = build_service(tmp)
            parsed = {
                "nodes": [
                    {"label": "Disease", "name": "糖尿病",
                     "properties": {"description": "代谢性疾病"}},
                    # 空属性无关系 → 低分被拒
                    {"label": "Symptom", "name": "口干", "properties": {"symptom_desc": ""}},
                ],
                "relationships": [
                    # 带 verified_candidate 标记（候选验证关系）才能提升端点
                    {"start": "糖尿病", "type": "has_symptom", "end": "口干",
                     "verified_candidate": True},
                ],
            }
            nodes, rels = service._persist_graph(
                "doc_purge", parsed, NODE_CLASSES, RELATION_TEMPLATES,
            )
            by_name = {n["name"]: n for n in nodes}
            # 糖尿病：属性填充+关系 → active
            self.assertEqual(by_name["糖尿病"]["status"], "active")
            # 口干：空属性但被类型合规关系连接 → 端点保留为 active
            self.assertEqual(by_name["口干"]["status"], "active")
            # 入图不等于高分：空属性/无证据的端点分很低，但挂着就能入图
            self.assertIn("no_evidence", by_name["口干"]["quality_flags"])
            self.assertEqual(rels[0]["status"], "active")

            with service.db.connect() as conn:
                db_rows = conn.execute(
                    "SELECT name, status FROM kg_nodes WHERE doc_id = ?", ("doc_purge",)
                ).fetchall()
            # 物理清除后库内只剩 active 节点，关系无悬空边
            self.assertEqual({r["name"] for r in db_rows}, {"糖尿病", "口干"})
            self.assertTrue(all(r["status"] == "active" for r in db_rows))
            with service.db.connect() as conn2:
                rel_rows = conn2.execute(
                    "SELECT status FROM kg_relationships WHERE doc_id = ?", ("doc_purge",)
                ).fetchall()
            self.assertEqual(len(rel_rows), 1)
            self.assertEqual(rel_rows[0]["status"], "active")

    def test_purge_disabled_keeps_review_rows(self):
        with tempfile.TemporaryDirectory() as tmp:
            service = build_service(tmp)
            service.settings.graph_purge_low_score = False
            parsed = {
                "nodes": [
                    {"label": "Symptom", "name": "口干", "properties": {"symptom_desc": ""}},
                ],
                "relationships": [],
            }
            nodes, _ = service._persist_graph(
                "doc_keep", parsed, NODE_CLASSES, RELATION_TEMPLATES,
            )
            self.assertEqual(nodes[0]["status"], "rejected")
            with service.db.connect() as conn:
                count = conn.execute(
                    "SELECT COUNT(1) c FROM kg_nodes WHERE doc_id = ?", ("doc_keep",)
                ).fetchone()["c"]
            self.assertEqual(count, 1)


if __name__ == "__main__":
    unittest.main()
