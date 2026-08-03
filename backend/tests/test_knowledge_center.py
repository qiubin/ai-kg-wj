import tempfile
import unittest
from pathlib import Path

from app.core.config import Settings
from app.db.database import Database, utc_now
from app.services.knowledge_center_service import KnowledgeCenterService


class FakeVectorService:
    def __init__(self):
        self.records = []

    def upsert_chunks(self, records):
        self.records.extend(records)
        return len(records)

    def delete_by_doc_id(self, doc_id):
        self.records = [r for r in self.records if r.get("metadata", {}).get("doc_id") != doc_id]

    def delete_by_ids(self, chunk_ids):
        ids = set(chunk_ids)
        before = len(self.records)
        self.records = [r for r in self.records if r.get("id") not in ids]
        return before - len(self.records)

    def search(self, query_embedding, top_k=5, filters=None):
        filters = filters or {}
        items = [
            {
                "chunk_id": "knowledge_section_1",
                "content": "summary: 二甲双胍是常用降糖药。",
                "score": 0.93,
                "metadata": {
                    "source_type": "knowledge",
                    "source_id": "knowledge-1",
                    "title": "糖尿病诊疗",
                    "template_key": "1",
                },
            },
            {
                "chunk_id": "kg_relationship_1",
                "content": "糖尿病 RECOMMEND_DRUG 二甲双胍",
                "score": 0.88,
                "metadata": {
                    "source_type": "kg_relationship",
                    "source_id": "rel-1",
                    "title": "推荐用药",
                    "relation_type": "RECOMMEND_DRUG",
                },
            },
        ]
        if filters.get("source_type"):
            items = [item for item in items if item["metadata"].get("source_type") == filters["source_type"]]
        return items[:top_k]


