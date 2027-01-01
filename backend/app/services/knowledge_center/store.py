"""StoreMixin：建表/迁移/模板 CRUD/抽取缓存/文本工具（服务基础设施）。"""

import asyncio
import json
import logging
import re
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

from app.clients.llm_client import LLMClient
from app.core.config import Settings
from app.db.database import Database, utc_now
from app.db.schema import ensure_once
from app.services.knowledge_center.concurrency import AdaptiveGate
from app.services.prompt_service import PromptService
from app.services.sys_config_service import SysConfigService, resolve_config
from app.templating import build_v3_graph_templates
from app.templating.v3_graph_schema import DIFFERENTIAL_RELATION_CODE, make_differential_rel
from app.templating.graph_relation_properties import (
    add_default_relation_properties,
    relation_property_schema,
    relation_template_key,
)

logger = logging.getLogger("zoe-cdss")


class StoreMixin:
    def __init__(
        self,
        db: Database,
        settings: Settings,
        vector_service: Any = None,
        *,
        run_schema: bool = True,
    ):
        self.db = db
        self.settings = settings
        self.vector_service = vector_service
        self.sys_config = SysConfigService(db)
        self.llm = LLMClient(settings, self.sys_config)
        self.prompt_service = PromptService(db)
        self.extract_cache: dict[str, dict[str, Any]] = {}
        # Per-template synonym expansions for evidence retrieval queries
        # (light-model enhancement; empty when disabled/failed).
        self._expansion_cache: dict[str, dict[str, str]] = {}
        # Shared by knowledge + graph calls in this service, preventing their
        # combined concurrency from exceeding the provider limit. Adaptive:
        # shrinks on transient failures, recovers on a stable run.
        self._llm_gate = AdaptiveGate(
            max(1, self._get_config("llm_extract_max_concurrency", 8))
        )
        # 运维脚本只要读库时传 run_schema=False：建表/迁移/清理都会写库，
        # 一个"只打印将要发生什么"的 dry-run 不应该顺带改数据。
        if run_schema:
            self.ensure_tables()

    def _get_config(self, key: str, default: Any = None) -> Any:
        """页面配置优先,其次 env。所有设置页暴露的键都必须经此读取。"""
        return resolve_config(self.settings, getattr(self, "sys_config", None), key, default)

    async def _gather_or_raise(self, coros: list[Any]) -> list[Any]:
        """Gather every coroutine, waiting for all, then raise the first error.

        Plain asyncio.gather raises immediately while the remaining tasks keep
        running in the background; with return_exceptions=True nothing is
        orphaned after this method returns.
        """
        results = await asyncio.gather(*coros, return_exceptions=True)
        for result in results:
            if isinstance(result, BaseException):
                raise result
        return results

    async def _gather_bounded(self, coros: list[Any], limit: int) -> list[Any]:
        """Run coroutines bounded by an asyncio.Semaphore sliding window.

        Avoids static batching barriers where slow calls block independent tasks.
        """
        limit = max(1, int(limit))
        if not coros:
            return []
        semaphore = asyncio.Semaphore(limit)

        async def _run_with_sem(coro: Any) -> Any:
            async with semaphore:
                return await coro

        tasks = [asyncio.create_task(_run_with_sem(coro)) for coro in coros]
        return await asyncio.gather(*tasks, return_exceptions=True)

    def ensure_tables(self) -> None:
        # Services are constructed per request; run the idempotent DDL once per
        # database instead of on every API call.  A versioned migration runner
        # is still the intended long-term replacement.
        ensure_once(self.db.path, "knowledge-center", self._ensure_tables)

    def _ensure_tables(self) -> None:
        with self.db.connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS knowledge_templates (
                    id TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    template_type TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS knowledge_items (
                    id TEXT PRIMARY KEY,
                    doc_id TEXT NOT NULL,
                    title TEXT NOT NULL,
                    knowledge_type TEXT NOT NULL,
                    template_id TEXT,
                    content_json TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'active',
                    quality_score REAL NOT NULL DEFAULT 1.0,
                    quality_flags TEXT NOT NULL DEFAULT '[]',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS knowledge_sections (
                    id TEXT PRIMARY KEY,
                    knowledge_id TEXT NOT NULL,
                    section_id TEXT NOT NULL,
                    label TEXT NOT NULL,
                    content TEXT NOT NULL,
                    sort_no INTEGER NOT NULL,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS kg_node_classes (
                    id TEXT PRIMARY KEY,
                    template_id TEXT,
                    class_code TEXT NOT NULL,
                    class_name TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS kg_relation_templates (
                    id TEXT PRIMARY KEY,
                    template_id TEXT,
                    source_class_code TEXT,
                    target_class_code TEXT,
                    relation_code TEXT NOT NULL,
                    relation_name TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS kg_nodes (
                    id TEXT PRIMARY KEY,
                    doc_id TEXT,
                    label TEXT NOT NULL,
                    name TEXT NOT NULL,
                    code TEXT,
                    properties_json TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'active',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS kg_relationships (
                    id TEXT PRIMARY KEY,
                    doc_id TEXT,
                    start_node_id TEXT NOT NULL,
                    start_node_name TEXT NOT NULL,
                    end_node_id TEXT NOT NULL,
                    end_node_name TEXT NOT NULL,
                    relation_type TEXT NOT NULL,
                    relation_name TEXT NOT NULL,
                    properties_json TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'active',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS knowledge_extraction_jobs (
                    id TEXT PRIMARY KEY,
                    doc_id TEXT NOT NULL,
                    knowledge_template_id TEXT,
                    graph_template_id TEXT,
                    knowledge_type TEXT DEFAULT '9999',
                    status TEXT NOT NULL,
                    message TEXT,
                    progress INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS knowledge_merged_items (
                    id TEXT PRIMARY KEY,
                    merge_group TEXT NOT NULL,
                    merge_key TEXT NOT NULL,
                    title TEXT NOT NULL,
                    content_json TEXT NOT NULL,
                    source_doc_ids_json TEXT NOT NULL,
                    source_count INTEGER NOT NULL DEFAULT 0,
                    conflict_fields_json TEXT NOT NULL DEFAULT '{}',
                    status TEXT NOT NULL DEFAULT 'pending',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    UNIQUE(merge_group, merge_key)
                );

                CREATE TABLE IF NOT EXISTS extraction_cache (
                    cache_key TEXT PRIMARY KEY,
                    result_json TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );

                CREATE INDEX IF NOT EXISTS idx_merged_items_group ON knowledge_merged_items(merge_group, status);
                CREATE INDEX IF NOT EXISTS idx_extraction_cache_created ON extraction_cache(created_at);
                """
            )
            # Ponytail migration: existing kg_nodes / kg_relationships predate the
            # status column. Add it idempotently and backfill legacy rows.
            for table in ("kg_nodes", "kg_relationships"):
                cols = {row["name"] for row in conn.execute(f"PRAGMA table_info({table})").fetchall()}
                if "status" not in cols:
                    conn.execute(f"ALTER TABLE {table} ADD COLUMN status TEXT NOT NULL DEFAULT 'active'")
            for table in ("kg_nodes", "kg_relationships"):
                conn.execute(f"UPDATE {table} SET status='active' WHERE status IS NULL OR status=''")

            # 字典身份列：抽取期 AC 字典匹配写入标准编码，同步期直接消费
            #（不再回查业务库）。dict_code = TableNameEnum 枚举名。
            kg_cols = {row["name"] for row in conn.execute("PRAGMA table_info(kg_nodes)").fetchall()}
            if "dict_code" not in kg_cols:
                conn.execute("ALTER TABLE kg_nodes ADD COLUMN dict_code TEXT NOT NULL DEFAULT ''")
            if "dict_name" not in kg_cols:
                conn.execute("ALTER TABLE kg_nodes ADD COLUMN dict_name TEXT NOT NULL DEFAULT ''")
            if "dict_term_code" not in kg_cols:
                conn.execute("ALTER TABLE kg_nodes ADD COLUMN dict_term_code TEXT NOT NULL DEFAULT ''")
            # 人工合并标记：被并入的节点指向保留节点（不物理删，保溯源）
            if "merged_into" not in kg_cols:
                conn.execute("ALTER TABLE kg_nodes ADD COLUMN merged_into TEXT NOT NULL DEFAULT ''")

            # Review-gate migration: knowledge items and graph nodes gain a
            # review status + quality scoring. Legacy rows stay 'active' so
            # previously approved data keeps working; new extractions land as
            # 'pending' and must pass review before business sync.
            ki_cols = {row["name"] for row in conn.execute("PRAGMA table_info(knowledge_items)").fetchall()}
            if "status" not in ki_cols:
                conn.execute("ALTER TABLE knowledge_items ADD COLUMN status TEXT NOT NULL DEFAULT 'active'")
            if "quality_score" not in ki_cols:
                conn.execute("ALTER TABLE knowledge_items ADD COLUMN quality_score REAL NOT NULL DEFAULT 1.0")
            if "quality_flags" not in ki_cols:
                conn.execute("ALTER TABLE knowledge_items ADD COLUMN quality_flags TEXT NOT NULL DEFAULT '[]'")
            for table in ("kg_nodes", "kg_relationships"):
                cols = {row["name"] for row in conn.execute(f"PRAGMA table_info({table})").fetchall()}
                if "quality_score" not in cols:
                    conn.execute(f"ALTER TABLE {table} ADD COLUMN quality_score REAL NOT NULL DEFAULT 1.0")
                if "quality_flags" not in cols:
                    conn.execute(f"ALTER TABLE {table} ADD COLUMN quality_flags TEXT NOT NULL DEFAULT '[]'")

            # 质量分分项：身份/内容/证据。总分只是这三项的可解释汇总，
            # 前端 Tooltip 与重算脚本都读这里，不再猜公式。
            node_cols = {row["name"] for row in conn.execute("PRAGMA table_info(kg_nodes)").fetchall()}
            if "score_detail_json" not in node_cols:
                conn.execute("ALTER TABLE kg_nodes ADD COLUMN score_detail_json TEXT NOT NULL DEFAULT '{}'")

            # Do NOT auto-activate legacy `pending` knowledge items here.
            # `pending` is the human review queue; the review API flips it to
            # active explicitly.  This used to run on every service
            # construction and silently bypassed the review gate.

            # Graph evidence/provenance migration: nodes & relationships gain
            # evidence + confidence + source section columns (idempotent).
            for table in ("kg_nodes", "kg_relationships"):
                cols = {row["name"] for row in conn.execute(f"PRAGMA table_info({table})").fetchall()}
                if "evidence_json" not in cols:
                    conn.execute(f"ALTER TABLE {table} ADD COLUMN evidence_json TEXT NOT NULL DEFAULT ''")
                if "confidence" not in cols:
                    conn.execute(f"ALTER TABLE {table} ADD COLUMN confidence REAL NOT NULL DEFAULT 0")
                if "source_section" not in cols:
                    conn.execute(f"ALTER TABLE {table} ADD COLUMN source_section TEXT NOT NULL DEFAULT ''")
                if "source_doc_ids_json" not in cols:
                    conn.execute(f"ALTER TABLE {table} ADD COLUMN source_doc_ids_json TEXT NOT NULL DEFAULT '[]'")
                if "source_count" not in cols:
                    conn.execute(f"ALTER TABLE {table} ADD COLUMN source_count INTEGER NOT NULL DEFAULT 1")
            node_cols_after = {row["name"] for row in conn.execute("PRAGMA table_info(kg_nodes)").fetchall()}
            if "conflicts_json" not in node_cols_after:
                conn.execute("ALTER TABLE kg_nodes ADD COLUMN conflicts_json TEXT NOT NULL DEFAULT '{}'")
            if "conflict_resolutions_json" not in node_cols_after:
                conn.execute(
                    "ALTER TABLE kg_nodes ADD COLUMN conflict_resolutions_json TEXT NOT NULL DEFAULT '{}'"
                )

            # 全局唯一图谱 + 文档来源快照表：
            # kg_nodes / kg_relationships 存全局唯一主实体/主边，
            # kg_node_sources / kg_rel_sources 存每篇文档的原始贡献快照；
            # 单篇重抽或删除文档时只更新/删除对应 source 行并重算主表，100% 可逆。
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS kg_node_sources (
                    node_id TEXT NOT NULL,
                    doc_id TEXT NOT NULL,
                    name TEXT NOT NULL DEFAULT '',
                    label TEXT NOT NULL DEFAULT '',
                    code TEXT NOT NULL DEFAULT '',
                    dict_code TEXT NOT NULL DEFAULT '',
                    dict_name TEXT NOT NULL DEFAULT '',
                    dict_term_code TEXT NOT NULL DEFAULT '',
                    properties_json TEXT NOT NULL DEFAULT '{}',
                    evidence_json TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL DEFAULT 'active',
                    quality_score REAL NOT NULL DEFAULT 1.0,
                    quality_flags TEXT NOT NULL DEFAULT '[]',
                    score_detail_json TEXT NOT NULL DEFAULT '{}',
                    confidence REAL NOT NULL DEFAULT 0,
                    source_section TEXT NOT NULL DEFAULT '',
                    doc_year INTEGER NOT NULL DEFAULT 0,
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY (node_id, doc_id)
                );
                CREATE INDEX IF NOT EXISTS idx_kg_node_sources_doc ON kg_node_sources(doc_id);

                CREATE TABLE IF NOT EXISTS kg_rel_sources (
                    rel_id TEXT NOT NULL,
                    doc_id TEXT NOT NULL,
                    relation_name TEXT NOT NULL DEFAULT '',
                    properties_json TEXT NOT NULL DEFAULT '{}',
                    evidence_json TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL DEFAULT 'active',
                    quality_score REAL NOT NULL DEFAULT 1.0,
                    quality_flags TEXT NOT NULL DEFAULT '[]',
                    confidence REAL NOT NULL DEFAULT 0,
                    source_section TEXT NOT NULL DEFAULT '',
                    doc_year INTEGER NOT NULL DEFAULT 0,
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY (rel_id, doc_id)
                );
                CREATE INDEX IF NOT EXISTS idx_kg_rel_sources_doc ON kg_rel_sources(doc_id);
                CREATE TRIGGER IF NOT EXISTS rel_review_downgrade
                AFTER UPDATE OF status ON kg_relationships
                WHEN NEW.status='pending' AND OLD.status='active'
                BEGIN
                    UPDATE kg_rel_sources SET status='pending',updated_at=NEW.updated_at
                    WHERE rel_id=NEW.id AND doc_id=NEW.doc_id AND status='active';
                END;
                UPDATE kg_rel_sources SET status='pending' WHERE status='active' AND EXISTS (
                    SELECT 1 FROM kg_relationships r WHERE r.id=kg_rel_sources.rel_id
                    AND r.doc_id=kg_rel_sources.doc_id AND r.status='pending'
                    AND r.start_node_name IN ('肥厚型心肌病','肥厚性心肌病')
                );
                """
            )

            # One-time quarantine of legacy script decisions with a synthetic reviewer.
            if not conn.execute("SELECT 1 FROM sqlite_master WHERE name='hcm_review_quarantine'").fetchone():
                conn.execute("CREATE TABLE hcm_review_quarantine AS SELECT * FROM kg_relationships WHERE status='active' AND evidence_json LIKE '%cardiology_specialist_4d_upgrade%'")
                conn.execute("UPDATE kg_relationships SET status='pending' WHERE id IN (SELECT id FROM hcm_review_quarantine)")

            # AI 预审列：graph_persist 重抽时会重置这些列（陈旧建议作废），
            # 因此不能等 AiReviewService 首次构造才迁移——纯抽取部署也会
            # 触碰这些列。与 ai_review_service._ensure_ai_columns 同构幂等。
            for table in ("kg_nodes", "kg_relationships"):
                cols = {row["name"] for row in conn.execute(f"PRAGMA table_info({table})").fetchall()}
                for col, ddl in (
                    ("ai_verdict", "TEXT"),
                    ("ai_reason", "TEXT"),
                    ("ai_confidence", "REAL"),
                    ("ai_reviewed_at", "TEXT"),
                    ("reviewed_by", "TEXT"),
                ):
                    if col not in cols:
                        conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} {ddl}")

            # Extraction job stats (per-status node/relation counts).
            job_cols_stats = {row["name"] for row in conn.execute("PRAGMA table_info(knowledge_extraction_jobs)").fetchall()}
            if "stats_json" not in job_cols_stats:
                conn.execute("ALTER TABLE knowledge_extraction_jobs ADD COLUMN stats_json TEXT NOT NULL DEFAULT ''")

            # knowledge_extraction_jobs may predate knowledge_type (background
            # task orchestration); add it idempotently.
            job_cols = {row["name"] for row in conn.execute("PRAGMA table_info(knowledge_extraction_jobs)").fetchall()}
            if "knowledge_type" not in job_cols:
                conn.execute("ALTER TABLE knowledge_extraction_jobs ADD COLUMN knowledge_type TEXT DEFAULT '9999'")
            self._seed_default_templates(conn)
            self._migrate_graph_template_scoring(conn)
            # Hot lookup paths for document-scoped queries and the merge layer.
            conn.execute("CREATE INDEX IF NOT EXISTS idx_knowledge_items_doc ON knowledge_items(doc_id)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_knowledge_items_template ON knowledge_items(template_id, knowledge_type)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_knowledge_sections_kid ON knowledge_sections(knowledge_id)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_kg_nodes_doc_status ON kg_nodes(doc_id, status)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_kg_relationships_doc_status ON kg_relationships(doc_id, status)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_extraction_jobs_status ON knowledge_extraction_jobs(status, updated_at)")
            # 实例主列表的分页过滤与排序（status 视图 + 标签筛选 + 质量分排序）
            conn.execute("CREATE INDEX IF NOT EXISTS idx_kg_nodes_status_label ON kg_nodes(status, label)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_kg_nodes_status_score ON kg_nodes(status, quality_score)")
            # 不随文档删除的残留：无主章节 + 过期抽取缓存（删除链路已就地清理，
            # 这里兜住历史数据和异常中断留下的记录，幂等）。
            self._purge_orphan_rows(conn)

    # 抽取缓存保留天数：键是 `<kind>:<doc_id>:<模板>:<模型>:<内容哈希>`，
    # 删文档后永不命中，只增不删会无限膨胀。
    EXTRACTION_CACHE_TTL_DAYS = 30

    def _purge_orphan_rows(self, conn: Any) -> dict[str, int]:
        """清理无主章节、无主任务记录与过期抽取缓存（启动时跑一次，幂等）。

        删除链路已经就地清理一遍，这里兜住历史版本留下的残留和异常中断。
        """
        orphan_sections = conn.execute(
            "DELETE FROM knowledge_sections WHERE knowledge_id NOT IN "
            "(SELECT id FROM knowledge_items)"
        ).rowcount or 0

        # 无主任务记录：它引用的文档全都已不存在。客户环境可关掉（只打日志），
        # 避免升级后突然发现历史任务记录被清空。
        job_cols = {r["name"] for r in conn.execute(
            "PRAGMA table_info(knowledge_extraction_jobs)").fetchall()}
        doc_ref = (
            "NOT EXISTS (SELECT 1 FROM documents d "
            "WHERE instr(COALESCE(j.doc_ids_json, ''), '\"' || d.id || '\"') > 0)"
            if "doc_ids_json" in job_cols
            else "1"
        )
        orphan_job_sql = (
            "FROM knowledge_extraction_jobs j"
            "  WHERE NOT EXISTS (SELECT 1 FROM documents d WHERE d.id = j.doc_id)"
            f"  AND {doc_ref}"
        )
        orphan_jobs = 0
        if bool(self._get_config("graph_purge_orphan_jobs", True)):
            orphan_jobs = conn.execute(
                "DELETE FROM knowledge_extraction_jobs WHERE id IN ("
                f"  SELECT j.id {orphan_job_sql}"
                ")"
            ).rowcount or 0
        else:
            orphan_jobs = conn.execute(
                f"SELECT COUNT(*) {orphan_job_sql}"
            ).fetchone()[0]
            if orphan_jobs:
                logger.warning(
                    "orphan extraction jobs found but purge disabled "
                    "(graph_purge_orphan_jobs=false): %d", orphan_jobs,
                )
                orphan_jobs = 0

        cutoff = (
            datetime.now(timezone.utc) - timedelta(days=int(self.EXTRACTION_CACHE_TTL_DAYS))
        ).strftime("%Y-%m-%dT%H:%M:%SZ")
        expired_cache = conn.execute(
            "DELETE FROM extraction_cache WHERE created_at < ?", (cutoff,)
        ).rowcount or 0
        if orphan_sections or orphan_jobs or expired_cache:
            logger.info(
                "purged orphan rows: sections=%d jobs=%d expired_cache=%d (cache cutoff %s)",
                orphan_sections, orphan_jobs, expired_cache, cutoff,
            )
        return {
            "orphan_sections": orphan_sections,
            "orphan_jobs": orphan_jobs,
            "expired_cache": expired_cache,
        }

    def _seed_default_templates(self, conn: Any) -> None:
        count = conn.execute("SELECT COUNT(*) FROM knowledge_templates").fetchone()[0]
        if count > 0:
            return

        now = utc_now()
        preset_knowledge = {
            "tpl_disease": {
                "name": "疾病知识模板",
                "template_type": "knowledge",
                "payload": {
                    "comment": "疾病知识",
                    "properties": [
                        {"id": "alias", "label": "别名"},
                        {"id": "engName", "label": "英文名"},
                        {"id": "commonPathogeny", "label": "常见病因"},
                        {"id": "commonSymptom", "label": "常见症状"},
                        {"id": "frequentCrowd", "label": "多发群体"},
                        {"id": "diseasePosition", "label": "常见发病部位"},
                        {"id": "heredity", "label": "是否遗传"},
                        {"id": "contagion", "label": "是否传染"},
                        {"id": "spreadChannel", "label": "传播途径"},
                    ],
                    "catalog": [
                        {"id": "summary", "label": "概述"},
                        {"id": "pathogeny", "label": "病因"},
                        {"id": "clinicalFeatures", "label": "临床表现"},
                        {"id": "symptom", "label": "症状"},
                        {"id": "examine", "label": "检查"},
                        {"id": "diagnostic", "label": "诊断"},
                        {"id": "diagnosticIdentify", "label": "鉴别诊断"},
                        {"id": "treatment", "label": "治疗"},
                        {"id": "concurrentDisease", "label": "并发疾病"},
                        {"id": "prevention", "label": "预防"},
                        {"id": "prognosis", "label": "预后"},
                    ],
                },
            },
            "tpl_drug": {
                "name": "药品说明书模板",
                "template_type": "knowledge",
                "payload": {
                    "comment": "药品说明书",
                    "properties": [
                        {"id": "genericName", "label": "通用名"},
                        {"id": "productName", "label": "商品名"},
                        {"id": "engName", "label": "英文名"},
                        {"id": "otcFlag", "label": "是否OTC"},
                        {"id": "bestBeforeDate", "label": "有效期"},
                    ],
                    "catalog": [
                        {"id": "summary", "label": "概述", "required": True},
                        {"id": "mainIngredients", "label": "成份"},
                        {"id": "indications", "label": "适应症", "required": True},
                        {"id": "usageDosage", "label": "用法用量"},
                        {"id": "contraindication", "label": "禁忌", "required": True},
                        {"id": "untowardEffect", "label": "不良反应"},
                        {"id": "mattersNeedAttention", "label": "注意事项", "required": True},
                        {"id": "drugInteraction", "label": "药物相互作用"},
                        {"id": "pregnantUseDrug", "label": "孕妇及哺乳期妇女用药"},
                        {"id": "childrenUseDrug", "label": "儿童用药"},
                        {"id": "oldManUseDrug", "label": "老人用药"},
                        {"id": "drugPharmacology", "label": "药理作用"},
                        {"id": "storage", "label": "贮藏"},
                        {"id": "manufacturer", "label": "生产企业"},
                    ],
                },
            },
            "tpl_symptom": {
                "name": "症状知识模板",
                "template_type": "knowledge",
                "payload": {
                    "comment": "症状知识",
                    "properties": [],
                    "catalog": [
                        {"id": "summary", "label": "概述"},
                        {"id": "pathogeny", "label": "病因"},
                        {"id": "clinicalFeatures", "label": "临床表现"},
                        {"id": "examine", "label": "检查"},
                        {"id": "diagnosticIdentify", "label": "鉴别诊断"},
                        {"id": "mitigationMethods", "label": "缓解方法"},
                        {"id": "commonDisease", "label": "常见疾病"},
                        {"id": "symptomaticDrugs", "label": "对症药品"},
                    ],
                },
            },
            "tpl_treatment": {
                "name": "治疗/处置知识模板",
                "template_type": "knowledge",
                "payload": {
                    "comment": "治疗知识",
                    "properties": [],
                    "catalog": [
                        {"id": "objective", "label": "目的"},
                        {"id": "preparationOfMaterials", "label": "用物准备"},
                        {"id": "operatingProcedures", "label": "操作程序"},
                        {"id": "mattersNeedAttention", "label": "注意事项"},
                    ],
                },
            },
            "tpl_surgery": {
                "name": "手术知识模板",
                "template_type": "knowledge",
                "payload": {
                    "comment": "手术知识",
                    "properties": [],
                    "catalog": [
                        {"id": "summary", "label": "概述"},
                        {"id": "indications", "label": "适应症"},
                        {"id": "contraindication", "label": "禁忌症"},
                        {"id": "preoperativePre", "label": "术前准备"},
                        {"id": "anaesthesiaWay", "label": "麻醉方式"},
                        {"id": "operativeSteps", "label": "手术步骤"},
                        {"id": "afterOpeCare", "label": "术后护理"},
                        {"id": "complication", "label": "并发症"},
                    ],
                },
            },
            "tpl_lab_test": {
                "name": "检验说明书模板",
                "template_type": "knowledge",
                "payload": {
                    "comment": "检验说明书",
                    "properties": [
                        {"id": "engName", "label": "英文缩写"},
                        {"id": "sexLimit", "label": "性别限制"},
                        {"id": "resultClass", "label": "结果类型"},
                    ],
                    "catalog": [
                        {"id": "summary", "label": "概述", "required": True},
                        {"id": "sampleGather", "label": "标本采集", "required": True},
                        {"id": "referenceScope", "label": "参考范围"},
                        {"id": "clinicalMean", "label": "临床意义"},
                        {"id": "mattersNeedAttention", "label": "注意事项"},
                    ],
                },
            },
            "tpl_general": {
                "name": "通用知识模板",
                "template_type": "knowledge",
                "payload": {
                    "comment": "通用知识模板",
                    "properties": [
                        {"id": "guideType", "label": "分类"},
                        {"id": "guideAuthor", "label": "作者"},
                        {"id": "publishTime", "label": "发布时间"},
                    ],
                    "catalog": [
                        {"id": "abstract", "label": "摘要"},
                        {"id": "summary", "label": "概述"},
                        {"id": "mainBody", "label": "正文"},
                        {"id": "references", "label": "参考文献"},
                    ],
                },
            },
        }

        for tpl_id, item in preset_knowledge.items():
            conn.execute(
                "INSERT INTO knowledge_templates(id, name, template_type, payload_json, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (tpl_id, item["name"], item["template_type"], json.dumps(item["payload"], ensure_ascii=False), now, now),
            )

        v3_graph_templates = build_v3_graph_templates()
        for item in v3_graph_templates:
            tpl_id = item["id"]
            name = item["name"]
            payload = {
                "node_classes": item["node_classes"],
                "relation_templates": item["relation_templates"],
            }
            conn.execute(
                "INSERT INTO knowledge_templates(id, name, template_type, payload_json, created_at, updated_at) "
                "VALUES (?, ?, 'graph', ?, ?, ?)",
                (tpl_id, name, json.dumps(payload, ensure_ascii=False), now, now),
            )
            node_classes = item["node_classes"]
            relation_templates = item["relation_templates"]
            for nc in node_classes:
                conn.execute(
                    "INSERT INTO kg_node_classes(id, template_id, class_code, class_name, payload_json, created_at) "
                    "VALUES (?, ?, ?, ?, ?, ?)",
                    (f"nc_{uuid.uuid4().hex[:12]}", tpl_id, nc["classCode"], nc["className"], json.dumps(nc, ensure_ascii=False), now),
                )
            for rt in relation_templates:
                conn.execute(
                    "INSERT INTO kg_relation_templates(id, template_id, source_class_code, target_class_code, relation_code, relation_name, payload_json, created_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (f"rt_{uuid.uuid4().hex[:12]}", tpl_id, rt["sourceClassCode"], rt["targetClassCode"], rt["relationCode"], rt["relationName"], json.dumps(rt, ensure_ascii=False), now),
                )

    def _migrate_graph_template_scoring(self, conn: Any) -> None:
        """历史图谱模板治理（幂等，只在内容变化时写库）。

        1. 把真实指南里可选、抽取几乎不产出的属性标 `required=False`，
           避免内容维度整类统一扣分；
        2. 清掉 `ddd` 占位类及引用它的关系。根类现在按模板关系推导
           （`_graph_root_classes`），历史 `Drug -> ddd` 这类脏关系会把
           Drug 误推导成根类，所以脏关系必须先清掉。模板清空后直接删模板。
        """
        for row in conn.execute(
            "SELECT id, payload_json FROM knowledge_templates WHERE template_type = 'graph'"
        ).fetchall():
            payload = json.loads(row["payload_json"] or "{}")
            if not isinstance(payload, dict):
                continue
            node_classes = payload.get("node_classes") or payload.get("nodeClasses") or []
            relation_templates = (
                payload.get("relation_templates") or payload.get("relationTemplates") or []
            )
            changed = False

            kept_classes = []
            for nc in node_classes:
                code = str(nc.get("classCode") or nc.get("code") or "")
                if code == "ddd":
                    changed = True
                    continue
                for prop in nc.get("properties") or []:
                    pcode = str(prop.get("code") or prop.get("id") or "")
                    if (
                        pcode in self.GRAPH_OPTIONAL_PROP_CODES
                        and prop.get("required") is not False
                    ):
                        prop["required"] = False
                        changed = True
                kept_classes.append(nc)

            kept_relations = []
            for rt in relation_templates:
                source = str(rt.get("sourceClassCode") or rt.get("source_class_code") or "")
                target = str(rt.get("targetClassCode") or rt.get("target_class_code") or "")
                if "ddd" in (source, target):
                    changed = True
                    continue
                if add_default_relation_properties(rt):
                    changed = True
                    conn.execute(
                        "UPDATE kg_relation_templates SET payload_json = ? WHERE template_id = ? "
                        "AND relation_code = ? AND source_class_code = ? AND target_class_code = ?",
                        (self.db.json_dumps(rt), row["id"], *relation_template_key(rt)),
                    )
                kept_relations.append(rt)

            if not kept_classes:
                conn.execute("DELETE FROM knowledge_templates WHERE id = ?", (row["id"],))
                conn.execute("DELETE FROM kg_node_classes WHERE template_id = ?", (row["id"],))
                conn.execute("DELETE FROM kg_relation_templates WHERE template_id = ?", (row["id"],))
                continue

            has_disease_class = any(
                str(nc.get("classCode") or nc.get("code") or nc.get("label") or "").strip() == "Disease"
                for nc in kept_classes
            )
            has_differential_rel = any(
                relation_template_key(rt) == (DIFFERENTIAL_RELATION_CODE, "Disease", "Disease")
                for rt in kept_relations
            )
            if has_disease_class and not has_differential_rel and (
                row["id"] == "tpl_biz_Disease" or len(kept_relations) > 0
            ):
                diff_rel = make_differential_rel(order=len(kept_relations) + 1)
                kept_relations.append(diff_rel)
                changed = True
                exists_rt = conn.execute(
                    "SELECT 1 FROM kg_relation_templates WHERE template_id = ? "
                    "AND relation_code = ? AND source_class_code = ? AND target_class_code = ?",
                    (row["id"], DIFFERENTIAL_RELATION_CODE, "Disease", "Disease"),
                ).fetchone()
                if not exists_rt:
                    conn.execute(
                        "INSERT INTO kg_relation_templates(id, template_id, source_class_code, "
                        "target_class_code, relation_code, relation_name, payload_json, created_at) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                        (
                            f"rt_{uuid.uuid4().hex[:12]}",
                            row["id"],
                            "Disease",
                            "Disease",
                            DIFFERENTIAL_RELATION_CODE,
                            "鉴别诊断",
                            self.db.json_dumps(diff_rel),
                            utc_now(),
                        ),
                    )

            if changed:
                payload["node_classes"] = kept_classes
                payload["relation_templates"] = kept_relations
                # 归一化后丢掉驼峰旧键，避免读取方看到两份不一致的定义
                payload.pop("nodeClasses", None)
                payload.pop("relationTemplates", None)
                conn.execute(
                    "UPDATE knowledge_templates SET payload_json = ?, updated_at = ? WHERE id = ?",
                    (self.db.json_dumps(payload), utc_now(), row["id"]),
                )
                # 冗余模板表同步清理 ddd 行（只写不读，留着会误导排查）
                conn.execute(
                    "DELETE FROM kg_node_classes WHERE template_id = ? AND class_code = 'ddd'",
                    (row["id"],),
                )
                conn.execute(
                    "DELETE FROM kg_relation_templates WHERE template_id = ? "
                    "AND (source_class_code = 'ddd' OR target_class_code = 'ddd')",
                    (row["id"],),
                )
    # ── template CRUD ──

    @staticmethod
    def _normalize_graph_payload(payload: dict[str, Any]) -> dict[str, Any]:
        """规范化图谱模板载荷，消除属性/关系中历史遗留的双键分裂（id/code、label/name、type/field_type）。"""
        if not isinstance(payload, dict):
            return payload
        normalized = dict(payload)
        raw_classes = normalized.get("node_classes") or normalized.get("nodeClasses")
        if isinstance(raw_classes, list):
            clean_classes: list[dict[str, Any]] = []
            for nc in raw_classes:
                if not isinstance(nc, dict):
                    continue
                item = dict(nc)
                class_code = str(item.get("classCode") or item.get("class_code") or item.get("code") or "").strip()
                class_name = str(item.get("className") or item.get("class_name") or item.get("name") or class_code).strip()
                if class_code:
                    item["classCode"] = class_code
                if class_name:
                    item["className"] = class_name
                if isinstance(item.get("properties"), list):
                    clean_props: list[dict[str, Any]] = []
                    for prop in item["properties"]:
                        if not isinstance(prop, dict):
                            continue
                        p = dict(prop)
                        p_code = str(p.get("code") or p.get("id") or "").strip()
                        p_name = str(p.get("label") or p.get("name") or p_code).strip()
                        p_type = str(p.get("type") or p.get("field_type") or "string").strip() or "string"
                        if p_code:
                            p["id"] = p_code
                            p["code"] = p_code
                        if p_name:
                            p["label"] = p_name
                            p["name"] = p_name
                        p["type"] = p_type
                        p["field_type"] = p_type
                        clean_props.append(p)
                    item["properties"] = clean_props
                clean_classes.append(item)
            normalized["node_classes"] = clean_classes
            normalized.pop("nodeClasses", None)

        raw_rels = normalized.get("relation_templates") or normalized.get("relationTemplates")
        if isinstance(raw_rels, list):
            clean_rels: list[dict[str, Any]] = []
            for rt in raw_rels:
                if not isinstance(rt, dict):
                    continue
                r = dict(rt)
                r_code = str(r.get("relationCode") or r.get("relation_code") or r.get("code") or "").strip()
                r_name = str(r.get("relationName") or r.get("relation_name") or r.get("name") or r_code).strip()
                src = str(r.get("sourceClassCode") or r.get("source_class_code") or "").strip()
                tgt = str(r.get("targetClassCode") or r.get("target_class_code") or "").strip()
                if r_code:
                    r["relationCode"] = r_code
                    r.pop("relation_code", None)
                if r_name:
                    r["relationName"] = r_name
                    r.pop("relation_name", None)
                if src:
                    r["sourceClassCode"] = src
                    r.pop("source_class_code", None)
                if tgt:
                    r["targetClassCode"] = tgt
                    r.pop("target_class_code", None)
                clean_rels.append(r)
            normalized["relation_templates"] = clean_rels
            normalized.pop("relationTemplates", None)
        return normalized

    def save_template(self, name: str, template_type: str, payload: dict[str, Any]) -> dict[str, Any]:
        if template_type not in {"knowledge", "graph"}:
            raise ValueError("template_type must be knowledge or graph")
        if template_type == "graph":
            payload = self._normalize_graph_payload(payload)
            self._validate_graph_template_closure(payload)
        template_id = f"tpl_{uuid.uuid4().hex[:12]}"
        now = utc_now()
        with self.db.connect() as conn:
            conn.execute(
                "INSERT INTO knowledge_templates(id, name, template_type, payload_json, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (template_id, name, template_type, self.db.json_dumps(payload), now, now),
            )
            if template_type == "graph":
                self._store_graph_template(template_id, payload, conn=conn)
        return self.get_template(template_id)

    def list_templates(self, template_type: str | None = None) -> list[dict[str, Any]]:
        sql = "SELECT * FROM knowledge_templates"
        args: tuple[Any, ...] = ()
        if template_type:
            sql += " WHERE template_type = ?"
            args = (template_type,)
        sql += " ORDER BY created_at DESC"
        with self.db.connect() as conn:
            rows = conn.execute(sql, args).fetchall()
        return [self._map_template(dict(row)) for row in rows]

    def get_template(self, template_id: str) -> dict[str, Any]:
        with self.db.connect() as conn:
            row = conn.execute("SELECT * FROM knowledge_templates WHERE id = ?", (template_id,)).fetchone()
        if not row:
            raise KeyError(f"Template not found: {template_id}")
        return self._map_template(dict(row))

    def update_template(self, template_id: str, name: str, payload: dict[str, Any]) -> dict[str, Any]:
        existing = self.get_template(template_id)
        if existing["template_type"] == "graph":
            payload = self._normalize_graph_payload(payload)
            self._validate_graph_template_closure(payload)
        now = utc_now()
        with self.db.connect() as conn:
            conn.execute(
                "UPDATE knowledge_templates SET name = ?, payload_json = ?, updated_at = ? WHERE id = ?",
                (name, self.db.json_dumps(payload), now, template_id),
            )
            if existing["template_type"] == "graph":
                self._store_graph_template(template_id, payload, conn=conn)
        return self.get_template(template_id)

    def delete_template(self, template_id: str) -> None:
        with self.db.connect() as conn:
            # 回归背景：模板删除后若 graph_template_groups.default_template_id
            # 仍指向它，抽取入口按包取默认模板会 404——删模板前先清引用。
            # 回归（复查实报）：全新库上 graph_template_groups 尚未建表
            # （它由 GraphTemplateGroupService 按需创建），UPDATE 直接报
            # "no such table"——先探测存在性。
            has_groups = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='graph_template_groups'"
            ).fetchone()
            if has_groups:
                conn.execute(
                    "UPDATE graph_template_groups SET default_template_id = NULL "
                    "WHERE default_template_id = ?",
                    (template_id,),
                )
            conn.execute("DELETE FROM knowledge_templates WHERE id = ?", (template_id,))
            conn.execute("DELETE FROM kg_node_classes WHERE template_id = ?", (template_id,))
            conn.execute("DELETE FROM kg_relation_templates WHERE template_id = ?", (template_id,))

    def _validate_graph_template_closure(self, payload: dict[str, Any]) -> None:
        """Reject graph templates whose relations reference unknown classes.

        模板族是"一类一模板"（Disease 模板只声明 Disease，关系指向
        Symptom/Drug 等兄弟模板里的类）——合法引用的宇宙是**全库模板声明过
        的类**，不是本模板内部。本模板声明的类天然合法；跨模板引用必须能在
        其他模板里找到定义（防手滑写错类名导致关系结构上永远无法填充）。
        """
        node_classes = payload.get("node_classes") or payload.get("nodeClasses") or []
        relation_templates = payload.get("relation_templates") or payload.get("relationTemplates") or []
        declared = set()
        violations: list[str] = []
        # 回归背景：节点属性编码此前零校验，重复/非法/保留字编码会一路
        # 存进模板并在抽取期产生脏属性——参照关系属性做同口径校验。
        seen_node_props: set[tuple[str, str]] = set()
        node_reserved = {"source", "evidence", "mention", "quote"}
        for nc in node_classes:
            code = str(nc.get("classCode") or nc.get("code") or nc.get("label") or "").strip()
            if code:
                declared.add(code)
            for prop in nc.get("properties") or []:
                if not isinstance(prop, dict):
                    continue
                prop_code = str(prop.get("code") or prop.get("id") or "").strip()
                if not prop_code:
                    continue
                cls = code or "?"
                if prop_code in node_reserved:
                    violations.append(f"节点类型 {cls} 的属性编码 {prop_code} 为系统保留字段")
                elif not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", prop_code):
                    violations.append(f"节点类型 {cls} 的属性编码 {prop_code} 不符合 [A-Za-z_][A-Za-z0-9_]* 规范")
                elif (cls, prop_code) in seen_node_props:
                    violations.append(f"节点类型 {cls} 的属性编码重复：{prop_code}")
                seen_node_props.add((cls, prop_code))
        if relation_templates:
            declared |= set(self._graph_class_catalog().keys())
        for rt in relation_templates:
            relation_property_schema(rt)
            rel_code = str(rt.get("relationCode") or rt.get("code") or "").strip()
            source = str(rt.get("sourceClassCode") or rt.get("source_class_code") or "").strip()
            target = str(rt.get("targetClassCode") or rt.get("target_class_code") or "").strip()
            if source and source not in declared:
                violations.append(f"关系 {rel_code} 的源类型 {source} 未在任何图谱模板中声明")
            if target and target not in declared:
                violations.append(f"关系 {rel_code} 的目标类型 {target} 未在任何图谱模板中声明")
        if violations:
            raise ValueError(
                "图谱模板类型闭包校验失败（关系引用了未声明的节点类型）：\n- "
                + "\n- ".join(violations[:10])
                + (f"\n…共 {len(violations)} 处" if len(violations) > 10 else "")
            )
    def _store_graph_template(self, template_id: str, payload: dict[str, Any], conn: Any | None = None) -> None:
        now = utc_now()
        node_classes = payload.get("node_classes") or payload.get("nodeClasses") or []
        relation_templates = payload.get("relation_templates") or payload.get("relationTemplates") or []

        def _write(active_conn: Any) -> None:
            active_conn.execute("DELETE FROM kg_node_classes WHERE template_id = ?", (template_id,))
            active_conn.execute("DELETE FROM kg_relation_templates WHERE template_id = ?", (template_id,))
            for item in node_classes:
                class_code = item.get("classCode") or item.get("class_code") or item.get("code") or item.get("label") or ""
                class_name = item.get("className") or item.get("class_name") or item.get("name") or class_code
                active_conn.execute(
                    "INSERT INTO kg_node_classes(id, template_id, class_code, class_name, payload_json, created_at) "
                    "VALUES (?, ?, ?, ?, ?, ?)",
                    (f"node_class_{uuid.uuid4().hex[:12]}", template_id, class_code, class_name, self.db.json_dumps(item), now),
                )
            for item in relation_templates:
                relation_code = item.get("relationCode") or item.get("relation_code") or item.get("code") or item.get("type") or ""
                relation_name = item.get("relationName") or item.get("relation_name") or item.get("name") or relation_code
                active_conn.execute(
                    "INSERT INTO kg_relation_templates(id, template_id, source_class_code, target_class_code, relation_code, relation_name, payload_json, created_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (f"rel_tpl_{uuid.uuid4().hex[:12]}", template_id,
                     item.get("sourceClassCode") or item.get("source_class_code") or "",
                     item.get("targetClassCode") or item.get("target_class_code") or "",
                     relation_code, relation_name, self.db.json_dumps(item), now),
                )

        if conn is not None:
            _write(conn)
            return
        with self.db.connect() as own_conn:
            _write(own_conn)
    # ── internal helpers ──

    def _document_text(self, doc_id: str) -> tuple[str, str]:
        with self.db.connect() as conn:
            doc = conn.execute("SELECT * FROM documents WHERE id = ?", (doc_id,)).fetchone()
            rows = conn.execute(
                "SELECT content, chunk_index, metadata_json FROM extraction_chunks WHERE doc_id = ?",
                (doc_id,),
            ).fetchall()
        if not doc:
            raise KeyError(f"Document not found: {doc_id}")
        # Tables first, then text; within each, preserve chunk_index order.
        # Chunks carry a section_title; rebuild the document with those as
        # markdown headings so the LLM sees structure (A2), not a flat blob.
        typed: list[tuple[int, int, str, str]] = []
        for r in rows:
            meta = self.db.json_loads(r["metadata_json"], {})
            priority = 0 if meta.get("content_type") == "table" else 1
            section = "" if meta.get("matched_source_page") else meta.get("section_title") or ""
            typed.append((priority, r["chunk_index"], r["content"], section))
        typed.sort(key=lambda x: (x[0], x[1]))

        parts: list[str] = []
        current_title: str | None = None
        buffer: list[str] = []
        for _, _, content, section_title in typed:
            if section_title != current_title:
                if buffer:
                    parts.append("\n\n".join(buffer))
                    buffer = []
                current_title = section_title
                if section_title:
                    parts.append(f"## {section_title}")
            buffer.append(content)
        if buffer:
            parts.append("\n\n".join(buffer))
        text = "\n\n".join(parts)
        if not text.strip():
            raise ValueError("Document has no parsed chunks")
        return text, doc["title"]
    def _cache_key(self, kind: str, doc_id: str, template_id: str, model: str, content_hash: str) -> str:
        return f"{kind}:{doc_id}:{template_id}:{model}:{content_hash}"

    def _cache_get(self, key: str) -> dict[str, Any] | None:
        val = self.extract_cache.get(key)
        if val is not None:
            # move to end (MRU)
            del self.extract_cache[key]
            self.extract_cache[key] = val
            return val
        try:
            with self.db.connect() as conn:
                row = conn.execute(
                    "SELECT result_json FROM extraction_cache WHERE cache_key = ?", (key,)
                ).fetchone()
                if row:
                    data = self.db.json_loads(row["result_json"])
                    if isinstance(data, dict):
                        self.extract_cache[key] = data
                        return data
        except Exception:
            pass
        return None

    def _cache_put(self, key: str, val: dict[str, Any]) -> None:
        cap = self.settings.llm_extract_cache_size
        if cap > 0:
            if key in self.extract_cache:
                del self.extract_cache[key]
            elif len(self.extract_cache) >= cap:
                self.extract_cache.pop(next(iter(self.extract_cache)))
            self.extract_cache[key] = val
        try:
            with self.db.connect() as conn:
                conn.execute(
                    "INSERT OR REPLACE INTO extraction_cache(cache_key, result_json, created_at) "
                    "VALUES (?, ?, ?)",
                    (key, self.db.json_dumps(val), utc_now()),
                )
        except Exception:
            pass

    def _split_text(self, text: str) -> list[str]:
        """Split a long document into overlapping segments for map-reduce (A4)."""
        limit = self._get_config("llm_max_input_chars", 15000)
        if len(text) <= limit:
            return [text]
        overlap = self._get_config("llm_extract_overlap", 2000)
        segments = []
        start = 0
        while start < len(text):
            end = min(start + limit, len(text))
            segments.append(text[start:end])
            if end >= len(text):
                break
            start = max(end - overlap, start + 1)
        return segments

    def _split_by_sections(self, text: str, limit: int | None = None) -> list[str]:
        """Split by markdown headings (## ...), merging small chapters so each
        segment stays under the per-call character budget. Chapters are kept
        whole whenever possible — cutting at heading boundaries preserves the
        semantic unit the template catalog maps to."""
        limit = limit if limit else self._get_config("llm_max_input_chars", 15000)
        if len(text) <= limit:
            return [text]
        parts = re.split(r"(?=^##\s)", text, flags=re.MULTILINE)
        segments: list[str] = []
        current = ""
        for part in parts:
            if not part.strip():
                continue
            if len(current) + len(part) <= limit:
                current += part
                continue
            if current:
                segments.append(current)
            current = part
            # A single oversized chapter is hard-split by window (rare).
            while len(current) > limit:
                segments.append(current[:limit])
                current = current[limit:]
        if current:
            segments.append(current)
        return segments or [text]
    @staticmethod
    def _map_template(row: dict[str, Any]) -> dict[str, Any]:
        row["payload"] = Database.json_loads(row.pop("payload_json"), {})
        return row

    @staticmethod
    def _pick_knowledge_spec(payload: dict[str, Any], knowledge_type: str) -> dict[str, Any]:
        default = {"comment": "General Knowledge", "properties": [], "catalog": [{"id": "summary", "label": "summary"}], "content": {}}
        if knowledge_type in payload and isinstance(payload[knowledge_type], dict):
            return payload[knowledge_type]
        # User's template format: {comment, properties:[...], catalog:[...], content:{...}}
        # at top level. Return the payload itself only when it carries a
        # non-empty template (otherwise we'd lose the catalog fallback).
        if isinstance(payload.get("properties"), list) and payload["properties"]:
            return payload
        if isinstance(payload.get("catalog"), list) and payload["catalog"]:
            return payload
        # Legacy format: each value is a knowledge-type dict.
        for value in payload.values():
            if isinstance(value, dict):
                return value
        return default
