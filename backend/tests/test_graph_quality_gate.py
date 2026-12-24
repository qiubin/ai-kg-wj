# -*- coding: utf-8 -*-
"""图谱抽取第一期改造回归测试：类型闭包校验、候选评分、三态门禁、关系评分。

只覆盖图谱链路；知识抽取链路由 test_knowledge_center.py 回归保证。
"""
import json
import tempfile
import unittest
from pathlib import Path

from app.core.config import Settings
from app.db.database import Database, utc_now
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
            # 本用例要读被拒行的落库评分，关闭默认的物理清除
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
            # 主干（Disease）有 active 出边 → 入图
            self.assertEqual(by_name["糖尿病"]["status"], "active")
            # 叶子经 active 关系挂到主干 → 入图（哪怕它自己零属性、零证据）
            self.assertEqual(by_name["口干"]["status"], "active")
            self.assertEqual(by_name["二甲双胍"]["status"], "active")
            # 质量分与状态解耦：口干分很低（缺编码/证据/属性），但挂着就能入图
            self.assertIn("no_evidence", by_name["口干"]["quality_flags"])
            self.assertLess(by_name["口干"]["quality_score"], 0.3)
            # 分项明细可解释
            detail = by_name["糖尿病"]["score_detail"]
            self.assertEqual(detail["version"], 2)
            self.assertEqual(detail["identity"], 0.15)  # 无标准码
            self.assertEqual(detail["evidence"], 0.25)  # 有原文引句
            self.assertEqual(detail["content_expected"], 2)
            self.assertEqual(detail["content_filled"], 2)
            # 识别证据入库
            with service.db.connect() as conn:
                row = conn.execute(
                    "SELECT evidence_json, confidence, source_section, score_detail_json FROM kg_nodes WHERE name = ?",
                    ("糖尿病",),
                ).fetchone()
                self.assertIn("代谢性疾病", row["evidence_json"])
                self.assertAlmostEqual(row["confidence"], 0.9, places=2)
                self.assertEqual(row["source_section"], "概述")
                self.assertIn('"identity"', row["score_detail_json"])

            # 关系：合规但没写引句 → 结构分 0.6（引句那 0.4 见 RelationScoring 用例）
            rel_map = {(r["start_node_name"], r["relation_type"], r["end_node_name"]): r for r in relationships}
            good = rel_map[("糖尿病", "has_symptom", "口干")]
            self.assertEqual(good["status"], "active")
            self.assertAlmostEqual(good["quality_score"], 0.6, places=2)
            self.assertIn("no_relation_evidence", good["quality_flags"])
            # 方向错配（Symptom->Medication 不在模板）的关系被拒
            direction = rel_map[("口干", "has_medication", "二甲双胍")]
            self.assertEqual(direction["status"], "rejected")
            self.assertIn("direction_mismatch", direction["quality_flags"])
            missing = rel_map[("幽灵节点", "has_symptom", "口干")]
            self.assertEqual(missing["status"], "rejected")
            self.assertIn("endpoint_missing", missing["quality_flags"])

            with service.db.connect() as conn:
                rows = conn.execute(
                    "SELECT status, quality_score FROM kg_relationships WHERE doc_id = ?",
                    ("doc_gate_test",),
                ).fetchall()
                # 被拒行不再是列默认 1.0，而是真实评分（缺端点/方向错各扣分）
                rejected_scores = [r["quality_score"] for r in rows if r["status"] == "rejected"]
                self.assertTrue(rejected_scores)
                self.assertTrue(all(s < 1.0 for s in rejected_scores))

    def test_orphan_nodes_stay_unattached(self):
        with tempfile.TemporaryDirectory() as tmp:
            service = self.build_service(tmp)
            parsed = {
                "nodes": [
                    # 属性填满、证据为零的主干，但一条关系都没有
                    {"label": "Disease", "name": "高血压",
                     "properties": {"aliases": "高血压病", "description": "血压持续升高"}},
                    # 孤立叶子：零关系，挂不到任何主干
                    {"label": "Symptom", "name": "头晕",
                     "properties": {"symptom_desc": "头部昏沉感"}},
                ],
                "relationships": [],
            }
            nodes, _ = service._persist_graph("doc_orphan", parsed, NODE_CLASSES, RELATION_TEMPLATES)
            by_name = {n["name"]: n for n in nodes}
            # 2026-11 策略：**未挂接 = 删除**（疾病与子节点一视同仁）。
            # CDSS 的查询永远是"疾病 → X"，挂不到任何已入图疾病上的节点，
            # 没有任何查询路径能到达它，留着只会误导审核。
            self.assertEqual(by_name["高血压"]["status"], "rejected")
            self.assertIn("unattached", by_name["高血压"]["quality_flags"])
            self.assertEqual(by_name["头晕"]["status"], "rejected")
            self.assertIn("unattached", by_name["头晕"]["quality_flags"])
            # 属性填满但无编码无证据：内容满分也拉不到“可信”
            self.assertGreater(by_name["高血压"]["quality_score"], 0.4)
            self.assertIn("no_code", by_name["高血压"]["quality_flags"])

            # 补一条关系后主干与叶子一起入图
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
            self.assertEqual(by_name_rel["糖尿病"]["status"], "active")
            self.assertEqual(by_name_rel["多饮"]["status"], "active")

    def test_deleting_last_relationship_demotes_orphans(self):
        with tempfile.TemporaryDirectory() as tmp:
            service = self.build_service(tmp)
            parsed = {
                "nodes": [
                    {"label": "Disease", "name": "糖尿病",
                     "properties": {"aliases": "消渴", "description": "代谢性疾病"}},
                    {"label": "Symptom", "name": "口干", "properties": {"symptom_desc": "口干"}},
                ],
                "relationships": [
                    {"start": "糖尿病", "type": "has_symptom", "end": "口干"},
                ],
            }
            service._persist_graph("doc_detach", parsed, NODE_CLASSES, RELATION_TEMPLATES)
            with service.db.connect() as conn:
                rel_id = conn.execute(
                    "SELECT id FROM kg_relationships WHERE doc_id = ?", ("doc_detach",),
                ).fetchone()["id"]
                statuses = {r["name"]: r["status"] for r in conn.execute(
                    "SELECT name, status FROM kg_nodes WHERE doc_id = ?", ("doc_detach",),
                ).fetchall()}
            self.assertEqual(statuses, {"糖尿病": "active", "口干": "active"})

            service.delete_kg_relationship(rel_id)

            with service.db.connect() as conn:
                statuses = {r["name"]: r["status"] for r in conn.execute(
                    "SELECT name, status FROM kg_nodes WHERE doc_id = ?", ("doc_detach",),
                ).fetchall()}
            # 唯一挂靠被删 → 按"未挂接即删除"策略，两个节点都被连带删除，
            # 不再退回 pending（没有人会去补一条已经没有依据的关系）。
            self.assertEqual(statuses, {})


