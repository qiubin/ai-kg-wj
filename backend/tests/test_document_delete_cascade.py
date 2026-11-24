# -*- coding: utf-8 -*-
"""删文档的残留清理回归：任务记录 / 抽取缓存 / 无主章节。

对应三处既有缺口：
1. delete_document_cascade 从不删 knowledge_extraction_jobs；
2. extraction_cache 只增不删，也没有 TTL；
3. 老删除路径留下的 knowledge_sections 无主行没人清。
"""
import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from app.core.config import Settings
from app.db.database import Database, utc_now
from app.services.knowledge_center_service import KnowledgeCenterService


def make_service(tmp: str) -> tuple[KnowledgeCenterService, Database]:
    root = Path(tmp)
    settings = Settings(
        data_dir=root,
        upload_dir=root / "uploads",
        parsed_dir=root / "parsed",
        sqlite_path=root / "sqlite" / "test.db",
        llm_api_url="http://fake-llm.test/v1/chat/completions",
        llm_model="fake-test-model",
    )
    settings.ensure_dirs()
    db = Database(settings.sqlite_path)
    service = KnowledgeCenterService(db, settings)
    # doc_ids_json 由 task_service 建列；生产库里存在，测试里补上以覆盖多文档任务。
    with db.connect() as conn:
        cols = {r["name"] for r in conn.execute("PRAGMA table_info(knowledge_extraction_jobs)").fetchall()}
        if "doc_ids_json" not in cols:
            conn.execute(
                "ALTER TABLE knowledge_extraction_jobs ADD COLUMN doc_ids_json TEXT NOT NULL DEFAULT '[]'"
            )
    return service, db


def seed_document(db: Database, doc_id: str) -> None:
    now = utc_now()
    with db.connect() as conn:
        conn.execute(
            "INSERT INTO documents(id, filename, title, mime_type, status, file_path, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (doc_id, f"{doc_id}.md", doc_id, "text/markdown", "parsed", f"{doc_id}.md", now, now),
        )


def seed_job(db: Database, job_id: str, doc_id: str, doc_ids: list[str] | None = None) -> None:
    now = utc_now()
    with db.connect() as conn:
        conn.execute(
            "INSERT INTO knowledge_extraction_jobs"
            "(id, doc_id, doc_ids_json, knowledge_template_id, graph_template_id, status, message, progress, created_at, updated_at) "
            "VALUES (?, ?, ?, NULL, 'tpl_graph', 'success', '', 100, ?, ?)",
            (job_id, doc_id, json.dumps(doc_ids or []), now, now),
        )


def seed_cache(db: Database, key: str, days_ago: int = 0) -> None:
    created = (
        datetime.now(timezone.utc) - timedelta(days=days_ago)
    ).strftime("%Y-%m-%dT%H:%M:%SZ")
    with db.connect() as conn:
        conn.execute(
            "INSERT INTO extraction_cache(cache_key, result_json, created_at) VALUES (?, ?, ?)",
            (key, "{}", created),
        )


def count(db: Database, sql: str, params: tuple = ()) -> int:
    with db.connect() as conn:
        return conn.execute(sql, params).fetchone()[0]


def hard_delete_document(db: Database, doc_id: str) -> None:
    """模拟 document_service.delete_document：级联之后再真正移除文档行。"""
    with db.connect() as conn:
        conn.execute("DELETE FROM documents WHERE id = ?", (doc_id,))


