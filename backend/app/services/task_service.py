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
import sqlite3
from contextlib import nullcontext
from datetime import datetime, timedelta
from sqlite3 import Connection
from typing import Any

from app.core.config import Settings
from app.db.database import Database, utc_now
from app.clients.llm_client import LLMClient
from app.services.document_service import DocumentService
from app.services.extraction_results import document_extraction_results
from app.services.knowledge_center.normalization import normalize_focus_diseases
from app.services.knowledge_center_service import KnowledgeCenterService
from app.services.rule_generation_service import RuleGenerationService
from app.services.sys_config_service import SysConfigService
from app.parsing.diagnostics import require_extractable_document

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
        # 组合规则生成器：懒加载（需要 LLMClient，由 API 层注入）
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
            if "pack_id" not in job_cols:
                conn.execute("ALTER TABLE knowledge_extraction_jobs ADD COLUMN pack_id TEXT")
            if "focus_diseases_json" not in job_cols:
                conn.execute("ALTER TABLE knowledge_extraction_jobs ADD COLUMN focus_diseases_json TEXT NOT NULL DEFAULT '[]'")
            if "template_schema_hash" not in job_cols:
                conn.execute("ALTER TABLE knowledge_extraction_jobs ADD COLUMN template_schema_hash TEXT")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_extraction_jobs_status ON knowledge_extraction_jobs(status, updated_at)")
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS knowledge_extraction_results (
                    job_id TEXT NOT NULL REFERENCES knowledge_extraction_jobs(id) ON DELETE CASCADE,
                    doc_id TEXT NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
                    payload_json TEXT NOT NULL,
                    PRIMARY KEY (job_id, doc_id)
                )
                """
            )

    def _rescue_stale_jobs(self) -> None:
        """只结算心跳过期（updated_at 早于 90 秒前）且仍在跑的任务。

        回归背景：原先无条件把所有 running/parsing/extracting 置 failed，
        多 worker 部署下会误杀其他进程正在跑的任务，改为只结算心跳过期的。
        复查实报：15 分钟阈值 vs 20s 心跳——重启后残留任务以 running 姿态
        滞留最长 15 分钟，且被 _find_running_job 当活任务复用（复用一个没人
        驱动的任务 → 前端永远转圈）。心跳 20s 一跳，90s（4 跳+余量）足够
        判死；其他 worker 的活任务每 20s 刷新，不会误杀。
        """
        # 回归背景：与 utc_now() 同格式（ISO 秒级 + Z），可直接字符串比较。
        cutoff = (datetime.utcnow() - timedelta(seconds=90)).isoformat(timespec="seconds") + "Z"
        with self.db.connect() as conn:
            # 读路径高频触发时先只读探测：无过期任务直接返回，绝不无谓抢 SQLite 写锁。
            stale = conn.execute(
                "SELECT 1 FROM knowledge_extraction_jobs "
                "WHERE status IN ('running','parsing','extracting') AND updated_at < ? LIMIT 1",
                (cutoff,),
            ).fetchone()
            if stale is None:
                return
            conn.execute(
                "UPDATE knowledge_extraction_jobs SET status = ?, message = ?, updated_at = ? "
                "WHERE status IN ('running','parsing','extracting') AND updated_at < ?",
                (JOB_FAILED, "任务心跳超时（90 秒无更新，进程可能已重启），已被结算，请重试", utc_now(), cutoff),
            )

    _last_sweep: float = 0.0

    def _sweep_stale_jobs(self) -> None:
        """读路径上的陈旧任务清扫（复查实报：重启后残留任务可能一直显示
        运行中——rescue 只在进程启动跑一次，之后无人结算）。30s 节流，
        与 rescue 同款 90s 心跳阈值，多 worker 活任务心跳新鲜不受影响。"""
        import time as _time

        now_mono = _time.monotonic()
        if now_mono - TaskService._last_sweep < 30:
            return
        TaskService._last_sweep = now_mono
        try:
            self._rescue_stale_jobs()
        except sqlite3.OperationalError as exc:
            if "locked" in str(exc).lower():
                TaskService._last_sweep = 0.0
                logger.warning("stale job sweep deferred (db busy): %s", exc)
                return
            raise

    async def submit_extraction(
        self,
        doc_id: str | None,
        knowledge_template_id: str | None,
        graph_template_id: str | None,
        knowledge_type: str,
        doc_ids: list[str] | None = None,
        pack_id: str | None = None,
        focus_diseases: list[str] | None = None,
    ) -> dict[str, Any]:
        """Submit (or reuse) an extraction job and return immediately."""
        # 排序归一（复查实报）：[B,A] 与 [A,B] 是同一批文档——写入与查重
        # 必须同一口径，否则换序提交查不到原任务会再跑一次。
        doc_ids = sorted(dict.fromkeys(doc_ids or ([doc_id] if doc_id else [])))
        if not doc_ids:
            raise ValueError("at least one document is required")
        focus_list = normalize_focus_diseases(focus_diseases)
        # 选包抽取：包给默认图谱模板；显式传了模板则以显式为准（高级覆盖）。
        if pack_id and not graph_template_id:
            from app.services.graph_template_group_service import GraphTemplateGroupService

            try:
                pack = GraphTemplateGroupService(self.db).get_group(pack_id)
            except KeyError as exc:
                raise ValueError(f"知识包不存在: {pack_id}") from exc
            graph_template_id = pack.get('default_template_id') or None
            if not graph_template_id:
                raise ValueError(f"知识包「{pack['name']}」未配置默认抽取模板，请先在模板页包设置中选择")
        if not knowledge_template_id and not graph_template_id:
            raise ValueError("至少需要选择一种模板（知识结构或图谱节点）")
        if focus_list and (not graph_template_id or knowledge_template_id):
            raise ValueError("按病种抽取仅支持图谱模板")
        # 生效的 LLM 配置来自 sys_configs（页面），env 只是回退。
        # 之前只检查 env 的 llm_api_url，导致页面保存后仍被判定为「未配置」。
        try:
            LLMClient(self.settings, SysConfigService(self.db)).api_url()
        except ValueError as exc:
            raise ValueError(f"{exc}；知识/图谱抽取必须使用模型，禁止降级") from exc

        # Fail fast on invalid inputs instead of letting the background task
        # discover them later (doc/template existence).
        for doc_ref in doc_ids:
            doc = self.document_service.get_document(doc_ref)  # KeyError -> 404
            # 回归（复查实报）：缺页/失败的文档若不在此拦截，抽取会在
            # 残缺切片上产出"看似成功"的知识。只拦截明确的非 parsed 状态
            # （failed/parsing/…）；status 为 NULL 的存量/测试数据放行。
            doc_status = str(doc.get("status") or "").strip()
            if doc_status and doc_status != "parsed":
                raise ValueError(
                    f"文档 {doc.get('filename') or doc_ref} 状态为 {doc_status}（需 parsed），"
                    "请先完成/修复解析再抽取"
                )
            require_extractable_document(doc)
        if knowledge_template_id:
            self.knowledge_center.get_template(knowledge_template_id)  # KeyError -> 404
        if graph_template_id:
            self.knowledge_center.get_template(graph_template_id)  # KeyError -> 404

        independent = graph_template_id and not knowledge_template_id and not focus_list
        groups = [[doc_ref] for doc_ref in doc_ids] if independent else [doc_ids]
        job_ids: list[str] = []
        queued: list[tuple[str, list[str]]] = []
        now = utc_now()
        with self.db.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            schema_hash = self._compute_template_schema_hash(conn, knowledge_template_id, graph_template_id)
            for group in groups:
                existing = self._find_running_job(
                    group, knowledge_template_id, graph_template_id, pack_id, focus_list, conn=conn,
                )
                if existing:
                    job_ids.append(existing)
                    continue
                job_id = f"job_{uuid.uuid4().hex[:12]}"
                conn.execute(
                    "INSERT INTO knowledge_extraction_jobs(id, doc_id, doc_ids_json, knowledge_template_id, graph_template_id, pack_id, focus_diseases_json, knowledge_type, template_schema_hash, status, message, progress, created_at, updated_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (job_id, group[0], self.db.json_dumps(group), knowledge_template_id, graph_template_id, pack_id, self.db.json_dumps(focus_list), knowledge_type, schema_hash, JOB_RUNNING, "", 0, now, now),
                )
                job_ids.append(job_id)
                queued.append((job_id, group))

        from app.core.notifier import notifier
        for job_id, group in queued:
            await notifier.broadcast({
                "type": "extract_status",
                "job_id": job_id,
                "doc_id": group[0],
                "doc_ids": group,
                "status": JOB_RUNNING,
                "message": "",
                "progress": 0,
            })
        for job_id, _ in queued:
            self._tasks[job_id] = asyncio.create_task(self._run(job_id))
        return {"job_id": job_ids[0], "job_ids": job_ids, "status": JOB_RUNNING, "reused": not queued}

    async def retry_job(self, job_id: str) -> dict[str, Any]:
        """Re-run a failed job from scratch (parse is content-hash cached).

        async：被 FastAPI 端点在事件循环内 await——此前同步 def 在线程池里
        裸调 asyncio.create_task 必抛 RuntimeError(no running loop) → 500。
        """
        job = self.get_job(job_id)
        if not job:
            raise KeyError(f"Job not found: {job_id}")
        if job["status"] != JOB_FAILED:
            # 无守卫时对 running 任务重试会出现同 job 两个并发 _run：
            # 双份心跳、进度互相覆盖、LLM 成本翻倍。
            raise ValueError(f"仅失败任务可重试（当前状态: {job['status']}）")
        with self.db.connect() as conn:
            schema_hash = self._compute_template_schema_hash(
                conn, job.get("knowledge_template_id"), job.get("graph_template_id")
            )
            conn.execute(
                "UPDATE knowledge_extraction_jobs SET status = ?, message = ?, progress = ?, "
                "template_schema_hash = ?, updated_at = ? WHERE id = ?",
                (JOB_RUNNING, "", 0, schema_hash, utc_now(), job_id),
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
            focus_diseases = normalize_focus_diseases(job.get("focus_diseases"))
            # Step 1: parse every document (content-hash cache makes repeats cheap).
            self._set_status(job_id, JOB_PARSING, "parsing documents", 5)
            for index, doc_ref in enumerate(doc_ids):
                doc = self.document_service.get_document(doc_ref)
                if self.document_service.needs_parse(doc):
                    await self.document_service.parse_document(doc_ref)
                # Also covers retries, queued jobs and quality changed by reparse.
                doc = self.document_service.get_document(doc_ref)
                require_extractable_document(doc)
                parse_progress = 5 + int(10 * (index + 1) / max(1, len(doc_ids)))
                self._set_status(job_id, JOB_PARSING, f"parsing {index + 1}/{len(doc_ids)}", parse_progress)

            # Step 2: extract every document, bounded by the process job gate.
            # 执行抽取前刷新一次模板指纹，确保记录的 template_schema_hash 严格对齐
            # 实际执行抽取时读取的模板版本（而非排队提交前的旧版本）。
            with self.db.connect() as conn:
                exec_hash = self._compute_template_schema_hash(
                    conn, job.get("knowledge_template_id"), job.get("graph_template_id")
                )
                conn.execute(
                    "UPDATE knowledge_extraction_jobs SET template_schema_hash = ? WHERE id = ?",
                    (exec_hash, job_id),
                )
            self._set_status(job_id, JOB_EXTRACTING, "waiting for LLM scheduler", 15)

            async def extract_one(doc_ref: str) -> dict[str, Any]:
                sub_job_id = job_id if len(doc_ids) == 1 else f"{job_id}:{doc_ref}"
                # 选包抽取：包字典域作为 AC 匹配白名单（中医文档不挂西医码）。
                pack_categories: list[str] | None = None
                if job.get("pack_id"):
                    from app.services.graph_template_group_service import GraphTemplateGroupService

                    try:
                        pack = GraphTemplateGroupService(self.db).get_group(str(job["pack_id"]))
                        pack_categories = pack.get("categories") or None
                    except KeyError:
                        pack_categories = None
                async with self._extract_gate:
                    document = self.document_service.get_document(doc_ref)
                    require_extractable_document(document)
                    extract_kwargs: dict[str, Any] = {
                        "doc_id": doc_ref,
                        "knowledge_template_id": job["knowledge_template_id"],
                        "graph_template_id": job["graph_template_id"],
                        "knowledge_type": job.get("knowledge_type") or "9999",
                        "job_id": sub_job_id,
                        "task_job_id": job_id,
                        "pack_categories": pack_categories,
                    }
                    if focus_diseases:
                        extract_kwargs["focus_diseases"] = focus_diseases
                    if len(doc_ids) > 1 and job["graph_template_id"]:
                        extract_kwargs["defer_conflict_resolve"] = True
                    outcome = await self.knowledge_center.extract_document(**extract_kwargs)
                    scope = (document.get("parse_quality") or {}).get("extraction_scope") or {}
                    if scope.get("mode") == "partial":
                        outcome["extraction_scope"] = scope
                    return outcome

            failures: list[str] = []
            successful_docs: list[str] = []
            outcomes: list[dict[str, Any]] = []
            graph_ids: dict[str, tuple[set[str], set[str]]] = {}
            pending = {asyncio.ensure_future(extract_one(doc_ref)): doc_ref for doc_ref in doc_ids}
            completed = 0
            while pending:
                done, _ = await asyncio.wait(pending.keys(), return_when=asyncio.FIRST_COMPLETED)
                for task in done:
                    doc_ref = pending.pop(task)
                    try:
                        outcome = await task
                        successful_docs.append(doc_ref)
                        if isinstance(outcome, dict):
                            outcomes.append(outcome)
                            if "graph_ids" in outcome:
                                graph_ids[doc_ref] = outcome["graph_ids"]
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
                and job["graph_template_id"]
                and graph_ids
                and hasattr(self.knowledge_center, "resolve_graph_conflicts")
                and bool(self.knowledge_center._get_config("graph_auto_resolve_conflicts", True))
            ):
                touched_node_ids = sorted({
                    nid for nids, _rids in graph_ids.values() for nid in nids if nid
                })
                if touched_node_ids:
                    try:
                        self._set_status(job_id, JOB_EXTRACTING, "AI 仲裁多文档属性差异", 92)
                        await self.knowledge_center.resolve_graph_conflicts(node_ids=touched_node_ids)
                    except Exception as exc:
                        logger.warning("batch graph conflict auto-resolve skipped: %s", exc)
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
            scopes = [o["extraction_scope"] for o in outcomes if o.get("extraction_scope")]
            if scopes:
                count = sum(scope["excluded_chunks"] for scope in scopes)
                success_message += f"（{len(scopes)} 份按已核对片段抽取，已隔离 {count} 个切片）"
            if failures:
                success_message += f"（{len(failures)} 份文档失败：{'；'.join(failures)}）"
            scoped = bool(focus_diseases)
            graph_only = bool(job["graph_template_id"] and not job["knowledge_template_id"])
            successful_docs.sort()
            edge_ids_by_doc = {doc: graph_ids[doc][1] for doc in graph_ids}
            if not failures:
                if self._basis_standards is not None or self._rule_generation is not None:
                    self._set_status(job_id, JOB_EXTRACTING, "drafting extraction rules", 95)
                if self._basis_standards is not None:
                    try:
                        for did in successful_docs:
                            if scoped:
                                stats = self._basis_standards.generate_from_edges(
                                    did, focus_diseases=focus_diseases, edge_ids=edge_ids_by_doc.get(did, set()),
                                )
                            else:
                                stats = self._basis_standards.generate_from_edges(did, local_only=graph_only)
                            if stats.get("created") or stats.get("staled"):
                                logger.info("basis standards drafted for %s: %s", did, stats)
                    except Exception as exc:
                        logger.warning("basis standard drafting skipped: %s", exc)
                if self._rule_generation is not None:
                    try:
                        if focus_diseases:
                            stats = await self._rule_generation.generate_for_docs_by_disease(
                                doc_ids, focus_diseases=focus_diseases,
                                edge_ids_by_doc=edge_ids_by_doc,
                            )
                            if stats.get("created") or stats.get("staled"):
                                logger.info(
                                    "rule drafts generated by disease for docs=%s focus=%s: %s",
                                    doc_ids, focus_diseases, stats,
                                )
                        else:
                            for did in successful_docs:
                                stats = await self._rule_generation.generate_for_doc(did, local_only=graph_only)
                                if stats.get("created") or stats.get("staled"):
                                    logger.info("rule drafts generated for %s: %s", did, stats)
                    except Exception as exc:
                        logger.warning("rule draft generation skipped: %s", exc)
            self._set_status(
                job_id, JOB_SUCCESS, success_message, 100,
                result_docs=successful_docs, graph_ids=graph_ids if scoped else None,
                include_graph_sources=graph_only,
            )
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
        """Refresh the job's (and active batch child jobs') updated_at every 20s while alive."""
        try:
            while True:
                await asyncio.sleep(20)
                try:
                    now = utc_now()
                    with self.db.connect() as conn:
                        conn.execute(
                            "UPDATE knowledge_extraction_jobs SET updated_at = ? "
                            "WHERE id = ? OR (id LIKE ? AND status IN ('running','parsing','extracting'))",
                            (now, job_id, f"{job_id}:%"),
                        )
                except Exception as exc:
                    logger.warning("job %s heartbeat skipped (will retry): %s", job_id, exc)
        except asyncio.CancelledError:
            pass

    # ── queries ──

    @staticmethod
    def _compute_template_schema_hash(
        conn: Any,
        knowledge_template_id: str | None,
        graph_template_id: str | None,
    ) -> str:
        """对当前任务所绑定的模板结构内容计算确定性指纹（SHA-256 前 16 位）。

        图谱模板一类一模板，抽取期会按关系引用闭包展开兄弟类模板，因此指纹同步纳入
        闭包内可达的所有兄弟类模板，确保修改关联类（如 Drug/LabBasis）也能准确检出漂移。
        """
        import hashlib
        import json as _json

        template_ids = [tid for tid in (knowledge_template_id, graph_template_id) if tid]
        if not template_ids:
            return ""
        has_table = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='knowledge_templates'"
        ).fetchone()
        if not has_table:
            return ""
        placeholders = ",".join("?" * len(template_ids))
        rows = conn.execute(
            f"SELECT id, template_type, payload_json FROM knowledge_templates WHERE id IN ({placeholders})",
            template_ids,
        ).fetchall()
        by_id = {str(r["id"]): (str(r["template_type"] or ""), str(r["payload_json"] or "")) for r in rows}

        # 若包含图谱模板且其声明了关系目标，将闭包可达的兄弟模板一并纳入指纹
        closure_extra: list[tuple[str, str, str]] = []
        if graph_template_id and graph_template_id in by_id:
            all_graph_rows = conn.execute(
                "SELECT id, payload_json FROM knowledge_templates WHERE template_type = 'graph'"
            ).fetchall()
            class_to_rows: dict[str, list[tuple[str, dict[str, Any], str]]] = {}
            root_payload: dict[str, Any] = {}
            for gr in all_graph_rows:
                gid = str(gr["id"])
                raw_p = str(gr["payload_json"] or "")
                try:
                    parsed_p = _json.loads(raw_p)
                except (TypeError, ValueError):
                    parsed_p = {}
                if not isinstance(parsed_p, dict):
                    parsed_p = {}
                if gid == graph_template_id:
                    root_payload = parsed_p
                for nc in parsed_p.get("node_classes") or parsed_p.get("nodeClasses") or []:
                    if not isinstance(nc, dict):
                        continue
                    code = str(nc.get("classCode") or nc.get("class_code") or nc.get("code") or "").strip()
                    if code:
                        class_to_rows.setdefault(code, []).append((gid, parsed_p, raw_p))

            visited_ids: set[str] = {graph_template_id}
            queue: list[dict[str, Any]] = [root_payload]
            while queue:
                cur = queue.pop(0)
                for rt in cur.get("relation_templates") or cur.get("relationTemplates") or []:
                    if not isinstance(rt, dict):
                        continue
                    for key in ("sourceClassCode", "source_class_code", "targetClassCode", "target_class_code"):
                        ref = str(rt.get(key) or "").strip()
                        if not ref:
                            continue
                        for gid, parsed_p, raw_p in class_to_rows.get(ref, ()):
                            if gid not in visited_ids:
                                visited_ids.add(gid)
                                closure_extra.append((gid, "graph", raw_p))
                                queue.append(parsed_p)
            closure_extra.sort(key=lambda item: item[0])

        parts: list[str] = []
        for tid in template_ids:
            if tid not in by_id:
                continue
            t_type, raw_payload = by_id[tid]
            try:
                normalized = _json.dumps(_json.loads(raw_payload), sort_keys=True, ensure_ascii=False)
            except (TypeError, ValueError):
                normalized = raw_payload
            parts.append(f"{tid}:{t_type}:{normalized}")
        for gid, t_type, raw_payload in closure_extra:
            try:
                normalized = _json.dumps(_json.loads(raw_payload), sort_keys=True, ensure_ascii=False)
            except (TypeError, ValueError):
                normalized = raw_payload
            parts.append(f"closure:{gid}:{t_type}:{normalized}")
        if not parts:
            return ""
        return hashlib.sha256("|".join(parts).encode("utf-8")).hexdigest()[:16]

    def _annotate_template_drift(self, conn: Any, jobs: list[dict[str, Any]]) -> None:
        """为任务标注 template_status 与 template_outdated：

        - unknown：历史任务未记录指纹；
        - deleted：任务记录了指纹但模板已被删除；
        - outdated：当前模板指纹与执行时指纹不同；
        - current：模板与执行时一致。
        """
        cache: dict[tuple[str | None, str | None], str] = {}
        for job in jobs:
            recorded = str(job.get("template_schema_hash") or "").strip()
            if not recorded:
                job["template_status"] = "unknown"
                job["template_outdated"] = False
                continue
            key = (job.get("knowledge_template_id"), job.get("graph_template_id"))
            if key not in cache:
                cache[key] = self._compute_template_schema_hash(conn, key[0], key[1])
            current = cache[key]
            if not current:
                job["template_status"] = "deleted"
                job["template_outdated"] = False
            elif current != recorded:
                job["template_status"] = "outdated"
                job["template_outdated"] = True
            else:
                job["template_status"] = "current"
                job["template_outdated"] = False

    def get_job(self, job_id: str) -> dict[str, Any] | None:
        self._sweep_stale_jobs()
        with self.db.connect() as conn:
            row = conn.execute(
                "SELECT * FROM knowledge_extraction_jobs WHERE id = ?", (job_id,)
            ).fetchone()
            if not row:
                return None
            job = dict(row)
            job["doc_ids"] = self.db.json_loads(job.pop("doc_ids_json", "[]"), [])
            job["focus_diseases"] = normalize_focus_diseases(
                self.db.json_loads(job.pop("focus_diseases_json", "[]"), [])
            )
            self._annotate_template_drift(conn, [job])
        return job

    def list_jobs(self, limit: int = 50) -> list[dict[str, Any]]:
        self._sweep_stale_jobs()
        with self.db.connect() as conn:
            rows = conn.execute(
                f"SELECT j.* FROM knowledge_extraction_jobs j WHERE {self._TOP_LEVEL_JOB} "
                "ORDER BY j.created_at DESC LIMIT ?",
                (limit,),
            ).fetchall()
            jobs = []
            for row in rows:
                job = dict(row)
                job["doc_ids"] = self.db.json_loads(job.pop("doc_ids_json", "[]"), [])
                job["focus_diseases"] = normalize_focus_diseases(
                    self.db.json_loads(job.pop("focus_diseases_json", "[]"), [])
                )
                jobs.append(job)
            self._annotate_template_drift(conn, jobs)
        return jobs

    _TOP_LEVEL_JOB = (
        "NOT EXISTS (SELECT 1 FROM knowledge_extraction_jobs parent "
        "WHERE parent.id = substr(j.id, 1, instr(j.id, ':') - 1) "
        "AND j.id = parent.id || ':' || j.doc_id)"
    )

    def list_history(self, page: int, page_size: int, doc_id: str | None, status: str | None) -> dict[str, Any]:
        self._sweep_stale_jobs()
        filters, params = [self._TOP_LEVEL_JOB], []
        if doc_id:
            filters.append(
                "(j.doc_id = ? OR EXISTS (SELECT 1 FROM json_each("
                "CASE WHEN json_valid(j.doc_ids_json) THEN j.doc_ids_json ELSE '[]' END"
                ") WHERE value = ?))"
            )
            params.extend((doc_id, doc_id))
        if status:
            filters.append("j.status = ?")
            params.append(status)
        where = f"WHERE {' AND '.join(filters)}"
        with self.db.connect() as conn:
            total = conn.execute(
                f"SELECT COUNT(*) FROM knowledge_extraction_jobs j {where}", params,
            ).fetchone()[0]
            rows = conn.execute(
                f"SELECT j.* FROM knowledge_extraction_jobs j {where} "
                "ORDER BY j.created_at DESC, j.id DESC LIMIT ? OFFSET ?",
                (*params, page_size, (page - 1) * page_size),
            ).fetchall()
            items = []
            for row in rows:
                job = dict(row)
                job["doc_ids"] = self.db.json_loads(job.pop("doc_ids_json"), []) or [job["doc_id"]]
                job["focus_diseases"] = normalize_focus_diseases(
                    self.db.json_loads(job.pop("focus_diseases_json", "[]"), [])
                )
                items.append(job)
            self._annotate_template_drift(conn, items)
        return {"items": items, "total": total}

    def get_document_result(self, job_id: str, doc_id: str) -> dict[str, Any]:
        job = self.get_job(job_id)
        if not job or doc_id not in (job["doc_ids"] or [job["doc_id"]]):
            raise KeyError("找不到该抽取记录对应的文档")
        if job["status"] != JOB_SUCCESS:
            raise ValueError("抽取成功后可以查看抽取结果")
        with self.db.connect() as conn:
            result = conn.execute(
                "SELECT payload_json FROM knowledge_extraction_results WHERE job_id = ? AND doc_id = ?",
                (job_id, doc_id),
            ).fetchone()
            if result is not None:
                return {"kind": "snapshot", **self.db.json_loads(result["payload_json"], {})}
            if not conn.execute("SELECT 1 FROM documents WHERE id = ?", (doc_id,)).fetchone():
                raise KeyError("该文档已删除")
            if conn.execute("SELECT 1 FROM knowledge_extraction_results WHERE job_id = ?", (job_id,)).fetchone():
                raise KeyError("该文档在这次批量抽取中没有成功产出")
            return {"kind": "current", **document_extraction_results(self.db, conn, doc_id)}

    def _find_running_job(
        self, doc_ids: list[str], knowledge_template_id: str | None, graph_template_id: str | None,
        pack_id: str | None = None,
        focus_diseases: list[str] | None = None,
        *,
        conn: Connection | None = None,
    ) -> str | None:
        """同批文档+模板+包+聚焦病种的**活**任务复用。

        回归（复查实报）：
        1. 幂等键按集合比较（排序后比对），兼容历史未排序的 doc_ids_json——
           [B,A] 存储的旧任务也要被 [A,B] 的提交命中，否则换序提交会双跑。
        2. 只复用心跳新鲜（90s 内）的任务；重启后残留的 running 任务
           没人驱动，复用它会让前端永远转圈——过期任务交给清扫/重启结算。
        3. pack_id 与 focus_diseases 参与匹配——两个知识包或不同目标病种不得互相复用。
        """
        wanted = sorted(dict.fromkeys(doc_ids or []))
        wanted_focus = sorted(x.lower() for x in normalize_focus_diseases(focus_diseases))
        cutoff = (datetime.utcnow() - timedelta(seconds=90)).isoformat(timespec="seconds") + "Z"
        with (nullcontext(conn) if conn is not None else self.db.connect()) as conn:
            rows = conn.execute(
                "SELECT id, doc_ids_json, focus_diseases_json FROM knowledge_extraction_jobs "
                "WHERE knowledge_template_id IS ? AND graph_template_id IS ? AND pack_id IS ? "
                "AND status IN ('running','parsing','extracting') "
                "AND updated_at >= ?",
                (knowledge_template_id, graph_template_id, pack_id, cutoff),
            ).fetchall()
        for row in rows:
            stored = sorted(set(self.db.json_loads(row["doc_ids_json"], []) or []))
            stored_focus = sorted(
                x.lower()
                for x in normalize_focus_diseases(
                    self.db.json_loads(row["focus_diseases_json"], []) or []
                )
            )
            if stored == wanted and stored_focus == wanted_focus:
                return row["id"]
        return None

    def _set_status(
        self,
        job_id: str,
        status: str,
        message: str,
        progress: int | None = None,
        *,
        result_docs: list[str] | None = None,
        graph_ids: dict[str, tuple[set[str], set[str]]] | None = None,
        include_graph_sources: bool = False,
    ) -> None:
        with self.db.connect() as conn:
            if result_docs is not None:
                batch_edges = set().union(*(ids[1] for ids in (graph_ids or {}).values()))
                conn.execute("DELETE FROM knowledge_extraction_results WHERE job_id = ?", (job_id,))
                for doc_id in result_docs:
                    if conn.execute("SELECT 1 FROM documents WHERE id = ?", (doc_id,)).fetchone():
                        payload = document_extraction_results(
                            self.db, conn, doc_id,
                            graph_ids=(graph_ids or {}).get(doc_id), batch_edges=batch_edges,
                            include_graph_sources=include_graph_sources,
                        )
                        conn.execute(
                            "INSERT INTO knowledge_extraction_results(job_id, doc_id, payload_json) VALUES (?, ?, ?)",
                            (job_id, doc_id, self.db.json_dumps(payload)),
                        )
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
