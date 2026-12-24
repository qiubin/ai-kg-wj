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
        self.rowcount = 1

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

    def fetchall(self):
        return self.conn.next_many()


class FakeOracleConn:
    """Queued fetch results; extra fetches return None / [] (not found)."""

    def __init__(self, fetchone_results=(), fetchall_results=()):
        self._fetchone_results = list(fetchone_results)
        self._fetchall_results = list(fetchall_results)
        self.cursor_obj = FakeCursor(self)
        self.commits = 0

    def next_single(self):
        if self._fetchone_results:
            return self._fetchone_results.pop(0)
        return None

    def next_many(self):
        if self._fetchall_results:
            return self._fetchall_results.pop(0)
        return []

    def cursor(self):
        return self.cursor_obj

    def commit(self):
        self.commits += 1

    def close(self):
        pass


class FakeCountResult:
    """Neo4j 回查结果（.single()）。"""

    def __init__(self, count):
        self._count = count

    def single(self):
        return {"c": self._count}


class BusinessSyncServiceTest(unittest.TestCase):
    def make_service(self, tmp: str, seed: bool = True):
        settings = Settings(
            data_dir=Path(tmp),
            upload_dir=Path(tmp) / "uploads",
            parsed_dir=Path(tmp) / "parsed",
            sqlite_path=Path(tmp) / "sqlite" / "test.db",
            # 单测禁止连真 Neo4j：显式清空（.env 里的 NEO4J_* 也不会生效）
            neo4j_uri="",
            neo4j_user="",
            neo4j_password="",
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

    def test_concurrent_graph_sync_is_rejected_instead_of_duplicating(self):
        """已有同步在跑时第二次提交必须直接拒绝，避免并发查重失效插入重复节点。"""
        with tempfile.TemporaryDirectory() as tmp:
            _, service = self.make_service(tmp)
            lock = BusinessSyncService._graph_sync_lock
            self.assertTrue(lock.acquire(blocking=False))
            try:
                with self.assertRaises(ValueError) as ctx:
                    service.sync_graph()
            finally:
                lock.release()
            self.assertIn("正在执行", str(ctx.exception))

    def test_sync_knowledge_doc_scope(self):
        with tempfile.TemporaryDirectory() as tmp:
            db, service = self.make_service(tmp)
            fake = FakeOracleConn([None])
            with patch.object(service, "_connect", return_value=fake):
                result = service.sync_knowledge(doc_id="doc-1")
            self.assertEqual(result["total"], 2)

            empty = service.sync_knowledge(doc_id="doc-not-exists")
            self.assertEqual(empty["total"], 0)

    # ── 删除传播：知识侧删除 → 业务库置失效 ──

    def _seed_sync_log(self, db: Database, rows) -> None:
        with db.connect() as conn:
            for local_id, entity_type, table, bid in rows:
                conn.execute(
                    "INSERT INTO business_sync_log(local_id, entity_type, business_table, business_id, "
                    "batch_id, synced_at) VALUES (?, ?, ?, ?, ?, ?)",
                    (local_id, entity_type, table, bid, "batch-test", NOW),
                )

    def test_invalidate_local_entities_marks_rows_invalid_and_requeues(self):
        with tempfile.TemporaryDirectory() as tmp:
            db, service = self.make_service(tmp, seed=False)
            self._seed_sync_log(db, [
                ("r-1", "kg_relationship", "zycdss.neo4j_relationship", "2119608393931436032"),
                ("n-1", "kg_node", "zycdss.neo4j_node", "2119608383756054528"),
                ("k-1", "knowledge", "zycdss.knowledge", "1900000000000000001"),
            ])
            fake = FakeOracleConn()
            with patch.object(service, "_connect", return_value=fake):
                out = service.invalidate_local_entities(["r-1", "n-1", "ghost"])
            self.assertEqual(out["invalidated_relationships"], 1)
            self.assertEqual(out["invalidated_nodes"], 1)
            self.assertEqual(out["failed"], 0)
            self.assertEqual(fake.commits, 1)
            sqls = [sql for sql, _ in fake.cursor_obj.executed]
            self.assertTrue(any(
                "zycdss.neo4j_relationship" in s and "VALID_FLAG = 0" in s
                for s in sqls))
            self.assertTrue(any(
                "zycdss.neo4j_node" in s and "VALID_FLAG = 0" in s
                for s in sqls))
            # knowledge 条目（非图谱实体）不参与删除传播
            self.assertFalse(any("zycdss.knowledge" in s for s in sqls))

    def test_invalidate_local_entities_without_mapping_skips_oracle(self):
        with tempfile.TemporaryDirectory() as tmp:
            db, service = self.make_service(tmp, seed=False)
            with patch.object(service, "_connect", side_effect=AssertionError("should not connect")):
                out = service.invalidate_local_entities(["never-synced"])
            self.assertEqual(out["invalidated_nodes"], 0)
            self.assertEqual(out["invalidated_relationships"], 0)
            self.assertEqual(out["failed"], 0)
            self.assertEqual(out["neo_deleted_relationships"], 0)

    def test_invalidate_local_entities_oracle_down_is_soft(self):
        with tempfile.TemporaryDirectory() as tmp:
            db, service = self.make_service(tmp, seed=False)
            self._seed_sync_log(db, [
                ("r-1", "kg_relationship", "zycdss.neo4j_relationship", "2119608393931436032"),
            ])
            with patch.object(service, "_connect", side_effect=RuntimeError("Oracle down")):
                out = service.invalidate_local_entities(["r-1"])
            self.assertEqual(out["failed"], 1)
            self.assertEqual(out["invalidated_relationships"], 0)

    def test_invalidate_local_entities_deletes_neo4j_when_configured(self):
        with tempfile.TemporaryDirectory() as tmp:
            db, service = self.make_service(tmp, seed=False)
            self._seed_sync_log(db, [
                ("r-1", "kg_relationship", "zycdss.neo4j_relationship", "2119608393931436032"),
                ("n-1", "kg_node", "zycdss.neo4j_node", "2119608383756054528"),
            ])
            fake = FakeOracleConn()
            calls = []

            class FakeCounters:
                relationships_deleted = 1
                nodes_deleted = 1

            class FakeResult:
                counters = FakeCounters()

                def consume(self):
                    return self

            class FakeSession:
                def run(self, query, **kwargs):
                    calls.append(query)
                    if "RETURN count" in query:
                        return FakeCountResult(0)
                    return FakeResult()

                def __enter__(self):
                    return self

                def __exit__(self, *args):
                    return False

            class FakeDriver:
                def session(self):
                    return FakeSession()

                def close(self):
                    pass

            with patch.dict("os.environ", {"NEO4J_URI": "bolt://fake:7687", "NEO4J_PASSWORD": "x"}), \
                    patch("neo4j.GraphDatabase.driver", return_value=FakeDriver()), \
                    patch.object(service, "_connect", return_value=fake):
                out = service.invalidate_local_entities(["r-1", "n-1"])
            self.assertEqual(out["neo_deleted_relationships"], 1)
            self.assertEqual(out["neo_deleted_nodes"], 1)
            self.assertEqual(out["neo_skipped"], 0)
            self.assertEqual(out["neo_left_nodes"], 0)
            # 边先删、节点后删，最后回查残留
            self.assertLess(
                next(i for i, q in enumerate(calls) if "DELETE r" in q),
                next(i for i, q in enumerate(calls) if "DELETE n" in q),
            )

    def test_invalidate_local_entities_reports_neo4j_leftovers(self):
        """节点仍被别的边挂着时必须把残留数报出来（不能静默成功）。"""
        with tempfile.TemporaryDirectory() as tmp:
            db, service = self.make_service(tmp, seed=False)
            self._seed_sync_log(db, [
                ("n-1", "kg_node", "zycdss.neo4j_node", "2119608383756054528"),
            ])
            fake = FakeOracleConn()

            class FakeCounters:
                relationships_deleted = 0
                nodes_deleted = 0

            class FakeResult:
                counters = FakeCounters()

                def consume(self):
                    return self

            class FakeSession:
                def run(self, query, **kwargs):
                    if "RETURN count" in query and "MATCH (n)" in query:
                        return FakeCountResult(1)
                    if "RETURN count" in query:
                        return FakeCountResult(0)
                    return FakeResult()

                def __enter__(self):
                    return self

                def __exit__(self, *args):
                    return False

            class FakeDriver:
                def session(self):
                    return FakeSession()

                def close(self):
                    pass

            with patch.dict("os.environ", {"NEO4J_URI": "bolt://fake:7687", "NEO4J_PASSWORD": "x"}), \
                    patch("neo4j.GraphDatabase.driver", return_value=FakeDriver()), \
                    patch.object(service, "_connect", return_value=fake):
                out = service.invalidate_local_entities(["n-1"])
            self.assertEqual(out["neo_left_nodes"], 1)

    def test_invalidate_local_entities_doc_scope_catches_old_batches(self):
        """映射只指向最后一批时，文档标题兜底要把旧批次一起失效。

        回归：重抽/重传再同步会在业务库留下多批行，旧批次没有映射、
        删除时按映射清不到，Oracle 仍是 VALID_FLAG=1，Neo4j 因此一直留着。
        """
        with tempfile.TemporaryDirectory() as tmp:
            db, service = self.make_service(tmp, seed=False)
            collect = FakeOracleConn(fetchall_results=[[(101,), (102,)], [(201,)]])
            update = FakeOracleConn()
            with patch.dict("os.environ", {"NEO4J_URI": "", "NEO4J_PASSWORD": ""}), \
                    patch.object(service, "_connect", side_effect=[collect, update]):
                out = service.invalidate_local_entities(["n-gone"], doc_title="共识A")
            sqls = [sql for sql, _ in update.cursor_obj.executed]
            self.assertTrue(any("zycdss.neo4j_node" in s and "VALID_FLAG = 0" in s for s in sqls))
            self.assertTrue(any("zycdss.neo4j_relationship" in s and "VALID_FLAG = 0" in s for s in sqls))
            node_binds = [params for sql, params in update.cursor_obj.executed
                          if "zycdss.neo4j_node" in sql]
            self.assertEqual([101, 102], [node_binds[0][f"id{j}"] for j in range(2)])
            rel_binds = [params for sql, params in update.cursor_obj.executed
                         if "zycdss.neo4j_relationship" in sql]
            self.assertEqual(201, rel_binds[0]["id0"])
            self.assertEqual(out["failed"], 0)

    def test_invalidate_local_entities_skips_shared_business_row(self):
        """同一业务行还被别的存活实体引用（共享疾病节点）时不能失效。"""
        with tempfile.TemporaryDirectory() as tmp:
            db, service = self.make_service(tmp, seed=True)  # 有 n-1 / n-2 / r-1
            self._seed_sync_log(db, [
                ("n-1", "kg_node", "zycdss.neo4j_node", "777"),
                ("n-2", "kg_node", "zycdss.neo4j_node", "777"),
            ])
            with patch.object(service, "_connect", side_effect=AssertionError("should not connect")):
                out = service.invalidate_local_entities(["n-1"])
            self.assertEqual(out["invalidated_nodes"], 0)
            self.assertEqual(out["neo_skipped"], 0)
            self.assertEqual(out["failed"], 0)

    def test_purge_graph_by_doc_title_dry_run_does_not_write(self):
        with tempfile.TemporaryDirectory() as tmp:
            db, service = self.make_service(tmp, seed=False)
            collect = FakeOracleConn(fetchall_results=[[(101,)], [(201,)]])
            with patch.object(service, "_connect", side_effect=[collect]), \
                    patch.object(service, "_delete_neo4j_entities") as neo:
                out = service.purge_graph_by_doc_title("共识A", apply=False)
            self.assertEqual(out["node_rows"], 1)
            self.assertEqual(out["relationship_rows"], 1)
            self.assertEqual(out["invalidated_nodes"], 0)
            neo.assert_not_called()


if __name__ == "__main__":
    unittest.main()


class RulesStandardsSyncTest(unittest.TestCase):
    """规则/标准同步：建表容错、upsert、叶子展开、失效传播。"""

    def make_service(self, tmp: str):
        settings = Settings(
            data_dir=Path(tmp),
            upload_dir=Path(tmp) / "uploads",
            parsed_dir=Path(tmp) / "parsed",
            sqlite_path=Path(tmp) / "sqlite" / "test.db",
            neo4j_uri="",
            neo4j_user="",
            neo4j_password="",
        )
        settings.ensure_dirs()
        db = Database(settings.sqlite_path)
        service = BusinessSyncService(db, settings)
        return db, service

    def seed_rule_and_standard(self, db: Database, *, include_st=False):
        from app.services.basis_standard_service import BasisStandardService
        from app.services.knowledge_center_service import KnowledgeCenterService
        from tests.test_rule_generation import _seed_basis_edge

        KnowledgeCenterService(db, Settings(sqlite_path=db.path, data_dir=Path(db.path).parent,
                                            upload_dir=Path(db.path).parent, parsed_dir=Path(db.path).parent))
        BasisStandardService(db)
        from app.services.rule_generation_service import RuleGenerationService

        RuleGenerationService(db)  # 建 generated_rules 表
        if include_st:
            _seed_basis_edge(db, rel_id="r2", lab_code="ST", lab_name="ST段抬高",
                             direction="POS", evidence="心电图可见ST段抬高")
        _seed_basis_edge(db, rel_id="r1", lab_code="CTN", lab_name="肌钙蛋白",
                         evidence="肌钙蛋白高于参考值上限的99百分位")
        now = utc_now()
        with db.connect() as conn:
            conn.execute(
                "INSERT INTO generated_rules(id, doc_id, disease_code, disease_name, rule_type, "
                "condition_json, min_hit, dedup_key, source_edge_ids, evidence_texts, llm_reason, "
                "test_case_json, status, content_hash, created_at, updated_at) "
                "VALUES ('kgrule_1', 'doc1', 'I21.0', '急性心肌梗死', 'combination', ?, 2, "
                "'dk1', '[]', '[]', '标志物+心电图', 'null', 'active', 'h1', ?, ?)",
                (json.dumps({"type": "and", "min_hit": 2, "leaves": [
                    {"lab_code": "CTN", "lab_name": "肌钙蛋白", "edge_id": "r1",
                     "standard_id": "bstd_r1",
                     "judgment": {"kind": "percentile", "percentile": 99}},
                    {"lab_code": "ST", "lab_name": "ST段抬高", "edge_id": "r2",
                     "standard_id": "bstd_r2",
                     "judgment": {"kind": "direction", "direction": "POS"}},
                ]}, ensure_ascii=False), now, now),
            )
            # 标准置 active（种子里默认 active）——确保同步取到
            conn.execute("UPDATE basis_standards SET status = 'active' WHERE edge_id = 'r1'")

    def test_ensure_rule_tables_tolerates_existing(self):
        """建表幂等：ORA-00955 忽略，其他错误上抛。"""
        with tempfile.TemporaryDirectory() as tmp:
            db, service = self.make_service(tmp)

            class Cursor:
                def __init__(self):
                    self.calls = 0
                def execute(self, sql, params=None):
                    self.calls += 1
                    if "KG_STANDARDS" in sql:
                        raise RuntimeError("ORA-00955: name is already used by an existing object")
                    if "KG_RULES " in sql:
                        raise RuntimeError("ORA-01031: insufficient privileges")

            with self.assertRaises(RuntimeError):
                service._ensure_rule_tables(Cursor())

    def test_ensure_rule_tables_retries_ora_14411(self):
        """ORA-14411（DDL 并发冲突）按退避重试，不向调用方抛错。"""
        with tempfile.TemporaryDirectory() as tmp:
            db, service = self.make_service(tmp)

            class Cursor:
                alter_calls = 0

                def execute(self, sql, params=None):
                    if sql.strip().upper().startswith("ALTER"):
                        Cursor.alter_calls += 1
                        if Cursor.alter_calls <= 2:
                            raise RuntimeError("ORA-14411: The DDL cannot be run concurrently with other DDLs")

            with patch.object(BusinessSyncService, "_RULE_TABLE_DDL", ()):
                with patch("time.sleep"):
                    service._ensure_rule_tables(Cursor())
            self.assertEqual(Cursor.alter_calls, len(BusinessSyncService._RULE_TABLE_ALTER_DDL) + 2)

    def test_sync_standards_inserts_and_invalidates(self):
        with tempfile.TemporaryDirectory() as tmp:
            db, service = self.make_service(tmp)
            self.seed_rule_and_standard(db)

            fake = FakeOracleConn(
                fetchone_results=[None],                 # 标准不存在 → INSERT
                fetchall_results=[[{"ID": "bstd_old"}]],  # 失效扫描：旧行不在 active 集
            )
            with patch.object(service, "_connect", return_value=fake):
                result = service.sync_standards()
            self.assertEqual(result["inserted"], 1)
            self.assertEqual(result["invalidated"], 1)
            sqls = [s for s, _ in fake.cursor_obj.executed]
            self.assertTrue(any("INSERT INTO ZYCDSS.KG_STANDARDS" in s for s in sqls))
            self.assertTrue(any("UPDATE ZYCDSS.KG_STANDARDS SET VALID_FLAG = 0" in s for s in sqls))

    def test_standard_exports_document_title_instead_of_generic_section(self):
        with tempfile.TemporaryDirectory() as tmp:
            db, service = self.make_service(tmp)
            self.seed_rule_and_standard(db)
            with db.connect() as conn:
                conn.execute(
                    "INSERT OR IGNORE INTO documents(id, filename, title, mime_type, status, file_path, created_at, updated_at) "
                    "VALUES ('doc1','demo.pdf','示例指南','application/pdf','parsed','demo.pdf',?,?)",
                    (utc_now(), utc_now()),
                )
                conn.execute("UPDATE documents SET title='示例指南' WHERE id='doc1'")
                conn.execute("UPDATE basis_standards SET source_name='正文' WHERE edge_id='r1'")
            self.assertEqual(service._load_active_standards()[0]["source_name"], "示例指南")
            with db.connect() as conn:
                conn.execute("UPDATE basis_standards SET source_name='人工核对指南' WHERE edge_id='r1'")
            self.assertEqual(service._load_active_standards()[0]["source_name"], "人工核对指南")

    def test_rule_with_missing_standard_is_not_exported(self):
        with tempfile.TemporaryDirectory() as tmp:
            db, service = self.make_service(tmp)
            self.seed_rule_and_standard(db)
            self.assertEqual(service._load_active_rules(), [])

    def test_sync_rules_expands_leaves(self):
        with tempfile.TemporaryDirectory() as tmp:
            db, service = self.make_service(tmp)
            self.seed_rule_and_standard(db, include_st=True)

            fake = FakeOracleConn(
                fetchone_results=[None],       # 规则不存在 → INSERT
                fetchall_results=[[]],         # 失效扫描：无旧行
            )
            with patch.object(service, "_connect", return_value=fake):
                result = service.sync_rules()
            self.assertEqual(result["inserted"], 1)
            self.assertEqual(result["leaves"], 2)
            sqls = [(s, p) for s, p in fake.cursor_obj.executed]
            leaf_inserts = [p for s, p in sqls if "INSERT INTO ZYCDSS.KG_RULE_LEAVES" in s]
            self.assertEqual(len(leaf_inserts), 2)
            # 叶子判定参数已展开：第一条叶子三参含 percentile=99；第二条含 POS 方向
            joined = [str(p) for p in leaf_inserts]
            self.assertTrue(any("99" in s or ", 99," in s for s in joined))
            self.assertTrue(any("POS" in s for s in joined))

    def test_sync_rules_dry_run_previews(self):
        with tempfile.TemporaryDirectory() as tmp:
            db, service = self.make_service(tmp)
            self.seed_rule_and_standard(db, include_st=True)
            result = service.sync_rules(dry_run=True)
            self.assertEqual(result["status"], "preview")
            self.assertEqual(result["preview"][0]["min_hit"], 2)
            self.assertEqual(len(result["preview"][0]["leaves"]), 2)

    def test_sync_standards_skips_biz_override_and_manual(self):
        """以业务库为主：已在业务端修改（BIZ_OVERRIDE）或手工维护（MANUAL）的标准同步时必须跳过覆盖。"""
        with tempfile.TemporaryDirectory() as tmp:
            db, service = self.make_service(tmp)
            self.seed_rule_and_standard(db)

            fake = FakeOracleConn(
                fetchone_results=[("bstd_r1", "BIZ_OVERRIDE")],
                fetchall_results=[[]],
            )
            with patch.object(service, "_connect", return_value=fake):
                result = service.sync_standards()
            self.assertEqual(result["inserted"], 0)
            self.assertEqual(result["updated"], 0)
            self.assertEqual(result["skipped_locked"], 1)
            self.assertEqual(result["skipped_items"][0]["sync_source"], "BIZ_OVERRIDE")
            sqls = [s for s, _ in fake.cursor_obj.executed]
            self.assertFalse(any("UPDATE ZYCDSS.KG_STANDARDS SET DISEASE_CODE" in s for s in sqls))
            self.assertTrue(any("NOT EXISTS" in s and "KG_RULE_LEAVES" in s for s in sqls))

    def test_sync_rules_skips_biz_override_without_touching_leaves(self):
        """以业务库为主：业务端已修改/停用的组合规则（BIZ_OVERRIDE）同步时不覆写头表、不删叶子。"""
        with tempfile.TemporaryDirectory() as tmp:
            db, service = self.make_service(tmp)
            self.seed_rule_and_standard(db, include_st=True)

            fake = FakeOracleConn(
                fetchone_results=[("kgrule_1", "BIZ_OVERRIDE")],
                fetchall_results=[[]],
            )
            with patch.object(service, "_connect", return_value=fake):
                result = service.sync_rules()
            self.assertEqual(result["inserted"], 0)
            self.assertEqual(result["updated"], 0)
            self.assertEqual(result["leaves"], 0)
            self.assertEqual(result["skipped_locked"], 1)
            sqls = [s for s, _ in fake.cursor_obj.executed]
            self.assertFalse(any("UPDATE ZYCDSS.KG_RULES SET DISEASE_CODE" in s for s in sqls))
            self.assertFalse(any("DELETE FROM ZYCDSS.KG_RULE_LEAVES" in s for s in sqls))

    def test_invalidate_standards_and_rules_respects_sync_source_platform(self):
        """删除文档级联失效业务库时，只能失效 SYNC_SOURCE='PLATFORM' 的行，不伤业务已改/手工行。"""
        with tempfile.TemporaryDirectory() as tmp:
            db, service = self.make_service(tmp)
            fake = FakeOracleConn()
            with patch.object(service, "_connect", return_value=fake):
                service.invalidate_standards_and_rules(["std_1"], ["rule_1"])
            sqls = [s for s, _ in fake.cursor_obj.executed]
            std_upd = next(s for s in sqls if "UPDATE ZYCDSS.KG_STANDARDS" in s)
            rule_upd = next(s for s in sqls if "UPDATE ZYCDSS.KG_RULES" in s)
            leaf_upd = next(s for s in sqls if "UPDATE ZYCDSS.KG_RULE_LEAVES" in s)
            self.assertIn("NVL(SYNC_SOURCE, 'PLATFORM') = 'PLATFORM'", std_upd)
            self.assertIn("NOT EXISTS", std_upd)
            self.assertIn("NVL(SYNC_SOURCE, 'PLATFORM') = 'PLATFORM'", rule_upd)
            self.assertIn("NVL(r.SYNC_SOURCE, 'PLATFORM') = 'PLATFORM'", leaf_upd)