# 三层检验模板：根类 LabPlan 不在任何硬编码名单里，根必须从模板关系推导。
LAB_NODE_CLASSES = [
    {"classCode": "LabPlan", "className": "检验方案", "properties": [
        {"code": "plan_desc", "name": "方案说明"}]},
    {"classCode": "LabItem", "className": "检验项目", "properties": [
        {"code": "item_desc", "name": "项目说明"}]},
    {"classCode": "LabBasis", "className": "检验依据", "properties": [
        {"code": "basis_desc", "name": "依据说明"}]},
    {"classCode": "Disease", "className": "疾病", "properties": [
        {"code": "aliases", "name": "别名"}]},
]
LAB_RELATION_TEMPLATES = [
    {"relationCode": "plan_has_item", "relationName": "方案包含项目",
     "sourceClassCode": "LabPlan", "targetClassCode": "LabItem"},
    {"relationCode": "item_has_basis", "relationName": "项目包含依据",
     "sourceClassCode": "LabItem", "targetClassCode": "LabBasis"},
]


class GraphRootClassDerivationTest(unittest.TestCase):
    def build_service(self, tmp: str) -> KnowledgeCenterService:
        settings = make_settings(Path(tmp))
        db = Database(settings.sqlite_path)
        return KnowledgeCenterService(db, settings)

    def test_root_classes_derived_from_relation_templates(self):
        derive = KnowledgeCenterService._graph_root_classes
        # 疾病模板：只有 Disease 从不被指向
        self.assertEqual(derive(RELATION_TEMPLATES), {"Disease"})
        # 三层检验模板：LabPlan 是根，中间层 LabItem 不是
        self.assertEqual(derive(LAB_RELATION_TEMPLATES), {"LabPlan"})
        # 关系成环时退化为所有起点类，避免"无根"
        cycle = [
            {"sourceClassCode": "A", "targetClassCode": "B"},
            {"sourceClassCode": "B", "targetClassCode": "A"},
        ]
        self.assertEqual(derive(cycle), {"A", "B"})
        # 没有任何关系模板：推导不出根，调用方走"有边即挂靠"的兜底
        self.assertEqual(derive([]), set())
        self.assertEqual(derive(None), set())

    def test_new_template_with_children_needs_no_code_change(self):
        """新增三层模板后，派生根自动生效，且孤立的疾病节点不连坐检验链。"""
        with tempfile.TemporaryDirectory() as tmp:
            service = self.build_service(tmp)
            service.settings.graph_purge_low_score = False
            parsed = {
                "nodes": [
                    {"label": "LabPlan", "name": "血常规检验方案",
                     "properties": {"plan_desc": "血常规"}},
                    {"label": "LabItem", "name": "白细胞计数",
                     "properties": {"item_desc": "白细胞计数"}},
                    {"label": "LabBasis", "name": "白细胞升高",
                     "properties": {"basis_desc": "白细胞升高"}},
                    # 顺手抽到的疾病节点，零关系：不能把上面的检验链连坐成未挂接
                    {"label": "Disease", "name": "糖尿病", "properties": {"aliases": "消渴"}},
                ],
                "relationships": [
                    {"start": "血常规检验方案", "type": "plan_has_item", "end": "白细胞计数"},
                    {"start": "白细胞计数", "type": "item_has_basis", "end": "白细胞升高",
                     "evidence": "血常规示白细胞升高"},
                ],
            }
            nodes, _ = service._persist_graph(
                "doc_labplan", parsed, LAB_NODE_CLASSES, LAB_RELATION_TEMPLATES
            )
            by_name = {n["name"]: n for n in nodes}
            self.assertEqual(by_name["血常规检验方案"]["status"], "active")
            self.assertEqual(by_name["白细胞计数"]["status"], "active")
            self.assertEqual(by_name["白细胞升高"]["status"], "active")
            # 没有连到任何根：按"未挂接即删除"策略落 rejected（不再保留 pending），
            # 但**不能把上面的检验链连坐** —— 检验链按自己的根（LabPlan）入图。
            self.assertEqual(by_name["糖尿病"]["status"], "rejected")

    def test_store_roots_union_covers_every_template(self):
        """人工改动后重算用库里的模板并集，单类模板也能各自推出自己的根。"""
        with tempfile.TemporaryDirectory() as tmp:
            service = self.build_service(tmp)
            service.save_template(
                "疾病", "graph",
                {"node_classes": [
                    {"classCode": "Disease", "className": "疾病"},
                    {"classCode": "Symptom", "className": "症状"},
                 ],
                 "relation_templates": [{"relationCode": "has_symptom", "relationName": "有症状",
                                         "sourceClassCode": "Disease", "targetClassCode": "Symptom"}]},
            )
            service.save_template(
                "检验方案", "graph",
                {"node_classes": [
                    {"classCode": "LabPlan", "className": "检验方案"},
                    {"classCode": "LabItem", "className": "检验项目"},
                 ],
                 "relation_templates": [{"relationCode": "plan_has_item", "relationName": "方案包含项目",
                                         "sourceClassCode": "LabPlan", "targetClassCode": "LabItem"}]},
            )
            with service.db.connect() as conn:
                roots = service._graph_root_classes_from_store(conn)
            self.assertIn("Disease", roots)
            self.assertIn("LabPlan", roots)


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


