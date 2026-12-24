"""Tests for the L3 orchestration layer: background extraction jobs."""

import asyncio
import tempfile
import unittest
from pathlib import Path
import pytest

from app.core.config import Settings
from app.core.notifier import notifier
from app.db.database import Database, utc_now
from app.services.task_service import (
    JOB_FAILED,
    JOB_RUNNING,
    ERR_LLM,
    ERR_PARSE,
    ERR_VALIDATION,
    TaskService,
    classify_error,
)
from app.services.knowledge_center_service import KnowledgeCenterService


def make_settings(root: Path) -> Settings:
    settings = Settings(
        data_dir=root,
        upload_dir=root / "uploads",
        parsed_dir=root / "parsed",
        sqlite_path=root / "sqlite" / "test.db",
        llm_api_url="http://localhost:9999/v1/chat/completions",
    )
    settings.ensure_dirs()
    return settings


class FakeDocumentService:
    def __init__(self):
        self.parse_calls = 0
        self.chunk_count = 0
        self.needs_parse_result = None  # None -> derive from chunk_count

    def get_document(self, doc_id):
        return {"id": doc_id, "chunk_count": self.chunk_count}

    def needs_parse(self, doc):
        if self.needs_parse_result is not None:
            return self.needs_parse_result
        return int(doc.get("chunk_count") or 0) == 0

    async def parse_document(self, doc_id):
        self.parse_calls += 1
        self.chunk_count = 10


class FakeKnowledgeCenter:
    def __init__(self):
        self.extract_calls = 0
        self.fail = False
        self.delay = 0.0
        self.active_calls = 0
        self.max_active_calls = 0
        self.result = None
        self.templates = {"tpl_k": {"id": "tpl_k"}, "tpl_g": {"id": "tpl_g"}}

    def get_template(self, template_id):
        if template_id not in self.templates:
            raise KeyError(f"Template not found: {template_id}")
        return self.templates[template_id]

    async def extract_document(self, **kwargs):
        self.extract_calls += 1
        self.last_kwargs = kwargs
        self.active_calls += 1
        self.max_active_calls = max(self.max_active_calls, self.active_calls)
        try:
            if self.delay:
                await __import__("asyncio").sleep(self.delay)
            if self.fail:
                raise RuntimeError("LLM 知识抽取失败（不降级）: boom")
            return self.result
        finally:
            self.active_calls -= 1


def test_extraction_history_filters_batch_documents_and_preserves_saved_results(tmp_path):
    settings = make_settings(tmp_path)
    db = Database(settings.sqlite_path)
    knowledge = KnowledgeCenterService(db, settings)
    service = TaskService(db, settings, FakeDocumentService(), knowledge)
    with db.connect() as conn:
        conn.executemany(
            "INSERT INTO documents(id, filename, title, status, file_path, created_at, updated_at) "
            "VALUES (?, ?, ?, 'parsed', '', '2026-01-01', '2026-01-01')",
            [("doc-a", "a.pdf", "A"), ("doc-b", "b.pdf", "B")],
        )
        conn.executemany(
            "INSERT INTO knowledge_extraction_jobs(id, doc_id, doc_ids_json, status, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            [
                ("old", "doc-b", "[]", "success", "2026-01-01", "2026-01-01"),
                ("batch", "doc-a", '["doc-a","doc-b"]', "extracting", "2026-01-02", "2026-01-02"),
                ("batch:doc-b", "doc-b", "[]", "success", "2026-01-03", "2026-01-03"),
            ],
        )
        conn.execute(
            "INSERT INTO kg_nodes(id, doc_id, name, label, properties_json, created_at, updated_at) "
            "VALUES ('node-b', 'doc-b', 'Original', 'Disease', '{}', '2026-01-01', '2026-01-01')"
        )

    service._set_status("batch", "success", "完成", 100, result_docs=["doc-b"])
    with db.connect() as conn:
        conn.execute("UPDATE kg_nodes SET name = 'Edited' WHERE id = 'node-b'")
    history = service.list_history(1, 1, "doc-b", "success")
    assert history["total"] == 2
    assert [job["id"] for job in history["items"]] == ["batch"]
    assert {job["id"] for job in service.list_jobs()} == {"batch", "old"}
    assert service.list_history(2, 1, "doc-b", "success")["items"][0]["doc_ids"] == ["doc-b"]

    snapshot = service.get_document_result("batch", "doc-b")
    assert snapshot["kind"] == "snapshot"
    assert snapshot["nodes"][0]["name"] == "Original"
    current = service.get_document_result("old", "doc-b")
    assert current["kind"] == "current"
    assert current["nodes"][0]["name"] == "Edited"
    with pytest.raises(KeyError):
        service.get_document_result("batch", "doc-a")

    with db.connect() as conn:
        conn.execute(
            "INSERT INTO kg_node_sources(node_id,doc_id,name,label,updated_at) "
            "VALUES ('node-b','doc-a','Local name','Disease','2026-01-02')"
        )
        conn.execute(
            "INSERT INTO kg_nodes(id, doc_id, name, label, properties_json, created_at, updated_at) "
            "VALUES ('other', 'doc-a', 'Other disease', 'Disease', '{}', '2026-01-01', '2026-01-01')"
        )
    service._set_status(
        "batch", "success", "完成", 100, result_docs=["doc-a", "doc-b"],
        graph_ids={"doc-a": ({"node-b"}, set()), "doc-b": (set(), set())},
    )
    assert [node["name"] for node in service.get_document_result("batch", "doc-a")["nodes"]] == ["Local name"]
    assert service.get_document_result("batch", "doc-b")["nodes"] == []


