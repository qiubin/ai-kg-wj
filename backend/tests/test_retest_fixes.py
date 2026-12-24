# -*- coding: utf-8 -*-
"""用户复查反馈的回归测试（2026-11-21 第三批）。

覆盖：
1. AI 撤回范围：node_ids 只动节点表，不把其他文档的 ai 采纳关系撤了；
   业务失效失败时响应带 invalidation_failed。
2. 缺页质量闸：丢弃占比 >30% 判低质（10 页丢 9 页不再被 effective 覆盖豁免）。
3. 规则同步：ROLLBACK TO SAVEPOINT 失败时毒化事务——整体回滚、不 commit、
   status=error。
4. 任务：抽取只允许 parsed 文档；幂等键按集合比较（[B,A] 命中 [A,B]）；
   心跳过期 90s 的 running 任务不被复用。
5. 新库删模板：graph_template_groups 未建表时不报 no such table。
6. 提示词：delete_config 恢复默认（行删除），未知 key 拒绝。
"""
import json
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path

from app.core.config import Settings
from app.db.database import Database, utc_now
from app.services.knowledge_center_service import KnowledgeCenterService


def make_settings(root: Path) -> Settings:
    settings = Settings(
        data_dir=root,
        upload_dir=root / "uploads",
        parsed_dir=root / "parsed",
        sqlite_path=root / "sqlite" / "test.db",
        llm_api_url="http://fake-llm.test/v1/chat/completions",
        llm_model="fake-test-model",
    )
    settings.ensure_dirs()
    return settings


