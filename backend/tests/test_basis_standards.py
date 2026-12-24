"""依据标准（basis_standards）测试：起草口径识别、编辑、审批、stale 传播。"""
from __future__ import annotations

import asyncio
import json
import tempfile
import unittest
from pathlib import Path

from app.core.config import Settings
from app.db.database import Database, utc_now
from app.services.basis_standard_service import BasisStandardService
from app.services.knowledge_center_service import KnowledgeCenterService
from app.services import dict_mirror
from app.services.rule_generation_service import RuleGenerationService
from tests.test_rule_generation import _FakeLLM, _seed_basis_edge


def _make_db(root: str) -> Database:
    settings = Settings()
    settings.sqlite_path = Path(root) / "test.db"
    settings.upload_dir = Path(root) / "uploads"
    settings.parsed_dir = Path(root) / "parsed"
    settings.upload_dir.mkdir(parents=True, exist_ok=True)
    settings.parsed_dir.mkdir(parents=True, exist_ok=True)
    db = Database(settings.sqlite_path)
    KnowledgeCenterService(db, settings)  # 建 kg_* schema
    return db


class BasisStandardServiceTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.db = _make_db(self._tmp.name)
        self.svc = BasisStandardService(self.db)

    def tearDown(self):
        self._tmp.cleanup()

    def _set_quote(self, rel_id: str, quote: str):
        with self.db.connect() as conn:
            props = {"direction": "HIGH", "role": "DIAGNOSTIC", "strength": 0.9, "evidence_text": quote}
            conn.execute(
                "UPDATE kg_relationships SET properties_json = ? WHERE id = ?",
                (json.dumps(props, ensure_ascii=False), rel_id),
            )

    def test_percentile_recognized_from_quote(self):
        """心肌标志物典型表述："高于参考值上限的99百分位" → percentile 型。"""
        _seed_basis_edge(self.db, rel_id="r1", evidence="肌钙蛋白高于正常参考值上限的99百分位", standard_status=None)
        stats = self.svc.generate_from_edges()
        self.assertEqual(stats["created"], 1)
        item = self.svc.list_standards()["items"][0]
        self.assertEqual(item["judgment"]["kind"], "percentile")
        self.assertEqual(item["judgment"]["percentile"], 99)
        self.assertEqual(item["judgment_text"], "> 参考上限第 99 百分位")

    def test_uln_multiplier_recognized(self):
        _seed_basis_edge(self.db, rel_id="r1", lab_code="BNP", lab_name="BNP",
                         evidence="BNP 超过3倍正常上限提示心衰", standard_status=None)
        self.svc.generate_from_edges()
        item = self.svc.list_standards()["items"][0]
        self.assertEqual(item["judgment"]["kind"], "uln_multiplier")
        self.assertEqual(item["judgment"]["multiplier"], 3)

    def test_absolute_recognized(self):
        _seed_basis_edge(self.db, rel_id="r1", evidence="收缩压>180mmHg 时启动降压", standard_status=None)
        self.svc.generate_from_edges()
        item = self.svc.list_standards()["items"][0]
        self.assertEqual(item["judgment"]["kind"], "absolute")
        self.assertEqual(item["judgment"]["operator"], ">")
        self.assertEqual(item["judgment"]["value"], 180.0)
        self.assertIn("mmHg", item["judgment"].get("unit") or "")

    def test_direction_fallback(self):
        """引句无特殊表述 → 回落方向型（边的 direction）。"""
        _seed_basis_edge(self.db, rel_id="r1", evidence="ST段抬高提示心肌损伤", standard_status=None)
        self.svc.generate_from_edges()
        item = self.svc.list_standards()["items"][0]
        self.assertEqual(item["judgment"], {"kind": "direction", "direction": "HIGH"})

    def test_edit_and_approve(self):
        """人工改口径（direction→percentile）→ 回 pending → 审批 active。"""
        _seed_basis_edge(self.db, rel_id="r1", evidence="肌钙蛋白升高", standard_status=None)
        self.svc.generate_from_edges()
        item = self.svc.list_standards()["items"][0]
        self.assertTrue(
            self.svc.update_judgment(item["id"], {"kind": "percentile", "percentile": 99})["ok"]
        )
        item2 = self.svc.list_standards()["items"][0]
        self.assertEqual(item2["status"], "pending")
        self.assertEqual(item2["judgment"]["kind"], "percentile")
        self.assertTrue(self.svc.approve(item2["id"])["ok"])
        self.assertEqual(self.svc.list_standards()["items"][0]["status"], "active")

    def test_invalid_judgment_rejected(self):
        """非法口径（百分位越界/倍数越界/方向非法）拒绝编辑。"""
        _seed_basis_edge(self.db, rel_id="r1", standard_status=None)
        self.svc.generate_from_edges()
        sid = self.svc.list_standards()["items"][0]["id"]
        self.assertIn("百分位", self.svc.update_judgment(sid, {"kind": "percentile", "percentile": 120})["error"])
        self.assertIn("倍数", self.svc.update_judgment(sid, {"kind": "uln_multiplier", "multiplier": 99})["error"])
        self.assertIn("方向", self.svc.update_judgment(sid, {"kind": "direction", "direction": "UP"})["error"])

    def test_edge_change_stales_approved(self):
        """已批标准 + 依据边引句变化（口径识别结果变）→ 重新起草置 stale。"""
        _seed_basis_edge(self.db, rel_id="r1", evidence="肌钙蛋白升高", standard_status=None)
        self.svc.generate_from_edges()
        sid = self.svc.list_standards()["items"][0]["id"]
        self.assertTrue(self.svc.approve(sid)["ok"])
        # 引句变化：出现"99百分位" → 识别结果不同 → stale
        self._set_quote("r1", "肌钙蛋白高于参考值上限的99百分位")
        stats = self.svc.generate_from_edges()
        self.assertEqual(stats["staled"], 1)
        self.assertEqual(self.svc.list_standards()["items"][0]["status"], "stale")

    def test_idempotent_regeneration(self):
        _seed_basis_edge(self.db, rel_id="r1", evidence="肌钙蛋白升高", standard_status=None)
        first = self.svc.generate_from_edges()
        second = self.svc.generate_from_edges()
        self.assertEqual(first["created"], 1)
        self.assertEqual(second["skipped"], 1)
        self.assertEqual(self.svc.list_standards()["total"], 1)