def test_public_extraction_progress_and_terminal_state(tmp_path, monkeypatch):
    settings = make_settings(tmp_path)
    db = Database(settings.sqlite_path)
    docs = FakeDocumentService()
    docs.needs_parse_result = False
    knowledge = KnowledgeCenterService(db, settings)
    service = TaskService(db, settings, docs, knowledge)
    events = []
    rule_statuses = []
    extraction_statuses = {}
    extract_document = knowledge.extract_document

    async def capture_event(payload):
        events.append(payload)

    async def extract_graph(*args, progress, **kwargs):
        progress("graph entities 1/1", 70)
        progress("verifying graph relations", 75)
        return [], []

    async def capture_document_status(**kwargs):
        result = await extract_document(**kwargs)
        job_id = kwargs["job_id"]
        extraction_statuses[job_id] = service.get_job(job_id)["status"]
        return result

    class RuleGeneration:
        async def generate_for_doc(self, doc_id, *, local_only):
            job = next(job for job in service.list_jobs() if job["doc_id"] == doc_id)
            rule_statuses.append((job["status"], job["progress"]))
            return {"created": 0, "staled": 0}

    monkeypatch.setattr(notifier, "broadcast", capture_event)
    monkeypatch.setattr(knowledge, "get_template", lambda _: {"payload": {}})
    monkeypatch.setattr(knowledge, "_document_text", lambda _: ("text", "title"))
    monkeypatch.setattr(knowledge, "_extract_graph_with_llm", extract_graph)
    monkeypatch.setattr(knowledge, "extract_document", capture_document_status)

    async def run_jobs():
        batch = await service.submit_extraction(None, None, "tpl_g", "9999", doc_ids=["doc-a", "doc-b"], focus_diseases=["STEMI"])
        await service._tasks[batch["job_id"]]
        batch_events = list(events)
        events.clear()

        service._rule_generation = RuleGeneration()
        single = await service.submit_extraction("doc-c", None, "tpl_g", "9999")
        await service._tasks[single["job_id"]]
        return batch, batch_events, single

    batch, batch_events, single = asyncio.run(run_jobs())
    assert {event["job_id"] for event in batch_events} == {batch["job_id"]}
    assert batch_events[-1]["status"] == "success"
    assert any(event["message"] == "document extraction 1/2" for event in batch_events)
    assert any(event["message"] == "verifying graph relations" for event in events)
    assert extraction_statuses[single["job_id"]] == "extracting"
    assert rule_statuses == [("extracting", 95)]
    assert events[-1]["job_id"] == single["job_id"]
    assert events[-1]["status"] == "success"


