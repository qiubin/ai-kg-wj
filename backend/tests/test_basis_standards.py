"""依据标准（basis_standards）测试：起草口径识别、编辑、审批、stale 传播。"""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from app.core.config import Settings
from app.db.database import Database, utc_now
from app.services.basis_standard_service import BasisStandardService
from app.services.knowledge_center_service import KnowledgeCenterService
from tests.test_rule_generation import _seed_basis_edge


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
        _seed_basis_edge(self.db, rel_id="r1", evidence="BNP 超过3倍正常上限提示心衰", standard_status=None)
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


if __name__ == "__main__":
    unittest.main()
