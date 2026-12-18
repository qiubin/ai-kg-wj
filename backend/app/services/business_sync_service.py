"""Business-library sync service (业务库同步).

Pushes locally generated artefacts into the CDSS business Oracle database:

- 需求2 知识数据同步: knowledge_items -> zycdss.k_knowledge
  CONTENT 存放模板渲染数据 {"properties": [...], "catalog": [...], "content": {...}}，
  与业务库现有行结构保持一致。
- 需求3 图谱数据同步: kg_nodes / kg_relationships
  -> zycdss.neo4j_node / zycdss.neo4j_relationship (图谱节点实例)

Conventions (verified against the live business DB):
- k_knowledge.ID        32 位 UUID hex（大写）；
  TYPE/CHILD_TYPE/KNOWLEDGE_CLASS 按本地 knowledge_type 映射（见 KNOWLEDGE_TYPE_MAP）；
  KNOWLEDGE_TYPE 恒为 '15'；VERSION 'V1.0'；VALID_FLAG 1；IS_START 0；SORT_NO 90。
- neo4j_node.ID / neo4j_relationship.ID 为雪花 ID（业务侧应用生成，非序列），
  本服务用独立 worker id 生成，避免与业务侧冲突；
  VERSION 'MANUAL'；SYNC_STATUS 0（待 CDSS 推进 Neo4j 后才由 CDSS 置 1）；
  AUDIT_FLAG 0；VALID_FLAG 1；CLASS_CODE 'MANUAL'；
  每次同步共用一个 BATCH_ID（UUID）。
- 幂等：优先查本地 business_sync_log 取已同步业务 ID（转 UPDATE）；
  无记录时按业务键查库（k_knowledge: NAME+TYPE+CHILD_TYPE；node: LABEL+NAME；
  relationship: LABEL+START_ID+END_ID），命中则复用 ID 转 UPDATE，否则 INSERT。

The Oracle connection is page-configured (系统设置 -> 数据库配置, sys_configs)
and shared with RuleSourceService via app.db.oracle.
"""

import json
import logging
import os
import re
import threading
import time
import uuid
from typing import Any

from app.core.config import Settings
from app.db.database import Database, utc_now
from app.db.oracle import config_from_mapping, connect as oracle_connect
from app.db.schema import ensure_once
from app.services.knowledge_center_service import KnowledgeCenterService
from app.services.sys_config_service import SysConfigService
from app.services.recommendation_evidence import RELATION_REVIEW_FLAGS
from app.services.judgment import standard_requires_context
from app.services.rule_evidence import execution_flags, standard_link_flags
from app.services.basis_standard_service import invalid_standard_ids

logger = logging.getLogger("zoe-cdss")

# 知识属性中文标签 → 业务模板英文键（同步写 PROPERTIES 前归一）。
# CDSS 的 Neo4j MERGE 把属性名原样拼进 Cypher，非标识符键会让同步语法报错。
_PROP_KEY_MAP = {
    "诊断依据": "diagnosticCriteria",
    "别名/同义词": "aliasSynonym",
    "常见症状关联": "commonSymptoms",
    "拼音缩写": "spellShort",
    "ICD10诊断编码": "icd10",
}
_PROP_KEY_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")

# 关系类型英中文映射字典 (neo4j_relationship NAME 中文支持)
RELATION_TYPE_CN_MAP: dict[str, str] = {
    # 临床疾病与诊断
    "has_symptom": "症状",
    "has_sign": "体征",
    "has_vital_sign_item": "生命体征",
    "has_clinical_subtype": "临床亚型",
    "has_standard_diagnosis": "标准诊断",
    "has_alias": "别名",
    "has_definition": "疾病定义",
    "has_definition_component": "定义拆解明细",
    "has_etiology": "病因",
    "has_pathophysiology": "病理生理",
    "has_epidemiology": "流行病学",
    "has_risk_factor": "危险因素",
    "has_complication": "并发症",
    "has_differential_diagnosis": "鉴别诊断",
    "disease_has_differential": "鉴别诊断",
    "has_differential_rule": "鉴别规则",
    "has_diagnostic_criteria": "诊断标准",
    "has_diagnostic_component": "诊断标准明细",
    "has_risk_stratification": "风险分层",
    "has_prognosis": "预后",
    "has_prevention": "预防",
    "has_followup": "随访",
    "has_contraindication": "禁忌",
    # 检查与检验
    "has_exam_plan": "检查方案",
    "has_exam_item": "检查项目",
    "DISEASE_HAS_EXAM_BASIS": "疾病有检查依据",
    "has_exam_observation": "疾病有检查依据",
    "includes_exam_item": "包含检查项目",
    "has_lab_plan": "检验方案",
    "has_lab_item": "检验项目",
    "DISEASE_HAS_LAB_BASIS": "疾病有检验依据",
    "has_lab_subitem": "疾病有检验依据",
    "lab_item_has_subitem": "包含检验细项",
    "includes_lab_item": "包含检验项目",
    "uses_lab_sample": "使用标本",
    # 治疗与药物
    "has_treatment_plan": "治疗方案",
    "has_treatment_item": "治疗项目",
    "has_medication": "推荐药物",
    "has_procedure": "推荐手术",
    "recommends_medication": "推荐药品",
    "recommends_procedure": "推荐手术",
    "recommends_treatment_item": "推荐治疗项目",
    "recommends_action": "推荐措施",
    "includes_medication": "包含药品",
    "includes_procedure": "包含手术/操作",
    "includes_treatment_item": "包含治疗项目",
    # 规则与指南
    "has_clinical_rule": "临床规则",
    "has_threshold_rule": "阈值规则",
    "has_clinical_pathway": "专病路径",
    "based_on_guideline": "依据指南",
    "supported_by_evidence": "证据支撑",
    "uses_primary_guideline": "主依据指南",
    "uses_primary_evidence": "主依据证据",
    "uses_supporting_evidence": "支持证据",
    "has_source_section": "文献章节",
    "has_evidence": "证据片段",
    # 分类层级
    "has_category": "专科大类",
    "has_subcategory": "疾病亚类",
    "has_disease": "包含疾病",
    # 通用概念与扩展
    "has_department": "所属科室",
    "has_body_part": "发病部位",
    "has_cause": "病因",
    "has_target_population": "易发人群",
    "has_side_effect": "不良反应",
    "related_to": "关联",
}


def resolve_relation_cn_name(relation_name: str | None, relation_type: str | None) -> str:
    """Resolve Chinese name for neo4j_relationship.NAME."""
    if relation_name and re.search(r"[\u4e00-\u9fa5]", relation_name):
        return relation_name.strip()
    if relation_name:
        key = relation_name.strip().lower()
        if key in RELATION_TYPE_CN_MAP:
            return RELATION_TYPE_CN_MAP[key]
    if relation_type:
        key = relation_type.strip().lower()
        if key in RELATION_TYPE_CN_MAP:
            return RELATION_TYPE_CN_MAP[key]
    if relation_name and relation_name.strip():
        return relation_name.strip()
    if relation_type and relation_type.strip():
        return relation_type.strip()
    return "关联"


# 需求2 类型映射：本地 knowledge_type -> (TYPE, CHILD_TYPE, KNOWLEDGE_CLASS)
KNOWLEDGE_TYPE_MAP: dict[str, tuple[str, str | None, str | None]] = {
    "1": ("1", None, None),      # 疾病
    "3": ("3", None, None),      # 治疗
    "6": ("6", None, "6"),       # 药品
    "9": ("9", None, None),      # 症状
    "11": ("11", None, None),    # 手术
    "8-1": ("8", "8-1", None),   # 检验
    "8-2": ("8", "8-2", None),   # 检查
}
BUSINESS_KNOWLEDGE_TYPE = "15"  # 知识类型：专科知识生产平台产出
DEFAULT_SORT_NO = 90
DEFAULT_OPERATOR = "112"  # CREATE_OPERATOR，可由 sys_configs.business_sync_operator 覆盖

TEMPLATE_NAME_TYPE_MAP: dict[str, tuple[str, str | None, str | None]] = {
    "检验检查说明书-检查": ("8", "8-2", None),
    "检验检查说明书-检验": ("8", "8-1", None),
    "检查知识": ("8", "8-2", None),
    "检验知识": ("8", "8-1", None),
    "检查说明书": ("8", "8-2", None),
    "检验说明书": ("8", "8-1", None),
    "药品说明书": ("6", None, "6"),
    "症状知识": ("9", None, None),
    "手术知识": ("11", None, None),
    "治疗知识": ("3", None, None),
    "疾病知识": ("1", None, None),
}

# 溯源/来源字段的候选 section id（取第一个非空值作为 k_knowledge.SOURCE）
_SOURCE_SECTION_IDS = ("laiyuan", "source", "来源")


class Snowflake:
    """Minimal snowflake ID generator matching the business ID shape.

    41 bits timestamp (twitter epoch) | 10 bits worker | 12 bits sequence.
    Worker id 899 keeps generated IDs disjoint from the CDSS app's pool.
    """

    EPOCH = 1288834974657
    WORKER_ID = 899

    def __init__(self) -> None:
        self._last = -1
        self._seq = 0
        self._lock = threading.Lock()

    def next_id(self) -> int:
        with self._lock:
            now = int(time.time() * 1000)
            if now < self._last:
                now = self._last
            if now == self._last:
                self._seq = (self._seq + 1) & 0xFFF
                if self._seq == 0:
                    while now <= self._last:
                        time.sleep(0.001)
                        now = int(time.time() * 1000)
            else:
                self._seq = 0
            self._last = now
            return ((now - self.EPOCH) << 22) | (self.WORKER_ID << 12) | self._seq


_snowflake = Snowflake()


def spell_code(name: str) -> str:
    """拼音首字母码（SPELL_CODE），如 肺通气功能 -> FTQGN。

    非py拼音环境（未安装 pypinyin）返回空串，由调用方置 NULL。
    """
    try:
        from pypinyin import Style, lazy_pinyin
    except ImportError:
        return ""
    parts = lazy_pinyin(name or "", style=Style.FIRST_LETTER, errors="default")
    return "".join(p for p in parts if p).upper()


