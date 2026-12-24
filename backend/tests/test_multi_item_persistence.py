"""Tests for entity-level (item_key) multi-item knowledge persistence."""

import tempfile
import unittest
from pathlib import Path

from app.core.config import Settings
from app.db.database import Database
from app.services.knowledge_center_service import KnowledgeCenterService

SPEC = {
    "comment": "检验检查说明书",
    "item_key": "examName",
    "properties": [
        {"id": "examName", "label": "检验名称"},
        {"id": "engName", "label": "英文缩写"},
    ],
    "catalog": [
        {"id": "summary", "label": "概述"},
        {"id": "referenceScope", "label": "参考范围"},
    ],
    "content": {},
}


class MultiItemPersistenceTest(unittest.TestCase):
    def make_service(self, root: Path) -> tuple[KnowledgeCenterService, Database]:
        settings = Settings(
            data_dir=root,
            upload_dir=root / "uploads",
            parsed_dir=root / "parsed",
            sqlite_path=root / "sqlite" / "test.db",
        )
        settings.ensure_dirs()
        db = Database(settings.sqlite_path)
        return KnowledgeCenterService(db, settings), db

    def parsed(self) -> dict:
        return {
            "items": [
                {
                    "item_key_value": "糖化血红蛋白",
                    "properties": {"examName": "糖化血红蛋白", "engName": "HbA1c"},
                    "content": {"summary": "反映近2-3月平均血糖。", "referenceScope": "4-6%"},
                },
                {
                    "item_key_value": "空腹血糖",
                    "properties": {"examName": "空腹血糖", "engName": "FBG"},
                    "content": {"summary": "空腹8小时以上采血。", "referenceScope": "3.9-6.1mmol/L"},
                },
            ],
            "document_meta": {"version": "2024"},
        }

    def test_persist_multi_creates_one_item_per_entity(self):
        with tempfile.TemporaryDirectory() as tmp:
            service, db = self.make_service(Path(tmp))
            item_ids, sections, props = service._persist_knowledge_multi(
                "doc_1", "检验指南", "1", "tpl_k", SPEC, self.parsed()
            )
            self.assertEqual(len(item_ids), 2)
            with db.connect() as conn:
                rows = conn.execute(
                    "SELECT title, content_json FROM knowledge_items WHERE doc_id='doc_1'"
                ).fetchall()
                self.assertEqual(len(rows), 2)
                titles = {r["title"] for r in rows}
                self.assertEqual(titles, {"糖化血红蛋白", "空腹血糖"})
                for r in rows:
                    content = db.json_loads(r["content_json"])
                    self.assertEqual(content["item_key"], r["title"])
                    self.assertEqual(content["document_meta"]["version"], "2024")

    def test_repersist_merges_incrementally_not_duplicates(self):
        with tempfile.TemporaryDirectory() as tmp:
            service, db = self.make_service(Path(tmp))
            service._persist_knowledge_multi("doc_1", "检验指南", "1", "tpl_k", SPEC, self.parsed())

            # Re-run with one existing entity updated + one brand new entity.
            updated = self.parsed()
            updated["items"][0]["content"]["summary"] = "更新后的概述。"
            updated["items"].append({
                "item_key_value": "餐后2小时血糖",
                "properties": {"examName": "餐后2小时血糖", "engName": "2hPG"},
                "content": {"summary": "餐后2小时采血。", "referenceScope": "<7.8mmol/L"},
            })
            item_ids, _, _ = service._persist_knowledge_multi("doc_1", "检验指南", "1", "tpl_k", SPEC, updated)

            with db.connect() as conn:
                rows = conn.execute(
                    "SELECT title FROM knowledge_items WHERE doc_id='doc_1' ORDER BY title"
                ).fetchall()
                # 2 original entities + 1 new = 3, no duplicates.
                self.assertEqual({r["title"] for r in rows}, {"空腹血糖", "餐后2小时血糖", "糖化血红蛋白"})
                self.assertEqual(len(item_ids), 3)

    def test_document_level_flow_unchanged_without_item_key(self):
        with tempfile.TemporaryDirectory() as tmp:
            service, db = self.make_service(Path(tmp))
            spec = {k: v for k, v in SPEC.items() if k != "item_key"}
            parsed = {
                "properties": {"examName": "糖化血红蛋白"},
                "content": {"summary": "概述", "referenceScope": "4-6%"},
            }
            knowledge_id, _, _ = service._persist_knowledge("doc_1", "检验指南", "1", "tpl_k", spec, parsed)
            self.assertIsInstance(knowledge_id, str)


if __name__ == "__main__":
    unittest.main()