class DeleteDocumentCascadeTest(unittest.TestCase):
    def test_cascade_removes_jobs_and_cache_of_the_doc(self):
        with tempfile.TemporaryDirectory() as tmp:
            service, db = make_service(tmp)
            seed_document(db, "doc_a")
            seed_document(db, "doc_b")
            seed_job(db, "job_a", "doc_a")
            # 多文档任务：doc_b 还在，历史必须保留
            seed_job(db, "job_ab", "doc_a", ["doc_a", "doc_b"])
            seed_cache(db, "g:doc_a:tpl_disease:model:h1")
            seed_cache(db, "k:doc_a:tpl_disease:model:h2")
            seed_cache(db, "g:doc_b:tpl_disease:model:h3")

            stats = service.delete_document_cascade("doc_a")

            self.assertEqual(stats["deleted_extraction_jobs"], 1)
            self.assertEqual(stats["deleted_cache_rows"], 2)
            self.assertEqual(count(db, "SELECT COUNT(*) FROM knowledge_extraction_jobs WHERE id='job_a'"), 0)
            self.assertEqual(count(db, "SELECT COUNT(*) FROM knowledge_extraction_jobs WHERE id='job_ab'"), 1)
            self.assertEqual(count(db, "SELECT COUNT(*) FROM extraction_cache WHERE cache_key LIKE '%doc_a%'"), 0)
            self.assertEqual(count(db, "SELECT COUNT(*) FROM extraction_cache WHERE cache_key LIKE '%doc_b%'"), 1)

    def test_multi_doc_job_removed_only_after_last_doc(self):
        with tempfile.TemporaryDirectory() as tmp:
            service, db = make_service(tmp)
            seed_document(db, "doc_a")
            seed_document(db, "doc_b")
            seed_job(db, "job_ab", "doc_a", ["doc_a", "doc_b"])

            service.delete_document_cascade("doc_a")
            hard_delete_document(db, "doc_a")
            self.assertEqual(count(db, "SELECT COUNT(*) FROM knowledge_extraction_jobs WHERE id='job_ab'"), 1)

            service.delete_document_cascade("doc_b")
            hard_delete_document(db, "doc_b")
            self.assertEqual(count(db, "SELECT COUNT(*) FROM knowledge_extraction_jobs WHERE id='job_ab'"), 0)


    def test_cascade_reports_graph_propagation_stats(self):
        """删除结果要带回 Oracle / Neo4j 传播统计（前端据此提示残留）。"""
        with tempfile.TemporaryDirectory() as tmp:
            service, db = make_service(tmp)
            seed_document(db, "doc_a")
            stats = service.delete_document_cascade("doc_a")
            for key in ("graph_invalidated_nodes", "graph_invalidated_relationships",
                        "graph_neo_deleted_nodes", "graph_neo_deleted_relationships",
                        "graph_neo_left_nodes", "graph_neo_left_relationships",
                        "graph_neo_skipped", "graph_failed"):
                self.assertIn(key, stats)
                self.assertEqual(stats[key], 0)

    def test_cascade_removes_dangling_relationship_without_doc_id(self):
        """doc_id 为空的悬挂关系不随节点删除消失，必须按端点一起清掉。"""
        with tempfile.TemporaryDirectory() as tmp:
            service, db = make_service(tmp)
            seed_document(db, "doc_a")
            now = utc_now()
            with db.connect() as conn:
                for node_id, label, name in (("n1", "Disease", "糖尿病"), ("n2", "Symptom", "多饮")):
                    conn.execute(
                        "INSERT INTO kg_nodes(id, doc_id, label, name, code, properties_json, status, "
                        "created_at, updated_at) VALUES (?, 'doc_a', ?, ?, '', '{}', 'active', ?, ?)",
                        (node_id, label, name, now, now),
                    )
                conn.execute(
                    "INSERT INTO kg_relationships(id, doc_id, start_node_id, start_node_name, end_node_id, "
                    "end_node_name, relation_type, relation_name, properties_json, status, created_at, updated_at) "
                    "VALUES ('r_dangling', NULL, 'n1', '糖尿病', 'n2', '多饮', 'HAS_SYMPTOM', '症状', '{}', "
                    "'active', ?, ?)",
                    (now, now),
                )

            stats = service.delete_document_cascade("doc_a")

            self.assertEqual(stats["deleted_kg_nodes"], 2)
            self.assertEqual(stats["deleted_kg_relationships"], 1)
            self.assertEqual(count(db, "SELECT COUNT(*) FROM kg_relationships WHERE id='r_dangling'"), 0)


