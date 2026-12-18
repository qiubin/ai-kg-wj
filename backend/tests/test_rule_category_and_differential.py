"""Tests for per-category rule basis configs, differential rule drafting/simulation, and Oracle sync."""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.knowledge import (
    get_basis_standard_service,
    get_rule_category_config_service,
    get_rule_generation_service,
    router,
)
from app.core.config import Settings
from app.db.database import Database, utc_now
from app.services.basis_standard_service import BasisStandardService
from app.services.business_sync_service import BusinessSyncService
from app.services.knowledge_center_service import KnowledgeCenterService
from app.services.rule_category_config_service import RuleCategoryConfigService
from app.services.rule_generation_service import RuleGenerationService
from tests.test_business_sync_service import FakeOracleConn
from tests.test_rule_generation import _FakeLLM, _seed_basis_edge


def _seed_disease_relation_templates(db: Database) -> None:
    """Mirror the business Disease template's rule-relevant relations; v3 only seeds lab/exam."""
    relations = (
        ("DISEASE_HAS_LAB_BASIS", "检验依据", "LabBasis"),
        ("DISEASE_HAS_EXAM_BASIS", "检查依据", "ExamBasis"),
        ("HAS_SYMPTOM", "症状", "Symptom"),
    )
    now = utc_now()
    with db.connect() as conn:
        existing = {
            str(row["relation_code"])
            for row in conn.execute(
                "SELECT relation_code FROM kg_relation_templates WHERE source_class_code = 'Disease'"
            ).fetchall()
        }
        for code, name, target in relations:
            if code in existing:
                continue
            conn.execute(
                "INSERT INTO kg_relation_templates("
                "id, template_id, source_class_code, target_class_code, relation_code, "
                "relation_name, payload_json, created_at) "
                "VALUES (?, 'tpl_test_disease', 'Disease', ?, ?, ?, '{}', ?)",
                (f"rt_test_{code.lower()}", target, code, name, now),
            )


def _env(tmp: str):
    p = Path(tmp)
    settings = Settings(
        _env_file=None,
        data_dir=p,
        sqlite_path=p / "test.db",
        upload_dir=p / "uploads",
        parsed_dir=p / "parsed",
        neo4j_uri="",
        neo4j_user="",
        neo4j_password="",
    )
    settings.ensure_dirs()
    db = Database(settings.sqlite_path)
    KnowledgeCenterService(db, settings)
    BasisStandardService(db)
    _seed_disease_relation_templates(db)
    return settings, db


def _seed_diff_edge(
    db: Database,
    *,
    rel_id: str,
    src_code: str,
    src_name: str,
    tgt_code: str,
    tgt_name: str,
    priority: str = "COMMON",
    overlap_points: str = "",
    diff_points: str = "",
    key_tests: str = "",
    evidence_text: str = "",
    source_name: str = "5. 鉴别诊断",
):
    now = utc_now()
    with db.connect() as conn:
        conn.execute(
            "INSERT OR IGNORE INTO kg_nodes(id, doc_id, label, name, code, dict_term_code, properties_json, status, created_at, updated_at) "
            "VALUES (?, 'doc1', 'Disease', ?, ?, ?, '{}', 'active', ?, ?)",
            (f"node_src_{src_code}", src_name, src_code, src_code, now, now),
        )
        conn.execute(
            "INSERT OR IGNORE INTO kg_nodes(id, doc_id, label, name, code, dict_term_code, properties_json, status, created_at, updated_at) "
            "VALUES (?, 'doc1', 'Disease', ?, ?, ?, '{}', 'active', ?, ?)",
            (f"node_tgt_{tgt_code}_{rel_id}", tgt_name, tgt_code, tgt_code, now, now),
        )
        conn.execute(
            "INSERT INTO kg_relationships(id, doc_id, start_node_id, start_node_name, end_node_id, end_node_name, "
            "relation_type, relation_name, properties_json, status, created_at, updated_at) "
            "VALUES (?, 'doc1', ?, ?, ?, ?, 'DISEASE_HAS_DIFFERENTIAL', '鉴别诊断', ?, 'active', ?, ?)",
            (
                rel_id,
                f"node_src_{src_code}",
                src_name,
                f"node_tgt_{tgt_code}_{rel_id}",
                tgt_name,
                json.dumps(
                    {
                        "priority": priority,
                        "overlap_points": overlap_points,
                        "diff_points": diff_points,
                        "key_tests": key_tests,
                        "evidence_text": evidence_text,
                        "source_name": source_name,
                    },
                    ensure_ascii=False,
                ),
                now,
                now,
            ),
        )


class RuleCategoryConfigAndDifferentialTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.settings, self.db = _env(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def test_category_config_api_and_candidate_filtering(self):
        """按分类配置判断依据：关闭 symptom 后疑似候选池不再包含症状；鉴别配置独立生效。"""
        _seed_basis_edge(
            self.db,
            rel_id="r_ctn",
            disease_code="I21.0",
            disease_name="急性心肌梗死",
            lab_code="CTN",
            lab_name="肌钙蛋白",
        )
        now = utc_now()
        with self.db.connect() as conn:
            conn.execute(
                "INSERT INTO kg_nodes(id, doc_id, label, name, code, properties_json, status, created_at, updated_at) "
                "VALUES ('node_sym1', 'doc1', 'Symptom', '持续胸痛', 'SYM_PAIN', '{}', 'active', ?, ?)",
                (now, now),
            )
            conn.execute(
                "INSERT INTO kg_relationships(id, doc_id, start_node_id, start_node_name, end_node_id, end_node_name, "
                "relation_type, relation_name, properties_json, status, created_at, updated_at) "
                "VALUES ('r_sym1', 'doc1', 'node_I21.0', '急性心肌梗死', 'node_sym1', '持续胸痛', 'HAS_SYMPTOM', '有症状', ?, 'active', ?, ?)",
                (json.dumps({"evidence_text": "持续性胸骨后疼痛"}, ensure_ascii=False), now, now),
            )

        app = FastAPI()
        cfg_svc = RuleCategoryConfigService(self.db)
        rule_svc = RuleGenerationService(self.db)
        std_svc = BasisStandardService(self.db)
        app.include_router(router)
        app.dependency_overrides[get_rule_category_config_service] = lambda: cfg_svc
        app.dependency_overrides[get_rule_generation_service] = lambda: rule_svc
        app.dependency_overrides[get_basis_standard_service] = lambda: std_svc
        client = TestClient(app)

        res = client.get("/knowledge/rule-category-configs")
        self.assertEqual(res.status_code, 200)
        cats = {c["category"]: c for c in res.json()["items"]}
        self.assertIn("suspected", cats)
        self.assertIn("differential", cats)
        self.assertEqual(cats["suspected"]["enabled_item_kinds"], ["lab", "exam", "symptom"])
        self.assertEqual(cats["suspected"]["available_item_kinds"], ["lab", "exam", "symptom"])
        self.assertEqual(cats["differential"]["available_item_kinds"], ["exam", "lab", "symptom"])
        self.assertEqual(
            cats["suspected"]["item_kind_meta"]["lab"]["relation_type"],
            "DISEASE_HAS_LAB_BASIS",
        )
        self.assertFalse(cats["differential"]["constraints"]["include_suggest_tests"])

        # Default includes symptom
        cands_before = rule_svc.list_disease_candidates("I21.0", "suspected")
        self.assertEqual({c["item_kind"] for c in cands_before}, {"lab", "symptom"})

        # Disable symptom for suspected
        upd = client.put(
            "/knowledge/rule-category-configs/suspected",
            json={"enabled_item_kinds": ["lab", "exam"]},
        )
        self.assertEqual(upd.status_code, 200)
        self.assertEqual(upd.json()["enabled_item_kinds"], ["lab", "exam"])
        cands_after = rule_svc.list_disease_candidates("I21.0", "suspected")
        self.assertEqual({c["item_kind"] for c in cands_after}, {"lab"})

        # Validation rejects empty/no-objective suspected config
        bad = client.put(
            "/knowledge/rule-category-configs/suspected",
            json={"enabled_item_kinds": ["symptom"]},
        )
        self.assertEqual(bad.status_code, 400)

        # Reset restores symptom
        rst = client.post("/knowledge/rule-category-configs/suspected/reset")
        self.assertEqual(rst.status_code, 200)
        self.assertEqual(rst.json()["enabled_item_kinds"], ["lab", "exam", "symptom"])

        # 自定义分类已不再支持：创建与删除端点不存在，未知分类报错
        created_cat = client.post(
            "/knowledge/rule-category-configs",
            json={"category": "severity_assess", "display_name": "危重程度评估"},
        )
        self.assertEqual(created_cat.status_code, 405)
        unknown = client.put(
            "/knowledge/rule-category-configs/severity_assess",
            json={"enabled_item_kinds": ["lab"]},
        )
        self.assertEqual(unknown.status_code, 400)
        self.assertIn("不支持的规则分类", unknown.json()["detail"])

    def test_available_kinds_follow_disease_template(self):
        """可用证据类型跟着 Disease 图谱模板走，模板移除后配置页不再提供。"""
        svc = RuleCategoryConfigService(self.db)
        cfg = svc.get_config("suspected")
        self.assertIn("symptom", cfg["available_item_kinds"])
        self.assertIn("symptom", cfg["enabled_item_kinds"])

        with self.db.connect() as conn:
            conn.execute(
                "DELETE FROM kg_relation_templates "
                "WHERE source_class_code = 'Disease' AND relation_code = 'HAS_SYMPTOM'"
            )

        cats = {item["category"]: item for item in svc.list_configs()}
        self.assertEqual(cats["suspected"]["available_item_kinds"], ["lab", "exam"])
        self.assertEqual(cats["differential"]["available_item_kinds"], ["exam", "lab"])
        self.assertNotIn("symptom", cats["suspected"]["enabled_item_kinds"])
        self.assertIn("symptom", cats["suspected"]["unavailable_item_kinds"])

        with self.assertRaises(ValueError):
            svc.update_config("suspected", {"enabled_item_kinds": ["lab", "symptom"]})

    def test_unwired_sources_optional_and_default_off(self):
        """检验项目 / 检查项目 / 治疗 / 手术 / 用药可作为配置项保存，但默认不选、不标引擎支持。"""
        now = utc_now()
        extra = (
            ("RECOMMEND_LAB_CHECK", "检验项目", "LabCheck"),
            ("RECOMMEND_CHECK", "检查项目", "Check"),
            ("RECOMMEND_TREATMENT", "治疗项目", "Treatment"),
            ("RECOMMEND_OPERATION", "手术项目", "Operation"),
            ("DISEASE_HAS_INDICATED_DRUG", "适应药品", "Drug"),
        )
        with self.db.connect() as conn:
            for code, name, target in extra:
                conn.execute(
                    "INSERT OR IGNORE INTO kg_relation_templates("
                    "id, template_id, source_class_code, target_class_code, relation_code, "
                    "relation_name, payload_json, created_at) "
                    "VALUES (?, 'tpl_test_disease', 'Disease', ?, ?, ?, '{}', ?)",
                    (f"rt_opt_{code.lower()}", target, code, name, now),
                )

        svc = RuleCategoryConfigService(self.db)
        cfg = svc.get_config("suspected")
        for kind in ("lab_item", "exam_item", "treatment", "operation", "medication"):
            self.assertIn(kind, cfg["available_item_kinds"])
            self.assertNotIn(kind, cfg["enabled_item_kinds"])
            self.assertFalse(cfg["item_kind_meta"][kind]["engine_supported"])
            self.assertTrue(cfg["item_kind_meta"][kind]["in_template"])

        updated = svc.update_config("suspected", {"enabled_item_kinds": ["lab", "exam", "exam_item"]})
        self.assertIn("exam_item", updated["enabled_item_kinds"])
        self.assertEqual(
            svc.source_stats()["exam_item"],
            {"edges_total": 0, "edges_active": 0, "eligible": 0, "used_in_rules": 0},
        )

        rst = svc.reset_config("suspected")
        self.assertEqual(rst["enabled_item_kinds"], ["lab", "exam", "symptom"])

        sources = {s["kind"]: s for s in svc.list_sources()}
        self.assertTrue(sources["exam_item"]["in_template"])
        self.assertFalse(sources["exam_item"]["engine_supported"])
        self.assertTrue(sources["lab"]["engine_supported"])

    def test_builtin_evidence_filters_gate_candidate_pool(self):
        """内置入选规则真实驱动候选池：非 DIAGNOSTIC 角色的依据边进不了候选。"""
        _seed_basis_edge(
            self.db, rel_id="r_support", lab_code="CKMB", lab_name="肌酸激酶同工酶",
            role="SUPPORT", evidence="肌酸激酶同工酶升高支持心肌损伤",
        )
        svc = RuleCategoryConfigService(self.db)
        rule_svc = RuleGenerationService(self.db)

        # 内置默认只取 DIAGNOSTIC：SUPPORT 边被挡，可用数同步为 0
        self.assertNotIn(
            "r_support",
            {c["edge_id"] for c in rule_svc.list_disease_candidates("I21.0", "suspected")},
        )
        self.assertEqual(svc.source_stats(rule_svc.evidence_eligible_counts("suspected"))["lab"]["eligible"], 0)

        # 配置层不提供关闭入口：入库的开关字段被忽略，过滤仍生效
        with self.db.connect() as conn:
            cols = {r["name"] for r in conn.execute("PRAGMA table_info(rule_category_configs)").fetchall()}
        if "evidence_filters_json" in cols:
            with self.db.connect() as conn:
                conn.execute(
                    "UPDATE rule_category_configs SET evidence_filters_json = ? "
                    "WHERE category = 'suspected'",
                    (json.dumps({"basis_role_only_diagnostic": False}),),
                )
        self.assertNotIn(
            "r_support",
            {c["edge_id"] for c in rule_svc.list_disease_candidates("I21.0", "suspected")},
        )

    def test_unsupported_disease_relations_not_listed(self):
        """引擎不支持的疾病关系不再出现在证据来源清单里（已从配置页移除灰名单）。"""
        now = utc_now()
        with self.db.connect() as conn:
            conn.execute(
                "INSERT INTO kg_relationships(id, doc_id, start_node_id, start_node_name, end_node_id, end_node_name, "
                "relation_type, relation_name, properties_json, status, created_at, updated_at) "
                "VALUES ('r_img1', 'doc1', 'node_I21.0', '急性心肌梗死', 'node_img1', '室间隔增厚', "
                "'DISEASE_HAS_IMAGEOLOGY', '影像学表现', '{}', 'active', ?, ?)",
                (now, now),
            )
        svc = RuleCategoryConfigService(self.db)
        stats = svc.source_stats()
        self.assertNotIn("disease_has_imageology", stats)
        self.assertEqual(stats["lab"]["edges_total"], 0)

        # 不在注册表里的来源不能被勾进分类
        with self.assertRaises(ValueError):
            svc.update_config("suspected", {"enabled_item_kinds": ["lab", "disease_has_imageology"]})

    async def test_differential_drafting_dirty_gate_simulation_and_must_rule_out_gate(self):
        """鉴别规则起草：保留气胸与心包炎、过滤空边/损伤/父子边、支持三态试算与高危必排审批闸。"""
        _seed_diff_edge(
            self.db,
            rel_id="rel_peri",
            src_code="I21.3",
            src_name="急性ST段抬高型心肌梗死",
            tgt_code="I30.9",
            tgt_name="急性心包炎",
            priority="COMMON",
            overlap_points="胸痛",
            diff_points="发热、心包摩擦音、PR段压低、ST段弓背向下型抬高",
            key_tests="超声心动图等影像学检查",
            evidence_text="急性心包炎表现为发热、心包摩擦音、PR段压低、ST段弓背向下型抬高。",
        )
        _seed_diff_edge(
            self.db,
            rel_id="rel_pneu",
            src_code="I21.3",
            src_name="急性ST段抬高型心肌梗死",
            tgt_code="J93.9",
            tgt_name="气胸",
            priority="MUST_RULE_OUT",
            overlap_points="胸痛",
            diff_points="患侧呼吸音减弱",
            key_tests="胸部CT（排除气胸）",
            evidence_text="气胸表现为突发胸痛和患侧呼吸音减弱。",
        )
        # Dirty edges matching live DB samples
        _seed_diff_edge(
            self.db,
            rel_id="rel_empty",
            src_code="I21.3",
            src_name="急性ST段抬高型心肌梗死",
            tgt_code="G45.9",
            tgt_name="短暂性脑缺血发作",
            diff_points="",
            key_tests="",
        )
        _seed_diff_edge(
            self.db,
            rel_id="rel_stopword",
            src_code="I21.3",
            src_name="急性ST段抬高型心肌梗死",
            tgt_code="T14.9",
            tgt_name="损伤",
            diff_points="STEMI有特征性心电图表现",
            key_tests="心电图",
        )
        _seed_diff_edge(
            self.db,
            rel_id="rel_parent",
            src_code="I21.3",
            src_name="急性ST段抬高型心肌梗死",
            tgt_code="I21.9",
            tgt_name="急性心肌梗死",
            overlap_points="急性心肌梗死",
            diff_points="IRA无阻塞",
            key_tests="冠脉造影",
        )

        llm = _FakeLLM(
            [
                json.dumps(
                    {
                        "items": [
                            {"item_name": "患侧呼吸音减弱", "item_kind": "symptom", "leaf_role": "SUPPORT_TARGET", "direction": "POS"},
                        ]
                    },
                    ensure_ascii=False,
                ),
                json.dumps(
                    {
                        "items": [
                            {"item_name": "PR段压低", "item_kind": "exam", "leaf_role": "SUPPORT_TARGET", "direction": "POS"},
                            {"item_name": "心包摩擦音", "item_kind": "symptom", "leaf_role": "SUPPORT_TARGET", "direction": "POS"},
                        ]
                    },
                    ensure_ascii=False,
                ),
            ]
        )
        svc = RuleGenerationService(self.db, llm)
        stats = await svc.generate_all(rule_category="differential")
        self.assertEqual(stats["created"], 2)

        listed = svc.list_rules(rule_category="differential")
        self.assertEqual(listed["total"], 2)
        by_target = {r["target_disease_name"]: r for r in listed["items"]}
        self.assertEqual(set(by_target.keys()), {"急性心包炎", "气胸"})
        self.assertNotIn("损伤", by_target)
        self.assertNotIn("短暂性脑缺血发作", by_target)
        self.assertNotIn("急性心肌梗死", by_target)

        # Strictly respects configured evidence sources (exam/lab basis + symptom): no SUGGEST_TEST check names injected
        peri = by_target["急性心包炎"]
        suggest_names = [l["lab_name"] for l in peri["condition"]["leaves"] if l["leaf_role"] == "SUGGEST_TEST"]
        self.assertEqual(suggest_names, [])
        peri_names = [l["lab_name"] for l in peri["condition"]["leaves"]]
        self.assertIn("PR段压低", peri_names)
        self.assertIn("心包摩擦音", peri_names)

        pneu = by_target["气胸"]
        self.assertEqual(pneu["priority"], "MUST_RULE_OUT")
        self.assertIn("must_rule_out_requires_human_review", pneu["quality_flags"])

        # Both mandatory workup and descriptive combinations require individual review.
        with self.db.connect() as conn:
            ac = RuleGenerationService.auto_confirm(conn, None, utc_now())
        self.assertEqual(ac["confirmed"], 0)
        self.assertEqual(ac["blocked"], 2)
        self.assertIn("diff_combination_review", peri["quality_flags"])
        self.assertEqual(peri["min_hit"], 2)
        self.assertTrue(svc.approve_rule(peri["id"])["ok"])

        # Differential simulation
        sim_pos = svc.simulate_rule(
            pneu["id"],
            [
                {"code": "患侧呼吸音减弱", "available": True, "dir": "POS"},
            ],
        )
        # A single descriptive sign preserves the high-risk reminder without
        # inflating a mandatory workup to high suspicion.
        self.assertEqual(sim_pos["diff_status"], "MUST_RULE_OUT")
        self.assertTrue(sim_pos["triggered"])
        self.assertIn("单项", sim_pos["explanation"])

        # Manual differential save with RULE_OUT_TARGET & simulate LOW_LIKELIHOOD
        saved = svc.save_rule(
            {
                "disease_code": "I21.3",
                "disease_name": "急性ST段抬高型心肌梗死",
                "rule_category": "differential",
                "target_disease_code": "I26.9",
                "target_disease_name": "急性肺动脉栓塞",
                "priority": "MUST_RULE_OUT",
                "diff_summary": "D-二聚体正常可协助排除急性肺栓塞",
                "leaves": [
                    {
                        "item_kind": "lab",
                        "item_code": "DDIMER",
                        "item_name": "D-二聚体",
                        "leaf_role": "RULE_OUT_TARGET",
                        "judgment": {"kind": "direction", "direction": "NEG"},
                    },
                    {
                        "item_kind": "exam",
                        "item_code": "ctpa",
                        "item_name": "CTPA",
                        "leaf_role": "SUGGEST_TEST",
                        "judgment": {"kind": "direction", "direction": "POS"},
                    },
                ],
                "approve": True,
            }
        )
        self.assertTrue(saved["ok"])
        sim_out = svc.simulate_rule(
            saved["id"],
            [
                {"code": "DDIMER", "available": True, "dir": "NEG"},
                {"code": "ctpa", "available": True, "dir": "NEG"},
            ],
        )
        self.assertEqual(sim_out["diff_status"], "LOW_LIKELIHOOD")

    async def test_differential_test_case_uses_target_disease_code(self):
        """试算基线里的编码必须是**待鉴别疾病**的码。

        回归：此前把源疾病的码配上了目标疾病的名，界面显示「命中 气胸（I21.3）」
        ——I21.3 是 STEMI 的码，气胸是 J93.9。
        """
        _seed_diff_edge(
            self.db, rel_id="rel_pneu_code", src_code="I21.3", src_name="急性ST段抬高型心肌梗死",
            tgt_code="J93.9", tgt_name="气胸", overlap_points="胸痛", diff_points="患侧呼吸音减弱",
            key_tests="胸部CT", evidence_text="气胸表现为突发胸痛和患侧呼吸音减弱。",
        )
        svc = RuleGenerationService(self.db, llm=None)
        await svc.generate_all(rule_category="differential")
        rule = svc.list_rules(rule_category="differential")["items"][0]
        self.assertEqual(rule["target_disease_code"], "J93.9")
        expected = rule["test_case"]["expected"]
        self.assertIn("气胸", expected)
        self.assertIn("J93.9", expected)
        self.assertNotIn("I21.3", expected)

    async def test_self_referential_leaf_is_dropped_and_rule_pruned(self):
        """叶子名 == 目标疾病名 是同义反复（"有高血压则考虑高血压"），必须剔除。

        剔完不够 min_leaves 的规则整条不起草；还有其他真实鉴别要点的照常起草。
        """
        # HCM → 高血压：唯一要点就是"高血压"本身 → 整条不起草
        _seed_diff_edge(
            self.db, rel_id="rel_htn", src_code="I42.2", src_name="肥厚型心肌病",
            tgt_code="I10", tgt_name="高血压", overlap_points="心肌肥厚", diff_points="高血压",
            evidence_text="高血压性心肌肥厚患者有长期高血压病史。",
        )
        # HCM → 主动脉瓣狭窄：要点里一个同名叶子 + 一个真实叶子 → 只留真实叶子
        _seed_diff_edge(
            self.db, rel_id="rel_as", src_code="I42.2", src_name="肥厚型心肌病",
            tgt_code="I35.0", tgt_name="主动脉瓣狭窄", overlap_points="收缩期杂音",
            diff_points="主动脉瓣狭窄、跨瓣压差增大", evidence_text="主动脉瓣狭窄者跨瓣压差增大。",
        )
        svc = RuleGenerationService(self.db, llm=None)
        await svc.generate_all(rule_category="differential")
        by_target = {r["target_disease_name"]: r for r in svc.list_rules(rule_category="differential")["items"]}
        self.assertNotIn("高血压", by_target)
        self.assertIn("主动脉瓣狭窄", by_target)
        leaf_names = [l["lab_name"] for l in by_target["主动脉瓣狭窄"]["condition"]["leaves"]]
        self.assertNotIn("主动脉瓣狭窄", leaf_names)
        self.assertIn("跨瓣压差增大", leaf_names)

    def test_sync_rules_writes_extended_columns_and_preserves_biz_override(self):
        """Oracle 同步：写入新列、执行幂等 ALTER、并对 BIZ_OVERRIDE 跳过覆盖。"""
        _seed_basis_edge(self.db, rel_id="r1", lab_code="CTN", lab_name="肌钙蛋白")
        svc = RuleGenerationService(self.db)
        saved = svc.save_rule(
            {
                "disease_code": "I21.0",
                "disease_name": "急性心肌梗死",
                "rule_category": "differential",
                "target_disease_code": "I30.9",
                "target_disease_name": "急性心包炎",
                "priority": "MUST_RULE_OUT",
                "diff_summary": "PR段压低与心包摩擦音",
                "leaves": [
                    {
                        "item_kind": "exam",
                        "item_code": "pr_depress",
                        "item_name": "PR段压低",
                        "leaf_role": "SUPPORT_TARGET",
                        "judgment": {"kind": "direction", "direction": "POS"},
                    },
                    {
                        "item_kind": "exam",
                        "item_code": "friction_rub",
                        "item_name": "心包摩擦音",
                        "leaf_role": "SUPPORT_TARGET",
                        "judgment": {"kind": "direction", "direction": "POS"},
                    },
                ],
                "approve": True,
            }
        )
        self.assertTrue(saved["ok"])
        sync_svc = BusinessSyncService(self.db, self.settings)
        fake = FakeOracleConn(fetchone_results=[None], fetchall_results=[[]])
        with patch.object(sync_svc, "_connect", return_value=fake):
            res = sync_svc.sync_rules()
        self.assertEqual(res["inserted"], 1)
        self.assertEqual(res["leaves"], 2)
        sqls = fake.cursor_obj.executed
        self.assertTrue(any("ALTER TABLE ZYCDSS.KG_RULES ADD (RULE_CATEGORY" in s for s, _ in sqls))
        rule_ins = [(s, p) for s, p in sqls if "INSERT INTO ZYCDSS.KG_RULES" in s][0]
        self.assertIn("RULE_CATEGORY", rule_ins[0])
        self.assertIn("differential", rule_ins[1])
        self.assertIn("I30.9", rule_ins[1])
        self.assertIn("MUST_RULE_OUT", rule_ins[1])
        leaf_ins = [(s, p) for s, p in sqls if "INSERT INTO ZYCDSS.KG_RULE_LEAVES" in s][0]
        self.assertIn("LEAF_ROLE", leaf_ins[0])
        self.assertIn("SUPPORT_TARGET", leaf_ins[1])

        # Verify BIZ_OVERRIDE skipped
        fake_locked = FakeOracleConn(fetchone_results=[(saved["id"], "BIZ_OVERRIDE")], fetchall_results=[[]])
        with patch.object(sync_svc, "_connect", return_value=fake_locked):
            res2 = sync_svc.sync_rules()
        self.assertEqual(res2["skipped_locked"], 1)
        self.assertEqual(res2["inserted"], 0)

    async def test_generate_for_docs_by_disease_auto_drafts_differential_rules_with_focus_and_batch_isolation(self):
        """聚焦多文档抽取自动链路：即使病种只有鉴别边也能被发现，按 focus + edge_ids_by_doc 跨文档起草鉴别规则。"""
        now = utc_now()
        # doc1 & doc2 贡献肥厚型心肌病（I42.200）的两条鉴别边；doc_out 是批外边；肺栓塞是批内非聚焦病种。
        _seed_diff_edge(
            self.db,
            rel_id="rel_hcm_as",
            src_code="I42.200",
            src_name="肥厚型心肌病",
            tgt_code="I35.000",
            tgt_name="主动脉瓣狭窄",
            priority="COMMON",
            overlap_points="左心室壁增厚",
            diff_points="跨瓣压差增大",
            key_tests="超声心动图",
            evidence_text="主动脉瓣狭窄可引起继发性左心室壁增厚，需经超声心动图鉴别。",
        )
        _seed_diff_edge(
            self.db,
            rel_id="rel_hcm_cp",
            src_code="I42.200",
            src_name="肥厚型心肌病",
            tgt_code="I31.100",
            tgt_name="缩窄性心包炎",
            priority="MUST_RULE_OUT",
            overlap_points="呼吸困难",
            diff_points="心包钙化、需行心内导管检查鉴别",
            key_tests="心导管和造影检查",
            evidence_text="缩窄性心包炎需行心内导管检查鉴别。",
        )
        _seed_diff_edge(
            self.db,
            rel_id="rel_hcm_outside",
            src_code="I42.200",
            src_name="肥厚型心肌病",
            tgt_code="I10.000",
            tgt_name="高血压",
            diff_points="长期高血压病史",
            key_tests="动态血压监测",
            evidence_text="需排除高血压引起的继发性左室肥厚。",
        )
        _seed_diff_edge(
            self.db,
            rel_id="rel_pe_pneu",
            src_code="I26.900",
            src_name="肺栓塞",
            tgt_code="J93.900",
            tgt_name="气胸",
            diff_points="患侧呼吸音减弱",
            key_tests="胸部CT",
            evidence_text="肺栓塞需与气胸鉴别。",
        )
        with self.db.connect() as conn:
            conn.execute("UPDATE kg_relationships SET doc_id = 'doc2' WHERE id = 'rel_hcm_cp'")
            conn.execute("UPDATE kg_relationships SET doc_id = 'doc_out' WHERE id = 'rel_hcm_outside'")
            conn.execute("UPDATE kg_relationships SET doc_id = 'doc1' WHERE id = 'rel_pe_pneu'")

        svc = RuleGenerationService(self.db, llm=None)
        stats = await svc.generate_for_docs_by_disease(
            ["doc1", "doc2"],
            focus_diseases=["肥厚型心肌病 (I42.200)"],
            edge_ids_by_doc={
                "doc1": {"rel_hcm_as", "rel_pe_pneu"},
                "doc2": {"rel_hcm_cp"},
            },
        )
        self.assertEqual(stats["diseases"], 1)
        self.assertEqual(stats["diff_created"], 2)
        self.assertEqual(stats["created"], 2)

        listed = svc.list_rules(rule_category="differential")
        self.assertEqual(listed["total"], 2)
        targets = {(r["disease_code"], r["target_disease_name"]) for r in listed["items"]}
        self.assertEqual(targets, {("I42.200", "主动脉瓣狭窄"), ("I42.200", "缩窄性心包炎")})

    async def test_generate_for_doc_local_only_reads_consolidated_kg_rel_sources_for_differential(self):
        """单文档纯图谱抽取（local_only=True）：归并到旧 doc1 边的 doc2 鉴别贡献也能通过 kg_rel_sources 起草。"""
        now = utc_now()
        _seed_diff_edge(
            self.db,
            rel_id="rel_shared_diff",
            src_code="I42.200",
            src_name="肥厚型心肌病",
            tgt_code="I35.000",
            tgt_name="主动脉瓣狭窄",
            diff_points="主动脉瓣跨瓣压差升高",
            key_tests="超声心动图",
            evidence_text="doc1 原文",
        )
        _seed_diff_edge(
            self.db,
            rel_id="rel_pending_local",
            src_code="I42.200",
            src_name="肥厚型心肌病",
            tgt_code="I10.000",
            tgt_name="高血压",
            diff_points="对称性肥厚",
            key_tests="动态血压",
            evidence_text="doc1 原文",
        )
        with self.db.connect() as conn:
            conn.execute(
                "INSERT INTO kg_rel_sources(rel_id, doc_id, relation_name, properties_json, evidence_json, status, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    "rel_shared_diff",
                    "doc2",
                    "鉴别诊断",
                    json.dumps(
                        {
                            "priority": "MUST_RULE_OUT",
                            "diff_points": "主动脉瓣口面积缩小",
                            "key_tests": "经胸超声心动图",
                            "evidence_text": "doc2 指出主动脉瓣狭窄可见瓣口面积缩小。",
                        },
                        ensure_ascii=False,
                    ),
                    json.dumps({"quote": "doc2 指出主动脉瓣狭窄可见瓣口面积缩小。"}, ensure_ascii=False),
                    "active",
                    now,
                ),
            )
            # doc2 对另一条共享边的贡献为 pending，local_only=True 时不得起草
            conn.execute(
                "INSERT INTO kg_rel_sources(rel_id, doc_id, relation_name, properties_json, evidence_json, status, updated_at) "
                "VALUES (?, ?, ?, '{}', '{}', 'pending', ?)",
                ("rel_pending_local", "doc2", "鉴别诊断", now),
            )

        svc = RuleGenerationService(self.db, llm=None)
        stats = await svc.generate_for_doc("doc2", local_only=True)
        self.assertEqual(stats["diseases"], 1)
        self.assertEqual(stats["diff_created"], 1)

        listed = svc.list_rules(doc_id="doc2", rule_category="differential")
        self.assertEqual(listed["total"], 1)
        rule = listed["items"][0]
        self.assertEqual(rule["target_disease_name"], "主动脉瓣狭窄")
        self.assertEqual(rule["priority"], "MUST_RULE_OUT")
        self.assertIn("主动脉瓣口面积缩小", rule["diff_summary"])

    async def test_task_service_focused_extraction_auto_drafts_differential_and_snapshots_results(self):
        """端到端 TaskService 聚焦抽取：完成后自动生成鉴别规则，且任务结果快照含完整鉴别字段。"""
        from app.services.task_service import TaskService

        now = utc_now()
        with self.db.connect() as conn:
            conn.execute(
                "INSERT OR IGNORE INTO documents(id, filename, title, mime_type, status, file_path, parsed_path, created_at, updated_at) "
                "VALUES ('doc1', 'doc1.pdf', 'doc1', 'application/pdf', 'parsed', '', '', ?, ?)",
                (now, now),
            )
        _seed_diff_edge(
            self.db,
            rel_id="rel_e2e_diff",
            src_code="I42.200",
            src_name="肥厚型心肌病",
            tgt_code="I31.100",
            tgt_name="缩窄性心包炎",
            priority="MUST_RULE_OUT",
            diff_points="心包增厚钙化",
            key_tests="心导管检查",
            evidence_text="缩窄性心包炎可见心包增厚钙化，必要时行心导管检查。",
        )

        class _FakeDocSvc:
            def get_document(self, doc_id: str):
                return {"id": doc_id, "filename": f"{doc_id}.pdf", "status": "parsed"}

            def needs_parse(self, doc):
                return False

        class _FakeKC:
            def get_template(self, tid: str):
                return {"id": tid, "name": "tpl", "template_type": "graph", "payload": {}}

            async def extract_document(self, **kwargs):
                return {
                    "status": "success",
                    "node_count": 2,
                    "relationship_count": 1,
                    "message": "items=0 sections=0 nodes=2(active=2 rejected=0) rels=1(active=1)",
                    "stats": {"node_active": 2, "node_pending": 0, "node_rejected": 0},
                    "graph_ids": ({"node_src_I42.200", "node_tgt_I31.100_rel_e2e_diff"}, {"rel_e2e_diff"}),
                }

        rule_svc = RuleGenerationService(self.db, llm=None)
        self.settings.llm_api_url = "http://fake-llm/v1"
        ts = TaskService(self.db, self.settings, _FakeDocSvc(), _FakeKC())
        ts._rule_generation = rule_svc

        submitted = await ts.submit_extraction(
            doc_id=None,
            doc_ids=["doc1"],
            knowledge_template_id=None,
            graph_template_id="tpl_g",
            knowledge_type="9999",
            focus_diseases=["肥厚型心肌病 (I42.200)"],
        )
        await ts._tasks[submitted["job_id"]]

        # 1) 规则工作台直接可见自动生成的鉴别规则
        listed = rule_svc.list_rules(disease_code="I42.200", rule_category="differential")
        self.assertEqual(listed["total"], 1)
        self.assertEqual(listed["items"][0]["target_disease_name"], "缩窄性心包炎")

        # 2) 任务结果快照同样包含鉴别规则及元数据
        snap = ts.get_document_result(submitted["job_id"], "doc1")
        self.assertEqual(len(snap["rules"]), 1)
        snap_rule = snap["rules"][0]
        self.assertEqual(snap_rule["rule_category"], "differential")
        self.assertEqual(snap_rule["target_disease_name"], "缩窄性心包炎")
        self.assertEqual(snap_rule["priority"], "MUST_RULE_OUT")
        self.assertIn("鉴别「缩窄性心包炎」", snap_rule["condition_text"])

    async def test_differential_dict_anchoring_strict_evidence_boundary_and_updates_in_place(self):
        """回归（Danon病 / 血色病 / 糖原贮积病场景）：
        - 严格遵守证据来源边界：仅输出检验依据(lab_subitem)/检查依据(exam_basis)/症状(symptom)，不绕过配置塞入检查/检验项目(SUGGEST_TEST)；
        - 拒绝把疾病名（肝硬化/糖尿病）误当症状；
        - 拒绝把与 overlap_points 同义重叠的所见（左心室壁肥厚 -> 左心室壁增厚）当鉴别条件；
        - 纯 key_tests 无鉴别要点边（缩窄性心包炎）及纯长句无依据边不起草垃圾规则；
        - 重跑时原地更新未锁定旧草稿不产生重复。
        """
        now = utc_now()
        with self.db.connect() as conn:
            conn.execute(
                "CREATE TABLE IF NOT EXISTS nlp_lexicon_terms ("
                "id TEXT PRIMARY KEY, code TEXT NOT NULL DEFAULT '', term TEXT NOT NULL, "
                "synonyms_json TEXT NOT NULL DEFAULT '[]', category TEXT NOT NULL DEFAULT 'disease', "
                "icd_category TEXT NOT NULL DEFAULT '', is_core INTEGER NOT NULL DEFAULT 0, "
                "extra_json TEXT NOT NULL DEFAULT '{}', created_at TEXT NOT NULL, updated_at TEXT NOT NULL)"
            )
            lex_rows = [
                ("lex_ck", "L101321", "血清肌酸激酶", "[]", "lab"),
                ("lex_chol", "S100517", "胆碱酯酶", "[]", "lab_subitem"),
                ("lex_gene", "L103389", "基因检测", "[]", "lab"),
                ("lex_dev", "Z100656", "发育迟缓", "[]", "symptom"),
                ("lex_skin", "Z101890", "皮肤色素沉着", "[]", "symptom"),
                ("lex_cirr_sym", "Z100869", "肝硬化", "[]", "symptom"),
                ("lex_cirr_dis", "K74.100", "肝硬化", "[]", "disease"),
                ("lex_lvh_eb", "左心室壁增厚", "左心室壁增厚", json.dumps(["左心室壁肥厚"], ensure_ascii=False), "exam_basis"),
            ]
            for lid, code, term, syns, cat in lex_rows:
                conn.execute(
                    "INSERT INTO nlp_lexicon_terms(id, code, term, synonyms_json, category, created_at, updated_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (lid, code, term, syns, cat, now, now),
                )
            conn.execute(
                "INSERT INTO kg_nodes(id, doc_id, label, name, code, dict_term_code, properties_json, status, created_at, updated_at) "
                "VALUES ('n_lvh', 'doc1', 'ExamBasis', '左心室高电压', '', '', '{}', 'pending', ?, ?)",
                (now, now),
            )
            conn.execute(
                "INSERT INTO kg_nodes(id, doc_id, label, name, code, dict_term_code, properties_json, status, created_at, updated_at) "
                "VALUES ('n_cath', 'doc1', 'Check', '心导管和造影检查', '', '', '{}', 'active', ?, ?)",
                (now, now),
            )

        # 1) Danon病：包含病理染色/长句 + 真实证据（左心室高电压、发育迟缓）+ key_tests（不应注入）
        _seed_diff_edge(
            self.db,
            rel_id="rel_danon",
            src_code="I42.200",
            src_name="肥厚型心肌病",
            tgt_code="E74.000",
            tgt_name="Danon病",
            priority="COMMON",
            overlap_points="左心室壁肥厚",
            diff_points=(
                "Danon病心肌细胞内可见嗜碱性颗粒，可以被非特异性酯酶和乙酰胆碱酯酶染色，"
                "过碘酸雪夫染色阳性，电镜检查可见自噬体堆积；X连锁显性遗传，伴骨骼肌病、智力发育迟缓；"
                "严重左心室壁肥厚，女性室壁厚度常达30 mm以上；心电图左心室高电压明显"
            ),
            key_tests="非特异性酯酶和乙酰胆碱酯酶染色、血清肌酸激酶、基因检测",
            evidence_text="Danon病心肌细胞内可见嗜碱性颗粒...",
        )
        # 2) 血色病：包含真实症状（皮肤色素沉着）+ 疾病伪症状（肝硬化）+ key_tests（基因检测）
        _seed_diff_edge(
            self.db,
            rel_id="rel_hemo",
            src_code="I42.200",
            src_name="肥厚型心肌病",
            tgt_code="E83.101",
            tgt_name="血色病",
            priority="COMMON",
            overlap_points="左心室壁增厚",
            diff_points="全身皮肤色素沉着、肝硬化",
            key_tests="基因检测",
            evidence_text="血色病可有全身皮肤色素沉着及肝硬化。",
        )
        # 3) 缩窄性心包炎：无 diff_points，仅有 key_tests -> 严格遵守证据来源边界，不起草纯检查项规则
        _seed_diff_edge(
            self.db,
            rel_id="rel_cp",
            src_code="I42.200",
            src_name="肥厚型心肌病",
            tgt_code="I31.100",
            tgt_name="缩窄性心包炎",
            priority="COMMON",
            diff_points="",
            key_tests="心导管和造影检查",
            evidence_text="需与缩窄性心包炎鉴别。",
        )
        # 4) 纯叙述文本边：无任何可对码术语也无有效依据 -> 不起草
        _seed_diff_edge(
            self.db,
            rel_id="rel_prose_only",
            src_code="I42.200",
            src_name="肥厚型心肌病",
            tgt_code="G71.900",
            tgt_name="神经肌肉病",
            priority="COMMON",
            diff_points="属于非肌小节蛋白基因突变引起的肥厚型心肌病病因",
            key_tests="",
            evidence_text="其余为非肌小节蛋白基因突变引起。",
        )

        svc = RuleGenerationService(self.db, llm=None)
        stats = await svc.generate_all(disease_code="I42.200", rule_category="differential")
        self.assertEqual(stats["created"], 2)

        listed = svc.list_rules(disease_code="I42.200", rule_category="differential")
        by_target = {r["target_disease_name"]: r for r in listed["items"]}
        self.assertEqual(set(by_target.keys()), {"Danon病", "血色病"})
        self.assertNotIn("缩窄性心包炎", by_target)
        self.assertNotIn("神经肌肉病", by_target)

        danon = by_target["Danon病"]
        danon_leaves = danon["condition"]["leaves"]
        danon_names = [lf["lab_name"] for lf in danon_leaves]
        # 禁止长句伪指标、染色误命中、同义重叠所见（左心室壁肥厚->左心室壁增厚）及 SUGGEST_TEST 检查项目
        self.assertNotIn("X连锁显性遗传", danon_names)
        self.assertNotIn("Danon病心肌细胞内可见嗜碱性颗粒", danon_names)
        self.assertNotIn("女性室壁厚度常达30 mm以上", danon_names)
        self.assertNotIn("胆碱酯酶", danon_names)
        self.assertNotIn("左心室壁增厚", danon_names)
        self.assertNotIn("基因检测", danon_names)
        self.assertNotIn("血清肌酸激酶", danon_names)
        self.assertEqual([lf for lf in danon_leaves if lf["leaf_role"] == "SUGGEST_TEST"], [])
        # 必须包含真实检查依据与症状
        self.assertIn("左心室高电压", danon_names)
        self.assertIn("发育迟缓", danon_names)
        self.assertIn("X连锁显性遗传", danon["diff_summary"])

        # 血色病：保留皮肤色素沉着，剔除被医院症状字典污染的疾病词「肝硬化」及检查项「基因检测」
        hemo_names = [lf["lab_name"] for lf in by_target["血色病"]["condition"]["leaves"]]
        self.assertEqual(hemo_names, ["皮肤色素沉着"])

        # 模拟验证：多叶子共享 edge_id 时按 leaf_index 精准隔离
        sim_findings = [
            {
                "leaf_index": idx,
                "leaf_role": lf["leaf_role"],
                "code": lf["lab_code"],
                "name": lf["lab_name"],
                "available": idx != 0,
                "dir": "POS",
            }
            for idx, lf in enumerate(danon_leaves)
        ]
        sim_res = svc.simulate_rule(danon["id"], sim_findings)
        self.assertIsNone(sim_res["leaf_results"][0]["matched"])
        self.assertTrue(sim_res["leaf_results"][1]["matched"])

        # 重跑起草（修改上游边内容后）：原地更新未锁定旧草稿，不产生重复行
        with self.db.connect() as conn:
            conn.execute(
                "UPDATE kg_relationships SET properties_json = ? WHERE id = 'rel_hemo'",
                (
                    json.dumps(
                        {"priority": "MUST_RULE_OUT", "diff_points": "全身皮肤色素沉着、发育迟缓", "evidence_text": "更新"},
                        ensure_ascii=False,
                    ),
                ),
            )
        stats2 = await svc.generate_all(disease_code="I42.200", rule_category="differential")
        self.assertEqual(stats2["created"], 0)
        self.assertEqual(stats2["staled"], 1)
        listed2 = svc.list_rules(disease_code="I42.200", rule_category="differential")
        self.assertEqual(listed2["total"], 2)

        # differential_stats 正确反映图谱鉴别边数量与已生成规则数
        app = FastAPI()
        cfg_svc = RuleCategoryConfigService(self.db)
        std_svc = BasisStandardService(self.db)
        app.include_router(router)
        app.dependency_overrides[get_rule_category_config_service] = lambda: cfg_svc
        app.dependency_overrides[get_rule_generation_service] = lambda: svc
        app.dependency_overrides[get_basis_standard_service] = lambda: std_svc
        client = TestClient(app)
        cfg_res = client.get("/knowledge/rule-category-configs").json()["items"]
        diff_cfg = next(c for c in cfg_res if c["category"] == "differential")
        self.assertEqual(diff_cfg["differential_stats"]["edges_total"], 4)
        self.assertEqual(diff_cfg["differential_stats"]["edges_active"], 4)
        self.assertEqual(diff_cfg["differential_stats"]["eligible"], 3)
        self.assertEqual(diff_cfg["differential_stats"]["rules_count"], 2)

    def test_exam_basis_noise_rejected_and_clean_finding_auto_registered(self):
        """检查依据过滤设备/缺证据噪声，正经有证据所见自动补进本地词典并激活。"""
        from app.services.exam_basis_dict import ExamBasisDict

        ExamBasisDict.invalidate()
        kc = KnowledgeCenterService(self.db, self.settings)
        now = utc_now()
        with self.db.connect() as conn:
            conn.execute(
                "INSERT INTO documents(id, filename, title, mime_type, status, file_path, created_at, updated_at) "
                "VALUES ('doc_hcm_basis', 'hcm.md', 'HCM指南', 'text/markdown', 'parsed', 'hcm.md', ?, ?)",
                (now, now),
            )
            conn.execute(
                "INSERT INTO chunks(id, doc_id, doc_title, content, page_no, section_title, chunk_index, metadata_json, created_at) "
                "VALUES ('chk_hcm_1', 'doc_hcm_basis', 'HCM指南', ?, 1, '诊断', 0, '{}', ?)",
                ("肥厚型心肌病心电图常表现为左心室高电压。肥厚型心肌病常规行12导联心电图。随访行超声心动图LVEF及LVOTG监测。", now),
            )
        node_classes = [
            {"classCode": "Disease", "className": "疾病", "properties": []},
            {"classCode": "ExamBasis", "className": "检查依据", "properties": []},
            {"classCode": "LabBasis", "className": "检验依据", "properties": []},
        ]
        rel_templates = [
            {"relationCode": "DISEASE_HAS_EXAM_BASIS", "relationName": "检查依据",
             "sourceClassCode": "Disease", "targetClassCode": "ExamBasis"},
            {"relationCode": "DISEASE_HAS_LAB_BASIS", "relationName": "检验依据",
             "sourceClassCode": "Disease", "targetClassCode": "LabBasis"},
        ]
        parsed = {
            "nodes": [
                {"label": "Disease", "name": "肥厚型心肌病"},
                {"label": "ExamBasis", "name": "12导联心电图"},
                {"label": "ExamBasis", "name": "12导联心电图和超声心动图"},
                {"label": "ExamBasis", "name": "左心室高电压"},
                {"label": "ExamBasis", "name": "无证据所见"},
                {"label": "LabBasis", "name": "超声心动图LVEF及LVOTG监测"},
            ],
            "relationships": [
                {"start": "肥厚型心肌病", "type": "DISEASE_HAS_EXAM_BASIS", "end": "左心室高电压",
                 "evidence": "肥厚型心肌病心电图常表现为左心室高电压。",
                 "properties": {"polarity": "POS", "role": "DIAGNOSTIC", "evidence_text": "肥厚型心肌病心电图常表现为左心室高电压。"}},
                {"start": "肥厚型心肌病", "type": "DISEASE_HAS_EXAM_BASIS", "end": "12导联心电图",
                 "evidence": "肥厚型心肌病常规行12导联心电图。"},
                {"start": "肥厚型心肌病", "type": "DISEASE_HAS_LAB_BASIS", "end": "超声心动图LVEF及LVOTG监测",
                 "evidence": "随访行超声心动图LVEF及LVOTG监测。"},
            ],
        }
        entity_info = {
            ("Disease", "肥厚型心肌病"): {"evidence": "肥厚型心肌病心电图常表现为左心室高电压。", "section": "诊断"},
            ("ExamBasis", "左心室高电压"): {"evidence": "肥厚型心肌病心电图常表现为左心室高电压。", "section": "诊断"},
            ("ExamBasis", "12导联心电图"): {"evidence": "肥厚型心肌病常规行12导联心电图。", "section": "诊断"},
            ("ExamBasis", "12导联心电图和超声心动图"): {"evidence": "", "section": "诊断"},
            ("ExamBasis", "无证据所见"): {"evidence": "", "section": "诊断"},
            ("LabBasis", "超声心动图LVEF及LVOTG监测"): {"evidence": "随访行超声心动图LVEF及LVOTG监测。", "section": "随访"},
        }
        nodes_out, rels_out = kc._persist_graph(
            "doc_hcm_basis", parsed, node_classes, rel_templates, entity_info=entity_info,
        )
        by_name = {n["name"]: n for n in nodes_out}
        # 明显噪声（检查设备名 / 缺证据 / 影像监测进检验依据）全部拒掉
        self.assertEqual(by_name["12导联心电图"]["status"], "rejected")
        self.assertEqual(by_name["12导联心电图和超声心动图"]["status"], "rejected")
        self.assertEqual(by_name["无证据所见"]["status"], "rejected")
        self.assertEqual(by_name["超声心动图LVEF及LVOTG监测"]["status"], "rejected")
        # 正经有证据所见自动补进 exam_basis 词典并激活
        self.assertEqual(by_name["左心室高电压"]["status"], "active")
        self.assertTrue(bool(by_name["左心室高电压"]["code"]))
        self.assertIsNotNone(ExamBasisDict.lookup(self.db, "左心室高电压"))
        lvh_rel = next(r for r in rels_out if r["end_node_name"] == "左心室高电压")
        self.assertEqual(lvh_rel["status"], "active")

    async def test_differential_blocks_generic_symptom_truncation_and_supports_thresholds_and_subsection_context(self):
        """回归（肥厚型心肌病鉴别场景）：
        - 禁止把「收缩功能障碍」截断错配为通用症状脏词「功能障碍」；
        - causal overlap_points 不误杀「生长激素」「胰岛素样生长因子I」；
        - 支持从标准词表候选做语义对码（心腔扩张不能推断具体部位，左心室壁均匀肥厚->左心室对称性肥厚）；
        - 支持鉴别阈值口径（如主动脉瓣狭窄 室壁厚度≤15 mm -> absolute <= 15 mm）；
        - 边 diff_points 只有总述空话时，能自动召回指南对应小节（4.4.7 淀粉样变 / 4.2.4 超声）里的真实检查依据。
        """
        from app.services import exam_basis_dict

        exam_basis_dict.ExamBasisDict.invalidate()
        exam_basis_dict.seed_into_mirror(self.db)
        now = utc_now()
        with self.db.connect() as conn:
            conn.execute(
                "INSERT OR IGNORE INTO documents(id, filename, title, mime_type, status, file_path, created_at, updated_at) "
                "VALUES ('doc1', 'hcm.pdf', 'HCM指南', 'application/pdf', 'parsed', 'hcm.pdf', ?, ?)",
                (now, now),
            )
            conn.execute(
                "INSERT OR IGNORE INTO nlp_lexicon_terms(id, code, term, synonyms_json, category, created_at, updated_at) "
                "VALUES "
                "('sym_dysfunc', 'Z100810', '功能障碍', '[]', 'symptom', ?, ?),"
                "('lab_gh', '8313', '生长激素', '[]', 'lab_subitem', ?, ?),"
                "('lab_igf1', '8303', '胰岛素样生长因子I', '[]', 'lab_subitem', ?, ?)",
                (now, now, now, now, now, now),
            )
            chunks = [
                (
                    "ec_1", "doc1", 1,
                    "4.2.1 心电图\n如果左心室壁增厚伴肢体导联低电压，则倾向诊断心脏淀粉样变。",
                ),
                (
                    "ec_2", "doc1", 2,
                    "4.2.4 超声心动图\n心肌呈斑点或颗粒状回声、少量心包积液、LVEF轻度减低伴限制性充盈多提示淀粉样变。",
                ),
                (
                    "ec_3", "doc1", 3,
                    "4.4.2 主动脉瓣狭窄和先天性主动脉瓣下隔膜\n"
                    "主动脉瓣狭窄中20%~30%合并不对称性心肌肥厚，心肌肥厚的程度通常相对较轻（室壁厚度≤15 mm），"
                    "主动脉瓣狭窄程度常为中度以上，而HCM患者一般无明显的主动脉瓣病变。",
                ),
                (
                    "ec_4", "doc1", 4,
                    "4.4.5 内分泌异常\n"
                    "肢端肥大症时由于生长激素和胰岛素样生长因子-1分泌过多，会刺激肌小节蛋白合成从而导致心肌肥厚，"
                    "通常为左心室壁均匀肥厚伴有心腔扩张，且较早出现严重的收缩功能障碍，检测生长激素及生长因子水平可以鉴别。",
                ),
            ]
            for cid, did, cidx, content in chunks:
                conn.execute(
                    "INSERT INTO chunks(id, doc_id, doc_title, content, page_no, section_title, chunk_index, metadata_json, created_at) "
                    "VALUES (?, ?, 'HCM指南', ?, ?, '', ?, '{}', ?)",
                    (cid, did, content, cidx, cidx, now),
                )

        _seed_diff_edge(
            self.db,
            rel_id="rel_hcm_acro",
            src_code="I42.200",
            src_name="肥厚型心肌病",
            tgt_code="E22.001",
            tgt_name="肢端肥大症",
            overlap_points="生长激素和胰岛素样生长因子-1分泌过多刺激肌小节蛋白合成导致心肌肥厚",
            diff_points="通常为左心室壁均匀肥厚伴有心腔扩张，且较早出现严重的收缩功能障碍",
            evidence_text="肢端肥大症时由于生长激素和胰岛素样生长因子-1分泌过多，会刺激肌小节蛋白合成从而导致心肌肥厚，通常为左心室壁均匀肥厚伴有心腔扩张，且较早出现严重的收缩功能障碍，检测生长激素及生长因子水平可以鉴别。",
        )
        _seed_diff_edge(
            self.db,
            rel_id="rel_hcm_amyloid",
            src_code="I42.200",
            src_name="肥厚型心肌病",
            tgt_code="E85.900",
            tgt_name="淀粉样变",
            overlap_points="可单独导致或伴有左心室壁肥厚",
            diff_points="代谢性疾病或系统性疾病，在治疗上与HCM存在本质区别",
            evidence_text="部分代谢性疾病或系统性疾病，包括淀粉样变、糖原贮积病，会单独导致或伴有左心室壁肥厚。",
        )
        _seed_diff_edge(
            self.db,
            rel_id="rel_hcm_as",
            src_code="I42.200",
            src_name="肥厚型心肌病",
            tgt_code="I35.000",
            tgt_name="主动脉瓣狭窄",
            overlap_points="主动脉瓣狭窄中20%~30%合并不对称性心肌肥厚",
            diff_points="主动脉瓣狭窄心肌肥厚程度通常相对较轻（室壁厚度≤15 mm），主动脉瓣狭窄程度常为中度以上",
            evidence_text="主动脉瓣狭窄中20%~30%合并不对称性心肌肥厚，心肌肥厚的程度通常相对较轻（室壁厚度≤15 mm），主动脉瓣狭窄程度常为中度以上。",
        )

        # Ordered by target_disease_name: 主动脉瓣狭窄, 淀粉样变, 肢端肥大症
        llm = _FakeLLM(
            [
                json.dumps(
                    {
                        "reason": "主动脉瓣狭窄所致肥厚通常较轻（室壁厚度≤15 mm），可与典型肥厚型心肌病区分。",
                        "items": [
                            {
                                "item_name": "左心室壁增厚",
                                "source_phrase": "室壁厚度≤15 mm",
                                "item_kind": "exam",
                                "leaf_role": "SUPPORT_TARGET",
                                "direction": "POS",
                                "operator": "<=",
                                "value": 15,
                                "unit": "mm",
                            },
                        ],
                    },
                    ensure_ascii=False,
                ),
                json.dumps(
                    {
                        "reason": "肢体导联低电压合并心肌颗粒状回声及心包积液高度提示心脏淀粉样变。",
                        "items": [
                            {"item_name": "肢体导联低电压", "source_phrase": "肢体导联低电压", "item_kind": "exam", "leaf_role": "SUPPORT_TARGET", "direction": "POS"},
                            {"item_name": "心肌颗粒状回声", "source_phrase": "心肌呈斑点或颗粒状回声", "item_kind": "exam", "leaf_role": "SUPPORT_TARGET", "direction": "POS"},
                            {"item_name": "心包积液", "source_phrase": "少量心包积液", "item_kind": "exam", "leaf_role": "SUPPORT_TARGET", "direction": "POS"},
                        ],
                    },
                    ensure_ascii=False,
                ),
                json.dumps(
                    {
                        "reason": "生长激素与IGF-1升高伴左心室对称性肥厚、增大及收缩功能障碍支持肢端肥大症。",
                        "items": [
                            {"item_name": "生长激素", "source_phrase": "生长激素", "item_kind": "lab", "leaf_role": "SUPPORT_TARGET", "direction": "HIGH"},
                            {"item_name": "胰岛素样生长因子I", "source_phrase": "胰岛素样生长因子-1", "item_kind": "lab", "leaf_role": "SUPPORT_TARGET", "direction": "HIGH"},
                            {"item_name": "左心室对称性肥厚", "source_phrase": "左心室壁均匀肥厚", "item_kind": "exam", "leaf_role": "SUPPORT_TARGET", "direction": "POS"},
                            {"item_name": "左心室增大", "source_phrase": "心腔扩张", "item_kind": "exam", "leaf_role": "SUPPORT_TARGET", "direction": "POS"},
                            {"item_name": "左心室收缩功能障碍", "source_phrase": "收缩功能障碍", "item_kind": "exam", "leaf_role": "SUPPORT_TARGET", "direction": "POS"},
                            {"item_name": "功能障碍", "source_phrase": "收缩功能障碍", "item_kind": "symptom", "leaf_role": "SUPPORT_TARGET", "direction": "POS"},
                        ],
                    },
                    ensure_ascii=False,
                ),
            ]
        )
        svc = RuleGenerationService(self.db, llm)
        stats = await svc.generate_all(disease_code="I42.200", rule_category="differential")
        self.assertEqual(stats["created"], 2)

        by_target = {r["target_disease_name"]: r for r in svc.list_rules(disease_code="I42.200", rule_category="differential")["items"]}
        # 1) 肢端肥大症：绝无「功能障碍」脏词，有完整检验+检查依据，且不卡 diff_single_finding
        acro = by_target["肢端肥大症"]
        acro_names = [lf["lab_name"] for lf in acro["condition"]["leaves"]]
        self.assertNotIn("功能障碍", acro_names)
        self.assertIn("生长激素", acro_names)
        self.assertIn("胰岛素样生长因子I", acro_names)
        self.assertIn("左心室对称性肥厚", acro_names)
        self.assertNotIn("左心室增大", acro_names)
        self.assertIn("左心室收缩功能障碍", acro_names)
        self.assertEqual(acro["quality_flags"], ["diff_combination_review"])

        # 2) 淀粉样变：成功从指南其他小节召回真实检查依据，不卡 diff_single_finding，可人工审核通过
        amy = by_target["淀粉样变"]
        amy_names = [lf["lab_name"] for lf in amy["condition"]["leaves"]]
        # 另一节的低电压有独立前提，不能与本句的超声描述拼接。
        self.assertNotIn("肢体导联低电压", amy_names)
        self.assertNotIn("肢体导联低电压", amy["llm_reason"])
        self.assertIn("diff_combination_review", amy["quality_flags"])
        self.assertIn("心肌颗粒状回声", amy_names)
        self.assertIn("心包积液", amy_names)
        self.assertNotIn("diff_single_finding", amy["quality_flags"])
        self.assertTrue(svc.approve_rule(amy["id"])["ok"])

        # 单一上界不构成鉴别规则。独立验证阈值解析仍保留比较符、数值和单位。
        self.assertNotIn("主动脉瓣狭窄", by_target)
        from app.services.differential_rule_drafter import _build_leaf_judgment
        threshold = _build_leaf_judgment(
            "室壁厚度≤15 mm", "左心室壁增厚", "exam", "POS", source_phrase="室壁厚度≤15 mm",
            raw_entry={"operator": "<=", "value": 15, "unit": "mm"},
        )
        self.assertEqual(threshold, {"kind": "absolute", "operator": "<=", "value": 15.0, "unit": "mm"})
        exam_basis_dict.ExamBasisDict.invalidate()