class RollbackScopeTest(unittest.TestCase):
    """node_ids 撤回不得波及其他文档的 ai 采纳关系。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.settings = make_settings(Path(self._tmp.name))
        self.db = Database(self.settings.sqlite_path)
        # kg_* 表由 KnowledgeCenterService 的建表迁移创建
        KnowledgeCenterService(self.db, self.settings)
        with self.db.connect() as conn:
            conn.execute(
                "INSERT INTO kg_nodes(id, doc_id, label, name, properties_json, status, reviewed_by, created_at, updated_at) "
                "VALUES ('n_a', 'docA', 'Disease', '病A', '{}', 'active', 'ai', ?, ?)",
                (utc_now(), utc_now())
            )
            conn.execute(
                "INSERT INTO kg_relationships(id, doc_id, start_node_id, start_node_name, end_node_id, "
                "end_node_name, relation_type, relation_name, properties_json, status, reviewed_by, created_at, updated_at) "
                "VALUES ('r_a', 'docA', 'n_a', '病A', 'n_a2', 'X', 'has_symptom', '症状', '{}', 'active', 'ai', ?, ?)",
                (utc_now(), utc_now())
            )
            # 文档 B：一条与撤回无关的 ai 采纳关系
            conn.execute(
                "INSERT INTO kg_relationships(id, doc_id, start_node_id, start_node_name, end_node_id, "
                "end_node_name, relation_type, relation_name, properties_json, status, reviewed_by, created_at, updated_at) "
                "VALUES ('r_b', 'docB', 'n_b', '病B', 'n_b2', 'Y', 'has_symptom', '症状', '{}', 'active', 'ai', ?, ?)",
                (utc_now(), utc_now())
            )
            conn.execute(
                "INSERT INTO kg_nodes(id, doc_id, label, name, properties_json, status, reviewed_by, created_at, updated_at) "
                "VALUES ('n_b', 'docB', 'Disease', '病B', '{}', 'active', 'ai', ?, ?)",
                (utc_now(), utc_now())
            )

    def _service(self):
        from app.services.ai_review_service import AiReviewService

        return AiReviewService(self.db, llm=None)  # type: ignore[arg-type]

    def test_node_only_rollback_does_not_touch_relationships(self):
        result = self._service().rollback_ai_adopted(node_ids=["n_a"])
        self.assertEqual(result["nodes"], 1)
        self.assertEqual(result["relationships"], 0)
        with self.db.connect() as conn:
            self.assertEqual(
                conn.execute("SELECT status FROM kg_relationships WHERE id='r_a'").fetchone()["status"],
                "active",
                "只撤节点时，同文档关系也不该被动（未显式指定）",
            )
            self.assertEqual(
                conn.execute("SELECT status FROM kg_relationships WHERE id='r_b'").fetchone()["status"],
                "active",
                "其他文档的 ai 采纳关系绝不能被撤",
            )

    def test_doc_scoped_rollback_touches_both_tables_in_doc(self):
        result = self._service().rollback_ai_adopted(doc_id="docA")
        self.assertEqual(result["nodes"], 1)
        self.assertEqual(result["relationships"], 1)
        with self.db.connect() as conn:
            self.assertEqual(
                conn.execute("SELECT status FROM kg_relationships WHERE id='r_b'").fetchone()["status"],
                "active",
            )

    def _seed_sync_log(self) -> None:
        with self.db.connect() as conn:
            conn.execute(
                "CREATE TABLE IF NOT EXISTS business_sync_log ("
                "local_id TEXT, entity_type TEXT, business_table TEXT, business_id TEXT, "
                "batch_id TEXT, synced_at TEXT)"
            )
            conn.execute(
                "INSERT INTO business_sync_log(local_id, entity_type, business_table, business_id, batch_id, synced_at) "
                "VALUES ('n_a', 'kg_node', 'zycdss.neo4j_node', '1', 'b', 't')"
            )

    def test_doc_and_node_ids_intersect(self):
        """复查实报：同时给 doc_id 与 node_ids 时不得撤到文档之外。"""
        result = self._service().rollback_ai_adopted(doc_id="docA", node_ids=["n_a", "n_b"])
        self.assertEqual(result["nodes"], 1)  # 只撤 docA 的 n_a，docB 的 n_b 不动
        with self.db.connect() as conn:
            self.assertEqual(
                conn.execute("SELECT status FROM kg_nodes WHERE id='n_b'").fetchone()["status"],
                "active",
            )

    def test_invalidation_failure_keeps_rows_retryable(self):
        """失效优先：失效失败 → 本地不翻状态（可整批重试），返回 invalidation_failed。"""
        self._seed_sync_log()
        import app.services.business_sync_service as bss

        svc = self._service()
        original = bss.BusinessSyncService
        bss.BusinessSyncService = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("ORA-03113"))
        try:
            result = svc.rollback_ai_adopted(node_ids=["n_a"])
        finally:
            bss.BusinessSyncService = original
        self.assertTrue(result.get("invalidation_failed"))
        self.assertEqual(result["nodes"], 0)
        with self.db.connect() as conn:
            row = conn.execute("SELECT status, reviewed_by FROM kg_nodes WHERE id='n_a'").fetchone()
        self.assertEqual(row["status"], "active", "失效失败时本地必须保持可重试状态")
        self.assertEqual(row["reviewed_by"], "ai")

    def test_force_rolls_back_without_invalidation(self):
        self._seed_sync_log()
        result = self._service().rollback_ai_adopted(node_ids=["n_a"], force=True)
        self.assertEqual(result["nodes"], 1)
        self.assertTrue(result.get("invalidation_skipped"))
        with self.db.connect() as conn:
            self.assertEqual(
                conn.execute("SELECT status FROM kg_nodes WHERE id='n_a'").fetchone()["status"],
                "pending",
            )

    def test_invalidation_failed_count_keeps_rows(self):
        """复查实报：业务库返回 failed 计数（不抛异常）也算失败——
        旧版只查"返回非空"，失效失败被当成功，本地照样翻状态。"""
        self._seed_sync_log()
        import app.services.business_sync_service as bss

        svc = self._service()

        class FailCountStub:
            def __init__(self2, db, settings):
                pass

            def invalidate_local_entities(self2, ids, doc_title=None):
                return {"invalidated_nodes": 0, "invalidated_relationships": 0,
                        "failed": len(ids)}

        original = bss.BusinessSyncService
        bss.BusinessSyncService = FailCountStub
        try:
            result = svc.rollback_ai_adopted(node_ids=["n_a"])
        finally:
            bss.BusinessSyncService = original
        self.assertTrue(result.get("invalidation_failed"), "failed 计数非零必须视为失败")
        self.assertEqual(result["nodes"], 0)
        with self.db.connect() as conn:
            row = conn.execute("SELECT status, reviewed_by FROM kg_nodes WHERE id='n_a'").fetchone()
        self.assertEqual((row["status"], row["reviewed_by"]), ("active", "ai"),
                         "失效未确认时本地必须保持可重试状态")



class InvalidationImportTest(unittest.TestCase):
    """复查实报：assets.py 曾用相对导入 `.business_sync_service` 解析到
    不存在的模块，ImportError 被吞——业务失效从未真正执行。"""

    def test_invalidate_business_rows_hits_real_module(self):
        import app.services.business_sync_service as bss
        from app.services.knowledge_center_service import KnowledgeCenterService

        with tempfile.TemporaryDirectory() as tmp:
            settings = make_settings(Path(tmp))
            db = Database(settings.sqlite_path)
            svc = KnowledgeCenterService(db, settings)
            with db.connect() as conn:
                conn.execute(
                    "CREATE TABLE IF NOT EXISTS business_sync_log ("
                    "local_id TEXT, entity_type TEXT, business_table TEXT, business_id TEXT, "
                    "batch_id TEXT, synced_at TEXT)"
                )
                conn.execute(
                    "INSERT INTO business_sync_log(local_id, entity_type, business_table, business_id, batch_id, synced_at) "
                    "VALUES ('x', 'kg_node', 'zycdss.neo4j_node', '1', 'b', 't')"
                )
            calls: list[list[str]] = []

            class Stub:
                def __init__(self2, db, settings):
                    pass

                def invalidate_local_entities(self2, ids, doc_title=None):
                    calls.append(list(ids))
                    return {"invalidated": len(ids)}

            original = bss.BusinessSyncService
            bss.BusinessSyncService = Stub
            try:
                result = svc._invalidate_business_rows(["x"])
            finally:
                bss.BusinessSyncService = original
            self.assertEqual(calls, [["x"]], "必须真正调到 business_sync_service.invalidate_local_entities")
            self.assertEqual(result, {"invalidated": 1})

class DroppedPagesGateTest(unittest.TestCase):
    def test_catastrophic_drop_is_low_quality(self):
        from app.parsing.quality import is_low_quality

        # 10 页丢 9 页：coverage 0.1 + dropped 0.9 → effective 1.0 曾经过闸
        quality = {
            "coverage_ratio": 0.1,
            "effective_coverage_ratio": 1.0,
            "dropped_pages": list(range(1, 10)),
            "source_page_count": 10,
            "score": 0.9,
        }
        self.assertTrue(is_low_quality(quality))

    def test_small_drop_still_exempt(self):
        from app.parsing.quality import is_low_quality

        quality = {
            "coverage_ratio": 0.97,
            "effective_coverage_ratio": 1.0,
            "dropped_pages": [3],
            "source_page_count": 30,
            "score": 0.9,
        }
        self.assertFalse(is_low_quality(quality))

    def test_thirty_percent_drop_is_low_quality(self):
        """复查复现：10 页读到 7 页（丢 3 页=30%）此前仍放行。"""
        from app.parsing.quality import is_low_quality

        quality = {
            "coverage_ratio": 0.7,
            "effective_coverage_ratio": 1.0,
            "dropped_pages": [8, 9, 10],
            "source_page_count": 10,
            "score": 0.9,
        }
        self.assertTrue(is_low_quality(quality))


class _PoisonSavepointCursor:
    def __init__(self, conn):
        self._conn = conn

    def execute(self, sql, params=()):
        if "SAVEPOINT sp_rule" in sql and "ROLLBACK" not in sql and "RELEASE" not in sql:
            return
        if "ROLLBACK TO SAVEPOINT" in sql:
            raise RuntimeError("ORA-03113: connection lost")
        if sql.strip().upper().startswith(("INSERT", "UPDATE", "DELETE")):
            if "KG_RULE_LEAVES" in sql:
                # 第二叶插入失败（触发逐条回滚 → 回滚自身失败）
                if self._conn.leaf_inserts >= 1:
                    raise RuntimeError("ORA-00001: leaf violated")
                self._conn.leaf_inserts += 1
            self._conn.executed.append(sql)
            return
        if "CREATE" in sql.upper() or sql.strip().upper().startswith("SELECT"):
            return

    def fetchone(self):
        return None  # 无既有规则 → INSERT 路径

    def fetchall(self):
        return []


class _PoisonConn:
    def __init__(self):
        self.executed: list[str] = []
        self.committed = False
        self.rolled_back = False
        self.leaf_inserts = 0

    def cursor(self):
        return _PoisonSavepointCursor(self)

    def commit(self):
        self.committed = True

    def rollback(self):
        self.rolled_back = True

    def close(self):
        pass


class SyncRulesPoisonTest(unittest.TestCase):
    """ROLLBACK 失败 → 不 commit、整体回滚、status=error。"""

    def test_rollback_failure_poisons_transaction(self):
        from app.services.business_sync_service import BusinessSyncService

        svc = BusinessSyncService.__new__(BusinessSyncService)
        rule = {
            "id": "rule_x", "disease_code": "d1", "disease_name": "病",
            "condition": {"leaves": [
                {"lab_code": "c1", "lab_name": "项1", "judgment": {"kind": "direction", "direction": "HIGH"}},
                {"lab_code": "c2", "lab_name": "项2", "judgment": {"kind": "direction", "direction": "LOW"}},
            ]},
            "condition_text": "t", "min_hit": 2, "source_edge_ids": [], "llm_reason": None,
        }
        svc._load_active_rules = lambda *a, **k: [rule]
        recorded: list[tuple] = []
        svc._record_sync_log = lambda *a, **k: recorded.append(a)
        poison = _PoisonConn()
        svc._connect = lambda: poison
        result = svc.sync_rules()
        self.assertEqual(result["status"], "error")
        self.assertTrue(any("回滚失败" in f["reason"] for f in result["failed"]))
        self.assertFalse(poison.committed, "毒化事务不得 commit")
        self.assertTrue(poison.rolled_back, "毒化事务必须整体回滚")
        # 复查实报：整批撤销后计数与同步日志必须归零（提交并未发生）
        self.assertEqual(result["inserted"], 0)
        self.assertEqual(result["updated"], 0)
        self.assertEqual(result["leaves"], 0)
        self.assertEqual(recorded, [], "整批回滚不得写同步日志")


class TaskServiceGuardsTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        from app.services.document_service import DocumentService
        from app.services.task_service import TaskService

        self.settings = make_settings(Path(self._tmp.name))
        self.db = Database(self.settings.sqlite_path)
        self.kc = KnowledgeCenterService(self.db, self.settings)
        self.ts = TaskService(self.db, self.settings, DocumentService(self.db, self.settings), self.kc)
        with self.db.connect() as conn:
            for doc_id, status in (("doc_ok", "parsed"), ("doc_bad", "failed")):
                conn.execute(
                    "INSERT INTO documents(id, filename, title, mime_type, status, file_path, created_at, updated_at) "
                    "VALUES (?, ?, ?, 'text/plain', ?, 'x.txt', ?, ?)",
                    (doc_id, f"{doc_id}.txt", doc_id, status, utc_now(), utc_now()),
                )

    def tearDown(self):
        self._tmp.cleanup()

    def test_submit_rejects_non_parsed_doc(self):
        import asyncio

        with self.assertRaises(ValueError) as ctx:
            asyncio.run(self.ts.submit_extraction(
                doc_id="doc_bad", knowledge_template_id=None,
                graph_template_id="tpl_x", knowledge_type="9999",
            ))
        self.assertIn("parsed", str(ctx.exception))

    def test_idempotency_matches_unordered_batches(self):
        with self.db.connect() as conn:
            conn.execute(
                "INSERT INTO knowledge_extraction_jobs(id, doc_id, doc_ids_json, knowledge_template_id, "
                "graph_template_id, pack_id, status, progress, message, created_at, updated_at) "
                "VALUES ('job_legacy', 'docA', ?, NULL, 'tpl_x', NULL, 'running', 0, '', ?, ?)",
                (json.dumps(["docB", "docA"]), utc_now(), utc_now()),
            )
        # 心跳新鲜：[A,B] 的提交应命中 [B,A] 的存量任务
        hit = self.ts._find_running_job(["docA", "docB"], None, "tpl_x")
        self.assertEqual(hit, "job_legacy")

    def test_stale_running_job_not_reused(self):
        stale = (datetime.utcnow() - timedelta(seconds=300)).isoformat(timespec="seconds") + "Z"
        with self.db.connect() as conn:
            conn.execute(
                "INSERT INTO knowledge_extraction_jobs(id, doc_id, doc_ids_json, knowledge_template_id, "
                "graph_template_id, pack_id, status, progress, message, created_at, updated_at) "
                "VALUES ('job_stale', 'docA', ?, NULL, 'tpl_x', NULL, 'running', 0, '', ?, ?)",
                (json.dumps(["docA"]), stale, stale),
            )
        hit = self.ts._find_running_job(["docA"], None, "tpl_x")
        self.assertIsNone(hit, "重启后心跳过期的 running 任务不得被复用")

    def test_pack_mismatch_not_reused(self):
        """复查复现：两个知识包共用同一模板时，选包 B 不得复用包 A 的任务。"""
        with self.db.connect() as conn:
            conn.execute(
                "INSERT INTO knowledge_extraction_jobs(id, doc_id, doc_ids_json, knowledge_template_id, "
                "graph_template_id, pack_id, status, progress, message, created_at, updated_at) "
                "VALUES ('job_packA', 'docA', ?, NULL, 'tpl_x', 'packA', 'running', 0, '', ?, ?)",
                (json.dumps(["docA"]), utc_now(), utc_now()),
            )
        self.assertIsNone(self.ts._find_running_job(["docA"], None, "tpl_x", "packB"),
                          "包 B 不得复用包 A 的任务")
        self.assertIsNone(self.ts._find_running_job(["docA"], None, "tpl_x", None),
                          "无包查询也不得命中包 A 的任务（严格包归属）")
        # 无包（NULL）任务与无包查询互相复用——上面 legacy 用例已覆盖

    def test_stale_running_row_settled_by_read_sweep(self):
        """复查复现：过期 running 记录不再被复用，但会一直显示运行中——
        读路径清扫必须在 90s 后把它结算为 failed。"""
        from app.services.task_service import TaskService

        stale = (datetime.utcnow() - timedelta(seconds=300)).isoformat(timespec="seconds") + "Z"
        with self.db.connect() as conn:
            conn.execute(
                "INSERT INTO knowledge_extraction_jobs(id, doc_id, doc_ids_json, knowledge_template_id, "
                "graph_template_id, pack_id, status, progress, message, created_at, updated_at) "
                "VALUES ('job_zombie', 'docA', ?, NULL, 'tpl_x', NULL, 'running', 0, '', ?, ?)",
                (json.dumps(["docA"]), stale, stale),
            )
        TaskService._last_sweep = 0.0  # 绕过 30s 节流
        self.ts.get_job("job_zombie")
        with self.db.connect() as conn:
            status = conn.execute(
                "SELECT status FROM knowledge_extraction_jobs WHERE id='job_zombie'"
            ).fetchone()["status"]
        self.assertEqual(status, "failed", "陈旧 running 任务应被读路径清扫结算")


class FreshDbTemplateDeleteTest(unittest.TestCase):
    def test_delete_template_on_fresh_db_without_groups_table(self):
        with tempfile.TemporaryDirectory() as tmp:
            settings = make_settings(Path(tmp))
            db = Database(settings.sqlite_path)
            svc = KnowledgeCenterService(db, settings)
            with db.connect() as conn:
                conn.execute(
                    "INSERT INTO knowledge_templates(id, name, template_type, payload_json, created_at, updated_at) "
                    "VALUES ('tpl_fresh', 't', 'graph', '{}', ?, ?)",
                    (utc_now(), utc_now()),
                )
            # graph_template_groups 未建表：不得抛 no such table
            svc.delete_template("tpl_fresh")
            with db.connect() as conn:
                gone = conn.execute(
                    "SELECT 1 FROM knowledge_templates WHERE id='tpl_fresh'"
                ).fetchone()
            self.assertIsNone(gone)


class PromptDeleteTest(unittest.TestCase):
    def test_delete_config_restores_default(self):
        from app.services.prompt_service import PromptService

        with tempfile.TemporaryDirectory() as tmp:
            settings = make_settings(Path(tmp))
            db = Database(settings.sqlite_path)
            svc = PromptService(db)
            svc.save_configs_batch({"graph_system": "自定义覆盖"})
            self.assertTrue(svc.delete_config("graph_system"))
            self.assertEqual(svc.get_all_configs(), {})
            self.assertFalse(svc.delete_config("graph_system"))  # 已删：removed=False
            with self.assertRaises(ValueError):
                svc.delete_config("not_a_key")



class DocumentDroppedPagesTest(unittest.TestCase):
    """复查实报：缺页明细只塞在 get_document 里不够——列表接口读不到、
    response_model 又过滤未声明字段，前端黄标永远不出现。"""

    def _build(self, tmp: str):
        from app.services.document_service import DocumentService

        settings = make_settings(Path(tmp))
        db = Database(settings.sqlite_path)
        svc = DocumentService(db, settings)
        with db.connect() as conn:
            conn.execute(
                "INSERT INTO documents(id, filename, title, mime_type, status, file_path, created_at, updated_at) "
                "VALUES ('d1', 'a.pdf', 'a', 'application/pdf', 'parsed', 'x', ?, ?)",
                (utc_now(), utc_now()),
            )
            conn.execute(
                "INSERT INTO chunks(id, doc_id, doc_title, content, page_no, chunk_index, metadata_json, created_at) "
                "VALUES ('c1', 'd1', 'a', '正文', 1, 0, ?, ?)",
                (json.dumps({"parse_quality": {"dropped_pages": [4, 7], "source_page_count": 10}}), utc_now()),
            )
        return svc

    def test_list_documents_carries_dropped_pages(self):
        with tempfile.TemporaryDirectory() as tmp:
            svc = self._build(tmp)
            docs = svc.list_documents()
            self.assertEqual(docs[0]["dropped_pages"], [4, 7])
            self.assertEqual(docs[0]["source_page_count"], 10)

    def test_document_out_schema_keeps_dropped_pages(self):
        from app.schemas.document import DocumentOut

        out = DocumentOut.model_validate({
            "id": "d1", "filename": "a.pdf", "title": "a", "status": "parsed",
            "file_path": "x", "created_at": "t", "updated_at": "t", "chunk_count": 1,
            "dropped_pages": [4, 7], "source_page_count": 10,
        })
        self.assertEqual(out.dropped_pages, [4, 7])
        self.assertEqual(out.source_page_count, 10)

if __name__ == "__main__":
    unittest.main()
