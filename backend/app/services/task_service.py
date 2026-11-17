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
from app.clients.llm_client import LLMClient
from app.services.document_service import DocumentService
from app.services.knowledge_center_service import KnowledgeCenterService
from app.services.rule_generation_service import RuleGenerationService
from app.services.sys_config_service import SysConfigService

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
        # 组合规则草稿生成器：懒加载（需要 LLMClient，由 API 层注入）
        self._rule_generation: RuleGenerationService | None = None
        self._basis_standards = None  # BasisStandardService，API 层注入
        self._ensure_table()
        if not TaskService._rescue_done:
            self._rescue_stale_jobs()
            TaskService._rescue_done = True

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
            job_cols = {row["name"] for row in conn.execute("PRAGMA table_info(knowledge_extraction_jobs)").fetchall()}
            if "doc_ids_json" not in job_cols:
                conn.execute("ALTER TABLE knowledge_extraction_jobs ADD COLUMN doc_ids_json TEXT NOT NULL DEFAULT '[]'")
            if "progress" not in job_cols:
                conn.execute("ALTER TABLE knowledge_extraction_jobs ADD COLUMN progress INTEGER NOT NULL DEFAULT 0")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_extraction_jobs_status ON knowledge_extraction_jobs(status, updated_at)")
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
        doc_id: str | None,
        knowledge_template_id: str | None,
        graph_template_id: str | None,
        knowledge_type: str,
        doc_ids: list[str] | None = None,
    ) -> dict[str, Any]:
        """Submit (or reuse) an extraction job and return immediately."""
        doc_ids = list(dict.fromkeys(doc_ids or ([doc_id] if doc_id else [])))
        if not doc_ids:
            raise ValueError("at least one document is required")
        if not knowledge_template_id and not graph_template_id:
            raise ValueError("至少需要选择一种模板（知识结构或图谱节点）")
        # 生效的 LLM 配置来自 sys_configs（页面），env 只是回退。
        # 之前只检查 env 的 llm_api_url，导致页面保存后仍被判定为「未配置」。
        try:
            LLMClient(self.settings, SysConfigService(self.db)).api_url()
        except ValueError as exc:
            raise ValueError(f"{exc}；知识/图谱抽取必须使用模型，禁止降级") from exc

        # Fail fast on invalid inputs instead of letting the background task
        # discover them later (doc/template existence).
        for doc_ref in doc_ids:
            self.document_service.get_document(doc_ref)  # KeyError -> 404
        if knowledge_template_id:
            self.knowledge_center.get_template(knowledge_template_id)  # KeyError -> 404
        if graph_template_id:
            self.knowledge_center.get_template(graph_template_id)  # KeyError -> 404

        # Idempotency: an in-flight job for the same doc + templates wins.
        existing = self._find_running_job(doc_ids, knowledge_template_id, graph_template_id)
        if existing:
            return {"job_id": existing, "status": JOB_RUNNING, "reused": True}

        job_id = f"job_{uuid.uuid4().hex[:12]}"
        now = utc_now()
        with self.db.connect() as conn:
            conn.execute(
                "INSERT INTO knowledge_extraction_jobs(id, doc_id, doc_ids_json, knowledge_template_id, graph_template_id, knowledge_type, status, message, progress, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (job_id, doc_ids[0], self.db.json_dumps(doc_ids), knowledge_template_id, graph_template_id, knowledge_type, JOB_RUNNING, "", 0, now, now),
            )

        from app.core.notifier import notifier
        await notifier.broadcast({
            "type": "extract_status",
            "job_id": job_id,
            "doc_id": doc_ids[0],
            "doc_ids": doc_ids,
            "status": JOB_RUNNING,
            "message": "",
            "progress": 0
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
                "UPDATE knowledge_extraction_jobs SET status = ?, message = ?, progress = ?, updated_at = ? WHERE id = ?",
                (JOB_RUNNING, "", 0, utc_now(), job_id),
            )
            
        from app.core.notifier import notifier
        import asyncio
        payload = {
            "type": "extract_status",
            "job_id": job_id,
            "doc_id": job["doc_id"],
            "doc_ids": job.get("doc_ids") or [job["doc_id"]],
            "status": JOB_RUNNING,
            "message": "",
            "progress": 0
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
            doc_ids = job.get("doc_ids") or [job["doc_id"]]
            # Step 1: parse every document (content-hash cache makes repeats cheap).
            self._set_status(job_id, JOB_PARSING, "parsing documents", 5)
            for index, doc_ref in enumerate(doc_ids):
                doc = self.document_service.get_document(doc_ref)
                if self.document_service.needs_parse(doc):
                    await self.document_service.parse_document(doc_ref)
                parse_progress = 5 + int(10 * (index + 1) / max(1, len(doc_ids)))
                self._set_status(job_id, JOB_PARSING, f"parsing {index + 1}/{len(doc_ids)}", parse_progress)

            # Step 2: extract every document, bounded by the process job gate.
            self._set_status(job_id, JOB_EXTRACTING, "waiting for LLM scheduler", 15)

            async def extract_one(doc_ref: str) -> dict[str, Any]:
                sub_job_id = job_id if len(doc_ids) == 1 else f"{job_id}:{doc_ref}"
                async with self._extract_gate:
                    return await self.knowledge_center.extract_document(
                        doc_id=doc_ref,
                        knowledge_template_id=job["knowledge_template_id"],
                        graph_template_id=job["graph_template_id"],
                        knowledge_type=job.get("knowledge_type") or "9999",
                        job_id=sub_job_id,
                    )

            failures: list[str] = []
            outcomes: list[dict[str, Any]] = []
            pending = {asyncio.ensure_future(extract_one(doc_ref)): doc_ref for doc_ref in doc_ids}
            completed = 0
            while pending:
                done, _ = await asyncio.wait(pending.keys(), return_when=asyncio.FIRST_COMPLETED)
                for task in done:
                    doc_ref = pending.pop(task)
                    try:
                        outcome = await task
                        if isinstance(outcome, dict):
                            outcomes.append(outcome)
                    except asyncio.CancelledError:
                        raise
                    except BaseException as exc:
                        failures.append(f"{doc_ref}: {exc}")
                    completed += 1
                    extract_progress = 20 + int(70 * completed / max(1, len(doc_ids)))
                    self._set_status(
                        job_id,
                        JOB_EXTRACTING,
                        f"document extraction {completed}/{len(doc_ids)}",
                        extract_progress,
                    )

            if failures and len(failures) == len(doc_ids):
                raise RuntimeError("; ".join(str(item) for item in failures))
            if (
                len(doc_ids) > 1
                and job["knowledge_template_id"]
                and hasattr(self.knowledge_center, "merge_documents")
            ):
                self._set_status(job_id, JOB_EXTRACTING, "merging documents", 95)
                self.knowledge_center.merge_documents(
                    doc_ids=doc_ids,
                    knowledge_template_id=job["knowledge_template_id"],
                    knowledge_type=job.get("knowledge_type") or "9999",
                )
            # 成功消息必须带计数：只写「完成」会让「抽取成功但 0 条」无法分辨。
            if len(outcomes) == 1 and outcomes[0].get("message"):
                success_message = f"完成：{outcomes[0]['message']}"
            elif outcomes:
                total_items = sum(int(o.get("knowledge_count") or 0) for o in outcomes)
                total_sections = sum(int(o.get("section_count") or 0) for o in outcomes)
                total_nodes = sum(int(o.get("node_count") or 0) for o in outcomes)
                total_rels = sum(int(o.get("relationship_count") or 0) for o in outcomes)
                graph_stats = [o.get("stats") or {} for o in outcomes]
                active = sum(int(s.get("node_active") or 0) for s in graph_stats)
                pending_n = sum(int(s.get("node_pending") or 0) for s in graph_stats)
                rejected = sum(int(s.get("node_rejected") or 0) for s in graph_stats)
                success_message = (
                    f"完成：items={total_items} sections={total_sections} "
                    f"nodes={total_nodes}(active={active} pending={pending_n} rejected={rejected}) "
                    f"rels={total_rels}"
                )
            else:
                success_message = "完成"
            # 组合规则草稿 + 依据标准自动起草：抽取成功后跑一次；失败只记
            # 日志，不影响抽取任务的成功状态（两者均可手动补生成）。
            if not failures:
                # 顺序固定：先起草依据标准（判定权威源），再起草组合规则。
                # 规则只吃「标准已 active」的边——首次抽取后标准均为 pending，
                # 故规则要等标准审批后手动/再次生成，这是刻意的门禁顺序。
                if self._basis_standards is not None:
                    try:
                        stats = self._basis_standards.generate_from_edges()
                        if stats.get("created") or stats.get("staled"):
                            logger.info("basis standards drafted after extraction: %s", stats)
                    except Exception as exc:
                        logger.warning("basis standard drafting skipped: %s", exc)
                if self._rule_generation is not None:
                    try:
                        stats = await self._rule_generation.generate_all()
                        if stats.get("created") or stats.get("staled"):
                            logger.info("rule drafts generated after extraction: %s", stats)
                    except Exception as exc:
                        logger.warning("rule draft generation skipped: %s", exc)
            self._set_status(job_id, JOB_SUCCESS, success_message, 100)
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
        if not row:
            return None
        job = dict(row)
        job["doc_ids"] = self.db.json_loads(job.pop("doc_ids_json", "[]"), [])
        return job

    def list_jobs(self, limit: int = 50) -> list[dict[str, Any]]:
        with self.db.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM knowledge_extraction_jobs ORDER BY created_at DESC LIMIT ?",
                (limit,),
            ).fetchall()
        jobs = []
        for row in rows:
            job = dict(row)
            job["doc_ids"] = self.db.json_loads(job.pop("doc_ids_json", "[]"), [])
            jobs.append(job)
        return jobs

    def _find_running_job(
        self, doc_ids: list[str], knowledge_template_id: str | None, graph_template_id: str | None
    ) -> str | None:
        doc_ids_json = self.db.json_dumps(list(dict.fromkeys(doc_ids)))
        with self.db.connect() as conn:
            row = conn.execute(
                "SELECT id FROM knowledge_extraction_jobs "
                "WHERE doc_ids_json = ? AND knowledge_template_id IS ? AND graph_template_id IS ? "
                "AND status IN ('running','parsing','extracting') LIMIT 1",
                (doc_ids_json, knowledge_template_id, graph_template_id),
            ).fetchone()
        return row["id"] if row else None

    def _set_status(
        self,
        job_id: str,
        status: str,
        message: str,
        progress: int | None = None,
    ) -> None:
        with self.db.connect() as conn:
            conn.execute(
                "UPDATE knowledge_extraction_jobs SET status = ?, message = ?, progress = ?, updated_at = ? WHERE id = ?",
                (status, message, progress if progress is not None else 0, utc_now(), job_id),
            )
        job = self.get_job(job_id)
        if job:
            from app.core.notifier import notifier
            import asyncio
            payload = {
                "type": "extract_status",
                "job_id": job_id,
                "doc_id": job["doc_id"],
                "doc_ids": job.get("doc_ids") or [job["doc_id"]],
                "status": status,
                "message": message
            }
            if progress is not None:
                payload["progress"] = progress
            try:
                loop = asyncio.get_running_loop()
                loop.create_task(notifier.broadcast(payload))
            except RuntimeError:
                pass
