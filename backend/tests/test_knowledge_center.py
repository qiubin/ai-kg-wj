import json
import tempfile
import unittest
from pathlib import Path

from app.core.config import Settings
from app.db.database import Database, utc_now
from app.services.knowledge_center_service import KnowledgeCenterService

# ── Fake LLM responses (deterministic, no network) ──

KNOWLEDGE_LLM_RESPONSE = json.dumps(
    {
        "properties": {},
        "content": {
            "summary": "二甲双胍是常用降糖药。",
            "symptom": "多饮、多尿",
            "laiyuan": "测试指南",
        },
    },
    ensure_ascii=False,
)

GRAPH_LLM_RESPONSE = json.dumps(
    {
        "nodes": [
            {"label": "Disease", "name": "糖尿病"},
            {"label": "Symptom", "name": "多饮"},
            {"label": "Drug", "name": "二甲双胍"},
            {"label": "Check", "name": "糖化血红蛋白"},
        ],
        "relationships": [
            {"start": "糖尿病", "type": "HAS_SYMPTOM", "end": "多饮"},
            {"start": "糖尿病", "type": "RECOMMEND_DRUG", "end": "二甲双胍"},
            {"start": "糖尿病", "type": "RECOMMEND_CHECK", "end": "糖化血红蛋白"},
        ],
    },
    ensure_ascii=False,
)


def install_fake_llm(service: KnowledgeCenterService, knowledge_response: str = KNOWLEDGE_LLM_RESPONSE, graph_response: str = GRAPH_LLM_RESPONSE) -> None:
    """Replace LLMClient._chat with a deterministic fake keyed on prompt content."""

    async def fake_chat(user: str, system: str = "", model: str | None = None, temperature: float = 0.2, max_tokens: int = 2048, json_mode: bool = False, json_schema: dict | None = None) -> str:
        if "实体类型定义" in user:  # graph prompt marker
            return graph_response
        return knowledge_response

    service.llm._chat = fake_chat  # type: ignore[method-assign]