AMI_DEFINITION = (
    "根据第四版'全球心肌梗死定义'标准，心肌梗死是指急性心肌损伤［血清肌钙蛋白增高和（或）回落，"
    "且至少 1 次高于正常参考值上限的 99 百分位］，同时有急性心肌缺血的证据，包括：①心肌缺血症状；"
    "②新发的缺血性心电图改变；③新出现病理性 Q 波；④影像学证据。"
)


class StandardQualityGateTest(unittest.TestCase):
    """口径归属、质量标记、人工锁与同步前的自动确认。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.db = _make_db(self._tmp.name)
        self.svc = BasisStandardService(self.db)

    def tearDown(self):
        self._tmp.cleanup()

    def _seed_exam_edge(self, rel_id, lab_code, lab_name, evidence, direction="POS"):
        now = utc_now()
        with self.db.connect() as conn:
            conn.execute(
                "INSERT OR IGNORE INTO kg_nodes(id, doc_id, label, name, code, properties_json, status, created_at, updated_at) "
                "VALUES (?, 'doc1', 'ExamBasis', ?, ?, '{}', 'active', ?, ?)",
                (f"node_{rel_id}_end", lab_name, lab_code, now, now),
            )
            conn.execute(
                "INSERT INTO kg_relationships(id, doc_id, start_node_id, start_node_name, end_node_id, end_node_name, "
                "relation_type, relation_name, properties_json, status, created_at, updated_at) "
                "VALUES (?, 'doc1', 'node_I21.0', '急性心肌梗死', ?, ?, 'DISEASE_HAS_EXAM_BASIS', '疾病有检查依据', ?, 'active', ?, ?)",
                (rel_id, f"node_{rel_id}_end", lab_name,
                 json.dumps({"polarity": direction, "role": "DIAGNOSTIC", "strength": 0.9,
                             "evidence_text": evidence, "source_name": "测试指南"}, ensure_ascii=False),
                 now, now),
            )

    def _items(self):
        return {item["edge_id"]: item for item in self.svc.list_standards()["items"]}

    def _auto_confirm(self):
        with self.db.connect() as conn:
            return BasisStandardService.auto_confirm(conn, None, utc_now())

    def test_exam_item_keeps_direction_from_definition_sentence(self):
        _seed_basis_edge(self.db, rel_id="disease")  # 疾病起点节点
        self._seed_exam_edge("qw", "QW", "病理性Q波", AMI_DEFINITION)
        self.svc.generate_from_edges()
        item = self._items()["qw"]
        self.assertEqual(item["item_kind"], "exam")
        self.assertEqual(item["judgment"], {"kind": "direction", "direction": "POS"})
        self.assertEqual(item["quality_flags"], [])
        # 人工也不能把检查所见设成百分位
        error = self.svc.update_judgment(item["id"], {"kind": "percentile", "percentile": 99})["error"]
        self.assertIn("检查所见", error)

    def test_multiplier_bound_to_named_item_and_noise_ignored(self):
        _seed_basis_edge(self.db, rel_id="ckmb", lab_code="CK-MB", lab_name="CK-MB",
                         evidence="CK-MB和总CK 作为诊断依据时，其诊断标准值至少应是正常上限值的2 倍。",
                         standard_status=None)
        _seed_basis_edge(self.db, rel_id="age", lab_code="CTN", lab_name="肌钙蛋白",
                         evidence="年龄≥18岁且肌钙蛋白升高，差异有统计学意义(P<0.05)", standard_status=None)
        self.svc.generate_from_edges()
        items = {item["item_code"]: item for item in self._items().values()}
        self.assertEqual(items["CK-MB"]["judgment"], {"kind": "uln_multiplier", "multiplier": 2})
        self.assertEqual(items["CTN"]["judgment"], {"kind": "direction", "direction": "HIGH"})

    def test_auto_confirm_passes_gate_and_records_lineage(self):
        # 归属存疑要查疾病词典：这里只需要词典里有「稳定性心绞痛」
        with self.db.connect() as conn:
            dict_mirror.update_mirror(conn, "disease", [
                dict(business_id="stable", code="I20.800x012", term="稳定性心绞痛", aliases=[], metadata={}),
            ], partial=False)
        _seed_basis_edge(self.db, rel_id="title", lab_code="ST", lab_name="ST段抬高", direction="POS",
                         evidence="急性ST段抬高型心肌梗死诊断和治疗指南（2019）", standard_status=None)
        _seed_basis_edge(self.db, rel_id="pop", lab_code="CTNI", lab_name="肌钙蛋白I",
                         disease_code="I20.000", disease_name="不稳定型心绞痛",
                         evidence="非ST段抬高的稳定性心绞痛患者约30%肌钙蛋白I 升高", standard_status=None)
        _seed_basis_edge(self.db, rel_id="ok", lab_code="MYO", lab_name="肌红蛋白",
                         evidence="肌红蛋白超过3倍正常上限", standard_status=None)
        self.svc.generate_from_edges()
        items = self._items()
        self.assertEqual(items["title"]["quality_flags"], ["quote_is_title"])
        self.assertEqual(items["pop"]["quality_flags"], ["attribution_uncertain"])
        self.assertEqual(items["pop"]["blocking_reasons"], ["引句提到别的病种人群，归属待确认"])
        self.assertEqual(items["ok"]["quality_flags"], [])
        self.assertEqual(self._auto_confirm(), {"confirmed": 1, "blocked": 2, "revoked": 0})
        items = self._items()
        self.assertEqual((items["ok"]["status"], items["ok"]["reviewed_by"]), ("active", "auto"))
        self.assertTrue(items["ok"]["reviewed_at"])
        self.assertEqual((items["title"]["status"], items["title"]["reviewed_by"]), ("pending", ""))
        self.assertEqual((items["pop"]["status"], items["pop"]["reviewed_by"]), ("pending", ""))

    def test_human_locked_standard_survives_redraft(self):
        _seed_basis_edge(self.db, rel_id="r1", evidence="肌钙蛋白升高", standard_status=None)
        self.svc.generate_from_edges()
        sid = self._items()["r1"]["id"]
        updated = self.svc.update_judgment(sid, {"kind": "uln_multiplier", "multiplier": 3}, approve_immediately=True)
        self.assertTrue(updated["ok"])
        item = self._items()["r1"]
        self.assertEqual((item["status"], item["human_locked"], item["reviewed_by"]), ("active", 1, "human"))

        # 原文变了、自动识别出不同口径：人工口径不动，已生效的退回待审，锁还在
        with self.db.connect() as conn:
            conn.execute(
                "UPDATE kg_relationships SET properties_json = ? WHERE id = 'r1'",
                (json.dumps({"direction": "HIGH", "role": "DIAGNOSTIC", "strength": 0.9,
                             "evidence_text": "肌钙蛋白高于参考值上限的99百分位",
                             "source_name": "测试指南"}, ensure_ascii=False),),
            )
        self.assertEqual(self.svc.generate_from_edges()["staled"], 1)
        item = self._items()["r1"]
        self.assertEqual(item["status"], "stale")
        self.assertEqual(item["judgment"], {"kind": "uln_multiplier", "multiplier": 3})
        self.assertEqual(item["human_locked"], 1)
        self.assertEqual(self._auto_confirm(), {"confirmed": 0, "blocked": 0, "revoked": 0})
        self.assertTrue(self.svc.approve(sid)["ok"])
        self.assertEqual(self._items()["r1"]["status"], "active")

    def test_system_confirmed_items_are_revoked_when_gate_fails_later(self):
        """系统自动通过的标准和规则，后来过不了闸就自动退回待审。"""
        # 合成对照需要明确的共同引句，才能单独测试上游状态变化。
        quote = "测试判据必须同时满足肌钙蛋白升高和肌红蛋白升高。"
        _seed_basis_edge(self.db, rel_id="r1", lab_code="CTN", lab_name="肌钙蛋白", evidence=quote)
        _seed_basis_edge(self.db, rel_id="r2", lab_code="MYO", lab_name="肌红蛋白", evidence=quote)
        self.svc.generate_from_edges()
        rules = RuleGenerationService(
            self.db, _FakeLLM(['{"candidates":[{"leaf_indexes":[1,2],"min_hit":2,"reason":"组合"}]}']),
        )
        asyncio.run(rules.generate_all())
        # 造出来的标准已是生效状态且过得了闸：自动确认不动它
        self.assertEqual(self._auto_confirm(), {"confirmed": 0, "blocked": 0, "revoked": 0})
        with self.db.connect() as conn:
            self.assertEqual(
                RuleGenerationService.auto_confirm(conn, None, utc_now()),
                {"confirmed": 1, "blocked": 0, "revoked": 0},
            )
        # r1 的引句后来被认定是标题行：标准退回待审，引用它的规则一并退回
        with self.db.connect() as conn:
            conn.execute(
                "UPDATE basis_standards SET quality_flags = ? WHERE edge_id = 'r1'", ('["quote_is_title"]',),
            )
        self.assertEqual(self._auto_confirm(), {"confirmed": 0, "blocked": 0, "revoked": 1})
        items = self._items()
        self.assertEqual((items["r1"]["status"], items["r1"]["reviewed_by"]), ("stale", ""))
        self.assertEqual(items["r2"]["status"], "active")
        rule = RuleGenerationService(self.db, None).list_rules()["items"][0]
        self.assertEqual(rule["status"], "stale")
        self.assertEqual(rule["blocking_reasons"], ["引用的单项标准被质量闸拦下"])

    def test_quote_from_another_document_does_not_restale(self):
        """多篇文档共享同一条依据边：口径没变就不改写引句，也不反复置 stale。"""
        _seed_basis_edge(self.db, rel_id="r1", evidence="肌钙蛋白升高", standard_status=None)
        self.svc.generate_from_edges()
        with self.db.connect() as conn:
            conn.execute("UPDATE basis_standards SET status = 'active', reviewed_by = 'auto'")
            conn.execute(
                "UPDATE kg_relationships SET properties_json = ? WHERE id = 'r1'",
                (json.dumps({"direction": "HIGH", "role": "DIAGNOSTIC", "strength": 0.9,
                             "evidence_text": "血清肌钙蛋白升高", "source_name": "测试指南"}, ensure_ascii=False),),
            )
        stats = self.svc.generate_from_edges()
        self.assertEqual((stats["skipped"], stats["staled"]), (1, 0))
        item = self._items()["r1"]
        self.assertEqual((item["status"], item["evidence_text"], item["reviewed_by"]),
                         ("active", "肌钙蛋白升高", "auto"))

    def test_legacy_single_edge_unique_table_migrates_losslessly(self):
        """旧库 UNIQUE(edge_id) 表自动升级为 UNIQUE(edge_id, population_scope) 且保留存量行。"""
        with self.db.connect() as conn:
            conn.executescript(
                """
                DROP TABLE basis_standards;
                CREATE TABLE basis_standards (
                    id TEXT PRIMARY KEY,
                    edge_id TEXT NOT NULL UNIQUE,
                    doc_id TEXT,
                    disease_code TEXT NOT NULL,
                    disease_name TEXT NOT NULL,
                    item_kind TEXT NOT NULL,
                    item_code TEXT NOT NULL,
                    item_name TEXT NOT NULL,
                    judgment_json TEXT NOT NULL,
                    evidence_text TEXT,
                    source_name TEXT,
                    status TEXT NOT NULL DEFAULT 'pending',
                    content_hash TEXT NOT NULL,
                    reject_reason TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                INSERT INTO basis_standards(
                    id, edge_id, doc_id, disease_code, disease_name, item_kind,
                    item_code, item_name, judgment_json, evidence_text, source_name,
                    status, content_hash, created_at, updated_at
                ) VALUES (
                    'bstd_legacy1', 'r_old', 'doc1', 'I42.2', '肥厚型心肌病', 'exam',
                    'lvwt', '左心室壁增厚', '{"kind":"direction","direction":"POS"}',
                    '旧引句', '旧指南', 'active', 'hash1', '2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z'
                );
                """
            )
        self.svc._create_tables()
        items = self.svc.list_standards()["items"]
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["id"], "bstd_legacy1")
        self.assertEqual(items[0]["population_scope"], "")
        with self.db.connect() as conn:
            # Now inserting a second scope on the same edge_id must succeed.
            conn.execute(
                "INSERT INTO basis_standards(id, edge_id, population_scope, doc_id, disease_code, disease_name, "
                "item_kind, item_code, item_name, judgment_json, evidence_text, source_name, status, content_hash, created_at, updated_at) "
                "VALUES ('bstd_legacy2', 'r_old', 'child', 'doc2', 'I42.2', '肥厚型心肌病', 'exam', "
                "'lvwt', '左心室壁增厚', '{\"kind\":\"review\",\"derived_measure\":\"z_score\"}', '儿童Z值>2', '儿童共识', 'pending', 'hash2', '2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z')"
            )
        self.assertEqual(self.svc.list_standards()["total"], 2)


if __name__ == "__main__":
    unittest.main()