class PurgeOrphanRowsTest(unittest.TestCase):
    def test_removes_orphan_sections_and_expired_cache(self):
        with tempfile.TemporaryDirectory() as tmp:
            service, db = make_service(tmp)
            now = utc_now()
            with db.connect() as conn:
                conn.execute(
                    "INSERT INTO knowledge_sections(id, knowledge_id, section_id, label, content, sort_no, created_at) "
                    "VALUES ('sec_orphan', 'item_gone', 'summary', '概述', '文本', 0, ?)",
                    (now,),
                )
            seed_cache(db, "g:doc_x:tpl:model:old", days_ago=90)
            seed_cache(db, "g:doc_x:tpl:model:new", days_ago=1)

            with db.connect() as conn:
                stats = service._purge_orphan_rows(conn)

            self.assertEqual(stats["orphan_sections"], 1)
            self.assertEqual(stats["expired_cache"], 1)
            self.assertEqual(count(db, "SELECT COUNT(*) FROM knowledge_sections WHERE id='sec_orphan'"), 0)
            self.assertEqual(count(db, "SELECT COUNT(*) FROM extraction_cache WHERE cache_key LIKE '%:old'"), 0)
            self.assertEqual(count(db, "SELECT COUNT(*) FROM extraction_cache WHERE cache_key LIKE '%:new'"), 1)

    def test_removes_jobs_whose_documents_are_all_gone(self):
        with tempfile.TemporaryDirectory() as tmp:
            service, db = make_service(tmp)
            seed_document(db, "doc_alive")
            seed_job(db, "job_dead", "doc_gone")
            seed_job(db, "job_alive", "doc_alive")
            # 多文档任务里还有活文档 → 保留
            seed_job(db, "job_mixed", "doc_gone", ["doc_gone", "doc_alive"])

            with db.connect() as conn:
                stats = service._purge_orphan_rows(conn)

            self.assertEqual(stats["orphan_jobs"], 1)
            self.assertEqual(count(db, "SELECT COUNT(*) FROM knowledge_extraction_jobs WHERE id='job_dead'"), 0)
            self.assertEqual(count(db, "SELECT COUNT(*) FROM knowledge_extraction_jobs WHERE id='job_alive'"), 1)
            self.assertEqual(count(db, "SELECT COUNT(*) FROM knowledge_extraction_jobs WHERE id='job_mixed'"), 1)

    def test_keeps_sections_of_live_items(self):
        with tempfile.TemporaryDirectory() as tmp:
            service, db = make_service(tmp)
            now = utc_now()
            with db.connect() as conn:
                conn.execute(
                    "INSERT INTO knowledge_items(id, doc_id, title, knowledge_type, template_id, content_json, "
                    "status, quality_score, quality_flags, created_at, updated_at) "
                    "VALUES ('item_live', 'doc_a', '标题', '1', 'tpl_k', '{}', 'active', 1.0, '[]', ?, ?)",
                    (now, now),
                )
                conn.execute(
                    "INSERT INTO knowledge_sections(id, knowledge_id, section_id, label, content, sort_no, created_at) "
                    "VALUES ('sec_live', 'item_live', 'summary', '概述', '文本', 0, ?)",
                    (now,),
                )

            with db.connect() as conn:
                stats = service._purge_orphan_rows(conn)

            self.assertEqual(stats["orphan_sections"], 0)
            self.assertEqual(count(db, "SELECT COUNT(*) FROM knowledge_sections WHERE id='sec_live'"), 1)


