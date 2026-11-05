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


if __name__ == "__main__":
    unittest.main()
