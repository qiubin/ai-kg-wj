import json
import re
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app.core.config import Settings
from app.db.database import Database, utc_now
from app.services.business_sync_service import (
    KNOWLEDGE_TYPE_MAP,
    BusinessSyncService,
    Snowflake,
    spell_code,
)

NOW = "2026-01-01T00:00:00Z"


class FakeCursor:
    def __init__(self, conn):
        self.conn = conn
        self.executed = []

    def execute(self, sql, params=None):
        if params is not None and isinstance(params, (list, tuple)):
            # Validate positional binds count vs placeholders count in SQL
            placeholders = re.findall(r":\w+", sql)
            if placeholders and len(placeholders) != len(params):
                raise ValueError(
                    f"DPY-4009: {len(placeholders)} positional bind values are required but {len(params)} were provided"
                )
        self.executed.append((sql, list(params) if isinstance(params, (list, tuple)) else params))
        return self

    def fetchone(self):
        return self.conn.next_single()


class FakeOracleConn:
    """Queued fetchone() results; extra fetches return None (not found)."""

    def __init__(self, fetchone_results=()):
        self._fetchone_results = list(fetchone_results)
        self.cursor_obj = FakeCursor(self)
        self.commits = 0

    def next_single(self):
        if self._fetchone_results:
            return self._fetchone_results.pop(0)
        return None

    def cursor(self):
        return self.cursor_obj

    def commit(self):
        self.commits += 1

    def close(self):
        pass