class OrphanGraphPurgeTest(unittest.TestCase):
    def _seed_graph(self, db: Database) -> None:
        now = utc_now()
        seed_document(db, "doc_a")
        with db.connect() as conn:
            for node_id, doc_id, label, name in (
                ("n1", "doc_a", "Disease", "糖尿病"),
                ("n2", "doc_a", "Symptom", "多饮"),
                # 种子脚本写的无主节点：doc_id 为空，没有任何关系
                ("n_orphan", None, "ExamBasis", "ST段抬高"),
                # 无主但被有效关系引用：别的文档在用，必须保留
                ("n_shared", None, "ExamBasis", "ST段压低"),
            ):
                conn.execute(
                    "INSERT INTO kg_nodes(id, doc_id, label, name, code, properties_json, status, "
                    "created_at, updated_at) VALUES (?, ?, ?, ?, '', '{}', 'active', ?, ?)",
                    (node_id, doc_id, label, name, now, now),
                )
            conn.execute(
                "INSERT INTO kg_relationships(id, doc_id, start_node_id, start_node_name, end_node_id, "
                "end_node_name, relation_type, relation_name, properties_json, status, created_at, updated_at) "
                "VALUES ('r_live', 'doc_a', 'n1', '糖尿病', 'n_shared', 'ST段压低', 'HAS_SIGN', '体征', "
                "'{}', 'active', ?, ?)",
                (now, now),
            )
            # 悬空关系：start 节点已随文档删除
            conn.execute(
                "INSERT INTO kg_relationships(id, doc_id, start_node_id, start_node_name, end_node_id, "
                "end_node_name, relation_type, relation_name, properties_json, status, created_at, updated_at) "
                "VALUES ('r_dangling', NULL, 'n_gone', '已删疾病', 'n_orphan', 'ST段抬高', 'HAS_SIGN', '体征', "
                "'{}', 'active', ?, ?)",
                (now, now),
            )

    def test_dry_run_reports_without_deleting(self):
        with tempfile.TemporaryDirectory() as tmp:
            service, db = make_service(tmp)
            self._seed_graph(db)
            stats = service.purge_orphan_graph(apply=False)
            self.assertEqual(stats["orphan_nodes"], 1)       # n_orphan
            self.assertEqual(stats["orphan_nodes_kept"], 1)  # n_shared
            self.assertEqual(stats["dangling_relationships"], 1)
            self.assertEqual(stats["deleted_nodes"], 0)
            self.assertEqual(count(db, "SELECT COUNT(*) FROM kg_nodes"), 4)

    def test_apply_deletes_only_unreferenced_orphans(self):
        with tempfile.TemporaryDirectory() as tmp:
            service, db = make_service(tmp)
            self._seed_graph(db)
            stats = service.purge_orphan_graph(apply=True)
            self.assertEqual(stats["deleted_nodes"], 1)
            self.assertEqual(stats["deleted_relationships"], 1)
            self.assertEqual(count(db, "SELECT COUNT(*) FROM kg_nodes WHERE id='n_orphan'"), 0)
            self.assertEqual(count(db, "SELECT COUNT(*) FROM kg_relationships WHERE id='r_dangling'"), 0)
            # 文档节点、被有效边引用的共享节点、那条有效边都还在
            self.assertEqual(count(db, "SELECT COUNT(*) FROM kg_nodes WHERE id IN ('n1','n_shared')"), 2)
            self.assertEqual(count(db, "SELECT COUNT(*) FROM kg_relationships WHERE id='r_live'"), 1)