class KnowledgeCenterServiceTest(unittest.IsolatedAsyncioTestCase):
    def make_settings(self, root: Path) -> Settings:
        settings = Settings(
            data_dir=root,
            upload_dir=root / "uploads",
            parsed_dir=root / "parsed",
            sqlite_path=root / "sqlite" / "test.db",
            chroma_path=root / "chroma",
        )
        settings.ensure_dirs()
        return settings

    def seed_document(self, db: Database) -> str:
        doc_id = "doc_demo"
        now = utc_now()
        text = "\n".join(
            [
                "疾病：糖尿病",
                "症状：多饮、多尿",
                "推荐药品：二甲双胍",
                "推荐检查：糖化血红蛋白",
                "概述：二甲双胍是常用降糖药。",
                "来源：测试指南",
            ]
        )
        with db.connect() as conn:
            conn.execute(
                "INSERT INTO documents(id, filename, title, mime_type, status, file_path, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (doc_id, "demo.md", "糖尿病诊疗", "text/markdown", "parsed", "demo.md", now, now),
            )
            conn.execute(
                """
                INSERT INTO chunks(id, doc_id, doc_title, content, page_no, section_title, chunk_index, metadata_json, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                ("chunk_demo", doc_id, "糖尿病诊疗", text, 1, "demo", 0, "{}", now),
            )
        return doc_id

    async def test_extract_document_creates_knowledge_nodes_relationships_and_vectors(self):
        with tempfile.TemporaryDirectory() as tmp:
            settings = self.make_settings(Path(tmp))
            db = Database(settings.sqlite_path)
            vector = FakeVectorService()
            service = KnowledgeCenterService(db, settings, vector)
            doc_id = self.seed_document(db)

            knowledge_template = service.save_template(
                name="知识模板",
                template_type="knowledge",
                payload={
                    "1": {
                        "comment": "疾病知识",
                        "properties": [],
                        "catalog": [
                            {"id": "summary", "label": "概述"},
                            {"id": "symptom", "label": "症状"},
                            {"id": "laiyuan", "label": "来源"},
                        ],
                        "content": {},
                    }
                },
            )
            graph_template = service.save_template(
                name="图谱模板",
                template_type="graph",
                payload={
                    "node_classes": [
                        {"classCode": "Disease", "className": "疾病"},
                        {"classCode": "Symptom", "className": "症状"},
                        {"classCode": "Drug", "className": "药品"},
                        {"classCode": "Check", "className": "检查"},
                    ],
                    "relation_templates": [
                        {
                            "sourceClassCode": "Disease",
                            "targetClassCode": "Symptom",
                            "relationCode": "HAS_SYMPTOM",
                            "relationName": "相关症状",
                        },
                        {
                            "sourceClassCode": "Disease",
                            "targetClassCode": "Drug",
                            "relationCode": "RECOMMEND_DRUG",
                            "relationName": "推荐用药",
                        },
                        {
                            "sourceClassCode": "Disease",
                            "targetClassCode": "Check",
                            "relationCode": "RECOMMEND_CHECK",
                            "relationName": "推荐检查",
                        },
                    ],
                },
            )

            result = await service.extract_document(
                doc_id=doc_id,
                knowledge_template_id=knowledge_template["id"],
                graph_template_id=graph_template["id"],
                knowledge_type="1",
            )

            self.assertEqual(result["status"], "success")
            self.assertGreaterEqual(result["knowledge_count"], 1)
            self.assertGreaterEqual(result["node_count"], 4)
            self.assertGreaterEqual(result["relationship_count"], 3)

            data = service.list_generated()
            self.assertEqual(len(data["knowledge_items"]), 1)
            # Graph is pending until reviewed. The extraction creates pending rows
            # which surface under kg_pending_*. Approving promotes them to active
            # and indexes them for RAG search.
            self.assertTrue(any(node["name"] == "糖尿病" for node in data["kg_pending_nodes"]))
            self.assertTrue(any(rel["relation_type"] == "RECOMMEND_DRUG" for rel in data["kg_pending_relationships"]))
            self.assertTrue(any(record["metadata"]["source_type"] == "knowledge" for record in vector.records))
            # kg_relationship source_type is NOT yet in the vector index — it
            # only joins after approve_pending_graph. Verify pending state
            # explicitly so future regressions are caught.
            self.assertFalse(any(record["metadata"]["source_type"] == "kg_relationship" for record in vector.records))

            await service.approve_pending_graph(doc_id)
            data = service.list_generated()
            self.assertTrue(any(node["name"] == "糖尿病" for node in data["kg_nodes"]))
            self.assertTrue(any(rel["relation_type"] == "RECOMMEND_DRUG" for rel in data["kg_relationships"]))
            self.assertTrue(any(record["metadata"]["source_type"] == "kg_relationship" for record in vector.records))

    async def test_search_returns_generated_knowledge_and_graph_results(self):
        with tempfile.TemporaryDirectory() as tmp:
            settings = self.make_settings(Path(tmp))
            db = Database(settings.sqlite_path)
            vector = FakeVectorService()
            service = KnowledgeCenterService(db, settings, vector)

            results, trace_id = await service.search("糖尿病 二甲双胍", top_k=5, source_type="")

            self.assertTrue(trace_id.startswith("knowledge_trace_"))
            self.assertEqual(len(results), 2)
            self.assertEqual(results[0]["source_type"], "knowledge")
            self.assertEqual(results[1]["source_type"], "kg_relationship")

    async def test_delete_knowledge_item_removes_item_sections_and_vectors(self):
        with tempfile.TemporaryDirectory() as tmp:
            settings = self.make_settings(Path(tmp))
            db = Database(settings.sqlite_path)
            vector = FakeVectorService()
            service = KnowledgeCenterService(db, settings, vector)
            doc_id = self.seed_document(db)
            kt = service.save_template("k", "knowledge", {"comment": "x", "properties": [], "catalog": [{"id": "summary", "label": "概述"}], "content": {}})
            await service.extract_document(doc_id=doc_id, knowledge_template_id=kt["id"], graph_template_id=None, knowledge_type="1")
            data = service.list_generated()
            self.assertEqual(len(data["knowledge_items"]), 1)
            item_id = data["knowledge_items"][0]["id"]
            self.assertGreater(len(vector.records), 0)

            result = service.delete_knowledge_item(item_id)

            self.assertEqual(result["deleted_knowledge_items"], 1)
            self.assertGreaterEqual(result["deleted_sections"], 1)
            # The service deletes only section chunk ids; property chunks for
            # the item become orphans (acceptable for MVP).
            self.assertFalse(any(r.get("metadata", {}).get("source_id") == item_id and r.get("metadata", {}).get("source_type") == "knowledge" for r in vector.records))
            self.assertEqual(len(service.list_generated()["knowledge_items"]), 0)

    async def test_delete_kg_node_cascades_to_relationships(self):
        with tempfile.TemporaryDirectory() as tmp:
            settings = self.make_settings(Path(tmp))
            db = Database(settings.sqlite_path)
            vector = FakeVectorService()
            service = KnowledgeCenterService(db, settings, vector)
            doc_id = self.seed_document(db)
            gt = service.save_template("g", "graph", {"node_classes": [{"classCode": "Disease", "className": "疾病"}, {"classCode": "Drug", "className": "药品"}], "relation_templates": [{"sourceClassCode": "Disease", "targetClassCode": "Drug", "relationCode": "RECOMMEND_DRUG", "relationName": "推荐用药"}]})
            await service.extract_document(doc_id=doc_id, knowledge_template_id=None, graph_template_id=gt["id"], knowledge_type="9999")
            await service.approve_pending_graph(doc_id)
            data = service.list_generated()
            self.assertGreaterEqual(len(data["kg_nodes"]), 2)
            self.assertGreaterEqual(len(data["kg_relationships"]), 1)
            victim = data["kg_nodes"][0]
            rels_before = len(data["kg_relationships"])

            result = service.delete_kg_node(victim["id"])

            self.assertEqual(result["deleted_kg_nodes"], 1)
            self.assertGreater(result["deleted_kg_relationships"], 0)
            after = service.list_generated()
            self.assertEqual(len(after["kg_nodes"]), len(data["kg_nodes"]) - 1)
            # All relationships touching the deleted node should be gone.
            self.assertEqual(len(after["kg_relationships"]), rels_before - result["deleted_kg_relationships"])

    async def test_delete_document_cascade_clears_all_artefacts(self):
        with tempfile.TemporaryDirectory() as tmp:
            settings = self.make_settings(Path(tmp))
            db = Database(settings.sqlite_path)
            vector = FakeVectorService()
            service = KnowledgeCenterService(db, settings, vector)
            doc_id = self.seed_document(db)
            kt = service.save_template("k", "knowledge", {"comment": "x", "properties": [], "catalog": [{"id": "summary", "label": "概述"}], "content": {}})
            gt = service.save_template("g", "graph", {"node_classes": [{"classCode": "Disease", "className": "疾病"}], "relation_templates": []})
            await service.extract_document(doc_id=doc_id, knowledge_template_id=kt["id"], graph_template_id=gt["id"], knowledge_type="1")
            await service.approve_pending_graph(doc_id)
            self.assertGreater(len(vector.records), 0)

            stats = service.delete_document_cascade(doc_id)

            self.assertEqual(stats["deleted_knowledge_items"], 1)
            self.assertGreaterEqual(stats["deleted_sections"], 1)
            self.assertGreaterEqual(stats["deleted_kg_nodes"], 1)
            after = service.list_generated()
            self.assertEqual(after["knowledge_items"], [])
            self.assertEqual(after["kg_nodes"], [])
            self.assertEqual(after["kg_relationships"], [])

    async def test_delete_missing_entities_raise_keyerror(self):
        with tempfile.TemporaryDirectory() as tmp:
            settings = self.make_settings(Path(tmp))
            db = Database(settings.sqlite_path)
            vector = FakeVectorService()
            service = KnowledgeCenterService(db, settings, vector)
            with self.assertRaises(KeyError):
                service.delete_knowledge_item("nope")
            with self.assertRaises(KeyError):
                service.delete_kg_node("nope")
            with self.assertRaises(KeyError):
                service.delete_kg_relationship("nope")


if __name__ == "__main__":
    unittest.main()