class BusinessSyncServiceTest(unittest.TestCase):
    def make_service(self, tmp: str, seed: bool = True):
        settings = Settings(
            data_dir=Path(tmp),
            upload_dir=Path(tmp) / "uploads",
            parsed_dir=Path(tmp) / "parsed",
            sqlite_path=Path(tmp) / "sqlite" / "test.db",
        )
        settings.ensure_dirs()
        db = Database(settings.sqlite_path)
        service = BusinessSyncService(db, settings)
        if seed:
            self.seed(db)
        return db, service

    def seed(self, db: Database) -> None:
        tpl_payload = {
            "8-2": {
                "comment": "检验检查说明书-检查",
                "properties": [{"id": "engName", "label": "英文缩写"}],
                "catalog": [
                    {"id": "summary", "label": "概述"},
                    {"id": "laiyuan", "label": "来源"},
                ],
            }
        }
        content = {
            "properties": {"engName": "PFT", "extraProp": "额外"},
            "catalog": [
                {"id": "summary", "label": "概述"},
                {"id": "laiyuan", "label": "来源"},
            ],
            "content": {
                "summary": "肺通气功能检查说明",
                "laiyuan": "医学检验基础（人民卫生出版社）",
            },
        }
        with db.connect() as conn:
            conn.execute(
                "INSERT INTO documents(id, filename, title, mime_type, status, file_path, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                ("doc-1", "检验手册.md", "检验手册", "text/markdown", "parsed", "data/uploads/doc-1.md", NOW, NOW),
            )
            conn.execute(
                "INSERT INTO knowledge_templates(id, name, template_type, payload_json, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                ("tpl-1", "检验检查说明书", "knowledge", json.dumps(tpl_payload, ensure_ascii=False), NOW, NOW),
            )
            conn.execute(
                "INSERT INTO knowledge_items(id, doc_id, title, knowledge_type, template_id, content_json, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                ("k-1", "doc-1", "肺通气功能", "8-2", "tpl-1", json.dumps(content, ensure_ascii=False), NOW, NOW),
            )
            conn.execute(
                "INSERT INTO knowledge_items(id, doc_id, title, knowledge_type, template_id, content_json, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                ("k-2", "doc-1", "通用条目", "9999", "tpl-1", json.dumps({"properties": {}, "catalog": [], "content": {}}, ensure_ascii=False), NOW, NOW),
            )
            # dict_term_code：Disease 需 ICD10 锚定码（2026-11 图谱单源：
            # 锚不上的 Disease 不同步），FakeOracleConn 的字典查询返回
            # (DICT_ID, DICT_NAME) 支撑 DICT_ID/DICT_NAME 写入。
            for node_id, label, name, status, dict_term_code in (
                ("n-1", "Disease", "糖尿病", "active", "E10"),
                ("n-2", "Symptom", "多饮", "active", ""),
                ("n-3", "Symptom", "待审核症状", "pending", ""),
            ):
                conn.execute(
                    "INSERT INTO kg_nodes(id, doc_id, label, name, code, dict_term_code, properties_json, status, created_at, updated_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (node_id, "doc-1", label, name, "", dict_term_code,
                     json.dumps({"icd10": "E10"} if label == "Disease" else {}, ensure_ascii=False),
                     status, NOW, NOW),
                )
            conn.execute(
                "INSERT INTO kg_relationships(id, doc_id, start_node_id, start_node_name, end_node_id, end_node_name, "
                "relation_type, relation_name, properties_json, status, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                ("r-1", "doc-1", "n-1", "糖尿病", "n-2", "多饮", "HAS_SYMPTOM", "症状", "{}", "active", NOW, NOW),
            )

    # ── pure helpers ──

    def test_knowledge_type_map_covers_required_types(self):
        expect = {
            "1": ("1", None, None), "3": ("3", None, None), "6": ("6", None, "6"),
            "9": ("9", None, None), "11": ("11", None, None),
            "8-1": ("8", "8-1", None), "8-2": ("8", "8-2", None),
        }
        self.assertEqual(KNOWLEDGE_TYPE_MAP, expect)

    def test_spell_code_matches_business_format(self):
        self.assertEqual(spell_code("肺通气功能"), "FTQGN")
        self.assertEqual(spell_code("脑脊液常规检验（CSF）"), "NJYCGJY（CSF）")
        self.assertEqual(spell_code(""), "")

    def test_snowflake_ids_unique_and_increasing(self):
        gen = Snowflake()
        ids = [gen.next_id() for _ in range(1000)]
        self.assertEqual(len(set(ids)), len(ids))
        self.assertEqual(ids, sorted(ids))
        self.assertTrue(all(0 < i < (1 << 63) for i in ids))  # 64-bit positive

    # ── 需求2: knowledge sync ──

    def test_sync_knowledge_dry_run_renders_row(self):
        with tempfile.TemporaryDirectory() as tmp:
            db, service = self.make_service(tmp)
            result = service.sync_knowledge(dry_run=True)
            self.assertEqual(result["status"], "success")
            self.assertEqual(result["total"], 2)
            self.assertEqual(result["inserted"], 1)  # 9999 被跳过
            self.assertEqual(result["skipped"], 1)
            preview = result["preview"][0]
            self.assertEqual(preview["name"], "肺通气功能")
            self.assertEqual(preview["type"], "8")
            self.assertEqual(preview["child_type"], "8-2")
            self.assertIsNone(preview["knowledge_class"])
            self.assertEqual(preview["knowledge_type"], "15")
            self.assertEqual(preview["spell_code"], "FTQGN")
            self.assertEqual(preview["source"], "医学检验基础（人民卫生出版社）")
            self.assertIn("未配置业务库类型映射", result["failed"][0]["reason"])

    def test_sync_knowledge_inserts_then_updates_idempotently(self):
        with tempfile.TemporaryDirectory() as tmp:
            db, service = self.make_service(tmp)
            # 第一次：业务库无同名 -> INSERT
            fake = FakeOracleConn([None])
            with patch.object(service, "_connect", return_value=fake):
                result = service.sync_knowledge()
            self.assertEqual(result["inserted"], 1)
            self.assertEqual(result["updated"], 0)
            sql, params = fake.cursor_obj.executed[1]
            self.assertIn("INSERT INTO zycdss.k_knowledge", sql)
            # TYPE/CHILD_TYPE/KNOWLEDGE_TYPE 绑定值
            self.assertEqual(params[2], "8")          # :3 TYPE
            self.assertEqual(params[10], "8-2")       # :11 CHILD_TYPE
            self.assertEqual(params[12], "15")        # :13 KNOWLEDGE_TYPE
            content = json.loads(params[3])           # :4 CONTENT
            self.assertEqual(content["content"]["summary"], "肺通气功能检查说明")
            props = {p["id"]: p for p in content["properties"]}
            self.assertEqual(props["engName"]["value"], "PFT")
            self.assertEqual(props["engName"]["label"], "英文缩写")
            self.assertEqual(props["extraProp"]["value"], "额外")
            biz_id = params[0]
            self.assertTrue(biz_id and len(biz_id) == 32 and biz_id.isupper())

            # 第二次：本地日志命中 -> UPDATE，且不再查重
            fake2 = FakeOracleConn()
            with patch.object(service, "_connect", return_value=fake2):
                result2 = service.sync_knowledge()
            self.assertEqual(result2["inserted"], 0)
            self.assertEqual(result2["updated"], 1)
            sql2, params2 = fake2.cursor_obj.executed[0]
            self.assertIn("UPDATE zycdss.k_knowledge", sql2)
            self.assertEqual(params2[-1], biz_id)
            with db.connect() as conn:
                log = conn.execute(
                    "SELECT business_id FROM business_sync_log WHERE local_id='k-1' AND entity_type='knowledge'"
                ).fetchone()
            self.assertEqual(log["business_id"], biz_id)

    def test_sync_knowledge_dedup_on_name_type_reuses_id(self):
        with tempfile.TemporaryDirectory() as tmp:
            db, service = self.make_service(tmp)
            fake = FakeOracleConn([("EXISTINGID313131313131313131",)])
            with patch.object(service, "_connect", return_value=fake):
                result = service.sync_knowledge()
            self.assertEqual(result["inserted"], 0)
            self.assertEqual(result["updated"], 1)
            sql, params = fake.cursor_obj.executed[1]
            self.assertIn("UPDATE zycdss.k_knowledge", sql)
            self.assertEqual(params[-1], "EXISTINGID313131313131313131")

    # ── 需求3: graph sync ──

    def test_sync_graph_by_node_id_syncs_node_and_associated_relations(self):
        with tempfile.TemporaryDirectory() as tmp:
            db, service = self.make_service(tmp)
            # Add an isolated node and another separate pair of connected nodes
            with db.connect() as conn:
                conn.execute(
                    "INSERT INTO kg_nodes(id, doc_id, label, name, code, properties_json, status, created_at, updated_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    ("n-4", "doc-1", "Disease", "高血压", "", "{}", "active", NOW, NOW),
                )
                conn.execute(
                    "INSERT INTO kg_nodes(id, doc_id, label, name, code, properties_json, status, created_at, updated_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    ("n-5", "doc-1", "Symptom", "头晕", "", "{}", "active", NOW, NOW),
                )
                conn.execute(
                    "INSERT INTO kg_relationships(id, doc_id, start_node_id, start_node_name, end_node_id, end_node_name, "
                    "relation_type, relation_name, properties_json, status, created_at, updated_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    ("r-2", "doc-1", "n-4", "高血压", "n-5", "头晕", "HAS_SYMPTOM", "症状", "{}", "active", NOW, NOW),
                )

            # Sync ONLY n-1 ("糖尿病")
            # Should sync n-1, associated rel r-1, and endpoint n-2 ("多饮")
            # Should NOT sync n-3 (isolated), n-4, n-5, or r-2
            fake = FakeOracleConn([("DICTID1", "糖尿病"), None, None, None])  # n-1 字典锚定+查重miss, n-2 miss, r-1 miss
            with patch.object(service, "_connect", return_value=fake):
                result = service.sync_graph(node_ids=["n-1"])

            self.assertEqual(result["status"], "success")
            self.assertEqual(result["total_nodes"], 2)  # n-1 and n-2
            self.assertEqual(result["inserted_nodes"], 2)
            self.assertEqual(result["total_relationships"], 1)  # r-1
            self.assertEqual(result["inserted_relationships"], 1)

            inserts = [(sql, p) for sql, p in fake.cursor_obj.executed
                       if sql.startswith("INSERT INTO zycdss.neo4j_node")]
            self.assertEqual(len(inserts), 2)
            names = {p[2] for _, p in inserts}
            self.assertEqual(names, {"糖尿病", "多饮"})
            self.assertNotIn("高血压", names)
            self.assertNotIn("头晕", names)
            self.assertNotIn("待审核症状", names)

    def test_sync_graph_head_disease_does_not_pull_sibling_diseases(self):
        """When syncing 1级高血压, outbound/inbound relations to 2级高血压, 3级高血压 or 高血压 must not pull them in."""
        with tempfile.TemporaryDirectory() as tmp:
            db, service = self.make_service(tmp)
            with db.connect() as conn:
                conn.execute(
                    "INSERT INTO kg_nodes(id, doc_id, label, name, code, properties_json, status, created_at, updated_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    ("d-1", "doc-1", "Disease", "1级高血压", "", "{}", "active", NOW, NOW),  # dict_term_code 在下方 UPDATE 补
                )
                conn.execute(
                    "INSERT INTO kg_nodes(id, doc_id, label, name, code, properties_json, status, created_at, updated_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    ("d-2", "doc-1", "Disease", "2级高血压", "", "{}", "active", NOW, NOW),
                )
                conn.execute(
                    "INSERT INTO kg_nodes(id, doc_id, label, name, code, properties_json, status, created_at, updated_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    ("d-3", "doc-1", "Disease", "3级高血压", "", "{}", "active", NOW, NOW),
                )
                conn.execute(
                    "INSERT INTO kg_nodes(id, doc_id, label, name, code, properties_json, status, created_at, updated_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    ("s-1", "doc-1", "Symptom", "头晕", "", "{}", "active", NOW, NOW),
                )
                # 1) Outbound to symptom
                conn.execute(
                    "INSERT INTO kg_relationships(id, doc_id, start_node_id, start_node_name, end_node_id, end_node_name, "
                    "relation_type, relation_name, properties_json, status, created_at, updated_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    ("rel-1", "doc-1", "d-1", "1级高血压", "s-1", "头晕", "HAS_SYMPTOM", "症状", "{}", "active", NOW, NOW),
                )
                # 2) Outbound to 2级高血压 (differential diagnosis)
                conn.execute(
                    "INSERT INTO kg_relationships(id, doc_id, start_node_id, start_node_name, end_node_id, end_node_name, "
                    "relation_type, relation_name, properties_json, status, created_at, updated_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    ("rel-2", "doc-1", "d-1", "1级高血压", "d-2", "2级高血压", "has_differential_diagnosis", "鉴别诊断", "{}", "active", NOW, NOW),
                )
                # 3) Inbound from 3级高血压 (clinical subtype)
                conn.execute(
                    "INSERT INTO kg_relationships(id, doc_id, start_node_id, start_node_name, end_node_id, end_node_name, "
                    "relation_type, relation_name, properties_json, status, created_at, updated_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    ("rel-3", "doc-1", "d-3", "3级高血压", "d-1", "1级高血压", "has_clinical_subtype", "临床亚型", "{}", "active", NOW, NOW),
                )

            with db.connect() as conn:
                conn.execute(
                    "UPDATE kg_nodes SET dict_term_code = ? WHERE id = ?",
                    ("I10", "d-1"),
                )
            # Sync ONLY d-1 ("1级高血压")
            fake = FakeOracleConn([("DICTID1", "1级高血压"), None, None, None])  # d-1 字典锚定+查重miss, s-1 miss, rel-1 miss
            with patch.object(service, "_connect", return_value=fake):
                result = service.sync_graph(node_ids=["d-1"])

            self.assertEqual(result["status"], "success")
            self.assertEqual(result["total_nodes"], 2)  # d-1 and s-1
            self.assertEqual(result["inserted_nodes"], 2)
            self.assertEqual(result["total_relationships"], 1)  # rel-1
            self.assertEqual(result["inserted_relationships"], 1)

            inserts = [(sql, p) for sql, p in fake.cursor_obj.executed
                       if sql.startswith("INSERT INTO zycdss.neo4j_node")]
            self.assertEqual(len(inserts), 2)
            names = {p[2] for _, p in inserts}
            self.assertEqual(names, {"1级高血压", "头晕"})
            self.assertNotIn("2级高血压", names)
            self.assertNotIn("3级高血压", names)

    def test_sync_graph_all_nodes_and_relationships(self):
        with tempfile.TemporaryDirectory() as tmp:
            db, service = self.make_service(tmp)
            # In seed: n-1, n-2 active + n-3 pending (审核闸门：pending 不同步), r-1 (1 relation)
            fake = FakeOracleConn([("DICTID1", "糖尿病"), None, None, None])  # n-1 字典锚定+查重miss, n-2 miss, r-1 miss
            with patch.object(service, "_connect", return_value=fake):
                result = service.sync_graph()
            self.assertEqual(result["status"], "success")
            self.assertEqual(result["inserted_nodes"], 2)
            self.assertEqual(result["inserted_relationships"], 1)
            self.assertEqual(fake.commits, 1)

            inserts = [(sql, p) for sql, p in fake.cursor_obj.executed
                       if sql.startswith("INSERT INTO zycdss.neo4j_node")]
            self.assertEqual(len(inserts), 2)
            labels = {p[1] for _, p in inserts}
            self.assertEqual(labels, {"Disease", "Symptom"})
            names = {p[2] for _, p in inserts}
            self.assertEqual(names, {"糖尿病", "多饮"})
            self.assertNotIn("待审核症状", names)

            # PROPERTIES CLOB 带 name 与 spellShort
            disease_row = next(p for _, p in inserts if p[1] == "Disease")
            props = json.loads(disease_row[3])
            self.assertEqual(props["name"], "糖尿病")
            self.assertEqual(props["spellShort"], "TNB")
            self.assertEqual(props["icd10"], "E10")

            rel_sql, rel_params = next(
                (sql, p) for sql, p in fake.cursor_obj.executed
                if sql.startswith("INSERT INTO zycdss.neo4j_relationship")
            )
            self.assertEqual(rel_params[1], "HAS_SYMPTOM")   # LABEL
            self.assertEqual(rel_params[2], "症状")          # NAME (Chinese)

    def test_sync_graph_translates_english_relation_to_chinese_name(self):
        """When kg_relationships has English relation_name (e.g. has_medication), sync writes Chinese into neo4j_relationship.NAME."""
        with tempfile.TemporaryDirectory() as tmp:
            db, service = self.make_service(tmp)
            with db.connect() as conn:
                conn.execute(
                    "INSERT INTO kg_nodes(id, doc_id, label, name, code, properties_json, status, created_at, updated_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    ("n-med-1", "doc-1", "Medication", "二甲双胍", "", "{}", "active", NOW, NOW),
                )
                conn.execute(
                    "INSERT INTO kg_relationships(id, doc_id, start_node_id, start_node_name, end_node_id, end_node_name, "
                    "relation_type, relation_name, properties_json, status, created_at, updated_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    ("r-med-1", "doc-1", "n-1", "糖尿病", "n-med-1", "二甲双胍", "has_medication", "has_medication", "{}", "active", NOW, NOW),
                )
            fake = FakeOracleConn([("DICTID1", "糖尿病"), None, None, None])
            with patch.object(service, "_connect", return_value=fake):
                result = service.sync_graph(node_ids=["n-1"])

            self.assertEqual(result["status"], "success")
            rel_inserts = [p for sql, p in fake.cursor_obj.executed
                           if sql.startswith("INSERT INTO zycdss.neo4j_relationship")]
            med_rel = next(p for p in rel_inserts if p[1] == "has_medication")
            self.assertEqual(med_rel[1], "has_medication")   # LABEL
            self.assertEqual(med_rel[2], "推荐药物")          # NAME in Chinese!

    def test_sync_graph_reuses_existing_node_and_rel(self):
        with tempfile.TemporaryDirectory() as tmp:
            db, service = self.make_service(tmp)
            # n-1 命中已有业务节点(111)，n-2 未命中 -> 插入；r-1 命中已有关系(999)
            # （n-3 为 pending，审核闸门拦截，不参与同步）
            fake = FakeOracleConn([("DICTID1", "糖尿病"), ("111",), None, ("999",)])
            with patch.object(service, "_connect", return_value=fake):
                result = service.sync_graph()
            self.assertEqual(result["updated_nodes"], 1)
            self.assertEqual(result["inserted_nodes"], 1)
            self.assertEqual(result["updated_relationships"], 1)
            self.assertEqual(result["inserted_relationships"], 0)
            rel_updates = [p for sql, p in fake.cursor_obj.executed
                           if sql.startswith("UPDATE zycdss.neo4j_relationship")]
            self.assertEqual(rel_updates[0][-1], 999)

    def test_sync_graph_dry_run_makes_no_connection(self):
        with tempfile.TemporaryDirectory() as tmp:
            db, service = self.make_service(tmp)
            with patch.object(service, "_connect", side_effect=AssertionError("should not connect")):
                result = service.sync_graph(dry_run=True)
            self.assertEqual(result["inserted_nodes"], 2)
            self.assertEqual(result["total_relationships"], 1)
            self.assertEqual(len(result["preview"]["nodes"]), 2)

    def test_sync_knowledge_doc_scope(self):
        with tempfile.TemporaryDirectory() as tmp:
            db, service = self.make_service(tmp)
            fake = FakeOracleConn([None])
            with patch.object(service, "_connect", return_value=fake):
                result = service.sync_knowledge(doc_id="doc-1")
            self.assertEqual(result["total"], 2)

            empty = service.sync_knowledge(doc_id="doc-not-exists")
            self.assertEqual(empty["total"], 0)


if __name__ == "__main__":
    unittest.main()