class DeleteDocumentRulesCascadeTest(unittest.TestCase):
    """删文档级联清理规则中心：单项依据标准、组合规则、跨文档规则置 stale 及业务库失效传播。"""

    def test_cascade_deletes_single_doc_standards_and_rules_and_stales_cross_doc(self):
        from unittest.mock import MagicMock
        from app.services.basis_standard_service import BasisStandardService
        from app.services.rule_generation_service import RuleGenerationService

        with tempfile.TemporaryDirectory() as tmp:
            service, db = make_service(tmp)
            BasisStandardService(db)
            RuleGenerationService(db)
            seed_document(db, "doc_a")
            seed_document(db, "doc_b")
            now = utc_now()
            with db.connect() as conn:
                # 节点与关系：n_d 由 doc_a 与 doc_b 共同支撑；r_a 仅属于 doc_a，r_b 仅属于 doc_b
                from app.services.knowledge_center.graph_consolidation import (
                    ensure_source_tables_exist,
                    upsert_node_source,
                    upsert_rel_source,
                )

                ensure_source_tables_exist(conn)
                for nid, doc_id, label, name in [
                    ("n_d", "doc_a", "Disease", "急性心肌梗死"),
                    ("n_la", "doc_a", "LabBasis", "肌钙蛋白"),
                    ("n_lb", "doc_b", "ExamBasis", "ST段抬高"),
                ]:
                    conn.execute(
                        "INSERT INTO kg_nodes(id, doc_id, label, name, code, dict_term_code, properties_json, status, created_at, updated_at) "
                        "VALUES (?, ?, ?, ?, '', '', '{}', 'active', ?, ?)",
                        (nid, doc_id, label, name, now, now),
                    )
                upsert_node_source(conn, node_id="n_d", doc_id="doc_a", name="急性心肌梗死", label="Disease", now=now)
                upsert_node_source(conn, node_id="n_d", doc_id="doc_b", name="急性心肌梗死", label="Disease", now=now)
                upsert_node_source(conn, node_id="n_la", doc_id="doc_a", name="肌钙蛋白", label="LabBasis", now=now)
                upsert_node_source(conn, node_id="n_lb", doc_id="doc_b", name="ST段抬高", label="ExamBasis", now=now)
                conn.execute(
                    "INSERT INTO kg_relationships(id, doc_id, start_node_id, start_node_name, end_node_id, end_node_name, "
                    "relation_type, relation_name, properties_json, status, created_at, updated_at) "
                    "VALUES ('r_a', 'doc_a', 'n_d', '急性心肌梗死', 'n_la', '肌钙蛋白', 'DISEASE_HAS_LAB_BASIS', '检验依据', '{}', 'active', ?, ?)",
                    (now, now),
                )
                conn.execute(
                    "INSERT INTO kg_relationships(id, doc_id, start_node_id, start_node_name, end_node_id, end_node_name, "
                    "relation_type, relation_name, properties_json, status, created_at, updated_at) "
                    "VALUES ('r_b', 'doc_b', 'n_d', '急性心肌梗死', 'n_lb', 'ST段抬高', 'DISEASE_HAS_EXAM_BASIS', '检查依据', '{}', 'active', ?, ?)",
                    (now, now),
                )
                upsert_rel_source(conn, rel_id="r_a", doc_id="doc_a", relation_name="检验依据", now=now)
                upsert_rel_source(conn, rel_id="r_b", doc_id="doc_b", relation_name="检查依据", now=now)
                # 单项标准：std_a 来自 doc_a/r_a，std_b 来自 doc_b/r_b
                for sid, eid, did, iname in [
                    ("std_a", "r_a", "doc_a", "肌钙蛋白"),
                    ("std_b", "r_b", "doc_b", "ST段抬高"),
                ]:
                    conn.execute(
                        "INSERT INTO basis_standards(id, edge_id, doc_id, disease_code, disease_name, "
                        "item_kind, item_code, item_name, judgment_json, evidence_text, source_name, "
                        "status, content_hash, created_at, updated_at) "
                        "VALUES (?, ?, ?, 'I21', '急性心肌梗死', 'lab', 'C1', ?, '{}', '', '', 'active', 'h', ?, ?)",
                        (sid, eid, did, iname, now, now),
                    )
                # 组合规则：rule_a 仅依赖 doc_a，rule_cross 同时依赖 doc_a 与 doc_b
                conn.execute(
                    "INSERT INTO generated_rules(id, doc_id, disease_code, disease_name, rule_type, "
                    "condition_json, min_hit, dedup_key, source_edge_ids, evidence_texts, llm_reason, "
                    "test_case_json, status, content_hash, created_at, updated_at) "
                    "VALUES ('rule_a', 'doc_a', 'I21', '急性心肌梗死', 'combination', ?, 1, 'dk_a', '[\"r_a\"]', '[]', '', 'null', 'active', 'ha', ?, ?)",
                    (json.dumps({"leaves": [{"edge_id": "r_a", "standard_id": "std_a"}]}), now, now),
                )
                conn.execute(
                    "INSERT INTO generated_rules(id, doc_id, disease_code, disease_name, rule_type, "
                    "condition_json, min_hit, dedup_key, source_edge_ids, evidence_texts, llm_reason, "
                    "test_case_json, status, content_hash, created_at, updated_at) "
                    "VALUES ('rule_cross', '', 'I21', '急性心肌梗死', 'combination', ?, 2, 'dk_c', '[\"r_a\",\"r_b\"]', '[]', '', 'null', 'active', 'hc', ?, ?)",
                    (json.dumps({"leaves": [{"edge_id": "r_a", "standard_id": "std_a"}, {"edge_id": "r_b", "standard_id": "std_b"}]}), now, now),
                )
                # 同步日志：模拟 std_a 与 rule_a 曾同步到 Oracle
                conn.execute(
                    "CREATE TABLE IF NOT EXISTS business_sync_log ("
                    "entity_type TEXT, local_id TEXT, target_table TEXT, business_id TEXT, batch_id TEXT, synced_at TEXT)"
                )
                conn.execute(
                    "INSERT INTO business_sync_log VALUES ('kg_standard', 'std_a', 'zycdss.kg_standards', 'std_a', 'b1', ?)",
                    (now,),
                )
                conn.execute(
                    "INSERT INTO business_sync_log VALUES ('kg_rule', 'rule_a', 'zycdss.kg_rules', 'rule_a', 'b1', ?)",
                    (now,),
                )

            fake_sync = MagicMock()
            fake_sync.invalidate_local_entities.return_value = {}
            fake_sync.invalidate_standards_and_rules.return_value = {
                "invalidated_standards": 1, "invalidated_rules": 1, "failed": 0,
            }
            service._biz_sync_service = fake_sync

            # 1) 删除 doc_a：std_a、rule_a 删除并通知业务库失效；rule_cross 仍有 doc_b 的 r_b/std_b 支撑 -> 置 stale 不误删
            stats_a = service.delete_document_cascade("doc_a")
            hard_delete_document(db, "doc_a")
            self.assertEqual(stats_a["deleted_basis_standards"], 1)
            self.assertEqual(stats_a["deleted_generated_rules"], 1)
            self.assertEqual(stats_a["staled_generated_rules"], 1)
            self.assertEqual(stats_a["invalidated_standards"], 1)
            self.assertEqual(stats_a["invalidated_rules"], 1)
            fake_sync.invalidate_standards_and_rules.assert_called_once_with(["std_a"], ["rule_a"])

            self.assertEqual(count(db, "SELECT COUNT(*) FROM basis_standards WHERE id = 'std_a'"), 0)
            self.assertEqual(count(db, "SELECT COUNT(*) FROM basis_standards WHERE id = 'std_b'"), 1)
            self.assertEqual(count(db, "SELECT COUNT(*) FROM generated_rules WHERE id = 'rule_a'"), 0)
            with db.connect() as conn:
                cross_st = conn.execute("SELECT status FROM generated_rules WHERE id = 'rule_cross'").fetchone()["status"]
            self.assertEqual(cross_st, "stale")
            self.assertEqual(count(db, "SELECT COUNT(*) FROM business_sync_log WHERE local_id IN ('std_a','rule_a')"), 0)

            # 2) 再删除 doc_b：std_b 和失去全部支撑的 rule_cross 一并清空
            stats_b = service.delete_document_cascade("doc_b")
            hard_delete_document(db, "doc_b")
            self.assertEqual(stats_b["deleted_basis_standards"], 1)
            self.assertEqual(stats_b["deleted_generated_rules"], 1)
            self.assertEqual(count(db, "SELECT COUNT(*) FROM basis_standards"), 0)
            self.assertEqual(count(db, "SELECT COUNT(*) FROM generated_rules"), 0)


if __name__ == "__main__":
    unittest.main()
