"""Background extraction orchestration (L3).

Submits parse + extract pipelines as asyncio tasks so uploads return
immediately; job state lives in `knowledge_extraction_jobs` with a
step-level state machine:

    running -> parsing -> extracting -> success | failed

- idempotent: re-submitting the same doc + template reuses the running job
- retry: a failed job can be re-run from scratch (parse is cached by content
  hash, so re-parsing an unchanged file is free)
- errors are classified (parse_error / llm_error / validation_error) with a
  readable message for the UI
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from typing import Any

from app.core.config import Settings
from app.db.database import Database, utc_now
from app.services.document_service import DocumentService
from app.services.knowledge_center_service import KnowledgeCenterService

logger = logging.getLogger("zoe-cdss")

# Job states
JOB_RUNNING = "running"
JOB_PARSING = "parsing"
JOB_EXTRACTING = "extracting"
JOB_SUCCESS = "success"
JOB_FAILED = "failed"

# Error classification
ERR_PARSE = "parse_error"
ERR_LLM = "llm_error"
ERR_VALIDATION = "validation_error"
ERR_UNKNOWN = "unknown_error"


def classify_error(exc: Exception) -> str:
    message = str(exc)
    if "解析" in message or "parse" in message.lower() or "docling" in message.lower():
        return ERR_PARSE
    if "校验失败" in message or "validation" in message.lower():
        return ERR_VALIDATION
    if "LLM" in message or "llm" in message.lower():
        return ERR_LLM
    return ERR_UNKNOWN


class TaskService:
    def __init__(
        self,
        db: Database,
        settings: Settings,
        document_service: DocumentService,
        knowledge_center: KnowledgeCenterService,
    ):
        self.db = db
        self.settings = settings
        self.document_service = document_service
        self.knowledge_center = knowledge_center
        self._tasks: dict[str, asyncio.Task] = {}
        # The API dependency provides one process-wide TaskService instance,
        # making this the global document-extraction gate for the process.
        # Jobs wait in memory only; interrupted jobs are not resumed.
        self._extract_gate = asyncio.Semaphore(
            max(1, self.settings.llm_extract_max_concurrent_jobs)
        )
        self._ensure_table()
        if not TaskService._rescue_done:
            self._rescue_stale_jobs()
            TaskService._rescue_done = True

    # Rescue must run exactly once per process (on first construction, i.e.
    # service startup). Per-request TaskService instances or tests must not
    # kill jobs that are still running.
    _rescue_done: bool = False

    # ── lifecycle ──

    def _ensure_table(self) -> None:
        with self.db.connect() as conn:
            conn.execute(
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
    def _rescue_stale_jobs(self) -> None:
        """Jobs left in a running state by a previous process are dead."""
        with self.db.connect() as conn:
            conn.execute(
                "UPDATE knowledge_extraction_jobs SET status = ?, message = ?, updated_at = ? "
                "WHERE status IN ('running','parsing','extracting')",
                (JOB_FAILED, "服务重启，任务中断，请重试", utc_now()),
            )

    async def submit_extraction(
        self,
        doc_id: str,
        knowledge_template_id: str | None,
        graph_template_id: str | None,
        knowledge_type: str,
    ) -> dict[str, Any]:
        """Submit (or reuse) an extraction job and return immediately."""
        if not knowledge_template_id and not graph_template_id:
            raise ValueError("至少需要选择一种模板（知识结构或图谱节点）")
        if not self.settings.llm_api_url:
            raise ValueError("未配置 LLM API（llm_api_url），知识/图谱抽取必须使用模型，禁止降级")

        # Fail fast on invalid inputs instead of letting the background task
        # discover them later (doc/template existence).
        self.document_service.get_document(doc_id)  # KeyError -> 404
        if knowledge_template_id:
            self.knowledge_center.get_template(knowledge_template_id)  # KeyError -> 404
        if graph_template_id:
            self.knowledge_center.get_template(graph_template_id)  # KeyError -> 404

        # Idempotency: an in-flight job for the same doc + templates wins.
        self._ensure_table()
        if not TaskService._rescue_done:
            self._rescue_stale_jobs()
            TaskService._rescue_done = True

    # Rescue must run exactly once per process (on first construction, i.e.
    # service startup). Per-request TaskService instances or tests must not
    # kill jobs that are still running.
    _rescue_done: bool = False

    # ── lifecycle ──

    def _ensure_table(self) -> None:
        with self.db.connect() as conn:
            conn.execute(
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
    def _rescue_stale_jobs(self) -> None:
        """Jobs left in a running state by a previous process are dead."""
        with self.db.connect() as conn:
            conn.execute(
                "UPDATE knowledge_extraction_jobs SET status = ?, message = ?, updated_at = ? "
                "WHERE status IN ('running','parsing','extracting')",
                (JOB_FAILED, "服务重启，任务中断，请重试", utc_now()),
            )

    async def submit_extraction(
        self,
        doc_id: str,
        knowledge_template_id: str | None,
        graph_template_id: str | None,
        knowledge_type: str,
    ) -> dict[str, Any]:
        """Submit (or reuse) an extraction job and return immediately."""
        if not knowledge_template_id and not graph_template_id:
            raise ValueError("至少需要选择一种模板（知识结构或图谱节点）")
        if not self.settings.llm_api_url:
            raise ValueError("未配置 LLM API（llm_api_url），知识/图谱抽取必须使用模型，禁止降级")

        # Fail fast on invalid inputs instead of letting the background task
        # discover them later (doc/template existence).
        self.document_service.get_document(doc_id)  # KeyError -> 404
        if knowledge_template_id:
            self.knowledge_center.get_template(knowledge_template_id)  # KeyError -> 404
        if graph_template_id:
            self.knowledge_center.get_template(graph_template_id)  # KeyError -> 404

        # Idempotency: an in-flight job for the same doc + templates wins.
        existing = self._find_running_job(doc_id, knowledge_template_id, graph_template_id)
        if existing:
            return {"job_id": existing, "status": JOB_RUNNING, "reused": True}

        job_id = f"job_{uuid.uuid4().hex[:12]}"
        now = utc_now()
        with self.db.connect() as conn:
            conn.execute(
                "INSERT INTO knowledge_extraction_jobs(id, doc_id, knowledge_template_id, graph_template_id, knowledge_type, status, message, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (job_id, doc_id, knowledge_template_id, graph_template_id, knowledge_type, JOB_RUNNING, "", now, now),
            )

        from app.core.notifier import notifier
        await notifier.broadcast({
            "type": "extract_status",
            "job_id": job_id,
            "doc_id": doc_id,
            "status": JOB_RUNNING,
            "message": ""
        })

        task = asyncio.create_task(self._run(job_id))
        self._tasks[job_id] = task
        return {"job_id": job_id, "status": JOB_RUNNING, "reused": False}

    def retry_job(self, job_id: str) -> dict[str, Any]:
        """Re-run a failed job from scratch (parse is content-hash cached)."""
        job = self.get_job(job_id)
        if not job:
            raise KeyError(f"Job not found: {job_id}")
        with self.db.connect() as conn:
            conn.execute(
                "UPDATE knowledge_extraction_jobs SET status = ?, message = ?, updated_at = ? WHERE id = ?",
                (JOB_RUNNING, "", utc_now(), job_id),
            )
            
        from app.core.notifier import notifier
        import asyncio
        payload = {
            "type": "extract_status",
            "job_id": job_id,
            "doc_id": job["doc_id"],
            "status": JOB_RUNNING,
            "message": ""
        }
        try:
            loop = asyncio.get_running_loop()
            loop.create_task(notifier.broadcast(payload))
        except RuntimeError:
            pass
            
        task = asyncio.create_task(self._run(job_id))
        self._tasks[job_id] = task
        return {"job_id": job_id, "status": JOB_RUNNING}

    async def _run(self, job_id: str) -> None:
        # Heartbeat: refresh updated_at while the job runs so a long extraction
        # is distinguishable from a stalled one (also used by monitoring).
        heartbeat = asyncio.create_task(self._heartbeat(job_id))
        try:
            job = self.get_job(job_id)
            if not job:
                logger.error("job %s not found; task aborted", job_id)
                return
            doc_id = job["doc_id"]
            # Step 1: parse (cheap when content-hash cache hits). Also
            # re-runs when the existing chunks were built by an outdated
            # chunker (needs_parse checks the chunker_version metadata).
            self._set_status(job_id, JOB_PARSING, "文档解析中")
            doc = self.document_service.get_document(doc_id)
            if self.document_service.needs_parse(doc):
                await self.document_service.parse_document(doc_id)

            # Step 2: LLM extraction (strict schema + self-healing retry inside).
            self._set_status(job_id, JOB_EXTRACTING, "等待 LLM 调度")
            async with self._extract_gate:
                self._set_status(job_id, JOB_EXTRACTING, "LLM 检索式结构化抽取中")
                await self.knowledge_center.extract_document(
                    doc_id=doc_id,
                    knowledge_template_id=job["knowledge_template_id"],
                    graph_template_id=job["graph_template_id"],
                    knowledge_type=job.get("knowledge_type") or "9999",
                    job_id=job_id,
                )
            self._set_status(job_id, JOB_SUCCESS, "完成")
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.exception("job %s failed", job_id)
            try:
                self._set_status(job_id, JOB_FAILED, f"[{classify_error(exc)}] {exc}")
            except Exception:
                logger.exception("job %s failure status could not be persisted", job_id)
        finally:
            heartbeat.cancel()
            self._tasks.pop(job_id, None)

    async def _heartbeat(self, job_id: str) -> None:
        """Refresh the job's updated_at every 20s while the task is alive."""
        try:
            while True:
                await asyncio.sleep(20)
                with self.db.connect() as conn:
                    conn.execute(
                        "UPDATE knowledge_extraction_jobs SET updated_at = ? WHERE id = ?",
                        (utc_now(), job_id),
                    )
        except asyncio.CancelledError:
            pass

    # ── queries ──

    def get_job(self, job_id: str) -> dict[str, Any] | None:
        with self.db.connect() as conn:
            row = conn.execute(
                "SELECT * FROM knowledge_extraction_jobs WHERE id = ?", (job_id,)
            ).fetchone()
        return dict(row) if row else None

    def list_jobs(self, limit: int = 50) -> list[dict[str, Any]]:
        with self.db.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM knowledge_extraction_jobs ORDER BY created_at DESC LIMIT ?",
                (limit,),
            ).fetchall()
        return [dict(row) for row in rows]

    def _find_running_job(
        self, doc_id: str, knowledge_template_id: str | None, graph_template_id: str | None
    ) -> str | None:
        with self.db.connect() as conn:
            row = conn.execute(
                "SELECT id FROM knowledge_extraction_jobs "
                "WHERE doc_id = ? AND knowledge_template_id IS ? AND graph_template_id IS ? "
                "AND status IN ('running','parsing','extracting') LIMIT 1",
                (doc_id, knowledge_template_id, graph_template_id),
            ).fetchone()
        return row["id"] if row else None

    def _set_status(self, job_id: str, status: str, message: str) -> None:
        with self.db.connect() as conn:
            conn.execute(
                "UPDATE knowledge_extraction_jobs SET status = ?, message = ?, updated_at = ? WHERE id = ?",
                (status, message, utc_now(), job_id),
            )
        job = self.get_job(job_id)
        if job:
            from app.core.notifier import notifier
            import asyncio
            payload = {
                "type": "extract_status",
                "job_id": job_id,
                "doc_id": job["doc_id"],
                "status": status,
                "message": message
            }
            try:
                loop = asyncio.get_running_loop()
                loop.create_task(notifier.broadcast(payload))
            except RuntimeError:
                pass