class GraphSameCodeMergeTest(unittest.TestCase):
    """同码归并：同一个字典码 = 同一个实体。"""

    def build_service(self, tmp: str) -> KnowledgeCenterService:
        settings = make_settings(Path(tmp))
        db = Database(settings.sqlite_path)
        service = KnowledgeCenterService(db, settings)
        now = utc_now()
        with db.connect() as conn:
            conn.execute(
                "CREATE TABLE IF NOT EXISTS nlp_lexicon_terms ("
                "id TEXT PRIMARY KEY, code TEXT NOT NULL DEFAULT '', term TEXT NOT NULL, "
                "synonyms_json TEXT NOT NULL DEFAULT '[]', category TEXT NOT NULL DEFAULT 'disease', "
                "icd_category TEXT NOT NULL DEFAULT '', is_core INTEGER NOT NULL DEFAULT 0, "
                "extra_json TEXT NOT NULL DEFAULT '{}', created_at TEXT NOT NULL, updated_at TEXT NOT NULL)"
            )
            conn.execute(
                "INSERT INTO nlp_lexicon_terms(id, code, term, synonyms_json, category, "
                "icd_category, is_core, created_at, updated_at) VALUES (?, ?, ?, ?, ?, '', 0, ?, ?)",
                ("t1", "I21.900", "急性心肌梗死", json.dumps(["AMI"], ensure_ascii=False),
                 "disease", now, now),
            )
        return service

    def test_nodes_sharing_a_dictionary_code_are_folded(self):
        with tempfile.TemporaryDirectory() as tmp:
            service = self.build_service(tmp)
            service.settings.graph_purge_low_score = False
            parsed = {
                "nodes": [
                    {"label": "Disease", "name": "急性心肌梗死", "properties": {"aliases": "AMI"}},
                    # 缩写节点带了全称节点没有的属性：合并后不能丢
                    {"label": "Disease", "name": "AMI", "properties": {"icd10": "I21.9"}},
                    {"label": "Symptom", "name": "胸痛", "properties": {"symptom_desc": "胸痛"}},
                ],
                "relationships": [
                    # 端点写的是缩写版本，应被重定向到存活节点
                    {"start": "AMI", "type": "has_symptom", "end": "胸痛"},
                ],
            }
            nodes, rels = service._persist_graph(
                "doc_merge", parsed, NODE_CLASSES, RELATION_TEMPLATES)

            names = [n["name"] for n in nodes]
            self.assertIn("急性心肌梗死", names)
            self.assertNotIn("AMI", names)
            self.assertEqual(len(nodes), 2)
            survivor = next(n for n in nodes if n["name"] == "急性心肌梗死")
            self.assertEqual(survivor["properties"].get("icd10"), "I21.9")
            self.assertEqual(rels[0]["start_node_name"], "急性心肌梗死")
            self.assertEqual(rels[0]["status"], "active")

    def test_different_codes_stay_separate(self):
        """上下位（不同码）不合并：心肌梗死 ≠ 急性心肌梗死。"""
        with tempfile.TemporaryDirectory() as tmp:
            service = self.build_service(tmp)
            now = utc_now()
            with service.db.connect() as conn:
                conn.execute(
                    "INSERT INTO nlp_lexicon_terms(id, code, term, synonyms_json, category, "
                    "icd_category, is_core, created_at, updated_at) VALUES (?, ?, ?, '[]', ?, '', 0, ?, ?)",
                    ("t2", "I21.900x011", "心肌梗死", "disease", now, now),
                )
            service.settings.graph_purge_low_score = False
            parsed = {
                "nodes": [
                    {"label": "Disease", "name": "急性心肌梗死", "properties": {"aliases": "AMI"}},
                    {"label": "Disease", "name": "心肌梗死", "properties": {"aliases": "心梗"}},
                ],
                "relationships": [],
            }
            nodes, _ = service._persist_graph(
                "doc_merge2", parsed, NODE_CLASSES, RELATION_TEMPLATES)
            self.assertEqual({n["name"] for n in nodes}, {"急性心肌梗死", "心肌梗死"})