class KnowledgeCenterServiceTest(unittest.IsolatedAsyncioTestCase):
    def make_settings(self, root: Path) -> Settings:
        settings = Settings(
            data_dir=root,
            upload_dir=root / "uploads",
            parsed_dir=root / "parsed",
            sqlite_path=root / "sqlite" / "test.db",
            llm_api_url="http://fake-llm.test/v1/chat/completions",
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

    def make_service_impl(self, root: Path, with_llm: bool = True) -> tuple[KnowledgeCenterService, Database]:
        settings = self.make_settings(Path(root))
        if not with_llm:
            settings.llm_api_url = None
        db = Database(settings.sqlite_path)
        service = KnowledgeCenterService(db, settings)
        return service, db

    def save_templates(self, service: KnowledgeCenterService) -> tuple[dict, dict]:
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
                    {"sourceClassCode": "Disease", "targetClassCode": "Symptom", "relationCode": "HAS_SYMPTOM", "relationName": "相关症状"},
                    {"sourceClassCode": "Disease", "targetClassCode": "Drug", "relationCode": "RECOMMEND_DRUG", "relationName": "推荐用药"},
                    {"sourceClassCode": "Disease", "targetClassCode": "Check", "relationCode": "RECOMMEND_CHECK", "relationName": "推荐检查"},
                ],
            },
        )
        return knowledge_template, graph_template

    async def test_extract_document_creates_knowledge_nodes_and_relationships(self):
        with tempfile.TemporaryDirectory() as tmp:
            service, db = self.make_service_impl(tmp)
            install_fake_llm(service)
            doc_id = self.seed_document(db)
            kt, gt = self.save_templates(service)

            result = await service.extract_document(
                doc_id=doc_id,
                knowledge_template_id=kt["id"],
                graph_template_id=gt["id"],
                knowledge_type="1",
            )

            self.assertEqual(result["status"], "success")
            self.assertEqual(result["indexed_count"], 0)  # no vector index in current project
            self.assertGreaterEqual(result["knowledge_count"], 1)
            self.assertGreaterEqual(result["node_count"], 4)
            self.assertGreaterEqual(result["relationship_count"], 3)

            data = service.list_generated()
            self.assertEqual(len(data["knowledge_items"]), 1)
            item = data["knowledge_items"][0]
            self.assertEqual(item["content"]["content"]["symptom"], "多饮、多尿")
            # Graph rows are pending until reviewed.
            self.assertTrue(any(node["name"] == "糖尿病" for node in data["kg_pending_nodes"]))
            self.assertTrue(any(rel["relation_type"] == "RECOMMEND_DRUG" for rel in data["kg_pending_relationships"]))

            await service.approve_pending_graph(doc_id)
            data = service.list_generated()
            self.assertTrue(any(node["name"] == "糖尿病" for node in data["kg_nodes"]))
            self.assertTrue(any(rel["relation_type"] == "RECOMMEND_DRUG" for rel in data["kg_relationships"]))

    async def test_extract_without_llm_config_raises(self):
        """Extraction must fail loudly when no LLM API is configured — no regex fallback."""
        with tempfile.TemporaryDirectory() as tmp:
            service, db = self.make_service_impl(tmp, with_llm=False)
            doc_id = self.seed_document(db)
            kt, gt = self.save_templates(service)

            with self.assertRaises(ValueError) as ctx:
                await service.extract_document(
                    doc_id=doc_id,
                    knowledge_template_id=kt["id"],
                    graph_template_id=None,
                    knowledge_type="1",
                )
            self.assertIn("LLM", str(ctx.exception))

    async def test_extract_llm_failure_raises_and_job_failed(self):
        """LLM failure must surface as an error, never silently fall back."""
        with tempfile.TemporaryDirectory() as tmp:
            service, db = self.make_service_impl(tmp)
            doc_id = self.seed_document(db)
            kt, gt = self.save_templates(service)

            async def broken_chat(user: str, system: str = "", model: str | None = None, temperature: float = 0.2, max_tokens: int = 2048, json_mode: bool = False, json_schema: dict | None = None) -> str:
                raise RuntimeError("llm down")

            service.llm._chat = broken_chat  # type: ignore[method-assign]

            with self.assertRaises(RuntimeError):
                await service.extract_document(
                    doc_id=doc_id,
                    knowledge_template_id=kt["id"],
                    graph_template_id=gt["id"],
                    knowledge_type="1",
                )
            with service.db.connect() as conn:
                job = conn.execute("SELECT status, message FROM knowledge_extraction_jobs WHERE doc_id = ?", (doc_id,)).fetchone()
            self.assertEqual(job["status"], "failed")

    async def test_delete_knowledge_item_removes_item_and_sections(self):
        with tempfile.TemporaryDirectory() as tmp:
            service, db = self.make_service_impl(tmp)
            install_fake_llm(service)
            doc_id = self.seed_document(db)
            kt = service.save_template("k", "knowledge", {"comment": "x", "properties": [], "catalog": [{"id": "summary", "label": "概述"}], "content": {}})
            await service.extract_document(doc_id=doc_id, knowledge_template_id=kt["id"], graph_template_id=None, knowledge_type="1")
            data = service.list_generated()
            self.assertEqual(len(data["knowledge_items"]), 1)
            item_id = data["knowledge_items"][0]["id"]

            result = service.delete_knowledge_item(item_id)

            self.assertEqual(result["deleted_knowledge_items"], 1)
            self.assertGreaterEqual(result["deleted_sections"], 1)
            self.assertEqual(len(service.list_generated()["knowledge_items"]), 0)

    async def test_delete_kg_node_cascades_to_relationships(self):
        with tempfile.TemporaryDirectory() as tmp:
            service, db = self.make_service_impl(tmp)
            install_fake_llm(service)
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
            self.assertEqual(len(after["kg_relationships"]), rels_before - result["deleted_kg_relationships"])

    async def test_delete_document_cascade_clears_all_artefacts(self):
        with tempfile.TemporaryDirectory() as tmp:
            service, db = self.make_service_impl(tmp)
            install_fake_llm(service)
            doc_id = self.seed_document(db)
            kt = service.save_template("k", "knowledge", {"comment": "x", "properties": [], "catalog": [{"id": "summary", "label": "概述"}], "content": {}})
            gt = service.save_template("g", "graph", {"node_classes": [{"classCode": "Disease", "className": "疾病"}], "relation_templates": []})
            await service.extract_document(doc_id=doc_id, knowledge_template_id=kt["id"], graph_template_id=gt["id"], knowledge_type="1")
            await service.approve_pending_graph(doc_id)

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
            service, db = self.make_service_impl(tmp)
            with self.assertRaises(KeyError):
                service.delete_knowledge_item("nope")
            with self.assertRaises(KeyError):
                service.delete_kg_node("nope")
            with self.assertRaises(KeyError):
                service.delete_kg_relationship("nope")


if __name__ == "__main__":
    unittest.main()