class BusinessSyncService:
    """Sync local knowledge / graph data into the zycdss business Oracle DB."""

    # 图谱同步是「先按业务键查重、再 INSERT」的长事务（全量约 3~4 分钟）。
    # 并发的两次同步在对方提交前都查不到行，各自 INSERT 就会在业务库落下
    # 同名同码的重复节点（LABEL+NAME 或 LABEL+code 双份）。串行化：同一进程
    # 内只允许一个图谱同步在跑，第二个直接拒绝而不是排队（排队会撞 HTTP 超时）。
    _graph_sync_lock = threading.Lock()

    def __init__(self, db: Database, settings: Settings):
        self.db = db
        self.settings = settings
        self.sys_config = SysConfigService(db)
        KnowledgeCenterService(db, settings).ensure_tables()
        self._ensure_tables()
        # template payload cache (template_id -> {name, payload})
        self._tpl_cache: dict[str, dict[str, Any]] = {}

    def _ensure_tables(self) -> None:
        ensure_once(self.db.path, "business-sync", self._create_sync_log_table)

    def _create_sync_log_table(self) -> None:
        with self.db.connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS business_sync_log (
                    local_id TEXT NOT NULL,
                    entity_type TEXT NOT NULL,
                    business_table TEXT NOT NULL,
                    business_id TEXT NOT NULL,
                    batch_id TEXT,
                    synced_at TEXT NOT NULL,
                    PRIMARY KEY (local_id, entity_type)
                );
                CREATE INDEX IF NOT EXISTS idx_business_sync_log_entity
                    ON business_sync_log(entity_type, business_id);
                """
            )

    # ── Oracle helpers ──

    def _connect(self) -> "oracledb.Connection":
        config = config_from_mapping(self.sys_config.get_all_configs())
        return oracle_connect(config)

    def _operator(self) -> str:
        cfg = self.sys_config.get_all_configs() or {}
        return str(cfg.get("business_sync_operator") or DEFAULT_OPERATOR).strip() or DEFAULT_OPERATOR

    # ── shared: sync log ──

    def _load_sync_log(self, entity_type: str, local_ids: list[str]) -> dict[str, str]:
        if not local_ids:
            return {}
        placeholders = ",".join("?" * len(local_ids))
        with self.db.connect() as conn:
            rows = conn.execute(
                f"SELECT local_id, business_id FROM business_sync_log "
                f"WHERE entity_type = ? AND local_id IN ({placeholders})",
                (entity_type, *local_ids),
            ).fetchall()
        return {r["local_id"]: r["business_id"] for r in rows}

    def _record_sync_log(self, entity_type: str, entries: list[tuple[str, str, str]], batch_id: str) -> None:
        """entries: (local_id, business_table, business_id)"""
        if not entries:
            return
        now = utc_now()
        with self.db.connect() as conn:
            conn.executemany(
                "INSERT INTO business_sync_log(local_id, entity_type, business_table, business_id, batch_id, synced_at) "
                "VALUES (?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(local_id, entity_type) DO UPDATE SET "
                "business_table=excluded.business_table, business_id=excluded.business_id, "
                "batch_id=excluded.batch_id, synced_at=excluded.synced_at",
                [(lid, entity_type, table, bid, batch_id, now) for lid, table, bid in entries],
            )

    NODE_TABLE = "zycdss.neo4j_node"
    REL_TABLE = "zycdss.neo4j_relationship"
    # 文档级兜底扫描的规模上限：单文档正常几十~几百行，超限说明标题被复用
    # 或匹配条件写错，宁可跳过并告警，也不做超出预期的大范围失效。
    DOC_SCOPE_MAX_ROWS = 20000

    def _neo4j_credentials(self) -> tuple[str, str, str]:
        uri = (os.getenv("NEO4J_URI") or os.getenv("ZOE_NEO4J_URI")
               or str(getattr(self.settings, "neo4j_uri", "") or ""))
        user = (os.getenv("NEO4J_USER") or os.getenv("ZOE_NEO4J_USER")
                or str(getattr(self.settings, "neo4j_user", "") or "neo4j"))
        pwd = (os.getenv("NEO4J_PASSWORD") or os.getenv("ZOE_NEO4J_PASSWORD")
               or str(getattr(self.settings, "neo4j_password", "") or ""))
        return uri, user, pwd

    def _delete_neo4j_entities(self, rel_ids: list[int], node_ids: list[int]) -> dict[str, int]:
        """删除实体时同步清理 Neo4j（取消同步）。

        配置走环境变量 ``NEO4J_URI`` / ``NEO4J_USER`` / ``NEO4J_PASSWORD``
        （与 scripts/reconcile_graph_sync.py 一致）。未配置或驱动缺失时跳过并
        告警，Neo4j 侧改由对账脚本兜底。

        先删边再删节点：节点只在没有任何剩余边时删除——共享概念节点可能还被
        其他文档的边引用。删完回查一次，把"请求删但仍在"的 id 数报给调用方
        （``neo_left_*``）：CDSS 侧没有任何删除传播，这些残留只能靠对账脚本清，
        静默留在库里就是 Oracle 失效 / Neo4j 仍在的分叉。
        """
        out = {"neo_deleted_relationships": 0, "neo_deleted_nodes": 0, "neo_skipped": 0,
               "neo_left_relationships": 0, "neo_left_nodes": 0}
        if not rel_ids and not node_ids:
            return out
        uri, user, pwd = self._neo4j_credentials()
        if not (uri and pwd):
            logger.warning("NEO4J_* 未配置，跳过 Neo4j 删除（可用 scripts/reconcile_graph_sync.py 兜底）")
            out["neo_skipped"] = len(rel_ids) + len(node_ids)
            return out
        try:
            from neo4j import GraphDatabase
        except ImportError:
            logger.warning("未安装 neo4j 驱动，跳过 Neo4j 删除")
            out["neo_skipped"] = len(rel_ids) + len(node_ids)
            return out
        try:
            drv = GraphDatabase.driver(uri, auth=(user, pwd), connection_timeout=5)
            try:
                with drv.session() as session:
                    for i in range(0, len(rel_ids), 500):
                        res = session.run(
                            "MATCH ()-[r]->() WHERE r.id IN $ids DELETE r",
                            ids=rel_ids[i:i + 500]).consume()
                        out["neo_deleted_relationships"] += res.counters.relationships_deleted
                    for i in range(0, len(node_ids), 500):
                        res = session.run(
                            "MATCH (n) WHERE n.id IN $ids AND NOT (n)-[]-() DELETE n",
                            ids=node_ids[i:i + 500]).consume()
                        out["neo_deleted_nodes"] += res.counters.nodes_deleted
                    # 回查残留：边没删掉（id 不在 Neo4j / 另有 id 口径）或节点仍被
                    # 别的边挂着（共享节点、别的批次），都必须让上层看见。
                    for i in range(0, len(rel_ids), 500):
                        out["neo_left_relationships"] += int(session.run(
                            "MATCH ()-[r]->() WHERE r.id IN $ids RETURN count(r) AS c",
                            ids=rel_ids[i:i + 500]).single()["c"] or 0)
                    for i in range(0, len(node_ids), 500):
                        out["neo_left_nodes"] += int(session.run(
                            "MATCH (n) WHERE n.id IN $ids RETURN count(n) AS c",
                            ids=node_ids[i:i + 500]).single()["c"] or 0)
            finally:
                drv.close()
        except Exception as exc:
            logger.warning("Neo4j 删除失败（可由对账脚本重试）：%s", exc)
            out["neo_skipped"] = len(rel_ids) + len(node_ids)
            out["neo_left_relationships"] = len(rel_ids)
            out["neo_left_nodes"] = len(node_ids)
            return out
        if out["neo_left_relationships"] or out["neo_left_nodes"]:
            logger.warning(
                "Neo4j 残留：边 %d/%d、节点 %d/%d 未删除（共享节点或被别的批次占用；"
                "用 scripts/reconcile_graph_sync.py 复核）",
                out["neo_left_relationships"], len(rel_ids),
                out["neo_left_nodes"], len(node_ids),
            )
        return out

    @staticmethod
    def _dedupe_ints(values: Any) -> list[int]:
        seen: set[int] = set()
        for value in values or []:
            try:
                seen.add(int(value))
            except (TypeError, ValueError):
                continue
        return sorted(seen)

    def _live_local_ids(self, excluding: set[str]) -> set[str]:
        """business_sync_log 里本地实体仍然存在的 local_id（不含本次要删的）。

        这些实体对应的业务行可能被别的文档共用（同步按 LABEL+NAME / 字典码
        去重，同一 疾病 节点只有一行），删除其中一个文档不能把它置失效。

        关系要求两端节点都还在才算存活：文档删除后可能留下"doc_id 为空、
        端点已删"的悬挂关系，拿它当保护依据会把该删的业务边一直留在库里。
        """
        with self.db.connect() as conn:
            live = {r["id"] for r in conn.execute("SELECT id FROM kg_nodes")}
            live |= {r["id"] for r in conn.execute(
                "SELECT r.id FROM kg_relationships r "
                "JOIN kg_nodes s ON s.id = r.start_node_id "
                "JOIN kg_nodes e ON e.id = r.end_node_id"
            )}
            rows = conn.execute(
                "SELECT local_id FROM business_sync_log "
                "WHERE entity_type IN ('kg_node','kg_relationship')"
            ).fetchall()
        return {r["local_id"] for r in rows if r["local_id"] in live} - excluding

    def _protected_business_ids(self, excluding: set[str]) -> set[tuple[str, str]]:
        """仍被存活实体引用的 (business_table, business_id)：不得失效/从 Neo4j 删。"""
        live = self._live_local_ids(excluding)
        if not live:
            return set()
        placeholders = ",".join("?" * len(live))
        with self.db.connect() as conn:
            rows = conn.execute(
                "SELECT business_table, business_id FROM business_sync_log "
                "WHERE entity_type IN ('kg_node','kg_relationship') "
                f"AND local_id IN ({placeholders})",
                tuple(live),
            ).fetchall()
        out: set[tuple[str, str]] = set()
        for row in rows:
            out.add((str(row["business_table"] or "").strip().lower(), str(row["business_id"]).strip()))
        return out

    def _collect_doc_scoped_ids(
        self, doc_title: str, protected: set[tuple[str, str]]
    ) -> tuple[list[int], list[int]]:
        """按"文档标题"在业务库定位该文档产出的全部图谱行。

        为什么需要它：``business_sync_log`` 只保留每个本地实体的**最后一次**
        同步 id。同一文档重抽/重传后再同步，旧批次的行不再有映射，删除时按
        映射只能清掉最后一批，旧批次继续 VALID_FLAG=1 留在 Oracle，CDSS 也
        就继续把它们推在 Neo4j 里——表现为"Oracle 删了、Neo4j 还在"。

        同步时把文档标题写进了属性（节点 ``source`` / 依据边 ``source_name``
        / 普通边 ``source.doc``），用它做文档级兜底定位。已是 ``VALID_FLAG=0``
        的行也一并返回：Oracle 失效不代表 Neo4j 已经删掉，上一轮删除失败 /
        被跳过留下的边只有按同一口径再删一次才能收敛。仍被存活实体引用的
        业务行（共享节点）跳过。
        """
        title = str(doc_title or "").strip()
        if not title:
            return [], []
        conn = self._connect()
        node_ids: list[int] = []
        rel_ids: list[int] = []
        try:
            cur = conn.cursor()
            cur.execute(
                f"SELECT ID FROM {self.NODE_TABLE} WHERE "
                "PROPERTIES IS JSON "
                "AND (JSON_VALUE(PROPERTIES, '$.source') = :1 "
                "     OR JSON_VALUE(PROPERTIES, '$.source.doc') = :2)",
                (title, title),
            )
            node_ids = [int(r[0]) for r in cur.fetchall() if r and r[0] is not None]
            cur.execute(
                f"SELECT ID FROM {self.REL_TABLE} WHERE "
                "PROPERTIES IS JSON "
                "AND (JSON_VALUE(PROPERTIES, '$.source_name') = :1 "
                "     OR JSON_VALUE(PROPERTIES, '$.source.doc') = :2)",
                (title, title),
            )
            rel_ids = [int(r[0]) for r in cur.fetchall() if r and r[0] is not None]
        finally:
            conn.close()
        if len(node_ids) + len(rel_ids) > self.DOC_SCOPE_MAX_ROWS:
            logger.warning(
                "文档级图谱失效跳过：标题 %r 命中 %d 行，超过上限 %d"
                "（标题可能被多份文档复用）",
                title, len(node_ids) + len(rel_ids), self.DOC_SCOPE_MAX_ROWS,
            )
            return [], []
        node_ids = [i for i in self._dedupe_ints(node_ids)
                    if (self.NODE_TABLE, str(i)) not in protected]
        rel_ids = [i for i in self._dedupe_ints(rel_ids)
                   if (self.REL_TABLE, str(i)) not in protected]
        return node_ids, rel_ids

    def invalidate_local_entities(
        self, local_ids: list[str], doc_title: str | None = None
    ) -> dict[str, int]:
        """知识实体被删除后：先取消同步（删 Neo4j），再把业务库行置失效。

        失效范围 = 这些实体的同步映射 ∪（给了文档标题时的）该文档在业务库
        的全部图谱行。只把 ``VALID_FLAG`` 置 0；``SYNC_STATUS`` 保持原值——
        0 在 CDSS 语义里是"待同步"，删除后的行不应再被当成待推送（避免手动
        同步把失效数据复活）。**不删** ``business_sync_log`` 映射——映射是
        消费端重试和对账脚本定位业务行的唯一线索。

        Oracle/Neo4j 不可用时只记警告，不阻断本地删除，由
        ``scripts/reconcile_graph_sync.py`` 对账兜底。幂等。
        """
        ids = [str(x) for x in local_ids if str(x or "").strip()]
        result = {"invalidated_nodes": 0, "invalidated_relationships": 0, "failed": 0,
                  "neo_deleted_relationships": 0, "neo_deleted_nodes": 0, "neo_skipped": 0,
                  "neo_left_relationships": 0, "neo_left_nodes": 0}
        if not ids:
            return result
        protected = self._protected_business_ids(set(ids))
        with self.db.connect() as conn:
            mappings = conn.execute(
                "SELECT entity_type, business_table, business_id FROM business_sync_log "
                f"WHERE entity_type IN ('kg_node','kg_relationship') "
                f"AND local_id IN ({','.join('?' * len(ids))})",
                ids,
            ).fetchall()
        by_table: dict[str, list[int]] = {}
        for row in mappings:
            table = str(row["business_table"] or "").strip().lower()
            if table not in (self.NODE_TABLE, self.REL_TABLE):
                continue
            if (table, str(row["business_id"]).strip()) in protected:
                continue
            try:
                by_table.setdefault(table, []).append(int(row["business_id"]))
            except (TypeError, ValueError):
                continue
        # 文档级兜底：把重抽/重传留下的旧批次一并纳入（否则它们永远有效）。
        if doc_title:
            try:
                scope_nodes, scope_rels = self._collect_doc_scoped_ids(doc_title, protected)
                by_table.setdefault(self.NODE_TABLE, []).extend(scope_nodes)
                by_table.setdefault(self.REL_TABLE, []).extend(scope_rels)
            except Exception as exc:
                logger.warning("文档级图谱失效扫描失败（先按映射清理）：%s", exc)
        node_ids = self._dedupe_ints(by_table.get(self.NODE_TABLE))
        rel_ids = self._dedupe_ints(by_table.get(self.REL_TABLE))
        if not node_ids and not rel_ids:
            return result
        return self._propagate_graph_delete(node_ids, rel_ids, result)

    def purge_graph_by_doc_title(self, doc_title: str, apply: bool = False) -> dict[str, int]:
        """按文档标题清掉该文档在业务库 / Neo4j 的图谱残留（可 dry-run）。

        给``scripts/purge_doc_graph.py``与对账用：文档已经从本地删掉（本地实体
        和映射都没了）时，按标题把旧批次的行捞出来，先删 Neo4j 再置失效 Oracle。
        默认只统计不落库。
        """
        result = {"node_rows": 0, "relationship_rows": 0,
                  "invalidated_nodes": 0, "invalidated_relationships": 0, "failed": 0,
                  "neo_deleted_relationships": 0, "neo_deleted_nodes": 0, "neo_skipped": 0,
                  "neo_left_relationships": 0, "neo_left_nodes": 0}
        title = str(doc_title or "").strip()
        if not title:
            return result
        protected = self._protected_business_ids(set())
        node_ids, rel_ids = self._collect_doc_scoped_ids(title, protected)
        result["node_rows"] = len(node_ids)
        result["relationship_rows"] = len(rel_ids)
        if not apply or (not node_ids and not rel_ids):
            return result
        return self._propagate_graph_delete(node_ids, rel_ids, result)

    def _propagate_graph_delete(
        self, node_ids: list[int], rel_ids: list[int], result: dict[str, int]
    ) -> dict[str, int]:
        """先 Neo4j 取消同步，再置失效 Oracle（用户要求的顺序）。"""
        result.update(self._delete_neo4j_entities(rel_ids, node_ids))
        try:
            conn = self._connect()
        except Exception as exc:
            logger.warning("graph invalidate skipped (Oracle 不可用): %s", exc)
            result["failed"] = len(rel_ids) + len(node_ids)
            return result
        key_map = {self.NODE_TABLE: "invalidated_nodes",
                   self.REL_TABLE: "invalidated_relationships"}
        try:
            cur = conn.cursor()
            for table, ids_key in ((self.NODE_TABLE, node_ids), (self.REL_TABLE, rel_ids)):
                for i in range(0, len(ids_key), 500):
                    chunk = ids_key[i:i + 500]
                    binds = {f"id{j}": v for j, v in enumerate(chunk)}
                    cur.execute(
                        f"UPDATE {table} SET VALID_FLAG = 0, MODIFY_TIME = SYSDATE "
                        f"WHERE ID IN ({','.join(':' + k for k in binds)}) AND VALID_FLAG = 1",
                        binds,
                    )
                    result[key_map[table]] += cur.rowcount or 0
            conn.commit()
        except Exception as exc:
            logger.warning("graph invalidate failed: %s", exc)
            try:
                conn.rollback()
            except Exception:
                pass
            result["failed"] = len(rel_ids) + len(node_ids)
        finally:
            conn.close()
        return result

    def invalidate_standards_and_rules(
        self,
        standard_ids: list[str] | None = None,
        rule_ids: list[str] | None = None,
    ) -> dict[str, int]:
        """将已删除的依据标准与组合规则在 Oracle 业务库置 VALID_FLAG=0（非致命，Oracle 不可用静默跳过）。"""
        s_ids = [str(x).strip() for x in (standard_ids or []) if str(x or "").strip()]
        r_ids = [str(x).strip() for x in (rule_ids or []) if str(x or "").strip()]
        result = {"invalidated_standards": 0, "invalidated_rules": 0, "failed": 0}
        if not s_ids and not r_ids:
            return result
        try:
            conn = self._connect()
        except Exception as exc:
            logger.warning("standards/rules invalidate skipped (Oracle 不可用): %s", exc)
            result["failed"] = len(s_ids) + len(r_ids)
            return result
        try:
            cur = conn.cursor()
            if s_ids:
                for i in range(0, len(s_ids), 500):
                    chunk = s_ids[i:i + 500]
                    binds = {f"s{j}": v for j, v in enumerate(chunk)}
                    # 以业务库为主：仅失效 SYNC_SOURCE='PLATFORM' 且未被业务端手工/接管规则引用的标准
                    cur.execute(
                        f"UPDATE ZYCDSS.KG_STANDARDS SET VALID_FLAG = 0, MODIFY_TIME = SYSDATE "
                        f"WHERE ID IN ({','.join(':' + k for k in binds)}) "
                        f"AND VALID_FLAG = 1 AND NVL(SYNC_SOURCE, 'PLATFORM') = 'PLATFORM' "
                        f"AND NOT EXISTS ("
                        f"  SELECT 1 FROM ZYCDSS.KG_RULE_LEAVES l "
                        f"  JOIN ZYCDSS.KG_RULES r ON r.ID = l.RULE_ID "
                        f"  WHERE l.STANDARD_ID = ZYCDSS.KG_STANDARDS.ID "
                        f"    AND l.VALID_FLAG = 1 AND r.VALID_FLAG = 1 "
                        f"    AND NVL(r.SYNC_SOURCE, 'PLATFORM') <> 'PLATFORM'"
                        f")",
                        binds,
                    )
                    result["invalidated_standards"] += cur.rowcount or 0
            if r_ids:
                for i in range(0, len(r_ids), 500):
                    chunk = r_ids[i:i + 500]
                    binds = {f"r{j}": v for j, v in enumerate(chunk)}
                    in_clause = ",".join(":" + k for k in binds)
                    cur.execute(
                        f"UPDATE ZYCDSS.KG_RULES SET VALID_FLAG = 0, MODIFY_TIME = SYSDATE "
                        f"WHERE ID IN ({in_clause}) AND VALID_FLAG = 1 "
                        f"AND NVL(SYNC_SOURCE, 'PLATFORM') = 'PLATFORM'",
                        binds,
                    )
                    result["invalidated_rules"] += cur.rowcount or 0
                    try:
                        cur.execute(
                            f"UPDATE ZYCDSS.KG_RULE_LEAVES SET VALID_FLAG = 0 "
                            f"WHERE RULE_ID IN ({in_clause}) AND VALID_FLAG = 1 "
                            f"AND EXISTS ("
                            f"  SELECT 1 FROM ZYCDSS.KG_RULES r "
                            f"  WHERE r.ID = ZYCDSS.KG_RULE_LEAVES.RULE_ID "
                            f"    AND NVL(r.SYNC_SOURCE, 'PLATFORM') = 'PLATFORM'"
                            f")",
                            binds,
                        )
                    except Exception:
                        pass
            conn.commit()
        except Exception as exc:
            logger.warning("standards/rules invalidate failed: %s", exc)
            try:
                conn.rollback()
            except Exception:
                pass
            result["failed"] = len(s_ids) + len(r_ids)
        finally:
            conn.close()
        return result

    def _get_template_info(self, template_id: str) -> dict[str, Any]:
        if not template_id:
            return {"name": "", "payload": {}}
        if template_id not in self._tpl_cache:
            with self.db.connect() as conn:
                row = conn.execute(
                    "SELECT name, payload_json FROM knowledge_templates WHERE id = ?", (template_id,)
                ).fetchone()
            if row:
                payload = self.db.json_loads(row["payload_json"] if row else None, {}) or {}
                self._tpl_cache[template_id] = {
                    "name": str(row["name"] or ""),
                    "payload": payload if isinstance(payload, dict) else {},
                }
            else:
                self._tpl_cache[template_id] = {"name": "", "payload": {}}
        return self._tpl_cache[template_id]

    def _resolve_knowledge_type_mapping(
        self, item: dict[str, Any]
    ) -> tuple[str, str | None, str | None] | None:
        """根据条目的 knowledge_type 或关联模板名称推断业务库 (TYPE, CHILD_TYPE, KNOWLEDGE_CLASS)。"""
        ktype = str(item.get("knowledge_type") or "").strip()

        # 1. 直接匹配标准类型字典
        if ktype in KNOWLEDGE_TYPE_MAP:
            return KNOWLEDGE_TYPE_MAP[ktype]

        # 2. 若为 9999 或自定义类型，结合模板名称及备注进行智能推导
        template_id = item.get("template_id")
        if template_id:
            tpl_info = self._get_template_info(template_id)
            tpl_name = tpl_info.get("name", "").strip()
            comment = str(tpl_info.get("payload", {}).get("comment") or "").strip()
            for text in (tpl_name, comment):
                if not text:
                    continue
                if text in TEMPLATE_NAME_TYPE_MAP:
                    return TEMPLATE_NAME_TYPE_MAP[text]
                if text.endswith("-检查") or text.endswith("检查"):
                    return ("8", "8-2", None)
                if text.endswith("-检验") or text.endswith("检验"):
                    return ("8", "8-1", None)
                if "药品" in text:
                    return ("6", None, "6")
                if "症状" in text:
                    return ("9", None, None)
                if "手术" in text:
                    return ("11", None, None)
                if "治疗" in text:
                    return ("3", None, None)
                if "疾病" in text:
                    return ("1", None, None)

        return None

    # ── 需求2: knowledge_items -> zycdss.k_knowledge ──

    def sync_knowledge(
        self,
        item_ids: list[str] | None = None,
        doc_id: str | None = None,
        dry_run: bool = False,
    ) -> dict[str, Any]:
        """Push local knowledge items into zycdss.k_knowledge.

        Scope: item_ids list, or all items of one document, or everything.
        """
        items = self._load_knowledge_items(item_ids, doc_id)
        if not items:
            return self._knowledge_result(0, 0, 0, 0, [], "本地无匹配的知识条目")

        operator = self._operator()
        log_map = self._load_sync_log("knowledge", [it["id"] for it in items])
        rows: list[dict[str, Any]] = []
        skipped: list[dict[str, str]] = []
        for item in items:
            mapping = self._resolve_knowledge_type_mapping(item)
            if mapping is None:
                skipped.append(
                    {"id": item["id"], "title": item["title"],
                     "reason": f"knowledge_type={item['knowledge_type']} 未配置业务库类型映射，跳过"}
                )
                continue
            rows.append(self._build_knowledge_row(item, mapping, log_map.get(item["id"]), operator))

        if dry_run:
            return self._knowledge_result(
                total=len(items), inserted=sum(1 for r in rows if r["op"] == "insert"),
                updated=sum(1 for r in rows if r["op"] == "update"),
                skipped=len(skipped), failed=skipped,
                preview=[self._preview_row(r) for r in rows[:5]],
                message="dry-run 预检完成（未写库）",
                batch_id=None,
            )

        inserted = updated = 0
        failed: list[dict[str, str]] = list(skipped)
        log_entries: list[tuple[str, str, str]] = []
        batch_id = str(uuid.uuid4())
        try:
            conn = self._connect()
        except Exception as exc:
            raise RuntimeError(f"业务库连接失败: {exc}") from exc
        try:
            cur = conn.cursor()
            for row in rows:
                try:
                    existing_id = row["id"] if row["op"] == "update" else self._find_knowledge(cur, row)
                    if existing_id:
                        row["id"] = str(existing_id)
                        self._update_knowledge(cur, row)
                        updated += 1
                    else:
                        self._insert_knowledge(cur, row)
                        inserted += 1
                    log_entries.append((row["local_id"], "zycdss.k_knowledge", row["id"]))
                except Exception as exc:
                    logger.exception("sync knowledge %s failed", row.get("local_id"))
                    failed.append({"id": row["local_id"], "title": row["name"], "reason": str(exc)})
            conn.commit()
        finally:
            conn.close()
        self._record_sync_log("knowledge", log_entries, batch_id)
        return self._knowledge_result(
            total=len(items), inserted=inserted, updated=updated,
            skipped=len(skipped), failed=failed, batch_id=batch_id,
        )

    def _knowledge_result(
        self, total: int, inserted: int, updated: int, skipped: int,
        failed: list[dict[str, str]], message: str = "知识同步完成",
        preview: list[dict[str, Any]] | None = None, batch_id: str | None = None,
    ) -> dict[str, Any]:
        return {
            "target": "zycdss.k_knowledge",
            "batch_id": batch_id,
            "status": "success",
            "message": message,
            "total": total,
            "inserted": inserted,
            "updated": updated,
            "skipped": skipped,
            "failed": failed,
            "preview": preview or [],
        }

    def _load_knowledge_items(
        self, item_ids: list[str] | None, doc_id: str | None
    ) -> list[dict[str, Any]]:
        with self.db.connect() as conn:
            if item_ids:
                placeholders = ",".join("?" * len(item_ids))
                rows = conn.execute(
                    f"SELECT * FROM knowledge_items WHERE status = 'active' AND id IN ({placeholders})",
                    list(item_ids),
                ).fetchall()
            elif doc_id:
                rows = conn.execute(
                    "SELECT * FROM knowledge_items WHERE status = 'active' AND doc_id = ? ORDER BY created_at", (doc_id,)
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM knowledge_items WHERE status = 'active' ORDER BY created_at"
                ).fetchall()
            items = []
            for row in rows:
                item = dict(row)
                item["content"] = self.db.json_loads(item.pop("content_json"), {}) or {}
                doc = conn.execute("SELECT title FROM documents WHERE id = ?", (item["doc_id"],)).fetchone()
                item["doc_title"] = doc["title"] if doc else ""
                items.append(item)
        return items

    def _build_knowledge_row(
        self, item: dict[str, Any], mapping: tuple[str, str | None, str | None],
        known_business_id: str | None, operator: str,
    ) -> dict[str, Any]:
        biz_type, child_type, knowledge_class = mapping
        content = self._render_business_content(item)
        return {
            "local_id": item["id"],
            "id": known_business_id or uuid.uuid4().hex.upper(),
            "op": "update" if known_business_id else "insert",
            "name": item["title"] or "",
            "type": biz_type,
            "child_type": child_type,
            "knowledge_class": knowledge_class,
            "knowledge_type": BUSINESS_KNOWLEDGE_TYPE,
            "content": content,
            "version": "V1.0",
            "source": self._extract_source(item),
            "spell": spell_code(item["title"] or ""),
            "sort_no": DEFAULT_SORT_NO,
            "operator": operator,
        }

    def _render_business_content(self, item: dict[str, Any]) -> str:
        """Render the local content_json into the business CONTENT shape.

        Business rows store {"properties": [定义列表], "catalog": [定义列表],
        "content": {section_id: 文本}}；本地 properties 是 {id: 值}，
        渲染时把值并回属性定义（额外字段，前端读取不受影响）。
        """
        content = item.get("content") or {}
        prop_values = content.get("properties") or {}
        catalog = content.get("catalog") or []
        sections = content.get("content") or {}

        prop_defs = self._template_property_defs(item)
        properties: list[dict[str, Any]] = []
        for prop in prop_defs:
            pid = str(prop.get("id") or "").strip()
            if not pid:
                continue
            entry = dict(prop)
            value = prop_values.get(pid)
            if value not in (None, ""):
                entry["value"] = str(value)
            properties.append(entry)
        # 本地有值但模板定义缺失的属性，补成 {id, label, value} 兜底
        defined = {str(p.get("id")) for p in properties}
        for pid, value in (prop_values or {}).items():
            if str(pid) not in defined and value not in (None, ""):
                properties.append({"id": str(pid), "label": str(pid), "value": str(value)})

        return self.db.json_dumps({"properties": properties, "catalog": catalog, "content": sections})

    def _template_property_defs(self, item: dict[str, Any]) -> list[dict[str, Any]]:
        template_id = item.get("template_id")
        if not template_id:
            return []
        tpl_info = self._get_template_info(template_id)
        payload = tpl_info.get("payload", {})
        spec = KnowledgeCenterService._pick_knowledge_spec(
            payload, str(item.get("knowledge_type") or "")
        )
        props = spec.get("properties")
        return props if isinstance(props, list) else []

    def _extract_source(self, item: dict[str, Any]) -> str:
        """k_knowledge.SOURCE：优先内容里的“来源”，其次文档元信息，最后文档标题。"""
        content = item.get("content") or {}
        sections = content.get("content") or {}
        for sid in _SOURCE_SECTION_IDS:
            for key, value in sections.items():
                if str(key).lower() == sid and str(value or "").strip():
                    return str(value).strip()
        meta = content.get("document_meta") or {}
        for key in ("sourceName", "source", "organ", "title"):
            value = str(meta.get(key) or "").strip()
            if value:
                return value
        return str(item.get("doc_title") or "").strip()

    def _find_knowledge(self, cur: Any, row: dict[str, Any]) -> str | None:
        """Dedup on (NAME, TYPE, CHILD_TYPE); returns an existing business ID."""
        cur.execute(
            "SELECT ID FROM zycdss.k_knowledge "
            "WHERE NAME = :1 AND TYPE = :2 AND NVL(CHILD_TYPE, '~') = NVL(:3, '~') "
            "AND ROWNUM = 1",
            (row["name"], row["type"], row["child_type"]),
        )
        found = cur.fetchone()
        return str(found[0]) if found else None

    def _insert_knowledge(self, cur: Any, row: dict[str, Any]) -> None:
        cur.execute(
            "INSERT INTO zycdss.k_knowledge "
            "(ID, NAME, TYPE, CONTENT, VERSION, SOURCE, VALID_FLAG, SPELL_CODE, "
            " SORT_NO, CREATE_TIME, CREATE_OPERATOR, REMARK, CHILD_TYPE, IS_START, "
            " KNOWLEDGE_CLASS, KNOWLEDGE_TYPE) "
            "VALUES (:1, :2, :3, :4, :5, :6, 1, :7, :8, SYSDATE, :9, :10, :11, 0, :12, :13)",
            (
                row["id"], row["name"], row["type"], row["content"], row["version"],
                row["source"], row["spell"] or None, row["sort_no"], row["operator"],
                None, row["child_type"], row["knowledge_class"], row["knowledge_type"],
            ),
        )

    def _update_knowledge(self, cur: Any, row: dict[str, Any]) -> None:
        cur.execute(
            "UPDATE zycdss.k_knowledge SET NAME = :1, CONTENT = :2, VERSION = :3, "
            "SOURCE = :4, SPELL_CODE = :5, CHILD_TYPE = :6, KNOWLEDGE_CLASS = :7, "
            "KNOWLEDGE_TYPE = :8, VALID_FLAG = 1, MODIFY_TIME = SYSDATE, "
            "MODIFY_OPERATOR = :9 WHERE ID = :10",
            (
                row["name"], row["content"], row["version"], row["source"],
                row["spell"] or None, row["child_type"], row["knowledge_class"],
                row["knowledge_type"], row["operator"], row["id"],
            ),
        )

    @staticmethod
    def _preview_row(row: dict[str, Any]) -> dict[str, Any]:
        return {
            "id": row["id"], "name": row["name"], "type": row["type"],
            "child_type": row["child_type"], "knowledge_class": row["knowledge_class"],
            "knowledge_type": row["knowledge_type"], "source": row["source"],
            "spell_code": row["spell"], "op": row["op"],
        }

    # ── 需求3: kg_nodes / kg_relationships -> neo4j_node / neo4j_relationship ──

    def sync_graph(
        self,
        node_ids: list[str] | None = None,
        doc_id: str | None = None,
        dry_run: bool = False,
        include_pending: bool = False,
        include_rules: bool = False,
    ) -> dict[str, Any]:
        """Push graph node instances (+ their associated relationships) to Oracle.

        - include_pending=True（同步即确认）：范围内待核对（pending）的节点和关系一并参与同步，
          写入业务库成功后自动在本地置为 active（reviewed_by='human'）；缺字典码被强契约拦截的
          仍留在 failed 并维持原状态。
        - include_rules=True：图谱同步完成后，自动刷新并确认对应病种的依据标准与组合规则，
          一并写入 ZYCDSS.KG_STANDARDS / KG_RULES / KG_RULE_LEAVES。
        - 串行执行：已有同步在跑时直接拒绝（见 ``_graph_sync_lock``），避免并发查重失效产生重复节点。
        """
        if not BusinessSyncService._graph_sync_lock.acquire(blocking=False):
            raise ValueError("图谱同步正在执行中，请等待当前批次完成后重试（勿并发/重复提交）")
        try:
            return self._sync_graph_locked(
                node_ids=node_ids,
                doc_id=doc_id,
                dry_run=dry_run,
                include_pending=include_pending,
                include_rules=include_rules,
            )
        finally:
            BusinessSyncService._graph_sync_lock.release()

    def _sync_graph_locked(
        self,
        node_ids: list[str] | None = None,
        doc_id: str | None = None,
        dry_run: bool = False,
        include_pending: bool = False,
        include_rules: bool = False,
    ) -> dict[str, Any]:
        nodes, rels = self._load_graph_data(node_ids, doc_id, include_pending=include_pending)
        if not nodes and not rels:
            return self._graph_result(0, 0, 0, 0, 0, 0, [], "本地无匹配的图谱数据")

        operator = self._operator()
        node_log = self._load_sync_log("kg_node", [n["id"] for n in nodes])
        rel_log = self._load_sync_log("kg_relationship", [r["id"] for r in rels])
        batch_id = str(uuid.uuid4())
        # doc_id -> 文档标题（溯源 source.doc 脱水用，一次批量预载）
        doc_titles = self._load_doc_titles([n.get("doc_id") for n in nodes if n.get("doc_id")])
        # local node id -> label（关系端点标签用，一次性预加载）
        label_map = {n["id"]: n["label"] for n in nodes}

        # local node id -> business snowflake id (session mapping, includes reused)
        id_map: dict[str, int] = {}

        if dry_run:
            node_rows = []
            for node in nodes:
                bid, op = self._plan_node(node, node_log.get(node["id"]))
                id_map[node["id"]] = int(bid)
                node_rows.append({"local_id": node["id"], "business_id": bid, "label": node["label"],
                                  "name": node["name"], "op": op})
            rel_rows = [
                {"local_id": r["id"], "label": r["relation_type"], "name": r["relation_name"],
                 "start": r["start_node_name"], "end": r["end_node_name"], "op": "insert"}
                for r in rels
            ]
            return self._graph_result(
                total_nodes=len(nodes), inserted_nodes=sum(x["op"] == "insert" for x in node_rows),
                updated_nodes=sum(x["op"] == "update" for x in node_rows),
                total_rels=len(rels), inserted_rels=len(rel_rows), updated_rels=0,
                failed=[], message="dry-run 预检完成（未写库）", batch_id=None,
                preview={"nodes": node_rows[:5], "relationships": rel_rows[:5]},
            )

        inserted_nodes = updated_nodes = inserted_rels = updated_rels = 0
        failed: list[dict[str, str]] = []
        node_log_entries: list[tuple[str, str, str]] = []
        rel_log_entries: list[tuple[str, str, str]] = []
        try:
            conn = self._connect()
        except Exception as exc:
            raise RuntimeError(f"业务库连接失败: {exc}") from exc
        try:
            cur = conn.cursor()
            # 1) nodes first (relationships reference node IDs)
            for node in nodes:
                try:
                    known = node_log.get(node["id"])
                    if node.get("_shallow_ref"):
                        # 鉴别诊断目标疾病仅作浅层端点引用：优先按字典身份复用业务库已有病节点，
                        # 且不覆写其属性（防止单病同步把目标病冲垮）。字典锚不上时（"限制型心肌病"
                        # 只命中带后缀标准名、"高血压引起的心肌肥厚"本无标准码）按 LABEL+NAME 复用，
                        # 仍无才插入最小锚定节点——下游鉴别规则对无码目标本就按名称兜底
                        # （differential_rule_drafter: target_disease_code = code or name），
                        # 这里硬拦截只会丢掉整条鉴别边。
                        identity = self._resolve_dict_identity(cur, node)
                        if identity is not None and not identity[0]:
                            identity = (None, None)
                        dict_term_code = str(node.get("dict_term_code") or "").strip()
                        bid = int(known) if known else None
                        if bid is None and dict_term_code:
                            bid = self._find_neo_node_by_dict(cur, node, dict_term_code)
                        if bid is None:
                            bid = self._find_neo_node(cur, node)
                        if bid is not None:
                            updated_nodes += 1
                        else:
                            bid = _snowflake.next_id()
                            self._insert_neo_node(cur, node, bid, batch_id, operator, doc_titles, identity)
                            inserted_nodes += 1
                        if not dict_term_code:
                            logger.info(
                                "shallow differential target synced by name without dict code: %s (%s)",
                                node.get("name"), node.get("label"),
                            )
                    elif known:
                        bid = int(known)
                        self._update_neo_node(cur, node, bid, batch_id, operator, doc_titles)
                        updated_nodes += 1
                    elif str(node.get("label") or "").strip() in self._STRICT_ANCHOR_LABELS:
                        # 临床强契约类（Disease）：必须成功锚定到标准字典 DICT_ID，
                        # 锚不上不同步（宁缺毋错）。
                        identity = self._resolve_dict_identity(cur, node)
                        if not identity or not identity[0]:
                            raise ValueError(
                                "锚定失败：dict_term_code 缺失或字典查无此码，"
                                "按图谱单源方案不同步（先补字典锚定再同步）"
                            )
                        bid = self._find_neo_node_by_dict(cur, node, str(node.get("dict_term_code")).strip())
                        if bid is None:
                            # 之前以无码浅层锚定入库的同名疾病（PROPERTIES 无 code）按名称复用，
                            # 否则同一疾病会在业务库落成「无码 + 有码」两行。
                            bid = self._find_uncoded_neo_node(cur, node)
                        if bid is not None:
                            self._update_neo_node(cur, node, bid, batch_id, operator, doc_titles, identity)
                            updated_nodes += 1
                        else:
                            bid = _snowflake.next_id()
                            self._insert_neo_node(cur, node, bid, batch_id, operator, doc_titles, identity)
                            inserted_nodes += 1
                    else:
                        # 其余已绑定类（药品/症状/检查/检验/手术/治疗/中医方剂…）：
                        # 只要挂上了 dict_term_code，就按 dict_bindings 查业务字典/知识表
                        # 回填 DICT_ID / DICT_NAME（查不到时不阻断同步，保留名称/属性更新）。
                        dict_term_code = str(node.get("dict_term_code") or "").strip()
                        if dict_term_code:
                            resolved_id = self._resolve_dict_identity(cur, node) or (None, None)
                            bid = self._find_neo_node_by_dict(cur, node, dict_term_code)
                            if bid is not None:
                                self._update_neo_node(cur, node, bid, batch_id, operator, doc_titles, resolved_id)
                                updated_nodes += 1
                            else:
                                bid = _snowflake.next_id()
                                self._insert_neo_node(cur, node, bid, batch_id, operator, doc_titles, resolved_id)
                                inserted_nodes += 1
                        else:
                            bid = self._find_neo_node(cur, node)
                            if bid is not None:
                                self._update_neo_node(cur, node, bid, batch_id, operator, doc_titles, (None, None))
                                updated_nodes += 1
                            else:
                                bid = _snowflake.next_id()
                                self._insert_neo_node(cur, node, bid, batch_id, operator, doc_titles, (None, None))
                                inserted_nodes += 1
                    id_map[node["id"]] = bid
                    node_log_entries.append((node["id"], "zycdss.neo4j_node", str(bid)))
                except Exception as exc:
                    logger.exception("sync kg_node %s failed", node.get("id"))
                    failed.append({"id": node["id"], "name": node.get("name"), "reason": str(exc)})
            # 2) relationships (only when both endpoints were resolved)
            for rel in rels:
                try:
                    start_bid = id_map.get(rel["start_node_id"])
                    end_bid = id_map.get(rel["end_node_id"])
                    if start_bid is None or end_bid is None:
                        failed.append({"id": rel["id"], "name": rel["relation_name"],
                                       "reason": "端点节点不在本次同步范围，跳过关系"})
                        continue
                    endpoints = self._rel_endpoints(rel, label_map)
                    known = rel_log.get(rel["id"])
                    if known:
                        rid = int(known)
                        self._update_neo_rel(cur, rel, rid, start_bid, end_bid, endpoints, batch_id, operator, doc_titles)
                        updated_rels += 1
                    else:
                        rid = self._find_neo_rel(cur, rel, start_bid, end_bid)
                        if rid is not None:
                            self._update_neo_rel(cur, rel, rid, start_bid, end_bid, endpoints, batch_id, operator, doc_titles)
                            updated_rels += 1
                        else:
                            rid = _snowflake.next_id()
                            self._insert_neo_rel(cur, rel, rid, start_bid, end_bid, endpoints, batch_id, operator, doc_titles)
                            inserted_rels += 1
                    rel_log_entries.append((rel["id"], "zycdss.neo4j_relationship", str(rid)))
                except Exception as exc:
                    logger.exception("sync kg_relationship %s failed", rel.get("id"))
                    failed.append({"id": rel["id"], "name": rel.get("relation_name"), "reason": str(exc)})
            conn.commit()
            # EXAM_BASIS 别名回写（幂等）：图谱侧 canonical/别名是 NLP 词表
            # 的单源——同步成功后把 ExamBasis 的 code→aliases upsert 进
            # K_DICT_MAPPING_WORDS(TYPE=SYNONYM_WORDS, DICT_TYPE=EXAM_BASIS)，
            # TermCenterRuntimeService.loadFindingConcepts 刷新快照即生效。
            # 只增不减：业务侧人工维护的别名不覆盖。
            try:
                alias_stats = self._sync_exam_basis_aliases(cur, nodes)
                if alias_stats["written"]:
                    conn.commit()
                    logger.info("EXAM_BASIS alias writeback: %s", alias_stats)
            except Exception as exc:
                logger.warning("EXAM_BASIS alias writeback failed (non-fatal): %s", exc)
        finally:
            conn.close()
        self._record_sync_log("kg_node", node_log_entries, batch_id)
        self._record_sync_log("kg_relationship", rel_log_entries, batch_id)

        auto_approved_nodes = 0
        auto_approved_relationships = 0
        if include_pending:
            synced_pending_node_ids = [
                nid for nid, _, _ in node_log_entries
                if any(n["id"] == nid and n.get("status") == "pending" for n in nodes)
            ]
            synced_pending_rel_ids = [
                rid for rid, _, _ in rel_log_entries
                if any(r["id"] == rid and r.get("status") == "pending" for r in rels)
            ]
            if synced_pending_node_ids or synced_pending_rel_ids:
                now_ts = utc_now()
                with self.db.connect() as lconn:
                    if synced_pending_node_ids:
                        node_cols = {
                            r["name"] for r in lconn.execute("PRAGMA table_info(kg_nodes)").fetchall()
                        }
                        ph = ",".join("?" * len(synced_pending_node_ids))
                        if "reviewed_by" in node_cols:
                            cur_n = lconn.execute(
                                f"UPDATE kg_nodes SET status = 'active', "
                                f"reviewed_by = COALESCE(NULLIF(reviewed_by, ''), 'human'), "
                                f"updated_at = ? WHERE status = 'pending' AND id IN ({ph})",
                                [now_ts, *synced_pending_node_ids],
                            )
                        else:
                            cur_n = lconn.execute(
                                f"UPDATE kg_nodes SET status = 'active', "
                                f"updated_at = ? WHERE status = 'pending' AND id IN ({ph})",
                                [now_ts, *synced_pending_node_ids],
                            )
                        auto_approved_nodes = int(cur_n.rowcount or 0)
                    if synced_pending_rel_ids:
                        rel_cols = {
                            r["name"] for r in lconn.execute("PRAGMA table_info(kg_relationships)").fetchall()
                        }
                        ph = ",".join("?" * len(synced_pending_rel_ids))
                        if "reviewed_by" in rel_cols:
                            cur_r = lconn.execute(
                                f"UPDATE kg_relationships SET status = 'active', "
                                f"reviewed_by = COALESCE(NULLIF(reviewed_by, ''), 'human'), "
                                f"updated_at = ? WHERE status = 'pending' AND id IN ({ph})",
                                [now_ts, *synced_pending_rel_ids],
                            )
                        else:
                            cur_r = lconn.execute(
                                f"UPDATE kg_relationships SET status = 'active', "
                                f"updated_at = ? WHERE status = 'pending' AND id IN ({ph})",
                                [now_ts, *synced_pending_rel_ids],
                            )
                        auto_approved_relationships = int(cur_r.rowcount or 0)

        standards_sync: dict[str, Any] | None = None
        rules_sync: dict[str, Any] | None = None
        if include_rules:
            standards_sync, rules_sync = self._sync_bundled_standards_and_rules(
                nodes=nodes,
                synced_node_ids=set(id_map.keys()),
                full_scope=(not node_ids and not doc_id),
                doc_id=doc_id,
                auto_confirm=include_pending,
            )

        term_center_refreshed: bool | None = None
        if inserted_nodes or updated_nodes:
            term_center_refreshed = self._refresh_term_center_snapshot()
        msg_parts = ["图谱同步完成"]
        if auto_approved_nodes or auto_approved_relationships:
            msg_parts.append(f"自动确认 {auto_approved_nodes} 节点 / {auto_approved_relationships} 关系")
        if standards_sync and standards_sync.get("total", 0) > 0:
            skip_s = int(standards_sync.get("skipped_locked") or 0)
            skip_note = f" / 业务已改跳过 {skip_s}" if skip_s else ""
            msg_parts.append(
                f"依据标准 {standards_sync['total']}（新增 {standards_sync['inserted']} / 更新 {standards_sync['updated']}{skip_note}）"
            )
        if rules_sync and rules_sync.get("total", 0) > 0:
            skip_r = int(rules_sync.get("skipped_locked") or 0)
            skip_note = f" / 业务已改跳过 {skip_r}" if skip_r else ""
            msg_parts.append(
                f"组合规则 {rules_sync['total']}（新增 {rules_sync['inserted']} / 更新 {rules_sync['updated']}{skip_note}）"
            )
        return self._graph_result(
            total_nodes=len(nodes), inserted_nodes=inserted_nodes, updated_nodes=updated_nodes,
            total_rels=len(rels), inserted_rels=inserted_rels, updated_rels=updated_rels,
            failed=failed, message="；".join(msg_parts), batch_id=batch_id,
            term_center_refreshed=term_center_refreshed,
            auto_approved_nodes=auto_approved_nodes,
            auto_approved_relationships=auto_approved_relationships,
            standards_sync=standards_sync,
            rules_sync=rules_sync,
        )

    def _sync_bundled_standards_and_rules(
        self,
        *,
        nodes: list[dict[str, Any]],
        synced_node_ids: set[str],
        full_scope: bool,
        doc_id: str | None,
        auto_confirm: bool,
    ) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
        """图谱同步后联动刷新、确认并推送对应病种的依据标准与组合规则。"""
        disease_codes: set[str] = set()
        for n in nodes:
            if n.get("_shallow_ref") or n.get("id") not in synced_node_ids:
                continue
            if str(n.get("label") or "").strip() not in ("Disease", "标准诊断", "疾病"):
                continue
            props = self.db.json_loads(n.get("properties_json"), {}) or {}
            code = str(
                n.get("dict_term_code")
                or n.get("code")
                or props.get("icd10")
                or props.get("code")
                or props.get("dictTermCode")
                or ""
            ).strip()
            if code:
                disease_codes.add(code)

        if not full_scope and not disease_codes:
            return None, None

        # 1) 刷新依据标准（让本次新激活的依据边立刻生成/更新 basis_standards）
        try:
            from app.services.basis_standard_service import BasisStandardService

            BasisStandardService(self.db).generate_from_edges(
                doc_id=doc_id,
                focus_diseases=None if full_scope else sorted(disease_codes),
            )
        except Exception as exc:
            logger.warning("bundled basis standard refresh skipped: %s", exc)

        # 2) 自动确认范围内的待审 / 待重新确认依据标准与组合规则（已拒绝的绝不复活）。
        #    只放行通过质量闸的并记 reviewed_by='auto'；人工锁定和被拦截的保持原状、不推送。
        confirm_stats: dict[str, dict[str, int]] = {}
        with self.db.connect() as conn:
            tables = {
                r[0]
                for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
            }
            has_standards = "basis_standards" in tables
            has_rules = "generated_rules" in tables
            if auto_confirm:
                from app.services.basis_standard_service import BasisStandardService
                from app.services.rule_generation_service import RuleGenerationService

                # 两个服务各构造一次，确保表上已带上审核血缘列
                BasisStandardService(self.db)
                RuleGenerationService(self.db)
                now_ts = utc_now()
                scope = None if full_scope else set(disease_codes)
                # 先标准后规则：规则的闸要看它引用的标准有没有被拦
                if has_standards:
                    confirm_stats["standards"] = BasisStandardService.auto_confirm(conn, scope, now_ts)
                if has_rules:
                    confirm_stats["rules"] = RuleGenerationService.auto_confirm(conn, scope, now_ts)
                logger.info("auto confirm before sync: %s", confirm_stats)

        # 3) 推送依据标准与组合规则到 Oracle
        standards_summary: dict[str, Any] | None = None
        rules_summary: dict[str, Any] | None = None
        scopes: list[str | None] = [None] if full_scope else sorted(disease_codes)

        if has_standards:
            standards_summary = {
                "target": "zycdss.kg_standards",
                "total": 0, "inserted": 0, "updated": 0, "invalidated": 0,
                "skipped_locked": 0, "skipped_items": [],
                "failed": [], "status": "success",
            }
            for dcode in scopes:
                try:
                    res = self.sync_standards(disease_code=dcode)
                    standards_summary["total"] += int(res.get("total") or 0)
                    standards_summary["inserted"] += int(res.get("inserted") or 0)
                    standards_summary["updated"] += int(res.get("updated") or 0)
                    standards_summary["invalidated"] += int(res.get("invalidated") or 0)
                    standards_summary["skipped_locked"] += int(res.get("skipped_locked") or 0)
                    standards_summary["skipped_items"].extend(res.get("skipped_items") or [])
                    standards_summary["failed"].extend(res.get("failed") or [])
                except Exception as exc:
                    logger.warning("bundled sync_standards(%s) failed: %s", dcode, exc)
                    standards_summary["failed"].append({"id": dcode or "*", "reason": str(exc)})
            if standards_summary["failed"]:
                standards_summary["status"] = "partial"

        if has_rules:
            rules_summary = {
                "target": "zycdss.kg_rules / zycdss.kg_rule_leaves",
                "total": 0, "inserted": 0, "updated": 0, "leaves": 0, "invalidated": 0,
                "skipped_locked": 0, "skipped_items": [],
                "failed": [], "status": "success",
            }
            for dcode in scopes:
                try:
                    res = self.sync_rules(disease_code=dcode)
                    rules_summary["total"] += int(res.get("total") or 0)
                    rules_summary["inserted"] += int(res.get("inserted") or 0)
                    rules_summary["updated"] += int(res.get("updated") or 0)
                    rules_summary["leaves"] += int(res.get("leaves") or 0)
                    rules_summary["invalidated"] += int(res.get("invalidated") or 0)
                    rules_summary["skipped_locked"] += int(res.get("skipped_locked") or 0)
                    rules_summary["skipped_items"].extend(res.get("skipped_items") or [])
                    rules_summary["failed"].extend(res.get("failed") or [])
                except Exception as exc:
                    logger.warning("bundled sync_rules(%s) failed: %s", dcode, exc)
                    rules_summary["failed"].append({"id": dcode or "*", "reason": str(exc)})
            if rules_summary["failed"]:
                rules_summary["status"] = "partial"

        if auto_confirm:
            for summary, key in ((standards_summary, "standards"), (rules_summary, "rules")):
                if summary is not None:
                    summary["auto_confirmed"] = confirm_stats.get(key, {}).get("confirmed", 0)
                    summary["auto_blocked"] = confirm_stats.get(key, {}).get("blocked", 0)
                    summary["auto_revoked"] = confirm_stats.get(key, {}).get("revoked", 0)
        return standards_summary, rules_summary

    def _refresh_term_center_snapshot(self) -> bool | None:
        """同步成功后按配置联动刷新 CDSS 术语中心快照（非致命）。"""
        cfg = self.sys_config.get_all_configs() or {}
        url = str(
            cfg.get("cdss_term_center_refresh_url")
            or getattr(self.settings, "cdss_term_center_refresh_url", "")
            or ""
        ).strip()
        if not url:
            return None
        try:
            import httpx

            resp = httpx.post(url, timeout=5.0)
            ok = 200 <= resp.status_code < 300
            if ok:
                logger.info("CDSS term-center snapshot refreshed: %s -> %d", url, resp.status_code)
            else:
                logger.warning("CDSS term-center snapshot refresh HTTP %d: %s", resp.status_code, url)
            return ok
        except Exception as exc:
            logger.warning("CDSS term-center snapshot refresh failed (non-fatal): %s", exc)
            return False

    def reconcile_summary(self, doc_id: str | None = None) -> dict[str, Any]:
        """本地 SQLite ↔ business_sync_log 同步对账摘要 + 字典挂码率统计。

        纯本地只读查询（不依赖 Oracle 在线），用于图谱资产页实时提示：
        - 关系只计入证据门禁允许的 active，证据隔离和已有映射另列。
        - pending_sync：本地 active 但尚未同步到业务库；
        - outdated_sync：本地 active 且已同步，但本地 updated_at 晚于 synced_at；
        - orphan_mappings：同步日志里仍记录着映射，但本地节点/关系已删除或已非 active；
        - dict_coverage：active 节点的标准字典挂码覆盖率。
        """
        with self.db.connect() as conn:
            has_nodes = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='kg_nodes'"
            ).fetchone()
            has_rels = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='kg_relationships'"
            ).fetchone()
            if not has_nodes or not has_rels:
                empty = {"active": 0, "synced": 0, "pending_sync": 0, "outdated_sync": 0, "orphan_mappings": 0}
                return {
                    "doc_id": doc_id,
                    "nodes": dict(empty),
                    "relationships": dict(empty, evidence_blocked=0, blocked_synced=0),
                    "dict_coverage": {"active_nodes": 0, "coded_nodes": 0, "uncoded_nodes": 0, "coded_rate": None},
                    "codable_coverage": {"codable_nodes": 0, "coded_nodes": 0, "uncoded_nodes": 0, "coded_rate": None},
                }

            sync_map: dict[tuple[str, str], str] = {}
            for row in conn.execute(
                "SELECT entity_type, local_id, synced_at FROM business_sync_log "
                "WHERE entity_type IN ('kg_node', 'kg_relationship')"
            ).fetchall():
                sync_map[(str(row["entity_type"]), str(row["local_id"]))] = str(row["synced_at"] or "")

            def _summarize(table: str, entity_type: str) -> tuple[dict[str, int], int, int, int]:
                where = "WHERE doc_id = ?" if doc_id else ""
                params = [doc_id] if doc_id else []
                is_node = table == "kg_nodes"
                extra_cols = (", label, dict_term_code" if is_node else
                              ", kg_supported(evidence_json, relation_type, doc_id, start_node_name, end_node_name, properties_json) AS supported")
                if doc_id:
                    sources, key = ("kg_node_sources", "node_id") if is_node else ("kg_rel_sources", "rel_id")
                    if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (sources,)).fetchone():
                        where += f" OR EXISTS (SELECT 1 FROM {sources} s WHERE s.{key}={table}.id AND s.doc_id=?)"
                        params.append(doc_id)
                blocked_ids: set[str] = set()
                rows = conn.execute(
                    f"SELECT id, status, updated_at{extra_cols} FROM {table} {where}",
                    params,
                ).fetchall()
                codable_labels: set[str] = set()
                if table == "kg_nodes":
                    try:
                        from app.services import dict_bindings

                        codable_labels = set(dict_bindings.category_map(self.db).keys())
                    except Exception:
                        codable_labels = set()
                active_ids: set[str] = set()
                non_active_ids: set[str] = set()
                synced = pending_sync = outdated_sync = coded_nodes = 0
                codable_nodes = codable_coded = 0
                for r in rows:
                    rid = str(r["id"])
                    status = str(r["status"] or "")
                    if status == "active":
                        if not is_node and not r["supported"]:
                            blocked_ids.add(rid)
                            continue
                        active_ids.add(rid)
                        if table == "kg_nodes":
                            has_code = bool(str(r["dict_term_code"] or "").strip())
                            if has_code:
                                coded_nodes += 1
                            if str(r["label"] or "").strip() in codable_labels:
                                codable_nodes += 1
                                if has_code:
                                    codable_coded += 1
                        synced_at = sync_map.get((entity_type, rid))
                        if synced_at is None:
                            pending_sync += 1
                        else:
                            synced += 1
                            updated_at = str(r["updated_at"] or "")
                            if updated_at and synced_at and updated_at > synced_at:
                                outdated_sync += 1
                    else:
                        non_active_ids.add(rid)

                if doc_id:
                    # 指定文档时，统计该文档内已非 active 但仍残留同步映射的条目
                    orphan_mappings = sum(
                        1 for rid in non_active_ids if (entity_type, rid) in sync_map
                    )
                else:
                    # 全库视角：所有在 sync_log 里但本地非 active（含已物理删除）的映射
                    orphan_mappings = sum(
                        1 for (etype, rid) in sync_map
                        if etype == entity_type and rid not in active_ids and rid not in blocked_ids
                    )

                return {
                    **({} if is_node else {
                        "evidence_blocked": len(blocked_ids),
                        "blocked_synced": sum((entity_type, rid) in sync_map for rid in blocked_ids),
                    }),
                    "active": len(active_ids),
                    "synced": synced,
                    "pending_sync": pending_sync,
                    "outdated_sync": outdated_sync,
                    "orphan_mappings": orphan_mappings,
                }, coded_nodes, codable_nodes, codable_coded

            node_summary, coded_nodes, codable_nodes, codable_coded = _summarize("kg_nodes", "kg_node")
            rel_summary, _, _, _ = _summarize("kg_relationships", "kg_relationship")

        active_nodes = node_summary["active"]
        coded_rate = round(coded_nodes / active_nodes, 4) if active_nodes > 0 else None
        codable_rate = round(codable_coded / codable_nodes, 4) if codable_nodes > 0 else None
        return {
            "doc_id": doc_id,
            "nodes": node_summary,
            "relationships": rel_summary,
            "dict_coverage": {
                "active_nodes": active_nodes,
                "coded_nodes": coded_nodes,
                "uncoded_nodes": max(0, active_nodes - coded_nodes),
                "coded_rate": coded_rate,
            },
            "codable_coverage": {
                "codable_nodes": codable_nodes,
                "coded_nodes": codable_coded,
                "uncoded_nodes": max(0, codable_nodes - codable_coded),
                "coded_rate": codable_rate,
            },
        }

    def _sync_exam_basis_aliases(self, cur: Any, nodes: list[dict[str, Any]]) -> dict[str, int]:
        """ExamBasis code→aliases → K_DICT_MAPPING_WORDS(DICT_TYPE='EXAM_BASIS')。

        WORD_KEY=canonical code，WORD_VALUE=逗号分隔别名（含 canonical 名，
        NLP 侧按 code 分组取别名，标准名本身也进词面）。已存在的行合并
        别名后 UPDATE；没有的 INSERT。失败不阻断同步（调用方 catch）。
        """
        code_aliases: dict[str, set[str]] = {}
        # 检查所见的全部写法都发布：标准名、镜像别名、同义词页补的本地别名。
        # 抽取证据里的写法由字典补充审核发布。
        if not any(node.get("label") == "ExamBasis" for node in nodes):
            return {"codes": 0, "inserted": 0, "updated": 0, "written": 0}
        try:
            with self.db.connect() as conn:
                rows = conn.execute(
                    "SELECT code, term, synonyms_json FROM nlp_lexicon_terms "
                    "WHERE category = 'exam_basis' AND code != ''"
                ).fetchall()
                # 同义词页给检查所见补的本地别名也要让 CDSS 的 NLP 认得，一并发布
                if conn.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='dict_synonyms'"
                ).fetchone():
                    for code, synonym in conn.execute(
                        "SELECT target_code, synonym FROM dict_synonyms "
                        "WHERE category = 'exam_basis' AND enabled = 1"
                    ):
                        if str(code or "").strip() and str(synonym or "").strip():
                            code_aliases.setdefault(str(code).strip(), set()).add(str(synonym).strip())
            for code, term, synonyms_json in rows:
                entry = code_aliases.setdefault(str(code), set())
                if str(term or "").strip():
                    entry.add(str(term).strip())
                try:
                    for alias in json.loads(synonyms_json or "[]"):
                        if str(alias or "").strip():
                            entry.add(str(alias).strip())
                except (json.JSONDecodeError, TypeError):
                    pass
        except Exception as exc:
            logger.warning("exam basis alias source load failed: %s", exc)

        inserted = updated = 0
        for code, aliases in sorted(code_aliases.items()):
            if not aliases:
                continue
            value = ",".join(sorted(aliases))
            cur.execute(
                "SELECT WORD_VALUE FROM zycdss.K_DICT_MAPPING_WORDS "
                "WHERE TYPE = 'SYNONYM_WORDS' AND DICT_TYPE = 'EXAM_BASIS' "
                "AND WORD_KEY = :1 AND VALID_FLAG = 1 AND ROWNUM = 1",
                (code,),
            )
            row = cur.fetchone()
            if row:
                existing = {
                    part.strip()
                    for part in str(row[0] or "").replace("，", ",").split(",")
                    if part.strip()
                }
                merged = existing | aliases
                if merged == existing:
                    continue
                cur.execute(
                    "UPDATE zycdss.K_DICT_MAPPING_WORDS SET WORD_VALUE = :1 "
                    "WHERE TYPE = 'SYNONYM_WORDS' AND DICT_TYPE = 'EXAM_BASIS' "
                    "AND WORD_KEY = :2 AND VALID_FLAG = 1",
                    (",".join(sorted(merged)), code),
                )
                updated += 1
            else:
                cur.execute(
                    "INSERT INTO zycdss.K_DICT_MAPPING_WORDS "
                    "(ID, TYPE, DICT_TYPE, WORD_KEY, WORD_VALUE, VALID_FLAG, CREATE_TIME) "
                    "VALUES (:1, 'SYNONYM_WORDS', 'EXAM_BASIS', :2, :3, 1, SYSDATE)",
                    (str(_snowflake.next_id()), code, value),
                )
                inserted += 1
        return {"codes": len(code_aliases), "inserted": inserted, "updated": updated,
                "written": inserted + updated}

    def _plan_node(self, node: dict[str, Any], known: str | None) -> tuple[str, str]:
        if known:
            return known, "update"
        return str(_snowflake.next_id()), "insert"

    def _graph_result(
        self, total_nodes: int, inserted_nodes: int, updated_nodes: int,
        total_rels: int, inserted_rels: int, updated_rels: int,
        failed: list[dict[str, str]], message: str = "图谱同步完成",
        batch_id: str | None = None, preview: dict[str, Any] | None = None,
        term_center_refreshed: bool | None = None,
        auto_approved_nodes: int = 0,
        auto_approved_relationships: int = 0,
        standards_sync: dict[str, Any] | None = None,
        rules_sync: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        return {
            "target": "zycdss.neo4j_node / zycdss.neo4j_relationship",
            "batch_id": batch_id,
            "status": "success",
            "message": message,
            "total_nodes": total_nodes, "inserted_nodes": inserted_nodes, "updated_nodes": updated_nodes,
            "total_relationships": total_rels,
            "inserted_relationships": inserted_rels, "updated_relationships": updated_rels,
            "failed": failed,
            "preview": preview or {},
            "term_center_refreshed": term_center_refreshed,
            "auto_approved_nodes": auto_approved_nodes,
            "auto_approved_relationships": auto_approved_relationships,
            "standards_sync": standards_sync,
            "rules_sync": rules_sync,
        }

    def _load_graph_data(
        self, node_ids: list[str] | None, doc_id: str | None,
        include_pending: bool = False,
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        """Load graph nodes and their associated downward relationships.

        - If node_ids is specified: Treat the selected nodes as head/root nodes,
          traverse relations downwards (outbound), auto-include child components/targets,
          and avoid pulling in unrelated parent entities or other independent disease head nodes.
        - If doc_id is specified: Load nodes and relationships for that document, auto-including
          any external endpoints.
        - Otherwise (full sync): Load all nodes and all relationships.
        """
        status_cond = "status IN ('active', 'pending')" if include_pending else "status = 'active'"
        n_status_cond = "n.status IN ('active', 'pending')" if include_pending else "n.status = 'active'"
        r_status_cond = "r.status IN ('active', 'pending')" if include_pending else "r.status = 'active'"
        # Approval and evidence support are independent, including sync-with-approval.
        def _rel_cond(prefix: str) -> str:
            """边的可见条件：状态 + 排除带结构性反证标记的 pending 边。"""
            col = f"{prefix}status"
            support = f"kg_supported({prefix}evidence_json, {prefix}relation_type, {prefix}doc_id, {prefix}start_node_name, {prefix}end_node_name, {prefix}properties_json)"
            if not include_pending:
                return f"({col} = 'active' AND {support})"
            flags = f"{prefix}quality_flags"
            # The same set is used at extraction. Never promote a contested
            # relationship merely because the user selected its parent node.
            # Non-drug targets can also be rejected as detached at extraction.
            exclusions = RELATION_REVIEW_FLAGS | {"drug_edge_non_drug_target"}
            blocked = ", ".join(f"'{flag}'" for flag in sorted(exclusions))
            return (
                f"({support} AND ({col} = 'active' OR ({col} = 'pending' AND "
                f"CASE WHEN COALESCE({flags}, '') = '' THEN 1 "
                f"WHEN json_valid({flags}) THEN NOT EXISTS ("
                f"SELECT 1 FROM json_each({flags}) f WHERE f.value IN ({blocked})) "
                "ELSE 0 END)))"
            )

        rel_cond = _rel_cond("")
        r_status_cond = _rel_cond("r.")
        with self.db.connect() as conn:
            if node_ids:
                placeholders = ",".join("?" * len(node_ids))
                head_rows = conn.execute(
                    f"SELECT * FROM kg_nodes WHERE {status_cond} AND id IN ({placeholders})",
                    list(node_ids),
                ).fetchall()
                nodes = [dict(r) for r in head_rows]
                node_by_id = {n["id"]: n for n in nodes}
                head_ids = set(node_by_id.keys())

                # Downward BFS queue: start from selected head nodes, traverse outgoing edges
                queue = list(nodes)
                visited_node_ids = set(node_by_id.keys())
                visited_rel_ids: set[str] = set()
                synced_rels: list[dict[str, Any]] = []

                while queue:
                    curr_nodes = queue
                    queue = []
                    curr_ids = [n["id"] for n in curr_nodes]
                    curr_names = [n["name"] for n in curr_nodes if n.get("name")]

                    ph_ids = ",".join("?" * len(curr_ids))
                    sql = (
                        f"SELECT * FROM kg_relationships WHERE {rel_cond} "
                        f"AND (start_node_id IN ({ph_ids})"
                    )
                    params = list(curr_ids)
                    if curr_names:
                        ph_names = ",".join("?" * len(curr_names))
                        sql += f" OR start_node_name IN ({ph_names})"
                        params += list(curr_names)
                    sql += ")"

                    rel_rows = conn.execute(sql, params).fetchall()
                    for r in rel_rows:
                        rel = dict(r)
                        if rel["id"] in visited_rel_ids:
                            continue

                        # Align start_node_id if missing or mismatch
                        if not rel.get("start_node_id") or rel["start_node_id"] not in node_by_id:
                            sname = rel.get("start_node_name")
                            matched_start = next((n for n in nodes if n["name"] == sname), None)
                            if matched_start:
                                rel["start_node_id"] = matched_start["id"]

                        # Resolve target node
                        eid = rel.get("end_node_id")
                        ename = rel.get("end_node_name")
                        target_node = None
                        if eid and eid in node_by_id:
                            target_node = node_by_id[eid]
                        elif ename and any(n["name"] == ename for n in nodes):
                            target_node = next(n for n in nodes if n["name"] == ename)
                        else:
                            extra = None
                            if eid:
                                extra = conn.execute(f"SELECT * FROM kg_nodes WHERE {status_cond} AND id = ?", (eid,)).fetchone()
                            if not extra and ename:
                                extra = conn.execute(f"SELECT * FROM kg_nodes WHERE {status_cond} AND name = ? LIMIT 1", (ename,)).fetchone()
                            if extra is not None:
                                target_node = dict(extra)

                        if not target_node:
                            continue

                        # If target node is another independent Disease head entity (and not explicitly selected by user):
                        # only allow shallow endpoint inclusion for DISEASE_HAS_DIFFERENTIAL edges (without expanding its subtree).
                        target_label = target_node.get("label", "")
                        rel_type = str(rel.get("relation_type") or "").strip()
                        is_diff_target = (
                            target_label in ("Disease", "标准诊断", "疾病")
                            and target_node["id"] not in head_ids
                        )
                        if is_diff_target and rel_type not in self.DIFFERENTIAL_REL_TYPES:
                            continue

                        if not eid or eid != target_node["id"]:
                            rel["end_node_id"] = target_node["id"]

                        visited_rel_ids.add(rel["id"])
                        synced_rels.append(rel)

                        if target_node["id"] not in visited_node_ids:
                            visited_node_ids.add(target_node["id"])
                            if is_diff_target:
                                shallow_node = {**target_node, "_shallow_ref": True}
                                node_by_id[target_node["id"]] = shallow_node
                                nodes.append(shallow_node)
                                # 浅层引用终点不入 queue，避免拖入目标疾病的整棵子树
                            else:
                                node_by_id[target_node["id"]] = target_node
                                nodes.append(target_node)
                                # Continue downward traversal for child sub-components (e.g. 治疗方案 -> 药品)
                                queue.append(target_node)

                return nodes, synced_rels

            elif doc_id:
                has_sources = bool(
                    conn.execute(
                        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'kg_node_sources'"
                    ).fetchone()
                )
                if has_sources:
                    node_rows = conn.execute(
                        f"SELECT DISTINCT n.* FROM kg_nodes n WHERE {n_status_cond} "
                        "AND (n.doc_id = ? OR EXISTS ("
                        "  SELECT 1 FROM kg_node_sources s WHERE s.node_id = n.id AND s.doc_id = ?"
                        "))",
                        (doc_id, doc_id),
                    ).fetchall()
                    rel_rows = conn.execute(
                        f"SELECT DISTINCT r.* FROM kg_relationships r WHERE {r_status_cond} "
                        "AND (r.doc_id = ? OR EXISTS ("
                        "  SELECT 1 FROM kg_rel_sources s WHERE s.rel_id = r.id AND s.doc_id = ?"
                        "))",
                        (doc_id, doc_id),
                    ).fetchall()
                else:
                    node_rows = conn.execute(
                        f"SELECT * FROM kg_nodes WHERE {status_cond} AND doc_id = ?", (doc_id,)
                    ).fetchall()
                    rel_rows = conn.execute(
                        f"SELECT * FROM kg_relationships WHERE {rel_cond} AND doc_id = ?", (doc_id,)
                    ).fetchall()
                nodes = [dict(r) for r in node_rows]
                node_by_id = {n["id"]: n for n in nodes}
                rels = []
                for r in rel_rows:
                    rel = dict(r)
                    for endpoint_id, endpoint_name in (("start_node_id", "start_node_name"), ("end_node_id", "end_node_name")):
                        eid = rel.get(endpoint_id)
                        ename = rel.get(endpoint_name)
                        if eid and eid in node_by_id:
                            continue
                        if ename and any(n["name"] == ename for n in nodes):
                            matched = next(n for n in nodes if n["name"] == ename)
                            if not eid or eid != matched["id"]:
                                rel[endpoint_id] = matched["id"]
                            continue
                        extra = None
                        if eid:
                            extra = conn.execute(f"SELECT * FROM kg_nodes WHERE {status_cond} AND id = ?", (eid,)).fetchone()
                        if not extra and ename:
                            extra = conn.execute(f"SELECT * FROM kg_nodes WHERE {status_cond} AND name = ? LIMIT 1", (ename,)).fetchone()
                        if extra is not None:
                            node = dict(extra)
                            node_by_id[node["id"]] = node
                            if not eid:
                                rel[endpoint_id] = node["id"]
                            nodes.append(node)
                    rels.append(rel)
                return nodes, rels

            else:
                node_rows = conn.execute(f"SELECT * FROM kg_nodes WHERE {status_cond}").fetchall()
                nodes = [dict(r) for r in node_rows]
                node_by_id = {n["id"]: n for n in nodes}
                rel_rows = conn.execute(f"SELECT * FROM kg_relationships WHERE {rel_cond}").fetchall()
                rels = []
                for r in rel_rows:
                    rel = dict(r)
                    for endpoint_id, endpoint_name in (("start_node_id", "start_node_name"), ("end_node_id", "end_node_name")):
                        eid = rel.get(endpoint_id)
                        ename = rel.get(endpoint_name)
                        if (not eid or eid not in node_by_id) and ename:
                            matched = next((n for n in nodes if n["name"] == ename), None)
                            if matched:
                                rel[endpoint_id] = matched["id"]
                    rels.append(rel)
                return nodes, rels

    def _load_doc_titles(self, doc_ids: list[str]) -> dict[str, str]:
        """Batch-load doc_id -> title (source.doc dehydration)."""
        unique = list(dict.fromkeys(doc_ids))
        if not unique:
            return {}
        placeholders = ",".join("?" * len(unique))
        with self.db.connect() as conn:
            rows = conn.execute(
                f"SELECT id, title, filename FROM documents WHERE id IN ({placeholders})",
                unique,
            ).fetchall()
        return {r["id"]: str(r["title"] or r["filename"] or r["id"]) for r in rows}

    @staticmethod
    def _node_source_evidence(node: dict[str, Any], doc_title: str) -> tuple[dict[str, Any], dict[str, Any]]:
        """Dehydrate local evidence_json into self-contained source/evidence.

        Business DB consumers cannot resolve chunk_index/char offsets (no
        chunks table on their side), so only the verbatim quote + page +
        section survive. Legacy list-format evidence degrades to mention
        only; unaligned (paraphrased) properties simply have no entry —
        absence IS the "no textual basis" signal.
        """
        source: dict[str, Any] = {"doc": doc_title}
        evidence: dict[str, Any] = {}
        raw: Any = None
        try:
            raw = json.loads(node.get("evidence_json") or "")
        except (json.JSONDecodeError, TypeError):
            raw = None

        mention: dict[str, Any] = {}
        prop_spans: dict[str, Any] = {}
        if isinstance(raw, dict):
            m = raw.get("mention") or {}
            if isinstance(m, dict) and str(m.get("quote") or "").strip():
                mention = {
                    "quote": str(m["quote"])[:200],
                    **({"page": int(m["page_no"])} if m.get("page_no") else {}),
                    **({"section": str(m["section"])} if str(m.get("section") or "").strip() else {}),
                }
            spans = raw.get("properties") or {}
            if isinstance(spans, dict):
                for pid, span in spans.items():
                    if not isinstance(span, dict) or not str(span.get("quote") or "").strip():
                        continue
                    entry: dict[str, Any] = {"quote": str(span["quote"])[:200]}
                    if span.get("page_no"):
                        entry["page"] = int(span["page_no"])
                    if str(span.get("section_title") or "").strip():
                        entry["section"] = str(span["section_title"])
                    evidence[str(pid)] = entry
        elif isinstance(raw, list) and raw:
            # 旧格式 [\"...\"]：实体识别引句，无页码。
            first = str(raw[0] or "").strip()
            if first:
                mention = {"quote": first[:200]}

        if mention:
            source.update({k: v for k, v in mention.items() if k != "quote"})
            evidence["_mention"] = mention
        return source, evidence

    def _node_properties(self, node: dict[str, Any], doc_titles: dict[str, str] | None = None) -> str:
        """Build business PROPERTIES strictly along the business class template.

        模板契约（zoe-cdss-web 属性页按 NEO4J_NODE_RELATION 声明的属性渲染）：
        - 标准编码字段是 ``code``（模板属性"代码"），字典锚定命中时写入标准码；
        - ``source`` 是"文献/数据来源名称"——字符串（文档标题），不是嵌套对象
          （对象曾被业务属性页解析失败，整块属性渲染不出来）；
        - 不发明模板外字段：dictCode/dictTable/dictName/dictNo/dictTermCode/
          嵌套 evidence 全部不写（业务库 9.5 万节点无一带这些字段）。
        溯源引句按模板字段 ``evidence``（"溯源"）写纯字符串。
        """
        props = self.db.json_loads(node.get("properties_json"), {}) or {}
        if not isinstance(props, dict):
            props = {}
        # 属性键必须是合法 Cypher 标识符：CDSS 的 MERGE 把 key 直接内联进语句
        # （Neo4jMapper insertNode），键里带“/”、括号或纯中文会直接语法报错。
        # 中文标签先映射到业务模板的英文键，其余非法键丢弃（模板外字段不写）。
        clean_props: dict[str, Any] = {}
        for raw_key, value in props.items():
            key = _PROP_KEY_MAP.get(str(raw_key).strip(), str(raw_key).strip())
            if not _PROP_KEY_RE.match(key):
                continue
            if key in clean_props and str(clean_props.get(key) or "").strip():
                continue
            clean_props[key] = value
        props = clean_props
        props.setdefault("name", node.get("name") or "")
        if not props.get("spellShort"):
            short = spell_code(node.get("name") or "")
            if short:
                props["spellShort"] = short
        # 标准编码：字典锚定（kg_nodes.dict_term_code 列，AC 匹配 / 审核一键补码产物）
        # 为业务载荷 code 的权威来源——必须覆盖旧属性或旧 kg_nodes.code，避免本地挂了
        # 新码但业务同步载荷继续发出旧码（ExamBasis/LabBasis 尤其关键，CDSS 侧按 code 匹配）。
        dict_term_code = str(node.get("dict_term_code") or "").strip()
        if dict_term_code:
            props["code"] = dict_term_code
        elif node.get("code") and not props.get("code"):
            props["code"] = node["code"]
        # 溯源脱水：多文档合并节点输出纯字符串文献汇总（遵守 CDSS 字符串契约），引句进 evidence。
        doc_titles = doc_titles or {}
        src_doc_ids = self.db.json_loads(node.get("source_doc_ids_json"), []) or []
        if not isinstance(src_doc_ids, list) or not src_doc_ids:
            primary_did = str(node.get("doc_id") or "").strip()
            src_doc_ids = [primary_did] if primary_did else []
        ordered_titles: list[str] = []
        for did in src_doc_ids:
            t = str(doc_titles.get(str(did)) or "").strip()
            if t and t not in ordered_titles:
                ordered_titles.append(t)
        doc_title = ordered_titles[0] if ordered_titles else (doc_titles.get(str(node.get("doc_id") or "")) or "")
        if len(ordered_titles) > 1:
            joined_sources = "；".join(ordered_titles[:3])
            if len(ordered_titles) > 3:
                joined_sources += f" 等{len(ordered_titles)}篇"
            props["source"] = joined_sources[:200]
        elif doc_title:
            props["source"] = doc_title
        _source, evidence_ev = self._node_source_evidence(node, doc_title)
        mention = evidence_ev.get("_mention") if isinstance(evidence_ev, dict) else None
        if isinstance(mention, dict) and str(mention.get("quote") or "").strip():
            parts = [str(mention["quote"])[:200]]
            if mention.get("page"):
                suffix = f"（P{int(mention['page'])}"
                if mention.get("section"):
                    suffix += f" {mention['section']}"
                parts.append(suffix + "）")
            elif mention.get("section"):
                parts.append(f"（{mention['section']}）")
            props["evidence"] = "".join(parts)
        return self.db.json_dumps(props)


    # 临床强契约类：仅疾病（Disease）必须成功查到业务表 DICT_ID，锚不上则拒推；
    # 检验依据（LabBasis）有 dict_term_code 时照常查 K_LAB_SUBITEM_DICT 回填 DICT_ID/DICT_NAME，
    # 缺字典码时不拦截，按「标签 + 名称」照常同步写入业务库。
    _STRICT_ANCHOR_LABELS: set[str] = {"Disease"}

    # 兼容兜底表（运行时优先从 dict_bindings + dict_sources 动态解析全部绑定类）。
    _DICT_ID_TABLES: dict[str, tuple[str, str]] = {
        "Disease": ("K_ICD10_DICT", "CODE"),
        "LabBasis": ("K_LAB_SUBITEM_DICT", "CODE"),
    }

    def _resolve_dict_identity(
        self, cur: Any, node: dict[str, Any]
    ) -> tuple[str | None, str | None] | None:
        """节点 → (DICT_ID, DICT_NAME)：按 dict_bindings + dict_sources 查业务字典/知识表。

        覆盖全部已启用绑定类（疾病/检验依据/药品/症状/检验项目/检查项目/治疗/手术/中医方剂 K_KNOWLEDGE TYPE=24 及用户自建绑定）：
        - 强契约类（Disease）：缺码或查无此码返回 ("", "")，由 sync_graph 拒推；
        - 其余已绑定类（含 LabBasis）：有 dict_term_code 时查业务表回填 (DICT_ID, DICT_NAME)，无码或未查到返回 None（不阻断同步）；
        - 未绑定 / 本地所见字典（ExamBasis）：返回 None（不写 DICT_ID 列）。
        """
        from app.services import dict_bindings, dict_sources

        label = str(node.get("label") or "").strip()
        if not label:
            return None
        strict = label in self._STRICT_ANCHOR_LABELS

        target = None
        configured_dict_code = ""
        try:
            binding = dict_bindings.binding_for(self.db, label)
            if binding is not None and binding.enabled and (binding.dict_code or binding.dict_table):
                target = dict_sources.resolve_sync_table(binding.dict_code, binding.dict_table)
                configured_dict_code = binding.dict_code
        except Exception as exc:
            logger.warning("dict_bindings lookup failed during sync (%s): %s", label, exc)

        if target is None:
            fallback = self._DICT_ID_TABLES.get(label)
            if fallback is not None:
                target = dict_sources.SyncDictTarget(fallback[0], fallback[1], None, "oracle_dict")

        if target is None:
            return None

        dict_term_code = str(node.get("dict_term_code") or "").strip()
        if not dict_term_code:
            return ("", "") if strict else None

        try:
            evidence = json.loads(node.get("evidence_json") or "{}")
        except (ValueError, TypeError):
            evidence = {}
        identity = evidence.get("dictionary") if isinstance(evidence, dict) else None
        if (isinstance(identity, dict) and identity.get("code") == dict_term_code and identity.get("business_id")
                and identity.get("dict_code") == node.get("dict_code")
                and (not configured_dict_code or configured_dict_code == node.get("dict_code"))):
            params = [identity["business_id"], dict_term_code]
            query = (f"SELECT ID, {target.name_col} FROM zycdss.{target.table} "
                     f"WHERE ID = :1 AND {target.code_col} = :2 AND VALID_FLAG = 1")
            if target.type_filter is not None:
                query += " AND TYPE = :3"
                params.append(target.type_filter)
            cur.execute(query, params)
            found = cur.fetchone()
            return (str(found[0]), str(found[1] or "")) if found else (("", "") if strict else None)

        if target.type_filter is not None:
            cur.execute(
                f"SELECT ID, {target.name_col} FROM zycdss.{target.table} "
                f"WHERE {target.code_col} = :1 AND TYPE = :2 AND VALID_FLAG = 1 AND ROWNUM = 1",
                (dict_term_code, target.type_filter),
            )
        else:
            cur.execute(
                f"SELECT ID, {target.name_col} FROM zycdss.{target.table} "
                f"WHERE {target.code_col} = :1 AND VALID_FLAG = 1 AND ROWNUM = 1",
                (dict_term_code,),
            )
        found = cur.fetchone()
        if not found:
            if strict:
                return ("", "")
            logger.warning(
                "sync dict lookup missed: label=%s table=%s code=%s",
                label, target.table, dict_term_code,
            )
            return None
        return (str(found[0]), str(found[1] or ""))

    def _find_neo_node(self, cur: Any, node: dict[str, Any]) -> int | None:
        """按 LABEL+NAME 查重（含已失效行）。

        失效行也参与匹配并复用：删除文档会把行置 VALID_FLAG=0，重传同一份
        文档再同步时若只认有效行，就会再插一行新 ID，同一疾病在 Oracle /
        Neo4j 里越积越多（旧行没人能关联、也就永远删不掉）。
        """
        cur.execute(
            "SELECT ID FROM (SELECT ID FROM zycdss.neo4j_node "
            "WHERE LABEL = :1 AND NAME = :2 "
            "ORDER BY VALID_FLAG DESC, CREATE_TIME DESC) WHERE ROWNUM = 1",
            (node["label"], node["name"]),
        )
        found = cur.fetchone()
        return int(found[0]) if found else None

    def _find_uncoded_neo_node(self, cur: Any, node: dict[str, Any]) -> int | None:
        """按 LABEL+NAME 找**没有标准码**的同名行（含已失效行）。

        鉴别诊断浅层端点可能先以无码最小节点写入业务库（PROPERTIES 无
        ``code``）；该病之后作为主病种带码同步时，``_find_neo_node_by_dict``
        按码查不到它——不兜底就会落同名两行。只认无码行，避免覆盖业务侧
        已有其他编码的手工节点（宁缺毋错）。
        """
        cur.execute(
            "SELECT ID FROM (SELECT ID FROM zycdss.neo4j_node "
            "WHERE LABEL = :1 AND NAME = :2 "
            "AND NVL(JSON_VALUE(PROPERTIES, '$.code'), '') = '' "
            "ORDER BY VALID_FLAG DESC, CREATE_TIME DESC) WHERE ROWNUM = 1",
            (node["label"], node["name"]),
        )
        found = cur.fetchone()
        return int(found[0]) if found else None

    def _find_neo_node_by_dict(self, cur: Any, node: dict[str, Any], dict_term_code: str) -> int | None:
        """Dedup by dictionary identity (template ``code`` in PROPERTIES).

        业务节点的标准编码写在模板字段 ``code``（9.5 万节点无一携带
        dictTermCode），字典身份查重必须查 ``$.code``；``$.dictTermCode``
        仅作为旧同步产物的兜底——同码名称变体（CKD/慢性肾脏病）归并到
        同一业务节点。同样包含已失效行（见 ``_find_neo_node``）。
        """
        cur.execute(
            "SELECT ID FROM (SELECT ID FROM zycdss.neo4j_node WHERE LABEL = :1 "
            "AND (JSON_VALUE(PROPERTIES, '$.code') = :2 "
            "     OR JSON_VALUE(PROPERTIES, '$.dictTermCode') = :3) "
            "ORDER BY VALID_FLAG DESC, CREATE_TIME DESC) WHERE ROWNUM = 1",
            (node["label"], dict_term_code, dict_term_code),
        )
        found = cur.fetchone()
        return int(found[0]) if found else None

    def _insert_neo_node(
        self, cur: Any, node: dict[str, Any], bid: int, batch_id: str, operator: str,
        doc_titles: dict[str, str] | None = None,
        identity: tuple[str | None, str | None] | None = None,
    ) -> None:
        dict_id, dict_name = identity if identity is not None else (
            self._resolve_dict_identity(cur, node) or (None, None)
        )
        cur.execute(
            "INSERT INTO zycdss.neo4j_node "
            "(ID, LABEL, NAME, PROPERTIES, DICT_ID, DICT_NAME, AUDIT_FLAG, AUDIT_OPERATOR, VERSION, "
            " SYNC_STATUS, VALID_FLAG, CREATE_TIME, CREATE_OPERATOR, BATCH_ID, CLASS_CODE) "
            "VALUES (:1, :2, :3, :4, :5, :6, 0, :7, 'MANUAL', 0, 1, SYSDATE, :8, :9, 'MANUAL')",
            (bid, node["label"], node["name"], self._node_properties(node, doc_titles),
             dict_id, dict_name, operator, operator, batch_id),
        )

    def _update_neo_node(
        self, cur: Any, node: dict[str, Any], bid: int, batch_id: str, operator: str,
        doc_titles: dict[str, str] | None = None,
        identity: tuple[str | None, str | None] | None = None,
    ) -> None:
        dict_id, dict_name = identity if identity is not None else (
            self._resolve_dict_identity(cur, node) or (None, None)
        )
        if dict_id is None:
            # 无字典身份的 label：不动 DICT_ID 列（存量 9.5 万节点维持原值）
            cur.execute(
                "UPDATE zycdss.neo4j_node SET LABEL = :1, NAME = :2, PROPERTIES = :3, "
                "SYNC_STATUS = 0, VALID_FLAG = 1, BATCH_ID = :4, MODIFY_TIME = SYSDATE, "
                "MODIFY_OPERATOR = :5 WHERE ID = :6",
                (node["label"], node["name"], self._node_properties(node, doc_titles), batch_id, operator, bid),
            )
        else:
            cur.execute(
                "UPDATE zycdss.neo4j_node SET LABEL = :1, NAME = :2, PROPERTIES = :3, "
                "DICT_ID = :4, DICT_NAME = :5, "
                "SYNC_STATUS = 0, VALID_FLAG = 1, BATCH_ID = :6, MODIFY_TIME = SYSDATE, "
                "MODIFY_OPERATOR = :7 WHERE ID = :8",
                (node["label"], node["name"], self._node_properties(node, doc_titles),
                 dict_id, dict_name, batch_id, operator, bid),
            )

    # 2026-11 图谱单源：依据边类型（属性在边上的两类关系）
    BASIS_REL_TYPES = {"DISEASE_HAS_LAB_BASIS", "DISEASE_HAS_EXAM_BASIS"}
    DIFFERENTIAL_REL_TYPES = {"DISEASE_HAS_DIFFERENTIAL"}

    @classmethod
    def _rel_properties(cls, rel: dict[str, Any], doc_titles: dict[str, str] | None = None) -> str:
        """Relationship PROPERTIES（依据边与普通边两套口径）。

        依据边（DISEASE_HAS_*_BASIS，2026-11 图谱单源）：输出 CDSS
        recommendBasis Cypher 消费的**平铺键**——direction|polarity/
        evidence_text/source_name/role/strength。缺省：role=SUPPORT、
        strength=1.0、EXAM polarity=POS。evidence_text 优先取本地逐字引句
        （完整原文；模型改写的 evidence_text 常只抄半句，如溶栓筛查表只留
        数值子句）；source_name 取文档标题（缺文档名才回落章节）。
        不输出嵌套对象，也不用 ``source`` 键
        （CDSS 同步器对 source 键做字符串拼接，嵌套会写坏 Neo4j 边）。

        普通边：维持原脱水口径（source/evidence 对象），不动存量语义。
        """
        props = json.loads(rel.get("properties_json") or "{}")
        if not isinstance(props, dict):
            props = {}
        doc_titles = doc_titles or {}
        doc_title = doc_titles.get(str(rel.get("doc_id") or "")) or ""
        try:
            raw = json.loads(rel.get("evidence_json") or "")
        except (json.JSONDecodeError, TypeError):
            raw = None
        quote = ""
        if isinstance(raw, dict):
            quote = str(raw.get("quote") or "").strip()
        elif isinstance(raw, list) and raw:
            quote = str(raw[0] or "").strip()

        rel_type = str(rel.get("relation_type") or "").strip()
        if rel_type in cls.BASIS_REL_TYPES:
            flat: dict[str, Any] = {}
            if rel_type == "DISEASE_HAS_LAB_BASIS":
                direction = str(props.get("direction") or "").strip().upper()
                if direction:
                    flat["direction"] = direction
            else:
                flat["polarity"] = str(props.get("polarity") or "POS").strip().upper() or "POS"
            flat["evidence_text"] = (quote or str(props.get("evidence_text") or ""))[:500]
            flat["source_name"] = doc_title or str(props.get("source_name") or "")
            flat["role"] = str(props.get("role") or "SUPPORT").strip().upper() or "SUPPORT"
            try:
                flat["strength"] = float(props.get("strength") or 1.0)
            except (TypeError, ValueError):
                flat["strength"] = 1.0
            return json.dumps(flat, ensure_ascii=False)

        if rel_type in cls.DIFFERENTIAL_REL_TYPES:
            priority = str(props.get("priority") or "").strip().upper()
            priority = priority if priority in {"MUST_RULE_OUT", "COMMON"} else "COMMON"
            flat = {
                "priority": priority,
                "overlap_points": str(props.get("overlap_points") or "")[:300],
                "diff_points": str(props.get("diff_points") or "")[:500],
                "key_tests": str(props.get("key_tests") or "")[:300],
                "evidence_text": (quote or str(props.get("evidence_text") or ""))[:500],
                "source_name": doc_title or str(props.get("source_name") or ""),
                "weight": 100 if priority == "MUST_RULE_OUT" else 60,
            }
            return json.dumps(flat, ensure_ascii=False)

        # 普通边：原脱水逻辑
        source: dict[str, Any] = {"doc": doc_title} if doc_title else {}
        evidence: dict[str, Any] = {}
        if isinstance(raw, dict):
            if quote:
                evidence = {"quote": quote[:200]}
                if raw.get("page_no"):
                    evidence["page"] = int(raw["page_no"])
                    source["page"] = int(raw["page_no"])
                if str(raw.get("section_title") or "").strip():
                    evidence["section"] = str(raw["section_title"])
                    source["section"] = str(raw["section_title"])
        elif quote:
            evidence = {"quote": quote[:200]}
        if source:
            props["source"] = source
        if evidence:
            props["evidence"] = evidence
        return json.dumps(props, ensure_ascii=False)

    def _find_neo_rel(self, cur: Any, rel: dict[str, Any], start_bid: int, end_bid: int) -> int | None:
        """按 LABEL+端点查重；依据边额外比 direction/polarity。

        同一 Disease 与同一 LabBasis 概念节点间可以有 HIGH/LOW 两条依据边
        （同一检验项不同方向各自成依据），只按端点查重会把第二条当更新
        吞掉——方向键入查重条件，两条边各归各行。已失效行同样参与匹配，
        避免重传后同一条边在新批次里再插一次（见 ``_find_neo_node``）。
        """
        rel_type = str(rel.get("relation_type") or "")
        if rel_type in self.BASIS_REL_TYPES:
            props = json.loads(rel.get("properties_json") or "{}")
            key = "direction" if rel_type == "DISEASE_HAS_LAB_BASIS" else "polarity"
            value = str((props or {}).get(key) or ("POS" if key == "polarity" else "")).strip().upper()
            cur.execute(
                "SELECT ID FROM (SELECT ID FROM zycdss.neo4j_relationship "
                "WHERE LABEL = :1 AND START_ID = :2 AND END_ID = :3 "
                "AND JSON_VALUE(PROPERTIES, '$." + key + "') = :4 "
                "ORDER BY VALID_FLAG DESC, CREATE_TIME DESC) WHERE ROWNUM = 1",
                (rel_type, start_bid, end_bid, value or None),
            )
        else:
            cur.execute(
                "SELECT ID FROM (SELECT ID FROM zycdss.neo4j_relationship "
                "WHERE LABEL = :1 AND START_ID = :2 AND END_ID = :3 "
                "ORDER BY VALID_FLAG DESC, CREATE_TIME DESC) WHERE ROWNUM = 1",
                (rel_type, start_bid, end_bid),
            )
        found = cur.fetchone()
        return int(found[0]) if found else None

    def _insert_neo_rel(
        self, cur: Any, rel: dict[str, Any], rid: int, start_bid: int, end_bid: int,
        endpoints: tuple[str, str, str, str], batch_id: str, operator: str,
        doc_titles: dict[str, str] | None = None,
    ) -> None:
        start_label, start_name, end_label, end_name = endpoints
        rel_cn_name = resolve_relation_cn_name(rel.get("relation_name"), rel.get("relation_type"))
        cur.execute(
            "INSERT INTO zycdss.neo4j_relationship "
            "(ID, LABEL, NAME, PROPERTIES, START_ID, START_LABEL, START_NAME, "
            " END_ID, END_LABEL, END_NAME, VERSION, SYNC_STATUS, VALID_FLAG, "
            " CREATE_TIME, CREATE_OPERATOR, BATCH_ID) "
            "VALUES (:1, :2, :3, :4, :5, :6, :7, :8, :9, :10, 'MANUAL', 0, 1, "
            " SYSDATE, :11, :12)",
            (
                rid, rel["relation_type"], rel_cn_name,
                self._rel_properties(rel, doc_titles), start_bid, start_label, start_name,
                end_bid, end_label, end_name, operator, batch_id,
            ),
        )

    def _update_neo_rel(
        self, cur: Any, rel: dict[str, Any], rid: int, start_bid: int, end_bid: int,
        endpoints: tuple[str, str, str, str], batch_id: str, operator: str,
        doc_titles: dict[str, str] | None = None,
    ) -> None:
        start_label, start_name, end_label, end_name = endpoints
        rel_cn_name = resolve_relation_cn_name(rel.get("relation_name"), rel.get("relation_type"))
        cur.execute(
            "UPDATE zycdss.neo4j_relationship SET LABEL = :1, NAME = :2, PROPERTIES = :3, "
            "START_ID = :4, START_LABEL = :5, START_NAME = :6, END_ID = :7, END_LABEL = :8, "
            "END_NAME = :9, SYNC_STATUS = 0, VALID_FLAG = 1, BATCH_ID = :10, "
            "MODIFY_TIME = SYSDATE, MODIFY_OPERATOR = :11 WHERE ID = :12",
            (
                rel["relation_type"], rel_cn_name,
                self._rel_properties(rel, doc_titles), start_bid, start_label, start_name,
                end_bid, end_label, end_name, batch_id, operator, rid,
            ),
        )

    @staticmethod
    def _rel_endpoints(
        rel: dict[str, Any], label_map: dict[str, str]
    ) -> tuple[str, str, str, str]:
        """(start_label, start_name, end_label, end_name) from the preloaded map."""
        return (
            label_map.get(rel["start_node_id"], ""), rel["start_node_name"],
            label_map.get(rel["end_node_id"], ""), rel["end_node_name"],
        )

    # ── 依据标准 + 组合规则同步（KG_STANDARDS / KG_RULES / KG_RULE_LEAVES）──
    # 执行侧约定：KG_RULE_LEAVES 已按依据标准展开判定参数（方向/倍数/百分位/
    # 绝对值），Java 执行器单表即可判定；KG_STANDARDS 保留权威口径+指南引句，
    # 供展示与审计。VALID_FLAG=0 表示平台侧已失效（拒绝/stale），执行端忽略。

    _RULE_TABLE_DDL: tuple[str, ...] = (
        """
        CREATE TABLE ZYCDSS.KG_STANDARDS (
            ID VARCHAR2(64) PRIMARY KEY,
            DISEASE_CODE VARCHAR2(64) NOT NULL,
            DISEASE_NAME VARCHAR2(200),
            ITEM_KIND VARCHAR2(16),
            ITEM_CODE VARCHAR2(128) NOT NULL,
            ITEM_NAME VARCHAR2(200),
            JUDGMENT_KIND VARCHAR2(32) NOT NULL,
            DIRECTION VARCHAR2(16),
            MULTIPLIER NUMBER(4),
            PERCENTILE NUMBER(4),
            OPERATOR VARCHAR2(4),
            THRESHOLD NUMBER(12,4),
            UNIT VARCHAR2(32),
            EVIDENCE_TEXT VARCHAR2(2000),
            SOURCE_NAME VARCHAR2(500),
            EDGE_ID VARCHAR2(64),
            POPULATION_SCOPE VARCHAR2(32),
            VERSION NUMBER(10) DEFAULT 1,
            VALID_FLAG NUMBER(1) DEFAULT 1,
            SYNC_SOURCE VARCHAR2(16) DEFAULT 'PLATFORM',
            BATCH_ID VARCHAR2(64),
            CREATE_TIME DATE,
            MODIFY_TIME DATE
        )
        """,
        """
        CREATE TABLE ZYCDSS.KG_RULES (
            ID VARCHAR2(64) PRIMARY KEY,
            DISEASE_CODE VARCHAR2(64) NOT NULL,
            DISEASE_NAME VARCHAR2(200),
            CONDITION_TEXT VARCHAR2(1000),
            MIN_HIT NUMBER(4) NOT NULL,
            LEAF_COUNT NUMBER(4),
            SOURCE_EDGE_IDS VARCHAR2(2000),
            LLM_REASON VARCHAR2(1000),
            RULE_CATEGORY VARCHAR2(32) DEFAULT 'suspected',
            LOGIC_MODE VARCHAR2(32) DEFAULT 'k_of_n',
            TIER VARCHAR2(32) DEFAULT 'confirm',
            BOOST_SCORE NUMBER(6,2) DEFAULT 25,
            TARGET_DISEASE_CODE VARCHAR2(64),
            TARGET_DISEASE_NAME VARCHAR2(200),
            PRIORITY VARCHAR2(32),
            DIFF_SUMMARY VARCHAR2(1000),
            POPULATION_SCOPE VARCHAR2(32),
            VERSION NUMBER(10) DEFAULT 1,
            VALID_FLAG NUMBER(1) DEFAULT 1,
            SYNC_SOURCE VARCHAR2(16) DEFAULT 'PLATFORM',
            BATCH_ID VARCHAR2(64),
            CREATE_TIME DATE,
            MODIFY_TIME DATE
        )
        """,
        """
        CREATE TABLE ZYCDSS.KG_RULE_LEAVES (
            ID VARCHAR2(64) PRIMARY KEY,
            RULE_ID VARCHAR2(64) NOT NULL,
            SEQ NUMBER(4) NOT NULL,
            ITEM_KIND VARCHAR2(16),
            ITEM_CODE VARCHAR2(128) NOT NULL,
            ITEM_NAME VARCHAR2(200),
            STANDARD_ID VARCHAR2(64),
            JUDGMENT_KIND VARCHAR2(32),
            DIRECTION VARCHAR2(16),
            MULTIPLIER NUMBER(4),
            PERCENTILE NUMBER(4),
            OPERATOR VARCHAR2(4),
            THRESHOLD NUMBER(12,4),
            UNIT VARCHAR2(32),
            EDGE_ID VARCHAR2(64),
            GROUP_NO NUMBER(4) DEFAULT 1,
            LEAF_ROLE VARCHAR2(32) DEFAULT 'MATCH',
            POPULATION_SCOPE VARCHAR2(32),
            VALID_FLAG NUMBER(1) DEFAULT 1,
            CREATE_TIME DATE
        )
        """,
    )

    _RULE_TABLE_ALTER_DDL = (
        "ALTER TABLE ZYCDSS.KG_STANDARDS ADD (POPULATION_SCOPE VARCHAR2(32))",
        "ALTER TABLE ZYCDSS.KG_RULES ADD (RULE_CATEGORY VARCHAR2(32) DEFAULT 'suspected')",
        "ALTER TABLE ZYCDSS.KG_RULES ADD (LOGIC_MODE VARCHAR2(32) DEFAULT 'k_of_n')",
        "ALTER TABLE ZYCDSS.KG_RULES ADD (TIER VARCHAR2(32) DEFAULT 'confirm')",
        "ALTER TABLE ZYCDSS.KG_RULES ADD (BOOST_SCORE NUMBER(6,2) DEFAULT 25)",
        "ALTER TABLE ZYCDSS.KG_RULES ADD (TARGET_DISEASE_CODE VARCHAR2(64))",
        "ALTER TABLE ZYCDSS.KG_RULES ADD (TARGET_DISEASE_NAME VARCHAR2(200))",
        "ALTER TABLE ZYCDSS.KG_RULES ADD (PRIORITY VARCHAR2(32))",
        "ALTER TABLE ZYCDSS.KG_RULES ADD (DIFF_SUMMARY VARCHAR2(1000))",
        "ALTER TABLE ZYCDSS.KG_RULES ADD (POPULATION_SCOPE VARCHAR2(32))",
        "ALTER TABLE ZYCDSS.KG_RULE_LEAVES ADD (GROUP_NO NUMBER(4) DEFAULT 1)",
        "ALTER TABLE ZYCDSS.KG_RULE_LEAVES ADD (LEAF_ROLE VARCHAR2(32) DEFAULT 'MATCH')",
        "ALTER TABLE ZYCDSS.KG_RULE_LEAVES ADD (POPULATION_SCOPE VARCHAR2(32))",
    )

    def _ensure_rule_tables(self, cur: Any) -> None:
        """建表并幂等补列：ORA-00955(表已存在) / ORA-01430(列已存在) 忽略。

        ORA-14411（DDL 与其他 DDL 并发）为瞬时冲突：标准/规则同步在前端是
        Promise.all 并行触发的（RuleWorkbench.handleSync），两个请求各开一条
        Oracle 连接同时执行本方法里的 ALTER，必然互撞。此处按指数退避重试，
        而不是把 14411 当作结构错误抛给调用方。
        """
        for ddl in self._RULE_TABLE_DDL:
            try:
                cur.execute(ddl)
            except Exception as exc:  # noqa: BLE001 - 逐条容错，非"已存在"才抛
                message = str(exc)
                if "ORA-00955" in message or "already exists" in message.lower():
                    continue
                raise
        for alter in self._RULE_TABLE_ALTER_DDL:
            for attempt in range(5):
                try:
                    cur.execute(alter)
                    break
                except Exception as exc:  # noqa: BLE001 - 列已存在忽略；14411 退避重试
                    message = str(exc)
                    lower = message.lower()
                    if "ORA-01430" in message or "already exists" in lower or "duplicate column" in lower:
                        break
                    if "ORA-14411" in message and attempt < 4:
                        time.sleep(0.2 * (attempt + 1))
                        continue
                    raise

    @staticmethod
    def _judgment_columns(judgment: dict[str, Any]) -> tuple[Any, ...]:
        """判定口径 → Oracle 列值（供 KG_STANDARDS 与 KG_RULE_LEAVES 复用）。"""
        kind = str(judgment.get("kind") or "")
        direction = str(judgment.get("direction") or "") or None
        multiplier = judgment.get("multiplier")
        percentile = judgment.get("percentile")
        operator = str(judgment.get("operator") or "") or None
        threshold = judgment.get("value")
        unit = str(judgment.get("unit") or "") or None
        if kind == "direction":
            multiplier = percentile = threshold = None
            operator = unit = None
        return (kind, direction, multiplier, percentile, operator, threshold, unit)

    def _load_active_standards(
        self,
        standard_ids: list[str] | None = None,
        disease_code: str | None = None,
    ) -> list[dict[str, Any]]:
        with self.db.connect() as conn:
            sql = (
                "SELECT basis_standards.*, (SELECT title FROM documents d "
                "WHERE d.id = basis_standards.doc_id) AS doc_title "
                "FROM basis_standards WHERE status = 'active' AND EXISTS "
                "(SELECT 1 FROM kg_relationships r WHERE r.id=basis_standards.edge_id "
                "AND r.status='active' AND kg_supported(r.evidence_json, r.relation_type, r.doc_id, "
                "r.start_node_name, r.end_node_name, r.properties_json))"
            )
            params: list[Any] = []
            if standard_ids:
                sql += f" AND id IN ({','.join('?' * len(standard_ids))})"
                params.extend(standard_ids)
            if disease_code:
                sql += " AND disease_code = ?"
                params.append(disease_code)
            rows = [dict(row) for row in conn.execute(sql, params)]
            # 原文抽取的章节名（如“正文”）不能作为 CDSS 的指南书名。
            for row in rows:
                title = str(row.pop("doc_title", None) or "").strip()
                if title and str(row.get("source_name") or "").strip() in ("", "正文", "全文"):
                    row["source_name"] = title
            invalid = invalid_standard_ids(conn, (row["id"] for row in rows))
            return [row for row in rows if row["id"] not in invalid and not standard_requires_context(row)]

    def _load_active_rules(
        self,
        rule_ids: list[str] | None = None,
        doc_id: str | None = None,
        disease_code: str | None = None,
        rule_category: str | None = None,
    ) -> list[dict[str, Any]]:
        from app.services.rule_generation_service import format_condition_text

        with self.db.connect() as conn:
            sql = "SELECT * FROM generated_rules WHERE status = 'active'"
            params: list[Any] = []
            if rule_ids:
                sql += f" AND id IN ({','.join('?' * len(rule_ids))})"
                params.extend(rule_ids)
            if doc_id:
                sql += " AND doc_id = ?"
                params.append(doc_id)
            if disease_code:
                sql += " AND disease_code = ?"
                params.append(disease_code)
            if rule_category:
                sql += " AND COALESCE(NULLIF(rule_category, ''), 'suspected') = ?"
                params.append(str(rule_category).strip().lower())
            rows = [dict(r) for r in conn.execute(sql, params).fetchall()]
            std_ids = set()
            for row in rows:
                row["condition"] = json.loads(row.get("condition_json") or "{}")
                for leaf in row["condition"].get("leaves", []):
                    if leaf.get("standard_id"):
                        std_ids.add(leaf["standard_id"])
            std_rows: dict[str, dict[str, Any]] = {}
            if std_ids:
                placeholders = ",".join("?" * len(std_ids))
                for r in conn.execute(
                    f"SELECT * FROM basis_standards WHERE id IN ({placeholders})", list(std_ids)
                ).fetchall():
                    std_rows[r["id"]] = dict(r)
            invalid = invalid_standard_ids(conn, std_ids)
            referenced = set()
            for row in rows:
                ids = set(json.loads(row.get("source_edge_ids") or "[]"))
                for leaf in row["condition"].get("leaves", []):
                    ids.add(leaf.get("edge_id"))
                    ids.add(std_rows.get(leaf.get("standard_id"), {}).get("edge_id"))
                row["_edges"] = ids - {None, ""}
                referenced.update(row["_edges"])
            blocked_edges = referenced - {r[0] for r in conn.execute(
                "SELECT id FROM kg_relationships WHERE id IN (SELECT value FROM json_each(?)) "
                "AND status='active' AND kg_supported(evidence_json, relation_type, doc_id, "
                "start_node_name, end_node_name, properties_json)",
                (json.dumps(list(referenced)),),
            )}
        valid_rows: list[dict[str, Any]] = []
        for row in rows:
            if (row.pop("_edges") & blocked_edges or execution_flags(row)
                    or standard_link_flags(row, row["condition"], std_rows, invalid)):
                continue
            leaves = row["condition"].get("leaves", [])
            # 安全门禁：若叶子引用的本地标准存在但已非 active（如被改口径退回待审或被拒绝），拦截该规则外发
            blocked = False
            for leaf in leaves:
                sid = leaf.get("standard_id")
                if sid and (sid not in std_rows or std_rows[sid].get("status") != "active"
                            or standard_requires_context(std_rows[sid])):
                    blocked = True
                    break
            if blocked:
                continue
            row["rule_category"] = str(row.get("rule_category") or "suspected").strip().lower()
            row["condition_text"] = format_condition_text(row["condition"], row)
            for leaf in leaves:
                std = std_rows.get(leaf.get("standard_id") or "", {})
                leaf["item_kind"] = leaf.get("item_kind") or std.get("item_kind") or ("symptom" if not leaf.get("standard_id") else "lab")
            valid_rows.append(row)
        return valid_rows

    @staticmethod
    def _extract_sync_source(row: Any) -> str:
        """从 SELECT ID, SYNC_SOURCE 返回行解析业务库归属（兼容单列测试桩默认 PLATFORM）。"""
        if isinstance(row, dict):
            raw = row.get("SYNC_SOURCE") if "SYNC_SOURCE" in row else row.get("sync_source")
            return str(raw or "PLATFORM").strip().upper() or "PLATFORM"
        if isinstance(row, (list, tuple)) and len(row) >= 2:
            return str(row[1] or "PLATFORM").strip().upper() or "PLATFORM"
        return "PLATFORM"

    def _invalidate_missing(
        self,
        cur: Any,
        table: str,
        active_ids: set[str],
        disease_code: str | None = None,
        rule_category: str | None = None,
    ) -> int:
        """Oracle 中平台同步过、但本地已不 active 的行置 VALID_FLAG=0（支持按病种与规则分类限定范围）。

        以业务库为主：
        - 仅处理 SYNC_SOURCE = 'PLATFORM' 的行，不触碰 BIZ_OVERRIDE / MANUAL；
        - 失效 KG_STANDARDS 前保护仍被有效业务接管/手工规则引用的标准。
        """
        extra_guard = ""
        if table.upper() == "KG_STANDARDS":
            extra_guard = (
                " AND NOT EXISTS ("
                "SELECT 1 FROM ZYCDSS.KG_RULE_LEAVES l "
                "JOIN ZYCDSS.KG_RULES r ON r.ID = l.RULE_ID "
                "WHERE l.STANDARD_ID = ZYCDSS.KG_STANDARDS.ID "
                "AND l.VALID_FLAG = 1 AND r.VALID_FLAG = 1 "
                "AND NVL(r.SYNC_SOURCE, 'PLATFORM') <> 'PLATFORM')"
            )
        sql = f"SELECT ID FROM ZYCDSS.{table} WHERE VALID_FLAG = 1 AND SYNC_SOURCE = 'PLATFORM'"
        params: list[Any] = []
        if disease_code:
            sql += f" AND DISEASE_CODE = :{len(params) + 1}"
            params.append(disease_code)
        if table.upper() == "KG_RULES" and rule_category:
            sql += f" AND NVL(RULE_CATEGORY, 'suspected') = :{len(params) + 1}"
            params.append(str(rule_category).strip().lower())
        sql += extra_guard
        if params:
            cur.execute(sql, tuple(params))
        else:
            cur.execute(sql)
        rows = cur.fetchall() or []
        invalidated = 0
        for row in rows:
            row_id = row["ID"] if isinstance(row, dict) else row[0]
            if str(row_id) in active_ids:
                continue
            cur.execute(
                f"UPDATE ZYCDSS.{table} SET VALID_FLAG = 0, MODIFY_TIME = SYSDATE "
                f"WHERE ID = :1 AND NVL(SYNC_SOURCE, 'PLATFORM') = 'PLATFORM'",
                (row_id,),
            )
            invalidated += 1
        return invalidated

    def sync_standards(
        self,
        standard_ids: list[str] | None = None,
        disease_code: str | None = None,
        dry_run: bool = False,
    ) -> dict[str, Any]:
        """依据标准 → ZYCDSS.KG_STANDARDS（幂等 upsert + 业务库接管保护 + 按范围安全失效传播）。"""
        standards = self._load_active_standards(standard_ids, disease_code=disease_code)
        if dry_run:
            return {
                "target": "zycdss.kg_standards",
                "total": len(standards),
                "status": "preview",
                "preview": [
                    {
                        "id": s["id"],
                        "disease": s["disease_name"],
                        "item": s["item_name"],
                        "population_scope": s.get("population_scope") or "",
                        "judgment": json.loads(s["judgment_json"] or "{}"),
                        "status": s["status"],
                    }
                    for s in standards[:20]
                ],
            }
        batch_id = str(uuid.uuid4())
        inserted = updated = 0
        skipped_locked: list[dict[str, str]] = []
        failed: list[dict[str, str]] = []
        log_entries: list[tuple[str, str, str]] = []
        conn = self._connect()
        try:
            cur = conn.cursor()
            self._ensure_rule_tables(cur)
            for s in standards:
                judgment = json.loads(s.get("judgment_json") or "{}")
                kind, direction, multiplier, percentile, operator, threshold, unit = (
                    self._judgment_columns(judgment)
                )
                try:
                    cur.execute("SELECT ID, SYNC_SOURCE FROM ZYCDSS.KG_STANDARDS WHERE ID = :1", (s["id"],))
                    exists = cur.fetchone()
                    if exists:
                        sync_source = self._extract_sync_source(exists)
                        if sync_source != "PLATFORM":
                            skipped_locked.append({
                                "id": s["id"],
                                "item": str(s.get("item_name") or ""),
                                "sync_source": sync_source,
                                "reason": "已在业务库人工修改或维护，以业务库为准跳过覆盖",
                            })
                            continue
                        pop_scope = str(s.get("population_scope") or "").strip() or None
                        cur.execute(
                            "UPDATE ZYCDSS.KG_STANDARDS SET DISEASE_CODE = :1, DISEASE_NAME = :2, "
                            "ITEM_KIND = :3, ITEM_CODE = :4, ITEM_NAME = :5, JUDGMENT_KIND = :6, "
                            "DIRECTION = :7, MULTIPLIER = :8, PERCENTILE = :9, OPERATOR = :10, "
                            "THRESHOLD = :11, UNIT = :12, EVIDENCE_TEXT = :13, SOURCE_NAME = :14, "
                            "EDGE_ID = :15, POPULATION_SCOPE = :16, VALID_FLAG = 1, VERSION = NVL(VERSION, 1) + 1, "
                            "BATCH_ID = :17, MODIFY_TIME = SYSDATE WHERE ID = :18",
                            (
                                s["disease_code"], s["disease_name"], s["item_kind"], s["item_code"],
                                s["item_name"], kind, direction, multiplier, percentile, operator,
                                threshold, unit, s.get("evidence_text"), s.get("source_name"),
                                s.get("edge_id"), pop_scope, batch_id, s["id"],
                            ),
                        )
                        updated += 1
                    else:
                        pop_scope = str(s.get("population_scope") or "").strip() or None
                        cur.execute(
                            "INSERT INTO ZYCDSS.KG_STANDARDS "
                            "(ID, DISEASE_CODE, DISEASE_NAME, ITEM_KIND, ITEM_CODE, ITEM_NAME, "
                            " JUDGMENT_KIND, DIRECTION, MULTIPLIER, PERCENTILE, OPERATOR, THRESHOLD, "
                            " UNIT, EVIDENCE_TEXT, SOURCE_NAME, EDGE_ID, POPULATION_SCOPE, VERSION, VALID_FLAG, "
                            " SYNC_SOURCE, BATCH_ID, CREATE_TIME) "
                            "VALUES (:1, :2, :3, :4, :5, :6, :7, :8, :9, :10, :11, :12, :13, :14, "
                            " :15, :16, :17, 1, 1, 'PLATFORM', :18, SYSDATE)",
                            (
                                s["id"], s["disease_code"], s["disease_name"], s["item_kind"],
                                s["item_code"], s["item_name"], kind, direction, multiplier,
                                percentile, operator, threshold, unit, s.get("evidence_text"),
                                s.get("source_name"), s.get("edge_id"), pop_scope, batch_id,
                            ),
                        )
                        inserted += 1
                    log_entries.append((s["id"], "zycdss.kg_standards", s["id"]))
                except Exception as exc:  # noqa: BLE001
                    logger.exception("sync standard %s failed", s.get("id"))
                    failed.append({"id": s["id"], "item": s.get("item_name"), "reason": str(exc)})
            invalidated = 0
            if standard_ids is None:
                invalidated = self._invalidate_missing(
                    cur, "KG_STANDARDS", {s["id"] for s in standards}, disease_code=disease_code
                )
            conn.commit()
        finally:
            conn.close()
        if log_entries:
            self._record_sync_log("kg_standard", log_entries, batch_id)
        return {
            "target": "zycdss.kg_standards",
            "total": len(standards),
            "inserted": inserted,
            "updated": updated,
            "invalidated": invalidated,
            "skipped_locked": len(skipped_locked),
            "skipped_items": skipped_locked,
            "failed": failed,
            "batch_id": batch_id,
            "status": "success" if not failed else "partial",
        }

    def sync_rules(
        self,
        rule_ids: list[str] | None = None,
        doc_id: str | None = None,
        disease_code: str | None = None,
        rule_category: str | None = None,
        dry_run: bool = False,
    ) -> dict[str, Any]:
        """组合规则 + 叶子（判定参数已展开）→ ZYCDSS.KG_RULES / KG_RULE_LEAVES（尊重业务库接管）。"""
        rules = self._load_active_rules(
            rule_ids, doc_id, disease_code=disease_code, rule_category=rule_category
        )
        if dry_run:
            return {
                "target": "zycdss.kg_rules / zycdss.kg_rule_leaves",
                "total": len(rules),
                "status": "preview",
                "preview": [
                    {
                        "id": r["id"],
                        "rule_category": r.get("rule_category") or "suspected",
                        "disease": r["disease_name"],
                        "target_disease": r.get("target_disease_name") or "",
                        "condition_text": r.get("condition_text"),
                        "min_hit": r["min_hit"],
                        "leaves": [
                            {"code": l["lab_code"], "leaf_role": l.get("leaf_role") or "MATCH", "judgment": l.get("judgment")}
                            for l in r["condition"].get("leaves", [])
                        ],
                    }
                    for r in rules[:20]
                ],
            }
        batch_id = str(uuid.uuid4())
        inserted = updated = 0
        leaf_count = 0
        skipped_locked: list[dict[str, str]] = []
        failed: list[dict[str, str]] = []
        log_entries: list[tuple[str, str, str]] = []
        conn = self._connect()
        try:
            cur = conn.cursor()
            self._ensure_rule_tables(cur)
            # 回归（复查实报）：ROLLBACK TO SAVEPOINT 自身失败（连接断/会话
            # 级错误）时事务已不可信，绝不能再走末尾 commit 把半条规则落库。
            # 毒化标志置位后：停止处理剩余规则、整体回滚、status=error。
            txn_broken = False
            txn_broken_reason = ""
            for rule in rules:
                leaves = rule["condition"].get("leaves", [])
            # 回归 2026-11 评审：一条规则 = 头 INSERT/UPDATE + DELETE 叶子
            # + N 叶 INSERT 的多语句序列；原先逐条 try/catch 但末尾统一
            # commit，叶 INSERT 失败后已执行的头写入/DELETE 仍落库，Oracle
            # 出现缺叶规则。改为每条规则前 SAVEPOINT，异常时回滚到该点，
            # 保证单条规则的原子性。成功后不显式 RELEASE：oracledb thin 模式下
            # 该语句每次都报 ORA-00900，而同名 SAVEPOINT 在下一条规则前重建、
            # 以及事务提交时都会自动释放，不需要单独释放。
                cur.execute("SAVEPOINT sp_rule")
                # 异常回滚时用于回退计数的基线（在 try 外初始化，避免部分失败路径 NameError）
                head_is_insert = False
                rule_leaf_base = leaf_count
                try:
                    cur.execute("SELECT ID, SYNC_SOURCE FROM ZYCDSS.KG_RULES WHERE ID = :1", (rule["id"],))
                    exists = cur.fetchone()
                    if exists:
                        sync_source = self._extract_sync_source(exists)
                        if sync_source != "PLATFORM":
                            skipped_locked.append({
                                "id": rule["id"],
                                "disease": str(rule.get("disease_name") or ""),
                                "sync_source": sync_source,
                                "reason": "已在业务库人工修改或停用，以业务库为准跳过覆盖",
                            })
                            continue
                    cond = rule["condition"]
                    rule_cat = str(rule.get("rule_category") or "suspected").strip().lower()
                    logic_mode = str(cond.get("logic_mode") or ("differential" if rule_cat == "differential" else "k_of_n"))
                    tier = str(cond.get("tier") or "confirm")
                    boost_score = float(cond.get("boost_score") or (25 if tier == "early" else 35))
                    target_code = str(rule.get("target_disease_code") or cond.get("target_disease_code") or "").strip() or None
                    target_name = str(rule.get("target_disease_name") or cond.get("target_disease_name") or "").strip() or None
                    priority = str(rule.get("priority") or cond.get("priority") or "").strip() or None
                    diff_summary = str(rule.get("diff_summary") or "").strip()[:1000] or None
                    rule_scope = str(rule.get("population_scope") or cond.get("population_scope") or "").strip() or None
                    values = (
                        rule["disease_code"], rule["disease_name"], rule.get("condition_text"),
                        int(rule["min_hit"]), len(leaves),
                        str(rule.get("source_edge_ids") or "[]"),
                        rule.get("llm_reason"), batch_id,
                        rule_cat, logic_mode, tier, boost_score,
                        target_code, target_name, priority, diff_summary, rule_scope,
                    )
                    if exists:
                        cur.execute(
                            "UPDATE ZYCDSS.KG_RULES SET DISEASE_CODE = :1, DISEASE_NAME = :2, "
                            "CONDITION_TEXT = :3, MIN_HIT = :4, LEAF_COUNT = :5, "
                            "SOURCE_EDGE_IDS = :6, LLM_REASON = :7, VALID_FLAG = 1, "
                            "VERSION = NVL(VERSION, 1) + 1, BATCH_ID = :8, "
                            "RULE_CATEGORY = :9, LOGIC_MODE = :10, TIER = :11, BOOST_SCORE = :12, "
                            "TARGET_DISEASE_CODE = :13, TARGET_DISEASE_NAME = :14, PRIORITY = :15, "
                            "DIFF_SUMMARY = :16, POPULATION_SCOPE = :17, MODIFY_TIME = SYSDATE WHERE ID = :18",
                            (*values, rule["id"]),
                        )
                        updated += 1
                    else:
                        head_is_insert = True
                        cur.execute(
                            "INSERT INTO ZYCDSS.KG_RULES "
                            "(ID, DISEASE_CODE, DISEASE_NAME, CONDITION_TEXT, MIN_HIT, LEAF_COUNT, "
                            " SOURCE_EDGE_IDS, LLM_REASON, VERSION, VALID_FLAG, SYNC_SOURCE, "
                            " BATCH_ID, RULE_CATEGORY, LOGIC_MODE, TIER, BOOST_SCORE, "
                            " TARGET_DISEASE_CODE, TARGET_DISEASE_NAME, PRIORITY, DIFF_SUMMARY, POPULATION_SCOPE, CREATE_TIME) "
                            "VALUES (:1, :2, :3, :4, :5, :6, :7, :8, 1, 1, 'PLATFORM', :9, "
                            " :10, :11, :12, :13, :14, :15, :16, :17, :18, SYSDATE)",
                            (rule["id"], *values),
                        )
                        inserted += 1
                    cur.execute("DELETE FROM ZYCDSS.KG_RULE_LEAVES WHERE RULE_ID = :1", (rule["id"],))
                    for seq, leaf in enumerate(leaves):
                        judgment = leaf.get("judgment") or {}
                        kind, direction, multiplier, percentile, operator, threshold, unit = (
                            self._judgment_columns(judgment)
                        )
                        group_no = int(leaf.get("group_no") or (seq + 1))
                        leaf_role = str(leaf.get("leaf_role") or ("SUPPORT_TARGET" if rule_cat == "differential" else "MATCH")).upper()
                        leaf_scope = str(leaf.get("population_scope") or "").strip() or None
                        cur.execute(
                            "INSERT INTO ZYCDSS.KG_RULE_LEAVES "
                            "(ID, RULE_ID, SEQ, ITEM_KIND, ITEM_CODE, ITEM_NAME, STANDARD_ID, "
                            " JUDGMENT_KIND, DIRECTION, MULTIPLIER, PERCENTILE, OPERATOR, "
                            " THRESHOLD, UNIT, EDGE_ID, GROUP_NO, LEAF_ROLE, POPULATION_SCOPE, VALID_FLAG, CREATE_TIME) "
                            "VALUES (:1, :2, :3, :4, :5, :6, :7, :8, :9, :10, :11, :12, :13, "
                            " :14, :15, :16, :17, :18, 1, SYSDATE)",
                            (
                                f"{rule['id']}_{seq}", rule["id"], seq,
                                leaf.get("item_kind") or "lab", leaf["lab_code"],
                                leaf.get("lab_name"), leaf.get("standard_id"), kind, direction,
                                multiplier, percentile, operator, threshold, unit,
                                leaf.get("edge_id"), group_no, leaf_role, leaf_scope,
                            ),
                        )
                        leaf_count += 1
                    log_entries.append((rule["id"], "zycdss.kg_rules", rule["id"]))
                except Exception as exc:  # noqa: BLE001
                    # 回滚本条规则已执行的部分写入，避免缺叶规则落库；
                    # 计数同步回退（含已写入的头与叶子），保证返回值与库内一致
                    try:
                        cur.execute("ROLLBACK TO SAVEPOINT sp_rule")
                    except Exception as rollback_exc:  # noqa: BLE001
                        logger.exception(
                            "rollback to savepoint failed for rule %s: %s", rule.get("id"), rollback_exc
                        )
                        txn_broken = True
                        txn_broken_reason = (
                            f"规则 {rule.get('id')} 写入失败且回滚失败（{rollback_exc}），"
                            "已整体回滚本次同步"
                        )
                        failed.append({
                            "id": rule["id"], "disease": rule.get("disease_name"),
                            "reason": f"{exc}; 回滚失败: {rollback_exc}",
                        })
                        break
                    if head_is_insert:
                        inserted -= 1
                    else:
                        updated -= 1
                    leaf_count = rule_leaf_base
                    logger.exception("sync rule %s failed", rule.get("id"))
                    failed.append({"id": rule["id"], "disease": rule.get("disease_name"), "reason": str(exc)})
            invalidated = 0
            if txn_broken:
                conn.rollback()
                # 复查实报：整批撤销后「已写入」计数与同步日志必须归零——
                # 它们描述的是提交结果，而提交并未发生；残留计数会让
                # 对账与运维误判业务库里存在这些行。
                inserted = 0
                updated = 0
                leaf_count = 0
                log_entries = []
            else:
                if rule_ids is None and doc_id is None:
                    invalidated = self._invalidate_missing(
                        cur,
                        "KG_RULES",
                        {r["id"] for r in rules},
                        disease_code=disease_code,
                        rule_category=rule_category,
                    )
                conn.commit()
        finally:
            conn.close()
        if log_entries:
            self._record_sync_log("kg_rule", log_entries, batch_id)
        status = "error" if txn_broken else ("success" if not failed else "partial")
        result = {
            "target": "zycdss.kg_rules / zycdss.kg_rule_leaves",
            "total": len(rules),
            "inserted": inserted,
            "updated": updated,
            "leaves": leaf_count,
            "invalidated": invalidated,
            "skipped_locked": len(skipped_locked),
            "skipped_items": skipped_locked,
            "failed": failed,
            "batch_id": batch_id,
            "status": status,
        }
        if txn_broken_reason:
            result["message"] = txn_broken_reason
        return result
