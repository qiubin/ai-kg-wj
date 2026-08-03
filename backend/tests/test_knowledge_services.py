import tempfile
import unittest
from pathlib import Path

from app.core.config import Settings
from app.db.database import Database
from app.services.knowledge_sync_service import KnowledgeSyncService


class FakeOracleClient:
    def __init__(self):
        self.calls = []
        self.rows = {
            "zycdss.neo4j_node_class": [
                {"ID": "class-1", "CLASS_CODE": "Disease", "CLASS_NAME": "疾病"},
                {"ID": "class-2", "CLASS_CODE": "Drug", "CLASS_NAME": "药品"},
                {"ID": "class-3", "CLASS_CODE": "Check", "CLASS_NAME": "检查"},
            ],
            "zycdss.neo4j_node_relation": [
                {"ID": "tpl-1", "CLASS_ID": "class-1", "NAME": "推荐用药"},
                {"ID": "tpl-2", "CLASS_ID": "class-1", "NAME": "推荐检查"},
                {"ID": "tpl-3", "CLASS_ID": "class-1", "NAME": "相关症状"},
            ],
            "zycdss.neo4j_node": [
                {"ID": "node-1", "LABEL": "Disease", "NAME": "糖尿病", "CODE": "E11"},
                {"ID": "node-2", "LABEL": "Drug", "NAME": "二甲双胍", "CODE": "D001"},
                {"ID": "node-3", "LABEL": "Check", "NAME": "糖化血红蛋白", "CODE": "C001"},
            ],
            "zycdss.neo4j_relationship": [
                {"ID": "rel-1", "START_NODE_ID": "node-1", "END_NODE_ID": "node-2", "TYPE": "RECOMMEND_DRUG"},
                {"ID": "rel-2", "START_NODE_ID": "node-1", "END_NODE_ID": "node-3", "TYPE": "RECOMMEND_CHECK"},
                {"ID": "rel-3", "START_NODE_ID": "node-1", "END_NODE_ID": "node-x", "TYPE": "HAS_SYMPTOM"},
            ],
            "zycdss.k_knowledge": [
                {"ID": "know-1", "NAME": "糖尿病诊疗知识", "TYPE": "1", "CONTENT": "二甲双胍是常用降糖药。"},
                {"ID": "know-2", "NAME": "高血压诊疗知识", "TYPE": "1", "CONTENT": "控制血压需要生活方式干预。"},
                {"ID": "know-3", "NAME": "冠心病诊疗知识", "TYPE": "1", "CONTENT": "关注心绞痛症状。"},
            ],
        }

    def fetch_table(self, table_name, limit=None):
        self.calls.append((table_name, limit))
        rows = self.rows[table_name]
        return rows if limit is None else rows[:limit]


class FakeVectorService:
    def __init__(self):
        self.records = []

    def upsert_chunks(self, records):
        self.records.extend(records)
        return len(records)

    def search(self, query_embedding, top_k=5, filters=None):
        return [
            {
                "chunk_id": "knowledge_know-1",
                "content": "糖尿病诊疗知识\n二甲双胍是常用降糖药。",
                "score": 0.91,
                "metadata": {
                    "source_type": "knowledge",
                    "source_table": "zycdss.k_knowledge",
                    "source_id": "know-1",
                    "title": "糖尿病诊疗知识",
                },
            }
        ][:top_k]


class KnowledgeServicesTest(unittest.IsolatedAsyncioTestCase):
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

    async def test_sync_samples_business_tables_but_loads_all_graph_templates(self):
        with tempfile.TemporaryDirectory() as tmp:
            settings = self.make_settings(Path(tmp))
            db = Database(settings.sqlite_path)
            oracle = FakeOracleClient()
            vector = FakeVectorService()

            service = KnowledgeSyncService(db, settings, vector, oracle_client=oracle)
            result = await service.sync(scope="all", sample_limit=2)

            self.assertEqual(result["status"], "success")
            self.assertIn(("zycdss.neo4j_node_class", None), oracle.calls)
            self.assertIn(("zycdss.neo4j_node_relation", None), oracle.calls)
            self.assertIn(("zycdss.neo4j_node", 2), oracle.calls)
            self.assertIn(("zycdss.neo4j_relationship", 2), oracle.calls)
            self.assertIn(("zycdss.k_knowledge", 2), oracle.calls)

            with db.connect() as conn:
                self.assertEqual(conn.execute("SELECT COUNT(*) FROM kg_node_classes").fetchone()[0], 3)
                self.assertEqual(conn.execute("SELECT COUNT(*) FROM kg_relation_templates").fetchone()[0], 3)
                self.assertEqual(conn.execute("SELECT COUNT(*) FROM kg_nodes").fetchone()[0], 2)
                self.assertEqual(conn.execute("SELECT COUNT(*) FROM kg_relationships").fetchone()[0], 2)
                self.assertEqual(conn.execute("SELECT COUNT(*) FROM knowledge_items").fetchone()[0], 2)

            source_types = {record["metadata"]["source_type"] for record in vector.records}
            self.assertTrue({"knowledge", "kg_node", "kg_relationship", "kg_template"}.issubset(source_types))


if __name__ == "__main__":
    unittest.main()
