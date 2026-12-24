"""Tests for multi-document merging (merge_documents / list_merged)."""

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


class MergeDocumentsTest(unittest.TestCase):
    def make_service(self, root: Path) -> tuple[
        KnowledgeCenterService, Database, str
    ]:
        settings = Settings(
            data_dir=root,
            upload_dir=root / "uploads",
            parsed_dir=root / "parsed",
            sqlite_path=root / "sqlite" / "test.db",
        )
        settings.ensure_dirs()
        db = Database(settings.sqlite_path)
        service = KnowledgeCenterService(db, settings)
        template = service.save_template("检验指南", "knowledge", SPEC)
        return service, db, template["id"]

    def seed(
        self,
        service: KnowledgeCenterService,
        doc_id: str,
        title: str,
        items: list[dict],
    ) -> None:
        service._persist_knowledge_multi(
            doc_id, title, "1", self.tpl_id, SPEC, {
                "items": items, "document_meta": {"version": "2024"}
            },
        )

    def test_merge_keeps_first_nonempty_value_and_records_conflicts(self):
        with tempfile.TemporaryDirectory() as tmp:
            service, db, self.tpl_id = self.make_service(Path(tmp))
            self.seed(service, "doc_1", "指南A", [
                {
                    "item_key_value": "糖化血红蛋白",
                    "properties": {"examName": "糖化血红蛋白", "engName": "HbA1c"},
                    "content": {"summary": "反映近2-3月平均血糖。"},
                },
            ])
            self.seed(service, "doc_2", "指南B", [
                {
                    "item_key_value": "糖化血红蛋白",
                    "properties": {"examName": "糖化血红蛋白", "engName": "A1c"},
                    "content": {"summary": "糖尿病患者应定期检测。"},
                },
            ])
            result = service.merge_documents(["doc_1", "doc_2"], self.tpl_id, "1")
            self.assertEqual(result["merged_count"], 1)
            self.assertEqual(result["source_doc_count"], 2)
            self.assertEqual(result["conflict_count"], 1)

            merged = service.list_merged()
            self.assertEqual(len(merged), 1)
            item = merged[0]
            # Property keeps the first non-empty value (doc order), conflict recorded.
            self.assertEqual(item["content"]["properties"]["engName"], "HbA1c")
            self.assertEqual(
                set(item["conflict_fields"]["properties.engName"]), {"HbA1c", "A1c"}
            )
            # Content sections are concatenated, both sources preserved.
            summary = item["content"]["content"]["summary"]
            self.assertIn("反映近2-3月平均血糖。", summary)
            self.assertIn("糖尿病患者应定期检测。", summary)
            self.assertEqual(set(item["source_doc_ids"]), {"doc_1", "doc_2"})

    def test_merge_accumulates_three_way_conflicts(self):
        with tempfile.TemporaryDirectory() as tmp:
            service, db, self.tpl_id = self.make_service(Path(tmp))
            for index, doc in enumerate(["doc_1", "doc_2", "doc_3"], start=1):
                self.seed(service, doc, f"指南{index}", [
                    {
                        "item_key_value": "空腹血糖",
                        "properties": {"examName": "空腹血糖", "engName": f"FBG-{index}"},
                        "content": {"summary": f"来源{index}"},
                    },
                ])
            service.merge_documents(["doc_1", "doc_2", "doc_3"], self.tpl_id, "1")
            merged = service.list_merged()
            self.assertEqual(len(merged), 1)
            # A third different value must not overwrite the earlier conflict pair.
            self.assertEqual(
                set(merged[0]["conflict_fields"]["properties.engName"]),
                {"FBG-1", "FBG-2", "FBG-3"},
            )

    def test_merge_replaces_group_snapshot_per_doc_set(self):
        with tempfile.TemporaryDirectory() as tmp:
            service, db, self.tpl_id = self.make_service(Path(tmp))
            self.seed(service, "doc_1", "指南A", [
                {
                    "item_key_value": "糖化血红蛋白",
                    "properties": {"examName": "糖化血红蛋白", "engName": "HbA1c"},
                    "content": {"summary": "第一版"},
                },
            ])
            service.merge_documents(["doc_1"], self.tpl_id, "1")
            # Re-run with a larger set: the group is replaced, not appended.
            self.seed(service, "doc_2", "指南B", [
                {
                    "item_key_value": "空腹血糖",
                    "properties": {"examName": "空腹血糖", "engName": "FBG"},
                    "content": {"summary": "第二版"},
                },
            ])
            result = service.merge_documents(["doc_1", "doc_2"], self.tpl_id, "1")
            self.assertEqual(result["merged_count"], 2)
            merged = service.list_merged()
            self.assertEqual(len(merged), 2)
            self.assertEqual(
                {item["merge_key"] for item in merged}, {"糖化血红蛋白", "空腹血糖"}
            )


if __name__ == "__main__":
    unittest.main()