class GraphMergeEvidenceTest(unittest.TestCase):
    """同一条关系在多批结果里重复出现时，保留带原文引句的那条。"""

    def test_duplicate_relation_keeps_the_one_with_evidence(self):
        merged = KnowledgeCenterService._merge_graph([
            {"nodes": [], "relationships": [{"start": "A", "type": "has_symptom", "end": "B"}]},
            {"nodes": [], "relationships": [
                {"start": "A", "type": "has_symptom", "end": "B", "evidence": "原文原句"},
            ]},
        ])
        self.assertEqual(merged["relationships"][0]["evidence"], "原文原句")

    def test_evidence_not_lost_when_first_has_it(self):
        merged = KnowledgeCenterService._merge_graph([
            {"nodes": [], "relationships": [
                {"start": "A", "type": "has_symptom", "end": "B", "evidence": "先到的证据"},
            ]},
            {"nodes": [], "relationships": [{"start": "A", "type": "has_symptom", "end": "B"}]},
        ])
        self.assertEqual(merged["relationships"][0]["evidence"], "先到的证据")


class GraphRelationScoringTest(unittest.TestCase):
    """关系分：结构 0.6 + 原文引句 0.4，不再用补偿分把所有关系凑成 1.0。"""

    def build_service(self, tmp: str) -> KnowledgeCenterService:
        settings = make_settings(Path(tmp))
        db = Database(settings.sqlite_path)
        return KnowledgeCenterService(db, settings)

    def test_quote_decides_between_structural_and_full_score(self):
        with tempfile.TemporaryDirectory() as tmp:
            service = self.build_service(tmp)
            service.settings.graph_purge_low_score = False
            parsed = {
                "nodes": [
                    {"label": "Disease", "name": "糖尿病", "properties": {"aliases": "消渴"}},
                    {"label": "Symptom", "name": "口干", "properties": {"symptom_desc": "口干"}},
                    {"label": "Symptom", "name": "多饮", "properties": {"symptom_desc": "多饮"}},
                ],
                "relationships": [
                    {"start": "糖尿病", "type": "has_symptom", "end": "口干",
                     "evidence": "糖尿病常伴口干"},
                    {"start": "糖尿病", "type": "has_symptom", "end": "多饮"},
                ],
            }
            _, rels = service._persist_graph(
                "doc_relscore", parsed, NODE_CLASSES, RELATION_TEMPLATES)
            by_end = {r["end_node_name"]: r for r in rels}

            self.assertAlmostEqual(by_end["口干"]["quality_score"], 1.0, places=2)
            self.assertAlmostEqual(by_end["多饮"]["quality_score"], 0.6, places=2)
            self.assertIn("no_relation_evidence", by_end["多饮"]["quality_flags"])
            self.assertNotIn("no_relation_evidence", by_end["口干"]["quality_flags"])
            self.assertEqual(by_end["多饮"]["status"], "active")


if __name__ == "__main__":
    unittest.main()