class TaskServiceTest(unittest.IsolatedAsyncioTestCase):
    def build(self, tmp: str):
        settings = make_settings(Path(tmp))
        db = Database(settings.sqlite_path)
        # knowledge_extraction_jobs table lives in KnowledgeCenterService;
        # create it here for the standalone task tests.
        with db.connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS knowledge_extraction_jobs (
                    id TEXT PRIMARY KEY,
                    doc_id TEXT NOT NULL,
                    knowledge_template_id TEXT,
                    graph_template_id TEXT,
                    knowledge_type TEXT DEFAULT '9999',
                    status TEXT NOT NULL,
                    message TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                """
            )
        docs = FakeDocumentService()
        kc = FakeKnowledgeCenter()
        service = TaskService(db, settings, docs, kc)
        return settings, db, docs, kc, service

    async def test_submit_runs_pipeline_to_success(self):
        with tempfile.TemporaryDirectory() as tmp:
            _, _, docs, kc, service = self.build(tmp)
            result = await service.submit_extraction("doc_1", "tpl_k", None, "9999")
            self.assertEqual(result["status"], JOB_RUNNING)
            self.assertFalse(result["reused"])

            job = service.get_job(result["job_id"])
            self.assertIsNotNone(job)
            # Wait for the background task to finish.
            for _ in range(100):
                job = service.get_job(result["job_id"])
                if job["status"] in ("success", "failed", JOB_FAILED):
                    break
                await __import__("asyncio").sleep(0.05)
            self.assertEqual(job["status"], "success")
            self.assertEqual(docs.parse_calls, 1)
            self.assertEqual(kc.extract_calls, 1)
            self.assertEqual(kc.last_kwargs["job_id"], result["job_id"])
            self.assertEqual(kc.last_kwargs["knowledge_type"], "9999")

    async def test_parse_issues_reject_before_creating_job(self):
        with tempfile.TemporaryDirectory() as tmp:
            _, _, docs, kc, service = self.build(tmp)
            docs.get_document = lambda doc_id: {"id": doc_id, "status": "parsed", "parse_quality": {"dropped_pages": [2]}}
            with self.assertRaisesRegex(ValueError, "暂不可用于抽取"):
                await service.submit_extraction("doc_1", "tpl_k", None, "9999")
            self.assertEqual(service.list_jobs(), [])
            self.assertEqual(kc.extract_calls, 0)

    async def test_reparse_quality_failure_stops_job_and_retry_before_llm(self):
        with tempfile.TemporaryDirectory() as tmp:
            _, _, docs, kc, service = self.build(tmp)
            quality = {}
            docs.get_document = lambda doc_id: {"id": doc_id, "status": "parsed", "chunk_count": docs.chunk_count, "parse_quality": quality}

            async def bad_parse(doc_id):
                docs.chunk_count = 10
                quality.update({"issues": [{"code": "missing_table_numbers", "message": "数值缺失"}]})

            docs.parse_document = bad_parse
            result = await service.submit_extraction("doc_1", "tpl_k", None, "9999")
            await service._tasks[result["job_id"]]
            job = service.get_job(result["job_id"])
            self.assertEqual(job["status"], JOB_FAILED)
            self.assertIn(f"[{ERR_PARSE}]", job["message"])
            self.assertEqual(kc.extract_calls, 0)
            retried = await service.retry_job(result["job_id"])
            await service._tasks[retried["job_id"]]
            self.assertEqual(service.get_job(result["job_id"])["status"], JOB_FAILED)
            self.assertEqual(kc.extract_calls, 0)

    async def test_success_message_reports_counts(self):
        """成功消息必须带计数：只写「完成」会让「成功但 0 条」无法分辨。"""
        with tempfile.TemporaryDirectory() as tmp:
            _, _, docs, kc, service = self.build(tmp)
            kc.result = {
                "status": "success",
                "knowledge_count": 2,
                "section_count": 5,
                "node_count": 122,
                "relationship_count": 50,
                "message": "items=2 sections=5 nodes=122(active=101 pending=54 rejected=13) rels=50",
                "stats": {"node_active": 101, "node_pending": 54, "node_rejected": 13},
            }
            result = await service.submit_extraction("doc_1", "tpl_k", None, "9999")
            job = None
            for _ in range(100):
                job = service.get_job(result["job_id"])
                if job["status"] in ("success", "failed", JOB_FAILED):
                    break
                await __import__("asyncio").sleep(0.05)
            self.assertEqual(job["status"], "success")
            self.assertNotEqual(job["message"], "完成")
            self.assertIn("nodes=122", job["message"])
            self.assertIn("pending=54", job["message"])

    async def test_success_message_without_outcome_falls_back(self):
        """桩不返回计数时不应崩，退回「完成」。"""
        with tempfile.TemporaryDirectory() as tmp:
            _, _, docs, kc, service = self.build(tmp)
            result = await service.submit_extraction("doc_1", "tpl_k", None, "9999")
            job = None
            for _ in range(100):
                job = service.get_job(result["job_id"])
                if job["status"] in ("success", "failed", JOB_FAILED):
                    break
                await __import__("asyncio").sleep(0.05)
            self.assertEqual(job["status"], "success")
            self.assertEqual(job["message"], "完成")

    async def test_parse_is_skipped_when_chunks_exist(self):
        with tempfile.TemporaryDirectory() as tmp:
            _, _, docs, kc, service = self.build(tmp)
            docs.chunk_count = 5  # already parsed
            result = await service.submit_extraction("doc_1", None, "tpl_g", "9999")
            for _ in range(100):
                job = service.get_job(result["job_id"])
                if job["status"] in ("success", "failed", JOB_FAILED):
                    break
                await __import__("asyncio").sleep(0.05)
            self.assertEqual(job["status"], "success")
            self.assertEqual(docs.parse_calls, 0)

    async def test_document_extractions_use_global_job_gate(self):
        with tempfile.TemporaryDirectory() as tmp:
            _, _, docs, kc, service = self.build(tmp)
            docs.chunk_count = 5
            kc.delay = 0.1
            first = await service.submit_extraction("doc_1", "tpl_k", None, "9999")
            second = await service.submit_extraction("doc_2", "tpl_k", None, "9999")
            tasks = [service._tasks[first["job_id"]], service._tasks[second["job_id"]]]

            await __import__("asyncio").gather(*tasks)

            self.assertEqual(kc.extract_calls, 2)
            # Global job gate still bounds concurrency to the configured
            # limit (llm_extract_max_concurrent_jobs, default 2).
            self.assertEqual(
                kc.max_active_calls,
                service.settings.llm_extract_max_concurrent_jobs,
            )

    async def test_submit_is_idempotent_for_running_job(self):
        with tempfile.TemporaryDirectory() as tmp:
            _, _, _, kc, service = self.build(tmp)
            kc.delay = 0.2  # keep the first job in flight longer
            first = await service.submit_extraction("doc_1", "tpl_k", None, "9999")
            second = await service.submit_extraction("doc_1", "tpl_k", None, "9999")
            self.assertEqual(first["job_id"], second["job_id"])
            self.assertTrue(second["reused"])
            for _ in range(100):
                job = service.get_job(first["job_id"])
                if job["status"] in ("success", "failed", JOB_FAILED):
                    break
                await __import__("asyncio").sleep(0.05)

    async def test_failed_extraction_marks_job_failed(self):
        with tempfile.TemporaryDirectory() as tmp:
            _, _, _, kc, service = self.build(tmp)
            kc.fail = True
            result = await service.submit_extraction("doc_1", "tpl_k", None, "9999")
            for _ in range(100):
                job = service.get_job(result["job_id"])
                if job["status"] in ("success", "failed", JOB_FAILED):
                    break
                await __import__("asyncio").sleep(0.05)
            self.assertEqual(job["status"], JOB_FAILED)
            self.assertIn(ERR_LLM, job["message"])

    async def test_retry_reruns_failed_job(self):
        with tempfile.TemporaryDirectory() as tmp:
            _, _, _, kc, service = self.build(tmp)
            kc.fail = True
            result = await service.submit_extraction("doc_1", "tpl_k", None, "9999")
            for _ in range(100):
                job = service.get_job(result["job_id"])
                if job["status"] in ("success", "failed", JOB_FAILED):
                    break
                await __import__("asyncio").sleep(0.05)
            kc.fail = False
            # retry_job 已改 async（同步版本在无事件循环的线程池里裸调
            # asyncio.create_task 必炸，API 端点 500 的根因）。
            retried = await service.retry_job(result["job_id"])
            self.assertEqual(retried["status"], JOB_RUNNING)
            for _ in range(100):
                job = service.get_job(result["job_id"])
                if job["status"] in ("success", "failed", JOB_FAILED):
                    break
                await __import__("asyncio").sleep(0.05)
            self.assertEqual(job["status"], "success")

    async def test_running_job_survives_new_task_service_instance(self):
        """Regression: constructing another TaskService (as per-request
        dependency injection used to do) must NOT rescue (kill) jobs that are
        still running — rescue runs exactly once per process."""
        with tempfile.TemporaryDirectory() as tmp:
            settings, db, docs, kc, service = self.build(tmp)

            # Keep the job in flight long enough to "poll" it.
            import asyncio

            async def slow_parse(doc_id):
                await asyncio.sleep(0.5)
                docs.parse_calls += 1
                docs.chunk_count = 10

            docs.parse_document = slow_parse

            result = await service.submit_extraction("doc_1", "tpl_k", None, "9999")
            # Simulate the polling request: a brand-new TaskService instance.
            service2 = TaskService(db, settings, docs, kc)
            job = service2.get_job(result["job_id"])
            self.assertNotEqual(job["status"], JOB_FAILED)
            self.assertNotIn("服务重启", job["message"] or "")

    def test_validation_without_llm_config_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            settings = make_settings(Path(tmp))
            settings.llm_api_url = None
            db = Database(settings.sqlite_path)
            service = TaskService(db, settings, FakeDocumentService(), FakeKnowledgeCenter())
            import asyncio
            with self.assertRaises(ValueError):
                asyncio.run(
                    service.submit_extraction("doc_1", "tpl_k", None, "9999")
                )


class ErrorClassificationTest(unittest.TestCase):
    def test_classifies_by_message(self):
        self.assertEqual(classify_error(RuntimeError("docling parse failed")), ERR_PARSE)
        self.assertEqual(classify_error(RuntimeError("文档解析质量不达标")), ERR_PARSE)
        self.assertEqual(classify_error(RuntimeError("LLM 知识抽取失败")), ERR_LLM)
        self.assertEqual(classify_error(RuntimeError("LLM 知识抽取结果校验失败")), ERR_VALIDATION)
        self.assertEqual(classify_error(RuntimeError("unknown")), "unknown_error")


if __name__ == "__main__":
    unittest.main()
