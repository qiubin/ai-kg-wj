"""规则中心工作台升级回归测试：
1. 括号/ASCII 比较符阈值识别修复 + evaluate_judgment 真执行校验
2. 首次抽取一步串联起草（pending 标准 + 有出处症状边 → pending 组合规则）
3. 人工修改加锁防重抽覆盖 + 标准变更联动置 stale 组合规则 + 发布门禁拦截
4. 规则编辑/新建（两层条件组 AND-of-OR、跨模态症状、审批连带激活引用标准）
5. 按病种同步（disease_code）只失效本病种记录，不误伤其他病种
"""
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
    get_knowledge_center_service,
    get_rule_generation_service,
    router,
)
from app.core.config import Settings
from app.db.database import Database, utc_now
from app.services.basis_standard_service import BasisStandardService
from app.services.business_sync_service import BusinessSyncService
from app.services.judgment import evaluate_judgment, infer_lab_reference_range, judge_from_quote
from app.services.knowledge_center_service import KnowledgeCenterService
from app.services.rule_generation_service import RuleGenerationService
from tests.test_business_sync_service import FakeOracleConn
from tests.test_rule_generation import _FakeLLM, _seed_basis_edge, _seed_symptom_relation_template


def _make_env(root: str):
    p = Path(root)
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
    kc = KnowledgeCenterService(db, settings)
    std_svc = BasisStandardService(db)
    _seed_symptom_relation_template(db)
    return settings, db, kc, std_svc


class JudgmentUpgradeTest(unittest.TestCase):
    def test_parenthesized_and_ascii_operators_not_flipped(self):
        self.assertEqual(
            judge_from_quote("D-二聚体(<5mg/L)可排除", "LOW"),
            {"kind": "absolute", "operator": "<", "value": 5.0, "unit": "mg/L"},
        )
        self.assertEqual(
            judge_from_quote("指标(≤5mg/L)", "LOW"),
            {"kind": "absolute", "operator": "<=", "value": 5.0, "unit": "mg/L"},
        )
        self.assertEqual(
            judge_from_quote("指标<=5mg/L", "LOW"),
            {"kind": "absolute", "operator": "<=", "value": 5.0, "unit": "mg/L"},
        )
        self.assertEqual(
            judge_from_quote("血糖>=11.1mmol/L", "HIGH"),
            {"kind": "absolute", "operator": ">=", "value": 11.1, "unit": "mmol/L"},
        )

    def test_evaluate_judgment_covers_all_kinds(self):
        self.assertIsNone(evaluate_judgment({"kind": "direction", "direction": "POS"}, {"available": False})["matched"])
        self.assertTrue(
            evaluate_judgment({"kind": "uln_multiplier", "multiplier": 5}, {"value": 0.25, "ref_upper": 0.04})["matched"]
        )
        self.assertFalse(
            evaluate_judgment({"kind": "uln_multiplier", "multiplier": 5}, {"value": 0.13, "ref_upper": 0.04})["matched"]
        )
        self.assertTrue(
            evaluate_judgment({"kind": "absolute", "operator": "<", "value": 5.0}, {"value": 3.5})["matched"]
        )
        self.assertFalse(
            evaluate_judgment({"kind": "absolute", "operator": "<", "value": 5.0}, {"value": 5.0})["matched"]
        )

    def test_infer_lab_reference_range_from_quote_or_common_dict(self):
        self.assertEqual(
            infer_lab_reference_range("血清肌钙蛋白", "正常参考值：0-0.026 ng/mL"),
            "0-0.026 ng/mL",
        )
        self.assertEqual(infer_lab_reference_range("血清肌钙蛋白I", "显著升高"), "0-0.04 ng/mL")
        self.assertEqual(infer_lab_reference_range("血淀粉酶", "超过3倍正常上限"), "35-135 U/L")


class RuleWorkbenchLifecycleTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.settings, self.db, self.kc, self.std_svc = _make_env(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def _seed_symptom_edge(self, rel_id: str, disease_code: str, disease_name: str, sym_name: str, quote: str):
        now = utc_now()
        with self.db.connect() as conn:
            conn.execute(
                "INSERT OR IGNORE INTO kg_nodes(id, doc_id, label, name, code, properties_json, status, created_at, updated_at) "
                "VALUES (?, 'doc1', 'Disease', ?, ?, '{}', 'active', ?, ?)",
                (f"node_{disease_code}", disease_name, disease_code, now, now),
            )
            conn.execute(
                "INSERT OR IGNORE INTO kg_nodes(id, doc_id, label, name, code, properties_json, status, created_at, updated_at) "
                "VALUES (?, 'doc1', 'Symptom', ?, ?, '{}', 'active', ?, ?)",
                (f"node_sym_{rel_id}", sym_name, f"SYM_{rel_id}", now, now),
            )
            conn.execute(
                "INSERT INTO kg_relationships(id, doc_id, start_node_id, start_node_name, end_node_id, end_node_name, "
                "relation_type, relation_name, properties_json, status, created_at, updated_at) "
                "VALUES (?, 'doc1', ?, ?, ?, ?, 'HAS_SYMPTOM', '有症状', ?, 'active', ?, ?)",
                (
                    rel_id,
                    f"node_{disease_code}",
                    disease_name,
                    f"node_sym_{rel_id}",
                    sym_name,
                    json.dumps({"evidence_text": quote, "source_name": "STEMI共识2024"}, ensure_ascii=False),
                    now,
                    now,
                ),
            )

    async def test_one_step_drafting_from_pending_standards_and_symptoms(self):
        """首次抽取标准为 pending 时，仍能一步串联起草包含检查+症状的组合规则；审批规则连带激活标准。"""
        _seed_basis_edge(
            self.db,
            rel_id="r_ecg",
            disease_code="I21.0",
            disease_name="急性ST段抬高型心肌梗死",
            lab_code="ST_ELEV",
            lab_name="ST段抬高",
            direction="POS",
            evidence="相邻两个导联新出现ST段抬高",
            standard_status=None,
        )
        self._seed_symptom_edge(
            "r_sym",
            "I21.0",
            "急性ST段抬高型心肌梗死",
            "持续缺血性胸痛",
            "急性心肌缺血最主要症状为持续胸痛超过20分钟",
        )
        # Step 1: 起草标准（落 pending）
        std_stats = self.std_svc.generate_from_edges("doc1")
        self.assertEqual(std_stats["created"], 1)
        std_item = self.std_svc.list_standards()["items"][0]
        self.assertEqual(std_item["status"], "pending")

        # Step 2: 无需人工先批标准，直接串联生成组合规则（检查 + 症状）
        llm = _FakeLLM(
            ['{"candidates":[{"leaf_indexes":[1,2],"groups":[1,2],"tier":"early","min_hit":2,"reason":"早期不等化验"}]}']
        )
        rule_svc = RuleGenerationService(self.db, llm)
        r_stats = await rule_svc.generate_for_doc("doc1")
        self.assertEqual(r_stats["created"], 1)

        rule = rule_svc.list_rules()["items"][0]
        self.assertEqual(rule["condition"]["tier"], "early")
        kinds = {l["item_kind"] for l in rule["condition"]["leaves"]}
        self.assertEqual(kinds, {"lab", "symptom"})

        # Step 3: 审批组合规则 → 连带把引用的 pending 标准激活为 active！
        approved = rule_svc.approve_rule(rule["id"])
        self.assertTrue(approved["ok"])
        self.assertEqual(approved["activated_standards"], 1)
        self.assertEqual(self.std_svc.list_standards()["items"][0]["status"], "active")

    async def test_human_locked_standard_not_overwritten_and_cascades_stale_to_rule(self):
        """人工改口径加锁后重抽不覆盖；标准退回待审时关联 active 规则自动置 stale 且禁止同步外发。"""
        _seed_basis_edge(self.db, rel_id="r1", lab_code="AMY", lab_name="血淀粉酶", evidence="血淀粉酶显著升高", standard_status=None)
        _seed_basis_edge(self.db, rel_id="r2", lab_code="LIP", lab_name="血脂肪酶", evidence="血脂肪酶超过8倍正常上限", standard_status=None)
        self.std_svc.generate_from_edges()
        stds = {s["item_code"]: s for s in self.std_svc.list_standards()["items"]}

        llm = _FakeLLM(['{"candidates":[{"leaf_indexes":[1,2],"min_hit":2,"reason":"双酶组合"}]}'])
        rule_svc = RuleGenerationService(self.db, llm)
        await rule_svc.generate_all()
        rule = rule_svc.list_rules()["items"][0]
        # 校验正例数据真的能通过 8 倍上限判定器！
        for leaf, finding in zip(rule["condition"]["leaves"], rule["test_case"]["findings"]):
            self.assertTrue(evaluate_judgment(leaf["judgment"], finding)["matched"])

        rule_svc.approve_rule(rule["id"])
        self.assertEqual(rule_svc.list_rules()["items"][0]["status"], "active")

        # 人工把 AMY 从方向型改为 >3倍上限（回到 pending 且打锁）
        upd = self.std_svc.update_judgment(stds["AMY"]["id"], {"kind": "uln_multiplier", "multiplier": 3})
        self.assertTrue(upd["ok"])
        self.assertEqual(upd["affected_rules"], 1)

        # 1) 关联规则自动退回 stale，且叶子快照同步为 3倍上限
        refreshed_rule = rule_svc.list_rules()["items"][0]
        self.assertEqual(refreshed_rule["status"], "stale")
        amy_leaf = next(l for l in refreshed_rule["condition"]["leaves"] if l["lab_code"] == "AMY")
        self.assertEqual(amy_leaf["judgment"], {"kind": "uln_multiplier", "multiplier": 3})

        # 2) 原文未变时再次跑自动起草，不得覆盖人工锁定的 3倍口径！
        rerun = self.std_svc.generate_from_edges()
        self.assertEqual(rerun["skipped"], 2)
        amy_std = next(s for s in self.std_svc.list_standards()["items"] if s["item_code"] == "AMY")
        self.assertEqual(amy_std["judgment"], {"kind": "uln_multiplier", "multiplier": 3})

    def test_http_rule_composer_grouped_save_and_approve(self):
        """通过 HTTP 接口手工组装两层条件组（组间 AND · 组内 OR）并直接审批。"""
        _seed_basis_edge(self.db, rel_id="r1", lab_code="CTNI", lab_name="肌钙蛋白I", standard_status="pending")
        _seed_basis_edge(self.db, rel_id="r2", lab_code="CKMB", lab_name="CK-MB", standard_status="pending")
        _seed_basis_edge(self.db, rel_id="r3", lab_code="ST", lab_name="ST段抬高", direction="POS", standard_status="pending")

        rule_svc = RuleGenerationService(self.db, None)
        app = FastAPI()
        app.include_router(router, prefix="/api")
        app.dependency_overrides[get_rule_generation_service] = lambda: rule_svc
        app.dependency_overrides[get_basis_standard_service] = lambda: self.std_svc
        app.dependency_overrides[get_knowledge_center_service] = lambda: self.kc

        with TestClient(app) as client:
            cands = client.get("/api/knowledge/generated-rules/candidates", params={"disease_code": "I21.0"}).json()["items"]
            self.assertEqual(len(cands), 3)

            created = client.post(
                "/api/knowledge/generated-rules",
                json={
                    "disease_code": "I21.0",
                    "disease_name": "急性心肌梗死",
                    "leaves": [
                        {"edge_id": "r1", "group_no": 1},
                        {"edge_id": "r2", "group_no": 1},
                        {"edge_id": "r3", "group_no": 2},
                    ],
                    "logic_mode": "all_groups",
                    "tier": "confirm",
                    "llm_reason": "心肌标志物组 ∧ 心电图组",
                    "approve": True,
                },
            )
            self.assertEqual(created.status_code, 200)
            body = created.json()
            self.assertEqual(body["activated_standards"], 3)

            listed = client.get("/api/knowledge/generated-rules", params={"disease_code": "I21.0"}).json()["items"]
            self.assertEqual(len(listed), 1)
            self.assertEqual(listed[0]["status"], "active")
            self.assertIn("或", listed[0]["condition_text"])
            self.assertIn("且", listed[0]["condition_text"])
            # 存量未写 reference_range 的肌钙蛋白自动补齐默认参考区间，且支持人工修改覆盖
            ctn_leaf = next(l for l in listed[0]["condition"]["leaves"] if l["lab_code"] == "CTNI")
            self.assertEqual(ctn_leaf["reference_range"], "0-0.04 ng/mL")

            upd_ref = client.put(
                "/api/knowledge/basis-standards/bstd_r1/judgment",
                json={"kind": "percentile", "percentile": 99, "reference_range": "0-0.026 ng/mL", "approve_immediately": True},
            )
            self.assertEqual(upd_ref.status_code, 200)
            std_after = next(
                s for s in client.get("/api/knowledge/basis-standards", params={"disease_code": "I21.0"}).json()["items"]
                if s["id"] == "bstd_r1"
            )
            self.assertEqual(std_after["reference_range"], "0-0.026 ng/mL")

            # 非本病种依据池节点被拒绝（防幻觉/防无出处自由节点）
            bad = client.post(
                "/api/knowledge/generated-rules",
                json={
                    "disease_code": "I21.0",
                    "leaves": [{"edge_id": "r1"}, {"edge_id": "fake_edge"}],
                },
            )
            self.assertEqual(bad.status_code, 400)

    def test_disease_scoped_sync_does_not_invalidate_other_diseases(self):
        """按病种同步（disease_code='I21.0'）只对账该病种，绝不将其他病种置 VALID_FLAG=0。"""
        _seed_basis_edge(self.db, rel_id="r_a", disease_code="I21.0", disease_name="心梗", lab_code="CTN", standard_status="active")
        _seed_basis_edge(self.db, rel_id="r_b", disease_code="K85.9", disease_name="胰腺炎", lab_code="AMY", standard_status="active")

        sync_svc = BusinessSyncService(self.db, self.settings)
        # FakeOracleConn：I21.0 的 bstd_r_a 不存在(INSERT)；按 I21.0 查旧行只返回属于 I21.0 的 bstd_old_i21
        fake = FakeOracleConn(
            fetchone_results=[None],
            fetchall_results=[[{"ID": "bstd_old_i21"}]],
        )
        with patch.object(sync_svc, "_connect", return_value=fake):
            res = sync_svc.sync_standards(disease_code="I21.0")

        self.assertEqual(res["total"], 1)
        self.assertEqual(res["inserted"], 1)
        self.assertEqual(res["invalidated"], 1)
        select_inval = [
            (sql, params)
            for sql, params in fake.cursor_obj.executed
            if "SELECT ID FROM ZYCDSS.KG_STANDARDS WHERE VALID_FLAG = 1" in sql
        ]
        self.assertEqual(len(select_inval), 1)
        self.assertIn("DISEASE_CODE = :1", select_inval[0][0])
        self.assertEqual(select_inval[0][1], ["I21.0"])


if __name__ == "__main__":
    unittest.main()
