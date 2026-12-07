"""Combination-rule draft generation from reviewed basis edges.

流水线位置（2026-11 依据组合规则，方案定稿 v2）：

    指南 PDF → 抽取 → 依据边(DISEASE_HAS_LAB/EXAM_BASIS, active)
                        │
                        ▼ 本服务
              LLM 起草（哪些依据可组合、引句里有无阈值倍数）
                        │
                        ▼ 硬闸（代码，不信任 LLM）
              generated_rules(status=pending, 带血缘)
                        │ 医学专员审批（可删减叶子/调 min_hit，不可加条件）
                        ▼
              approved → 由 business_sync_service 同步到
              Oracle KG_RULES / KG_RULE_LEAVES（独立表，不进 neo4j_*，
              不进 R_RULES）——CDSS 侧用一条 SQL 计数执行。

设计纪律（与受控抽取同源）：
- LLM 只起草，不拍板：叶子必须来自输入的依据边（防幻觉），概念码必须在
  白名单内，数量有上限；落 pending 等人审。
- 血缘完整：每条草稿带 source_edge_ids + evidence_texts，审批人核对的是
  "指南确实这么写了"，不是 LLM 的想象力。
- 幂等：dedup_key = hash(疾病码 + 排序后叶子集)。重跑内容不变则跳过；
  依据边内容变化（content_hash 不同）→ 已批规则置 stale 复审。
- 阈值倍数只从引句原文识别（"超过N倍/大于N倍"），LLM 不得发明数值。
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
import uuid
import unicodedata
from typing import Any

from app.clients.llm_client import LLMClient
from app.db.database import Database
from app.db.schema import ensure_once

logger = logging.getLogger("zoe-cdss")

# 判定语义统一走 app.services.judgment（单一实现）；本服务只做组合。
from app.services.judgment import DIRECTIONS, evaluate_judgment, infer_lab_reference_range, judgment_text

# 依据边类型 → 方向属性键（与 knowledge_center_service.basis_edge_prop 同口径）
BASIS_EDGE_PROP = {
    "DISEASE_HAS_LAB_BASIS": "direction",
    "DISEASE_HAS_EXAM_BASIS": "polarity",
}

# 组合上限（engine v2 教训：无上限会生成几十条无意义组合）
MIN_LEAVES = 2
MAX_LEAVES = 4
# 每疾病草稿上限：防止单一疾病刷屏审核台
MAX_RULES_PER_DISEASE = 3
# 单次 LLM 调用超时（秒）
_LLM_TIMEOUT = 60

# 只认 role=DIAGNOSTIC 的边参与组合（MONITOR/SUPPORT 是随访/佐证，不构成组合判定）
_REQUIRED_ROLE = "DIAGNOSTIC"

# 低特异性通用心电图/检查所见：单独 1 项搭配症状时不能构成「确诊级（confirm +35）」规则，
# 硬闸自动降级为「早期疑似（early +25）」（例如肥厚型心肌病的「病理性Q波 + 晕厥/呼吸困难」）。
_LOW_SPECIFICITY_EXAM_NAMES = frozenset({
    "病理性q波", "异常q波", "q波",
    "t波倒置", "t波改变", "t波低平",
    "st段压低", "st-t改变", "st段改变",
    "左束支传导阻滞", "右束支传导阻滞", "完全性左束支传导阻滞", "完全性右束支传导阻滞",
    "心室壁瘤", "电轴左偏", "电轴右偏", "异常p波",
})

# 规则质量标记：命中任一条，同步时的自动确认就跳过这条规则，留在待审
FLAG_OR_INTENT_MISMATCH = "or_intent_mismatch"
FLAG_UPSTREAM_EDGE_MISSING = "upstream_edge_missing"
FLAG_UPSTREAM_EDGE_INACTIVE = "upstream_edge_inactive"
FLAG_UPSTREAM_EDGE_NOT_DIAGNOSTIC = "upstream_edge_not_diagnostic"
FLAG_LEAF_STANDARD_MISSING = "leaf_standard_missing"
FLAG_LEAF_STANDARD_REJECTED = "leaf_standard_rejected"
FLAG_LEAF_STANDARD_BLOCKED = "leaf_standard_blocked"
RULE_GATE_FLAGS = {
    FLAG_OR_INTENT_MISMATCH, FLAG_UPSTREAM_EDGE_MISSING, FLAG_UPSTREAM_EDGE_INACTIVE,
    FLAG_UPSTREAM_EDGE_NOT_DIAGNOSTIC, FLAG_LEAF_STANDARD_MISSING, FLAG_LEAF_STANDARD_REJECTED,
    FLAG_LEAF_STANDARD_BLOCKED,
}
RULE_FLAG_LABELS = {
    FLAG_OR_INTENT_MISMATCH: "说明写的是任一满足，规则却是全部满足",
    FLAG_UPSTREAM_EDGE_MISSING: "依据边已删除",
    FLAG_UPSTREAM_EDGE_INACTIVE: "依据边未入图",
    FLAG_UPSTREAM_EDGE_NOT_DIAGNOSTIC: "依据边不是诊断依据",
    FLAG_LEAF_STANDARD_MISSING: "引用的单项标准已不存在",
    FLAG_LEAF_STANDARD_REJECTED: "引用的单项标准已被驳回",
    FLAG_LEAF_STANDARD_BLOCKED: "引用的单项标准被质量闸拦下",
}
# 模型说明里的「任一 / 或」：互替关系没有落成分组时，规则结构和模型意图相反
_OR_INTENT = re.compile(r"任一|任意|任何一|其中之一|或")
_DIRECTION_TAILS = set("上下高低增减升降")
_SUFFIX_WORDS = re.compile(r"(增高|升高|降低|下降|减低|增加|减少|阳性|阴性|偏高|偏低|异常)+$")


def _json_object(value: Any) -> dict[str, Any]:
    if isinstance(value, dict):
        return value
    try:
        loaded = json.loads(value or "{}")
    except (TypeError, ValueError):
        return {}
    return loaded if isinstance(loaded, dict) else {}


def _json_list(value: Any) -> list[Any]:
    if isinstance(value, list):
        return value
    try:
        loaded = json.loads(value or "[]")
    except (TypeError, ValueError):
        return []
    return loaded if isinstance(loaded, list) else []


def _alt_stem(name: str) -> str:
    stem = re.sub(r"[\s\-_·（）()\"'“”]+", "", unicodedata.normalize("NFKC", str(name or "")).lower())
    return _SUFFIX_WORDS.sub("", stem)


def _alternatives(a: dict[str, Any], b: dict[str, Any]) -> bool:
    """两项是不是同一指标/同概念族的替代表述（肌钙蛋白/I/T，或同 concept_family 的室间隔肥厚/左心室壁增厚）。

    优先比对字典元数据 concept_family（全科室可配置，零硬编码）；无元数据时回落字面同干判断。
    """
    if a.get("item_kind") != b.get("item_kind"):
        return False
    fam_a = str(a.get("concept_family") or "").strip().lower()
    fam_b = str(b.get("concept_family") or "").strip().lower()
    if fam_a and fam_a == fam_b:
        return True
    sa, sb = _alt_stem(a.get("lab_name")), _alt_stem(b.get("lab_name"))
    if not sa or not sb or sa == sb:
        return False
    if sa.startswith(sb) or sb.startswith(sa):
        shorter, longer = sorted((sa, sb), key=len)
        tail = longer[len(shorter):]
        return len(shorter) >= 3 and len(tail) <= 6 and not (set(tail) & _DIRECTION_TAILS)
    common = 0
    for ca, cb in zip(sa, sb):
        if ca != cb:
            break
        common += 1
    ascii_pair = sa.isascii() and sb.isascii()
    if common < 4 and not (ascii_pair and common >= 3 and len(sa) - common == 1 and len(sb) - common == 1):
        return False
    tails = sa[common:] + sb[common:]
    return len(sa) - common <= 4 and len(sb) - common <= 4 and not (set(tails) & _DIRECTION_TAILS)


def _flag_label(flag: str) -> str:
    from app.services.judgment import STANDARD_FLAG_LABELS

    return RULE_FLAG_LABELS.get(flag) or STANDARD_FLAG_LABELS.get(flag) or flag

def _normalize_term_code(name: str) -> str:
    """节点名 → 归一化码：去空白/全角括号内容保留、转小写。

    与 ExamBasis 生产码域（归一化所见名）同构：'ST段抬高(弓背向上)' →
    'st段抬高(弓背向上)'。执行端对码不命中即静默不触发，错码无副作用。
    """
    return re.sub(r"\s+", "", str(name or "")).lower()


def _utc_now() -> str:
    from app.db.database import utc_now

    return utc_now()


def _dedup_key(disease_code: str, leaves: list[dict[str, Any]]) -> str:
    """Stable identity of a rule = disease + sorted source-edge set.

    概念（direction→ABOVE_ULN_N 等）不进 identity：依据边语义变化时
    dedup_key 命中同一条规则，content_hash 不同 → 走 stale 复审，
    而不是新插一条平行规则。
    """
    parts = sorted(
        f"{leaf.get('lab_code')}|{leaf.get('edge_id')}" for leaf in leaves
    )
    raw = f"{disease_code}||" + ";;".join(parts)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:32]


def _content_hash(
    leaves: list[dict[str, Any]],
    min_hit: int,
    evidence_texts: list[str],
    logic_mode: str = "k_of_n",
) -> str:
    """Content fingerprint excluding source refs (engine metadata.py 纪律：
    溯源增长不使已审条目失效，只有判定语义变化才 stale)。"""
    payload = {
        "leaves": sorted(
            json.dumps(
                {k: v for k, v in leaf.items() if k not in ("edge_id", "evidence_text", "standard_status", "judgment_text")},
                ensure_ascii=False,
                sort_keys=True,
            )
            for leaf in leaves
        ),
        "min_hit": min_hit,
        "logic_mode": logic_mode,
    }
    return hashlib.sha256(
        json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf-8")
    ).hexdigest()[:32]


def _leaf_label(leaf: dict[str, Any]) -> str:
    """叶子的判定语义 → 人读文本（判定来自依据标准快照 judgment）。"""
    return f"{leaf.get('lab_name') or leaf.get('lab_code')} {judgment_text(leaf.get('judgment') or {})}"


def format_condition_text(condition: dict[str, Any]) -> str:
    """渲染组合条件文本：支持两层分组（组间 AND、组内 OR）与扁平 K-of-N。"""
    leaves = condition.get("leaves") or []
    if condition.get("logic_mode") == "all_groups":
        groups: dict[int, list[dict[str, Any]]] = {}
        for leaf in leaves:
            gno = int(leaf.get("group_no") or 1)
            groups.setdefault(gno, []).append(leaf)
        if len(groups) >= 2:
            parts = []
            for gno in sorted(groups):
                g_leaves = groups[gno]
                inner = " 或 ".join(_leaf_label(l) for l in g_leaves)
                parts.append(f"({inner})" if len(g_leaves) > 1 else inner)
            return " 且 ".join(parts)
    return " 且 ".join(_leaf_label(l) for l in leaves)


class RuleGenerationService:
    """Generate combination-rule drafts from reviewed basis edges."""

    def __init__(self, db: Database, llm: LLMClient | None = None):
        self.db = db
        self.llm = llm
        self._ensure_tables()

    # ── 存储 ──────────────────────────────────────────────────────────

    def _ensure_tables(self) -> None:
        ensure_once(self.db.path, "rule-generation", self._create_tables)

    def _create_tables(self) -> None:
        with self.db.connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS generated_rules (
                    id TEXT PRIMARY KEY,
                    doc_id TEXT,
                    disease_code TEXT NOT NULL,
                    disease_name TEXT NOT NULL,
                    rule_type TEXT NOT NULL DEFAULT 'combination',
                    condition_json TEXT NOT NULL,
                    min_hit INTEGER NOT NULL DEFAULT 2,
                    dedup_key TEXT NOT NULL UNIQUE,
                    source_edge_ids TEXT NOT NULL,
                    evidence_texts TEXT NOT NULL,
                    llm_reason TEXT,
                    test_case_json TEXT,
                    status TEXT NOT NULL DEFAULT 'pending',
                    content_hash TEXT NOT NULL,
                    human_locked INTEGER NOT NULL DEFAULT 0,
                    reject_reason TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_generated_rules_doc
                    ON generated_rules(doc_id);
                CREATE INDEX IF NOT EXISTS idx_generated_rules_status
                    ON generated_rules(status);
                """
            )
            cols = {r["name"] for r in conn.execute("PRAGMA table_info(generated_rules)").fetchall()}
            if "human_locked" not in cols:
                conn.execute("ALTER TABLE generated_rules ADD COLUMN human_locked INTEGER NOT NULL DEFAULT 0")
            for column, decl in (
                ("quality_flags", "TEXT NOT NULL DEFAULT '[]'"),
                ("reviewed_by", "TEXT NOT NULL DEFAULT ''"),
                ("reviewed_at", "TEXT"),
            ):
                if column not in cols:
                    conn.execute(f"ALTER TABLE generated_rules ADD COLUMN {column} {decl}")

    # ── 数据加载：依据边与核心症状候选 ─────────────────────────────────

    def _load_basis_edges(
        self,
        doc_id: str | None = None,
        *,
        include_pending_standards: bool = False,
        include_symptoms: bool = False,
        disease_code_filter: str | None = None,
        edge_ids: set[str] | None = None,
        local_only: bool = False,
    ) -> list[dict[str, Any]]:
        """加载疾病的检验/检查依据标准边（及可选的有原句核心症状边）。

        - include_pending_standards=True：允许在抽取后直接串联起草 pending 规则草稿，
          无需人工先批完所有标准再手动二次点生成；审批规则时会连带激活所引标准。
        - include_symptoms=True：将带指南引句的 HAS_SYMPTOM 纳入跨模态候选（如胸痛+ST抬高）。
        """
        if edge_ids is not None and not edge_ids:
            return []
        local_only = bool(doc_id and (local_only or edge_ids is not None))
        statuses = "('active', 'pending', 'stale')" if include_pending_standards else "('active')"
        sql = (
            "SELECT r.id AS edge_id, r.doc_id, r.relation_type, r.properties_json, "
            "       s.name AS disease_name, s.code AS disease_code, s.dict_term_code AS disease_dict_code, "
            "       s.properties_json AS sprops, "
            "       e.name AS lab_name, e.code AS lab_code, e.dict_term_code AS lab_dict_code, "
            "       e.properties_json AS eprops, "
            "       b.id AS standard_id, b.item_kind AS item_kind, b.status AS standard_status, "
            "       b.judgment_json AS standard_judgment, "
            "       b.evidence_text AS standard_evidence, b.source_name AS standard_source "
            "FROM kg_relationships r "
            "JOIN kg_nodes s ON s.id = r.start_node_id "
            "JOIN kg_nodes e ON e.id = r.end_node_id "
            f"JOIN basis_standards b ON b.edge_id = r.id AND b.status IN {statuses} "
            "WHERE r.status = 'active' "
            "AND r.relation_type IN ('DISEASE_HAS_LAB_BASIS', 'DISEASE_HAS_EXAM_BASIS')"
        )
        params: list[Any] = []
        rows: list[dict[str, Any]] = []
        diseases_with_basis: set[str] = set()
        with self.db.connect() as conn:
            has_rel_sources = bool(
                conn.execute(
                    "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'kg_rel_sources'"
                ).fetchone()
            )
            if doc_id:
                if has_rel_sources:
                    sql += " AND (r.doc_id = ? OR EXISTS (SELECT 1 FROM kg_rel_sources s WHERE s.rel_id = r.id AND s.doc_id = ?))"
                    params.extend([doc_id, doc_id])
                else:
                    sql += " AND r.doc_id = ?"
                    params.append(doc_id)
            if edge_ids is not None:
                sql += " AND r.id IN (SELECT value FROM json_each(?))"
                params.append(json.dumps(sorted(edge_ids)))
            if local_only:
                sql += " AND b.doc_id = ?"
                params.append(doc_id)
            source_sql = (
                "SELECT properties_json, evidence_json FROM kg_rel_sources "
                "WHERE rel_id = ? AND doc_id = ? AND status = 'active'"
            )
            for r in conn.execute(sql, params).fetchall():
                rel = dict(r)
                if local_only and has_rel_sources:
                    source = conn.execute(source_sql, (rel["edge_id"], doc_id)).fetchone()
                    if source is not None:
                        rel.update(dict(source))
                    elif rel["doc_id"] != doc_id:
                        continue
                props = json.loads(rel.get("properties_json") or "{}")
                direction = str(
                    props.get(BASIS_EDGE_PROP.get(rel["relation_type"], "direction")) or ""
                ).strip().upper()
                if direction not in DIRECTIONS:
                    continue
                if str(props.get("role") or "").strip().upper() != _REQUIRED_ROLE:
                    continue
                sprops = json.loads(rel.get("sprops") or "{}")
                eprops = json.loads(rel.get("eprops") or "{}")
                disease_code = str(
                    rel.get("disease_dict_code")
                    or rel.get("disease_code")
                    or sprops.get("code")
                    or sprops.get("dictTermCode")
                    or sprops.get("icd10")
                    or ""
                ).strip()
                if disease_code_filter and disease_code != disease_code_filter:
                    continue
                lab_code = str(
                    rel.get("lab_dict_code")
                    or rel.get("lab_code")
                    or eprops.get("code")
                    or eprops.get("dictTermCode")
                    or _normalize_term_code(str(rel.get("lab_name") or ""))
                ).strip()
                if not disease_code or not lab_code:
                    continue
                judgment = json.loads(rel.get("standard_judgment") or "{}")
                item_kind = str(
                    rel.get("item_kind")
                    or ("lab" if rel["relation_type"].endswith("LAB_BASIS") else "exam")
                )
                exam_meta = {"default_role": "", "specificity": "", "concept_family": ""}
                if item_kind == "exam":
                    try:
                        from app.services.exam_basis_dict import ExamBasisDict

                        exam_meta = ExamBasisDict.metadata(self.db, lab_code)
                        if not any(exam_meta.values()):
                            exam_meta = ExamBasisDict.metadata(self.db, str(rel.get("lab_name") or ""))
                    except Exception:
                        pass
                diseases_with_basis.add(disease_code)
                rows.append(
                    {
                        "edge_id": rel["edge_id"],
                        "doc_id": doc_id if local_only else rel["doc_id"],
                        "disease_code": disease_code,
                        "disease_name": str(rel.get("disease_name") or disease_code),
                        "item_kind": item_kind,
                        "lab_code": lab_code,
                        "lab_name": str(rel.get("lab_name") or lab_code),
                        "direction": direction,
                        "strength": float(props.get("strength") or 0.8),
                        "evidence_text": str(rel.get("standard_evidence") or props.get("evidence_text") or "").strip(),
                        "source_name": str(rel.get("standard_source") or props.get("source_name") or "").strip(),
                        "standard_id": rel["standard_id"],
                        "standard_status": rel.get("standard_status") or "active",
                        "judgment": judgment,
                        "specificity": exam_meta.get("specificity") or "",
                        "concept_family": exam_meta.get("concept_family") or "",
                    }
                )

            if include_symptoms and (diseases_with_basis or disease_code_filter):
                sym_sql = (
                    "SELECT r.id AS edge_id, r.doc_id, r.properties_json, r.evidence_json, "
                    "       s.name AS disease_name, s.code AS disease_code, s.dict_term_code AS disease_dict_code, "
                    "       s.properties_json AS sprops, "
                    "       e.name AS sym_name, e.code AS sym_code, e.dict_term_code AS sym_dict_code, "
                    "       e.properties_json AS eprops "
                    "FROM kg_relationships r "
                    "JOIN kg_nodes s ON s.id = r.start_node_id "
                    "JOIN kg_nodes e ON e.id = r.end_node_id "
                    "WHERE r.status = 'active' AND UPPER(r.relation_type) = 'HAS_SYMPTOM'"
                )
                sym_params: list[Any] = []
                if doc_id:
                    if has_rel_sources:
                        sym_sql += " AND (r.doc_id = ? OR EXISTS (SELECT 1 FROM kg_rel_sources s WHERE s.rel_id = r.id AND s.doc_id = ?))"
                        sym_params.extend([doc_id, doc_id])
                    else:
                        sym_sql += " AND r.doc_id = ?"
                        sym_params.append(doc_id)
                if edge_ids is not None:
                    sym_sql += " AND r.id IN (SELECT value FROM json_each(?))"
                    sym_params.append(json.dumps(sorted(edge_ids)))
                per_disease_sym: dict[str, int] = {}
                for sr in conn.execute(sym_sql, sym_params).fetchall():
                    srel = dict(sr)
                    if local_only and has_rel_sources:
                        source = conn.execute(source_sql, (srel["edge_id"], doc_id)).fetchone()
                        if source is not None:
                            srel.update(dict(source))
                        elif srel["doc_id"] != doc_id:
                            continue
                    sprops = json.loads(srel.get("sprops") or "{}")
                    d_code = str(
                        srel.get("disease_dict_code")
                        or srel.get("disease_code")
                        or sprops.get("code")
                        or sprops.get("dictTermCode")
                        or sprops.get("icd10")
                        or ""
                    ).strip()
                    if not d_code:
                        continue
                    if disease_code_filter:
                        if d_code != disease_code_filter:
                            continue
                    elif d_code not in diseases_with_basis:
                        continue
                    rprops = json.loads(srel.get("properties_json") or "{}")
                    ev_obj = json.loads(srel.get("evidence_json") or "{}") if srel.get("evidence_json") else {}
                    quote = str(
                        rprops.get("evidence_text") or ev_obj.get("quote") or ""
                    ).strip()
                    if not quote:
                        continue
                    if not disease_code_filter and per_disease_sym.get(d_code, 0) >= 3:
                        continue
                    eprops = json.loads(srel.get("eprops") or "{}")
                    sym_code = str(
                        srel.get("sym_code")
                        or srel.get("sym_dict_code")
                        or eprops.get("code")
                        or eprops.get("dictTermCode")
                        or _normalize_term_code(str(srel.get("sym_name") or ""))
                    ).strip()
                    if not sym_code:
                        continue
                    per_disease_sym[d_code] = per_disease_sym.get(d_code, 0) + 1
                    rows.append(
                        {
                            "edge_id": srel["edge_id"],
                            "doc_id": doc_id if local_only else srel["doc_id"],
                            "disease_code": d_code,
                            "disease_name": str(srel.get("disease_name") or d_code),
                            "item_kind": "symptom",
                            "lab_code": sym_code,
                            "lab_name": str(srel.get("sym_name") or sym_code),
                            "direction": "POS",
                            "strength": float(rprops.get("strength") or 0.75),
                            "evidence_text": quote,
                            "source_name": str(rprops.get("source_name") or "").strip(),
                            "standard_id": None,
                            "standard_status": "active",
                            "judgment": {"kind": "direction", "direction": "POS"},
                        }
                    )
        return rows

    # ── LLM 起草层 ────────────────────────────────────────────────────

    def _build_prompt(
        self, disease_code: str, disease_name: str, edges: list[dict[str, Any]]
    ) -> tuple[str, str]:
        kind_tag = {"lab": "检验", "exam": "检查", "symptom": "症状"}
        lines = []
        for i, e in enumerate(edges, start=1):
            quote = (e["evidence_text"] or "（无引句）")[:120]
            tag = kind_tag.get(str(e.get("item_kind") or "lab"), "依据")
            fam_hint = f" 同族={e['concept_family']}" if e.get("concept_family") else ""
            lines.append(
                f"{i}. [{tag}] code={e['lab_code']}（{e['lab_name']}）"
                f"判定口径={judgment_text(e.get('judgment') or {})} "
                f"strength={e['strength']}{fam_hint} 引句：{quote}"
            )
        system = (
            "你是临床指南知识编辑。任务：把某疾病的诊断依据组合成候选组合规则"
            "（供医生端疑似疾病推荐加权使用）。只依据给定列表，禁止引入外部知识、"
            "禁止编造编码。只输出 JSON。"
        )
        user = (
            f"疾病：{disease_name}（{disease_code}）\n"
            f"可用依据项：\n" + "\n".join(lines) + "\n\n"
            "请挑选临床上适合组合才构成强诊断信号或早期疑似信号的 2-4 条依据组成候选规则。\n"
            "要求：\n"
            "- 叶子只能从上面列表选（序号即为叶子，判定口径已确定，不要改写）\n"
            "- 可跨模态组合（如 核心症状+心电图检查，或 心肌标志物检验+心电图检查）；"
            "若同类可替代指标可放入同一组号 groups（组间 AND、组内 OR）；"
            "若没有任何两条适合组合，返回空数组\n"
            "返回格式：\n"
            '{"candidates":[{"leaf_indexes":[1,2],"groups":[1,2],"tier":"confirm","min_hit":2,"reason":"一句话临床理由"}]}\n'
            "tier 取 confirm（确诊强依据：需包含核心确诊金标准或≥2项客观检验/检查指标）"
            "或 early（早期疑似依据：仅含单一非特异性心电图表现如病理性Q波/T波倒置/束支阻滞+症状时必须用 early）；"
            "leaf_indexes 序号从 1 起。只返回 JSON。"
        )
        return system, user

    async def _draft_via_llm(
        self, disease_code: str, disease_name: str, edges: list[dict[str, Any]]
    ) -> list[dict[str, Any]]:
        """Ask the LLM which edges combine; never trust the answer directly."""
        if self.llm is None:
            return []
        system, user = self._build_prompt(disease_code, disease_name, edges)
        try:
            # 回归：改用 LLMClient 公开方法 chat_json，不再触碰私有 _chat/_extract_json。
            data = await asyncio.wait_for(
                self.llm.chat_json(
                    user,
                    system=system,
                    temperature=0.0,
                    max_tokens=1024,
                ),
                timeout=_LLM_TIMEOUT,
            )
        except Exception as exc:
            logger.warning(
                "rule draft LLM skipped disease=%s: %s", disease_code, exc
            )
            return []
        candidates = data.get("candidates") if isinstance(data, dict) else None
        if not isinstance(candidates, list):
            return []
        return candidates[:MAX_RULES_PER_DISEASE]

    # ── 硬闸层：校验 LLM 输出并落库 ───────────────────────────────────

    def _build_rule(
        self,
        disease: dict[str, Any],
        edges: list[dict[str, Any]],
        leaf_indexes: list[int],
        min_hit: int,
        reason: str,
        groups: list[int] | None = None,
        tier: str | None = None,
    ) -> dict[str, Any] | None:
        """Validate one LLM candidate against the real edges; None = rejected."""
        try:
            idx = [int(i) for i in leaf_indexes]
        except (TypeError, ValueError):
            return None
        if len(idx) < MIN_LEAVES or len(idx) > MAX_LEAVES or len(set(idx)) != len(idx):
            return None
        if any(i < 1 or i > len(edges) for i in idx):
            return None
        try:
            mh = int(min_hit)
        except (TypeError, ValueError):
            mh = len(idx)
        if mh < MIN_LEAVES or mh > len(idx):
            mh = len(idx)

        picked = [edges[i - 1] for i in idx]
        # 禁止纯症状组进检验检查组合规则（至少含 1 条检验/检查标准）
        if all(e.get("item_kind") == "symptom" for e in picked):
            return None

        parsed_groups: list[int] = []
        if isinstance(groups, list) and len(groups) == len(idx):
            try:
                parsed_groups = [max(1, min(4, int(g))) for g in groups]
            except (TypeError, ValueError):
                parsed_groups = []
        if not parsed_groups:
            parsed_groups = list(range(1, len(idx) + 1))

        leaves: list[dict[str, Any]] = []
        for pos, e in enumerate(picked):
            judgment = e.get("judgment") or {}
            item_kind = str(e.get("item_kind") or "lab")
            if not judgment.get("kind"):
                return None
            if item_kind != "symptom" and not e.get("standard_id"):
                return None
            leaves.append(
                {
                    "item_kind": item_kind,
                    "lab_code": e["lab_code"],
                    "lab_name": e["lab_name"],
                    "edge_id": e["edge_id"],
                    "standard_id": e.get("standard_id"),
                    "group_no": parsed_groups[pos],
                    "judgment": judgment,
                }
            )

        # 同族的替代指标（肌钙蛋白 / 肌钙蛋白I / 肌钙蛋白T）必须落在同一组（组内 OR）：
        # 分散在不同组会让规则要求同时查几种互替的指标，而医院通常只查其中一种。
        for i in range(len(picked)):
            for k in range(i + 1, len(picked)):
                if parsed_groups[i] != parsed_groups[k] and _alternatives(picked[i], picked[k]):
                    keep, drop = min(parsed_groups[i], parsed_groups[k]), max(parsed_groups[i], parsed_groups[k])
                    parsed_groups = [keep if g == drop else g for g in parsed_groups]
        order: dict[int, int] = {}
        for pos, group_no in enumerate(parsed_groups):
            order.setdefault(group_no, len(order) + 1)
            leaves[pos]["group_no"] = order[group_no]
        distinct_groups = len(order)
        if distinct_groups < 2:
            return None  # 叶子全是同一项指标的替代表述：这是单项判断，不是组合规则
        logic_mode = "all_groups" if distinct_groups < len(leaves) else "k_of_n"
        min_hit_final = distinct_groups if logic_mode == "all_groups" else mh
        norm_tier = "early" if str(tier or "").lower() == "early" else "confirm"
        non_symptom_pairs = [
            (lf, e) for lf, e in zip(leaves, picked) if lf["item_kind"] != "symptom"
        ]
        non_symptom_groups = {lf["group_no"] for lf, _ in non_symptom_pairs}
        if norm_tier == "confirm" and len(non_symptom_groups) == 1:
            # 单一客观依据组 + 临床症状：优先查所见元数据 specificity=='low'，
            # 未配置元数据时回落低特异性通用心电图集合，强制降级为 early，不给确诊加分。
            def _is_low_spec_exam(lf: dict[str, Any], edge: dict[str, Any]) -> bool:
                if lf["item_kind"] != "exam":
                    return False
                spec = str(edge.get("specificity") or "").strip().lower()
                if spec == "low":
                    return True
                if spec == "high":
                    return False
                return (
                    _normalize_term_code(lf["lab_name"]) in _LOW_SPECIFICITY_EXAM_NAMES
                    or _normalize_term_code(lf["lab_code"]) in _LOW_SPECIFICITY_EXAM_NAMES
                )

            if all(_is_low_spec_exam(lf, e) for lf, e in non_symptom_pairs):
                norm_tier = "early"
        boost_score = 25 if norm_tier == "early" else 35

        flags: list[str] = []
        if logic_mode == "k_of_n" and min_hit_final >= len(leaves) and _OR_INTENT.search(str(reason or "")):
            flags.append(FLAG_OR_INTENT_MISMATCH)

        evidence_texts = [e["evidence_text"] for e in picked if e["evidence_text"]]
        doc_ids = {e["doc_id"] for e in picked if e["doc_id"]}
        return {
            "doc_id": sorted(doc_ids)[0] if doc_ids else None,
            "disease_code": disease["disease_code"],
            "disease_name": disease["disease_name"],
            "rule_type": "combination",
            "logic_mode": logic_mode,
            "tier": norm_tier,
            "boost_score": boost_score,
            "leaves": leaves,
            "min_hit": min_hit_final,
            "source_edge_ids": [e["edge_id"] for e in picked],
            "evidence_texts": evidence_texts,
            "llm_reason": str(reason or "").strip()[:500] or None,
            "quality_flags": flags,
            "test_case": self._build_test_case(disease, leaves),
        }

    @staticmethod
    def _build_test_case(
        disease: dict[str, Any], leaves: list[dict[str, Any]]
    ) -> dict[str, Any]:
        """生成可真实通过 evaluate_judgment 校验的阳性试算基线值。"""
        findings = []
        for leaf in leaves:
            finding: dict[str, Any] = {
                "code": leaf["lab_code"],
                "name": leaf["lab_name"],
                "item_kind": leaf.get("item_kind") or "lab",
                "available": True,
            }
            judgment = leaf.get("judgment") or {}
            kind = judgment.get("kind")
            if kind == "uln_multiplier":
                mult = int(judgment.get("multiplier") or 2)
                ref_u = 0.04
                finding.update({
                    "value": round(ref_u * (mult + 0.8), 3),
                    "unit": "示例单位",
                    "ref_upper": ref_u,
                    "dir": "HIGH",
                })
            elif kind == "percentile":
                finding.update({"value": 0.13, "unit": "示例单位", "ref_upper": 0.04, "dir": "HIGH"})
            elif kind == "direction":
                direction = judgment.get("direction")
                if direction == "HIGH":
                    finding.update({"value": 9.5, "unit": "示例单位", "ref_upper": 4.0, "dir": "HIGH"})
                elif direction == "LOW":
                    finding.update({"value": 1.2, "unit": "示例单位", "ref_lower": 3.5, "dir": "LOW"})
                elif direction == "POS":
                    finding.update({"value": "阳性", "dir": "POS"})
                elif direction == "NEG":
                    finding.update({"value": "阴性", "dir": "NEG"})
            elif kind == "absolute":
                thr = float(judgment.get("value") or 10.0)
                op = str(judgment.get("operator") or ">")
                sample_val = round(max(0.1, thr * 0.7), 2) if op in ("<", "<=") else round(thr * 1.2, 2)
                finding.update({
                    "value": sample_val,
                    "unit": judgment.get("unit") or "示例单位",
                    "dir": "LOW" if op in ("<", "<=") else "HIGH",
                })
            findings.append(finding)
        return {
            "disclaimer": "交互试算默认值：可在图形节点上实时调节实测值验证规则触发与阻断",
            "expected": f"命中 {disease['disease_name']}（{disease['disease_code']}）组合规则",
            "findings": findings,
        }

    def _persist(
        self, rule: dict[str, Any]
    ) -> str:
        """幂等落库。人工锁定（审批、修改、驳回过）的规则一律不动：结论归人，模型重跑不覆盖。"""
        now = _utc_now()
        leaves = rule["leaves"]
        logic_mode = rule.get("logic_mode") or "k_of_n"
        condition = {
            "type": "and",
            "logic_mode": logic_mode,
            "tier": rule.get("tier") or "confirm",
            "boost_score": int(rule.get("boost_score") or 35),
            "leaves": leaves,
            "min_hit": rule["min_hit"],
        }
        dedup = _dedup_key(rule["disease_code"], leaves)
        content = _content_hash(leaves, rule["min_hit"], rule["evidence_texts"], logic_mode)
        flags_json = json.dumps(rule.get("quality_flags") or [], ensure_ascii=False)
        with self.db.connect() as conn:
            existing = conn.execute(
                "SELECT * FROM generated_rules WHERE dedup_key = ?",
                (dedup,),
            ).fetchone()
            if existing:
                if existing["human_locked"]:
                    return "skipped"
                if existing["content_hash"] == content and existing["status"] in (
                    "pending",
                    "active",
                ):
                    if (existing["quality_flags"] or "[]") != flags_json:
                        conn.execute(
                            "UPDATE generated_rules SET quality_flags = ? WHERE id = ?",
                            (flags_json, existing["id"]),
                        )
                    return "skipped"
                conn.execute(
                    "UPDATE generated_rules SET condition_json = ?, min_hit = ?, "
                    "evidence_texts = ?, llm_reason = ?, test_case_json = ?, "
                    "source_edge_ids = ?, status = 'stale', content_hash = ?, quality_flags = ?, "
                    "reviewed_by = '', updated_at = ? WHERE id = ?",
                    (
                        json.dumps(condition, ensure_ascii=False),
                        rule["min_hit"],
                        json.dumps(rule["evidence_texts"], ensure_ascii=False),
                        rule["llm_reason"],
                        json.dumps(rule["test_case"], ensure_ascii=False),
                        json.dumps(rule["source_edge_ids"], ensure_ascii=False),
                        content,
                        flags_json,
                        now,
                        existing["id"],
                    ),
                )
                return "staled"
            conn.execute(
                "INSERT INTO generated_rules(id, doc_id, disease_code, disease_name, "
                "rule_type, condition_json, min_hit, dedup_key, source_edge_ids, "
                "evidence_texts, llm_reason, test_case_json, status, content_hash, "
                "human_locked, quality_flags, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'pending', ?, 0, ?, ?, ?)",
                (
                    f"kgrule_{uuid.uuid4().hex[:12]}",
                    rule["doc_id"],
                    rule["disease_code"],
                    rule["disease_name"],
                    rule["rule_type"],
                    json.dumps(condition, ensure_ascii=False),
                    rule["min_hit"],
                    dedup,
                    json.dumps(rule["source_edge_ids"], ensure_ascii=False),
                    json.dumps(rule["evidence_texts"], ensure_ascii=False),
                    rule["llm_reason"],
                    json.dumps(rule["test_case"], ensure_ascii=False),
                    content,
                    flags_json,
                    now,
                    now,
                ),
            )
            return "created"

    # ── 对外入口 ──────────────────────────────────────────────────────

    async def generate_for_doc(self, doc_id: str, *, local_only: bool = False) -> dict[str, int]:
        """为指定文档起草组合规则（包含待审依据标准与有引句症状边，一步到位）。"""
        edges = self._load_basis_edges(
            doc_id, include_pending_standards=True, include_symptoms=True, local_only=local_only,
        )
        return await self._generate(edges)

    def _touched_diseases_for_docs(self, doc_ids: list[str]) -> dict[str, str]:
        """查询这批文档涉及到的全部病种 {disease_code: disease_name}（兼容全局多文档来源快照表）。"""
        clean_docs = [str(d).strip() for d in (doc_ids or []) if str(d or "").strip()]
        if not clean_docs:
            return {}
        ph = ",".join("?" * len(clean_docs))
        diseases: dict[str, str] = {}
        with self.db.connect() as conn:
            tables = {
                r[0]
                for r in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'table'"
                ).fetchall()
            }
            if "kg_relationships" not in tables or "kg_nodes" not in tables:
                return {}
            has_rel_sources = "kg_rel_sources" in tables
            rel_filter = (
                f"(r.doc_id IN ({ph}) OR EXISTS (SELECT 1 FROM kg_rel_sources rs "
                f"WHERE rs.rel_id = r.id AND rs.doc_id IN ({ph})))"
                if has_rel_sources
                else f"r.doc_id IN ({ph})"
            )
            params = [*clean_docs, *clean_docs] if has_rel_sources else list(clean_docs)
            rows = conn.execute(
                "SELECT DISTINCT s.name AS disease_name, s.code AS disease_code, "
                "       s.dict_term_code AS disease_dict_code, s.properties_json AS sprops "
                "FROM kg_relationships r "
                "JOIN kg_nodes s ON s.id = r.start_node_id "
                "WHERE r.status = 'active' "
                "AND UPPER(r.relation_type) IN ('DISEASE_HAS_LAB_BASIS', 'DISEASE_HAS_EXAM_BASIS', 'HAS_SYMPTOM') "
                f"AND {rel_filter}",
                params,
            ).fetchall()
            for r in rows:
                sprops = json.loads(r["sprops"] or "{}")
                d_code = str(
                    r["disease_dict_code"]
                    or r["disease_code"]
                    or sprops.get("code")
                    or sprops.get("dictTermCode")
                    or sprops.get("icd10")
                    or ""
                ).strip()
                if d_code:
                    diseases.setdefault(d_code, str(r["disease_name"] or d_code))
        return diseases

    async def generate_for_docs_by_disease(
        self,
        doc_ids: list[str],
        *,
        focus_diseases: list[str] | None = None,
        edge_ids_by_doc: dict[str, set[str]] | None = None,
    ) -> dict[str, int]:
        """按病种维度跨文档汇总全部有效依据边后统一起草组合规则。

        - 先定位本批文档涉及的病种（若指定 focus_diseases 则仅保留命中的目标病种）；
        - 再对每个目标病种加载全局跨文档依据边与症状边，避免多份指南拆分孤立起草导致凑不齐组合。
        """
        touched = self._touched_diseases_for_docs(doc_ids)
        if focus_diseases:
            from app.services.knowledge_center.normalization import (
                expand_focus_disease_context,
                matches_focus_disease,
            )

            focus_ctx = expand_focus_disease_context(self.db, focus_diseases, strict=edge_ids_by_doc is not None)
            if focus_ctx.get("names") or focus_ctx.get("codes"):
                touched = {
                    code: name
                    for code, name in touched.items()
                    if matches_focus_disease(name, focus_ctx, code=code, strict=edge_ids_by_doc is not None)
                }
        if not touched:
            return {"diseases": 0, "candidates": 0, "created": 0, "staled": 0, "skipped": 0}

        combined: list[dict[str, Any]] = []
        seen_edges: set[str] = set()
        sources = doc_ids if edge_ids_by_doc is not None else [None]
        for disease_code in sorted(touched):
            for doc_id in sources:
                edge_ids = edge_ids_by_doc.get(doc_id, set()) if edge_ids_by_doc is not None else None
                for edge in self._load_basis_edges(
                    doc_id=doc_id,
                    include_pending_standards=True,
                    include_symptoms=True,
                    disease_code_filter=disease_code,
                    edge_ids=edge_ids,
                ):
                    eid = str(edge.get("edge_id") or "")
                    if eid and eid in seen_edges:
                        continue
                    if eid:
                        seen_edges.add(eid)
                    combined.append(edge)
        return await self._generate(combined)

    async def generate_all(self, disease_code: str | None = None) -> dict[str, int]:
        """全量或按单个病种重新起草组合规则（一步串联待审标准与核心症状）。"""
        edges = self._load_basis_edges(
            include_pending_standards=True,
            include_symptoms=True,
            disease_code_filter=disease_code,
        )
        return await self._generate(edges)

    async def _generate(self, edges: list[dict[str, Any]]) -> dict[str, int]:
        result = {"diseases": 0, "candidates": 0, "created": 0, "staled": 0, "skipped": 0}
        by_disease: dict[str, dict[str, Any]] = {}
        for e in edges:
            d = by_disease.setdefault(
                e["disease_code"],
                {"disease_code": e["disease_code"], "disease_name": e["disease_name"], "edges": []},
            )
            d["edges"].append(e)
        for disease_code, disease in by_disease.items():
            # 检验/检查优先排前，保证截断窗口内先覆盖定量依据标准，再补核心症状
            disease_edges = sorted(
                disease["edges"],
                key=lambda x: (1 if x.get("item_kind") == "symptom" else 0, -x["strength"], x["lab_code"]),
            )
            if len(disease_edges) < MIN_LEAVES:
                continue
            if all(e.get("item_kind") == "symptom" for e in disease_edges):
                continue
            disease_edges = disease_edges[:10]
            result["diseases"] += 1
            candidates = await self._draft_via_llm(
                disease_code, disease["disease_name"], disease_edges
            )
            count_this_disease = 0
            for cand in candidates:
                if not isinstance(cand, dict):
                    continue
                rule = self._build_rule(
                    disease,
                    disease_edges,
                    cand.get("leaf_indexes") or [],
                    cand.get("min_hit") or MIN_LEAVES,
                    str(cand.get("reason") or ""),
                    groups=cand.get("groups") if isinstance(cand.get("groups"), list) else None,
                    tier=str(cand.get("tier") or "") or None,
                )
                if rule is None:
                    continue
                action = self._persist(rule)
                result["candidates"] += 1
                result[action] = result.get(action, 0) + 1
                count_this_disease += 1
                if count_this_disease >= MAX_RULES_PER_DISEASE:
                    break
        logger.info(
            "rule generation done diseases=%s candidates=%s created=%s staled=%s skipped=%s",
            result["diseases"], result["candidates"], result["created"], result["staled"], result["skipped"],
        )
        return result

    def list_disease_candidates(self, disease_code: str) -> list[dict[str, Any]]:
        """返回某病种可用于组装/修改组合规则的全部有出处候选节点（依据标准 + 症状边）。"""
        edges = self._load_basis_edges(
            include_pending_standards=True,
            include_symptoms=True,
            disease_code_filter=disease_code,
        )
        out = []
        for e in edges:
            out.append(
                {
                    "edge_id": e["edge_id"],
                    "standard_id": e.get("standard_id"),
                    "standard_status": e.get("standard_status") or "active",
                    "item_kind": e.get("item_kind") or "lab",
                    "item_code": e["lab_code"],
                    "item_name": e["lab_name"],
                    "judgment": e["judgment"],
                    "judgment_text": judgment_text(e["judgment"]),
                    "evidence_text": e.get("evidence_text") or "",
                    "source_name": e.get("source_name") or "",
                }
            )
        return out

    # ── 查询 / 编辑 / 审批 ────────────────────────────────────────────

    def list_rules(
        self,
        doc_id: str | None = None,
        status: str | None = None,
        disease_code: str | None = None,
        page: int = 1,
        page_size: int = 20,
        exclude_rejected: bool = False,
    ) -> dict[str, Any]:
        where, params = [], []
        if doc_id:
            where.append("doc_id = ?")
            params.append(doc_id)
        if status:
            where.append("status = ?")
            params.append(status)
        if disease_code:
            where.append("disease_code = ?")
            params.append(disease_code)
        if exclude_rejected:
            where.append("status != 'rejected'")
        clause = ("WHERE " + " AND ".join(where)) if where else ""
        with self.db.connect() as conn:
            total = (
                conn.execute(
                    f"SELECT COUNT(*) AS c FROM generated_rules {clause}", params
                ).fetchone()["c"]
            )
            rows = conn.execute(
                f"SELECT * FROM generated_rules {clause} "
                f"ORDER BY CASE status WHEN 'pending' THEN 0 WHEN 'stale' THEN 1 "
                f"WHEN 'active' THEN 2 ELSE 3 END, updated_at DESC "
                f"LIMIT ? OFFSET ?",
                (*params, page_size, max(0, (page - 1) * page_size)),
            ).fetchall()
            std_ids: set[str] = set()
            edge_ids: set[str] = set()
            parsed_rows = []
            for r in rows:
                item = dict(r)
                item["condition"] = json.loads(item.pop("condition_json") or "{}")
                for leaf in item["condition"].get("leaves", []):
                    if leaf.get("standard_id"):
                        std_ids.add(str(leaf["standard_id"]))
                    if leaf.get("edge_id"):
                        edge_ids.add(str(leaf["edge_id"]))
                parsed_rows.append(item)
            std_map: dict[str, dict[str, Any]] = {}
            if std_ids:
                ph = ",".join("?" * len(std_ids))
                for sr in conn.execute(
                    f"SELECT id, item_kind, status, reference_range, evidence_text, source_name, judgment_json "
                    f"FROM basis_standards WHERE id IN ({ph})",
                    list(std_ids),
                ).fetchall():
                    std_map[sr["id"]] = dict(sr)
            edge_quote_map: dict[str, str] = {}
            edge_ref_map: dict[str, str] = {}
            if edge_ids:
                ph = ",".join("?" * len(edge_ids))
                for er in conn.execute(
                    f"SELECT id, properties_json FROM kg_relationships WHERE id IN ({ph})",
                    list(edge_ids),
                ).fetchall():
                    eprops = json.loads(er["properties_json"] or "{}")
                    edge_quote_map[er["id"]] = str(eprops.get("evidence_text") or "").strip()
                    edge_ref_map[er["id"]] = str(eprops.get("reference_range") or "").strip()

            gate_by_id: dict[str, list[str]] = {}
            for item in parsed_rows:
                item["_stored_flags"] = _json_list(item.pop("quality_flags", None))
                if item["status"] in ("pending", "stale") and not item.get("human_locked"):
                    gate_by_id[item["id"]] = self._gate_reasons(conn, item)

        items = []
        for item in parsed_rows:
            item["source_edge_ids"] = json.loads(item.pop("source_edge_ids") or "[]")
            item["evidence_texts"] = json.loads(item.pop("evidence_texts") or "[]")
            item["test_case"] = json.loads(item.pop("test_case_json") or "null")
            cond = item["condition"]
            cond.setdefault("logic_mode", "k_of_n")
            cond.setdefault("tier", "confirm")
            cond.setdefault("boost_score", 25 if cond["tier"] == "early" else 35)
            for pos, leaf in enumerate(cond.get("leaves", []), start=1):
                std = std_map.get(str(leaf.get("standard_id") or ""))
                eid = str(leaf.get("edge_id") or "")
                if std:
                    leaf["item_kind"] = leaf.get("item_kind") or std.get("item_kind") or "lab"
                    leaf["standard_status"] = std.get("status") or "active"
                    leaf["evidence_text"] = std.get("evidence_text") or edge_quote_map.get(eid, "")
                    leaf["source_name"] = std.get("source_name") or ""
                    ref_r = str(std.get("reference_range") or edge_ref_map.get(eid, "")).strip()
                else:
                    leaf.setdefault("item_kind", "symptom" if not leaf.get("standard_id") else "lab")
                    leaf.setdefault("standard_status", "active")
                    leaf.setdefault("evidence_text", edge_quote_map.get(eid, ""))
                    ref_r = edge_ref_map.get(eid, "")
                if not ref_r and leaf.get("item_kind") == "lab":
                    ref_r = infer_lab_reference_range(
                        str(leaf.get("lab_name") or ""), str(leaf.get("evidence_text") or "")
                    )
                leaf["reference_range"] = ref_r
                leaf.setdefault("group_no", pos)
                leaf["judgment_text"] = judgment_text(leaf.get("judgment") or {})
            item["condition_text"] = format_condition_text(cond)
            flags = list(item.pop("_stored_flags", []))
            for extra in (*self.own_flags(item, flags), *gate_by_id.get(item["id"], [])):
                if extra not in flags:
                    flags.append(extra)
            item["quality_flags"] = flags
            item["flag_labels"] = [_flag_label(flag) for flag in flags]
            item["blocking_reasons"] = (
                [_flag_label(flag) for flag in flags if flag in RULE_GATE_FLAGS]
                if item["status"] in ("pending", "stale") and not item.get("human_locked") else []
            )
            items.append(item)
        return {"total": total, "page": page, "page_size": page_size, "items": items}

    def simulate_rule(
        self, rule_id: str, findings: list[dict[str, Any]]
    ) -> dict[str, Any] | None:
        """规则试算（回归新增）：逐叶走 evaluate_judgment，组合语义对齐前端 evaluateRule。

        - k_of_n：命中叶数 ≥ min_hit（min_hit 下限 2，与前端一致）
        - all_groups：组间 AND、组内 OR（每组至少 1 叶命中）
        - 单叶 matched=None = 信息缺失/待查，不参与命中
        """
        with self.db.connect() as conn:
            row = conn.execute(
                "SELECT * FROM generated_rules WHERE id = ?", (rule_id,)
            ).fetchone()
        if row is None:
            return None
        cond = json.loads(row["condition_json"] or "{}")
        cond.setdefault("logic_mode", "k_of_n")
        leaves = cond.get("leaves") or []
        finding_map = {str(f.get("code") or ""): f for f in findings}

        leaf_results: list[dict[str, Any]] = []
        hit = 0
        for pos, leaf in enumerate(leaves, start=1):
            f = finding_map.get(str(leaf.get("lab_code") or ""))
            result = evaluate_judgment(leaf.get("judgment") or {}, f)
            if result.get("matched") is True:
                hit += 1
            leaf_results.append(
                {
                    "code": leaf.get("lab_code"),
                    "lab_name": leaf.get("lab_name"),
                    "group_no": int(leaf.get("group_no") or pos),
                    "matched": result.get("matched"),
                    "detail": result.get("detail", ""),
                }
            )

        if cond.get("logic_mode") == "all_groups":
            groups: dict[int, list[dict[str, Any]]] = {}
            for lr, leaf in zip(leaf_results, leaves):
                groups.setdefault(lr["group_no"], []).append(lr)
            group_hits = sum(
                1 for g in groups.values() if any(r["matched"] is True for r in g)
            )
            triggered = len(groups) > 0 and group_hits == len(groups)
        else:
            min_hit = max(2, int(row["min_hit"] or cond.get("min_hit") or 2))
            group_hits = hit
            triggered = hit >= min_hit

        missing = [r["lab_name"] or r["code"] for r in leaf_results if r["matched"] is None]
        if triggered:
            explanation = (
                f"已满足 {hit}/{len(leaves)} 项条件，触发"
                f"「{row['disease_name']}」疑似推荐。"
            )
        elif missing:
            explanation = f"当前满足 {hit} 项；待查项：{'、'.join(str(m) for m in missing)}。"
        else:
            explanation = f"当前仅满足 {hit} 项，不触发推荐。"
        return {
            "triggered": triggered,
            "hit_leaves": hit,
            "group_hits": group_hits,
            "leaf_results": leaf_results,
            "explanation": explanation,
        }

    @staticmethod
    def _activate_referenced_standards(conn: Any, leaves: list[dict[str, Any]], now: str) -> int:
        """规则获批时连带激活它引用的待审标准。

        标准不加锁：它的口径仍由系统按指南原文维护，原文变化可以自动刷新；
        刷新改了口径时，引用它的规则会退回待审（见标准服务的级联）。
        """
        std_ids = [str(l["standard_id"]) for l in leaves if l.get("standard_id")]
        if not std_ids:
            return 0
        ph = ",".join("?" * len(std_ids))
        cols = {r["name"] for r in conn.execute("PRAGMA table_info(basis_standards)").fetchall()}
        if "reviewed_by" in cols:
            conn.execute(
                f"UPDATE basis_standards SET status = 'active', "
                f"reviewed_by = CASE WHEN COALESCE(reviewed_by, '') = '' THEN 'human' ELSE reviewed_by END, "
                f"reviewed_at = COALESCE(reviewed_at, ?), updated_at = ? "
                f"WHERE id IN ({ph}) AND status IN ('pending', 'stale')",
                [now, now, *std_ids],
            )
        else:
            conn.execute(
                f"UPDATE basis_standards SET status = 'active', updated_at = ? "
                f"WHERE id IN ({ph}) AND status IN ('pending', 'stale')",
                [now, *std_ids],
            )
        return len(std_ids)

    def save_rule(
        self, payload: dict[str, Any], rule_id: str | None = None
    ) -> dict[str, Any]:
        """人工新建或修改组合规则（节点必须来自本病种真实依据池，保血缘且支持分组与直接审批）。"""
        disease_code = str(payload.get("disease_code") or "").strip()
        if not disease_code:
            return {"ok": False, "error": "缺少 disease_code"}
        pool = {c["edge_id"]: c for c in self.list_disease_candidates(disease_code)}
        if not pool and rule_id:
            # 兜底：测试环境或手工种子边未走完整图谱时，允许保留原规则内已有叶子
            with self.db.connect() as conn:
                old_row = conn.execute(
                    "SELECT disease_name, condition_json FROM generated_rules WHERE id = ?",
                    (rule_id,),
                ).fetchone()
                if old_row:
                    old_cond = json.loads(old_row["condition_json"] or "{}")
                    for l in old_cond.get("leaves") or []:
                        eid = str(l.get("edge_id") or l.get("lab_code") or "")
                        pool[eid] = {
                            "edge_id": eid,
                            "standard_id": l.get("standard_id"),
                            "item_kind": l.get("item_kind") or "lab",
                            "item_code": l["lab_code"],
                            "item_name": l.get("lab_name") or l["lab_code"],
                            "judgment": l.get("judgment") or {"kind": "direction", "direction": "POS"},
                            "evidence_text": l.get("evidence_text") or "",
                        }
        raw_leaves = payload.get("leaves") or []
        if not isinstance(raw_leaves, list) or len(raw_leaves) < MIN_LEAVES or len(raw_leaves) > 6:
            return {"ok": False, "error": f"组合规则需包含 {MIN_LEAVES}–6 个条件节点"}

        seen_edges: set[str] = set()
        built_leaves: list[dict[str, Any]] = []
        evidence_texts: list[str] = []
        source_edge_ids: list[str] = []
        for idx, item in enumerate(raw_leaves, start=1):
            edge_id = str(item.get("edge_id") or "").strip()
            cand = pool.get(edge_id)
            if not cand:
                return {"ok": False, "error": f"节点 {edge_id or idx} 不属于该病种已抽取的依据池"}
            if edge_id in seen_edges:
                return {"ok": False, "error": "同一依据节点不能重复加入同一条规则"}
            seen_edges.add(edge_id)
            gno = max(1, min(6, int(item.get("group_no") or idx)))
            built_leaves.append(
                {
                    "item_kind": cand["item_kind"],
                    "lab_code": cand["item_code"],
                    "lab_name": cand["item_name"],
                    "edge_id": cand["edge_id"],
                    "standard_id": cand.get("standard_id"),
                    "group_no": gno,
                    "judgment": cand["judgment"],
                }
            )
            source_edge_ids.append(cand["edge_id"])
            if cand.get("evidence_text"):
                evidence_texts.append(cand["evidence_text"])

        logic_mode = "all_groups" if payload.get("logic_mode") == "all_groups" else "k_of_n"
        distinct_groups = len({l["group_no"] for l in built_leaves})
        if logic_mode == "all_groups" and distinct_groups < 2:
            logic_mode = "k_of_n"
        if logic_mode == "all_groups":
            mh = distinct_groups
        else:
            mh = max(MIN_LEAVES, min(len(built_leaves), int(payload.get("min_hit") or len(built_leaves))))

        tier = "early" if str(payload.get("tier") or "") == "early" else "confirm"
        boost_score = max(5, min(100, int(payload.get("boost_score") or (25 if tier == "early" else 35))))
        reason = str(payload.get("llm_reason") or "").strip()[:500] or None
        approve_now = bool(payload.get("approve"))
        disease_name = str(payload.get("disease_name") or disease_code).strip()

        condition = {
            "type": "and",
            "logic_mode": logic_mode,
            "tier": tier,
            "boost_score": boost_score,
            "leaves": built_leaves,
            "min_hit": mh,
        }
        test_case = self._build_test_case(
            {"disease_code": disease_code, "disease_name": disease_name}, built_leaves
        )
        dedup = _dedup_key(disease_code, built_leaves)
        content = _content_hash(built_leaves, mh, evidence_texts, logic_mode)
        now = _utc_now()
        target_status = "active" if approve_now else "pending"

        with self.db.connect() as conn:
            if rule_id:
                cur_row = conn.execute(
                    "SELECT id FROM generated_rules WHERE id = ?", (rule_id,)
                ).fetchone()
                if not cur_row:
                    return {"ok": False, "error": "规则不存在"}
                conflict = conn.execute(
                    "SELECT id FROM generated_rules WHERE dedup_key = ? AND id != ?",
                    (dedup, rule_id),
                ).fetchone()
                if conflict:
                    return {"ok": False, "error": "相同节点组合的规则已存在"}
                conn.execute(
                    "UPDATE generated_rules SET condition_json = ?, min_hit = ?, dedup_key = ?, "
                    "source_edge_ids = ?, evidence_texts = ?, llm_reason = ?, test_case_json = ?, "
                    "status = ?, content_hash = ?, human_locked = 1, quality_flags = '[]', "
                    "reviewed_by = ?, reviewed_at = ?, updated_at = ? WHERE id = ?",
                    (
                        json.dumps(condition, ensure_ascii=False),
                        mh,
                        dedup,
                        json.dumps(source_edge_ids, ensure_ascii=False),
                        json.dumps(evidence_texts, ensure_ascii=False),
                        reason,
                        json.dumps(test_case, ensure_ascii=False),
                        target_status,
                        content,
                        "human" if approve_now else "",
                        now if approve_now else None,
                        now,
                        rule_id,
                    ),
                )
                saved_id = rule_id
            else:
                conflict = conn.execute(
                    "SELECT id FROM generated_rules WHERE dedup_key = ?", (dedup,)
                ).fetchone()
                if conflict:
                    return {"ok": False, "error": "相同节点组合的规则已存在，请直接编辑现有规则"}
                saved_id = f"kgrule_{uuid.uuid4().hex[:12]}"
                conn.execute(
                    "INSERT INTO generated_rules(id, doc_id, disease_code, disease_name, "
                    "rule_type, condition_json, min_hit, dedup_key, source_edge_ids, "
                    "evidence_texts, llm_reason, test_case_json, status, content_hash, "
                    "human_locked, quality_flags, reviewed_by, reviewed_at, created_at, updated_at) "
                    "VALUES (?, NULL, ?, ?, 'combination', ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, '[]', ?, ?, ?, ?)",
                    (
                        saved_id,
                        disease_code,
                        disease_name,
                        json.dumps(condition, ensure_ascii=False),
                        mh,
                        dedup,
                        json.dumps(source_edge_ids, ensure_ascii=False),
                        json.dumps(evidence_texts, ensure_ascii=False),
                        reason,
                        json.dumps(test_case, ensure_ascii=False),
                        target_status,
                        content,
                        "human" if approve_now else "",
                        now if approve_now else None,
                        now,
                        now,
                    ),
                )
            activated_standards = 0
            if approve_now:
                activated_standards = self._activate_referenced_standards(conn, built_leaves, now)
        return {"ok": True, "id": saved_id, "activated_standards": activated_standards}

    def approve_rule(
        self, rule_id: str, min_hit: int | None = None, drop_leaf_index: int | None = None
    ) -> dict[str, Any]:
        """审批通过组合规则，并连带激活其引用的待审依据标准（一处审批闭环）。"""
        now = _utc_now()
        with self.db.connect() as conn:
            row = conn.execute(
                "SELECT * FROM generated_rules WHERE id = ?", (rule_id,)
            ).fetchone()
            if not row:
                return {"ok": False, "error": "rule not found"}
            if row["status"] not in ("pending", "stale"):
                return {"ok": False, "error": f"status {row['status']} not approvable"}
            # 强依赖门禁：引用了依据边的规则启用前，上游依据边必须全部存在且处于 active
            src_edges = [str(eid) for eid in json.loads(row["source_edge_ids"] or "[]") if str(eid or "").strip()]
            if src_edges:
                has_rel_tbl = conn.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='kg_relationships'"
                ).fetchone()
                if has_rel_tbl:
                    ph = ",".join("?" * len(src_edges))
                    edge_rows = {
                        str(r["id"]): str(r["status"] or "")
                        for r in conn.execute(
                            f"SELECT id, status FROM kg_relationships WHERE id IN ({ph})", src_edges
                        ).fetchall()
                    }
                    bad_edges = [eid for eid in src_edges if edge_rows.get(eid) != "active"]
                    if bad_edges:
                        return {
                            "ok": False,
                            "error": f"上游依据边缺失或未审核通过（{', '.join(bad_edges[:3])}），不能启用该规则",
                        }
            condition = json.loads(row["condition_json"] or "{}")
            leaves = condition.get("leaves") or []
            edited = False
            if drop_leaf_index is not None:
                if not (0 <= drop_leaf_index < len(leaves)):
                    return {"ok": False, "error": "leaf index out of range"}
                leaves = [l for i, l in enumerate(leaves) if i != drop_leaf_index]
                if len(leaves) < MIN_LEAVES:
                    return {"ok": False, "error": "至少保留 2 个叶子；更少请直接拒绝"}
                edited = True
            if min_hit is not None:
                edited = True
            mh = int(min_hit) if min_hit else int(condition.get("min_hit") or MIN_LEAVES)
            mh = max(MIN_LEAVES, min(mh, len(leaves)))
            condition["leaves"] = leaves
            condition["min_hit"] = mh
            conn.execute(
                "UPDATE generated_rules SET condition_json = ?, min_hit = ?, "
                "status = 'active', human_locked = 1, reviewed_by = 'human', reviewed_at = ?, "
                "updated_at = ? WHERE id = ?",
                (json.dumps(condition, ensure_ascii=False), mh, now, now, rule_id),
            )
            activated_standards = self._activate_referenced_standards(conn, leaves, now)
        return {"ok": True, "activated_standards": activated_standards}

    def reject_rule(self, rule_id: str, reason: str = "") -> dict[str, Any]:
        now = _utc_now()
        with self.db.connect() as conn:
            updated = conn.execute(
                "UPDATE generated_rules SET status = 'rejected', reject_reason = ?, "
                "human_locked = 1, reviewed_by = 'human', reviewed_at = ?, updated_at = ? "
                "WHERE id = ? AND status IN ('pending', 'stale', 'active')",
                (reason.strip()[:500], now, now, rule_id),
            ).rowcount or 0
        return {"ok": bool(updated)}

    # ── 自动确认的质量闸 ──────────────────────────────────────────────

    @staticmethod
    def own_flags(rule: dict[str, Any], stored: list[str] | None = None) -> list[str]:
        """规则自身的质量标记：落库的 ∪ 按说明和结构现算的（存量规则没存标记也能被识别）。"""
        cond = rule.get("condition")
        if not isinstance(cond, dict):
            cond = _json_object(rule.get("condition_json"))
        leaves = (cond or {}).get("leaves") or []
        min_hit = int(rule.get("min_hit") or (cond or {}).get("min_hit") or 0)
        requires_all = (cond or {}).get("logic_mode", "k_of_n") != "all_groups" and min_hit >= len(leaves) > 0
        flags = list(stored if stored is not None else _json_list(rule.get("quality_flags")))
        if requires_all and _OR_INTENT.search(str(rule.get("llm_reason") or "")):
            if FLAG_OR_INTENT_MISMATCH not in flags:
                flags.append(FLAG_OR_INTENT_MISMATCH)
        return flags

    @classmethod
    def _gate_reasons(cls, conn: Any, rule: dict[str, Any]) -> list[str]:
        """自动确认前对单条规则把关，返回拦截标记（空 = 可以自动通过）。

        规则自身、上游依据边（存在、已入图、是诊断依据）、引用的单项标准任一有问题就不放行。
        """
        reasons = [flag for flag in cls.own_flags(rule) if flag in RULE_GATE_FLAGS]
        cond = rule.get("condition")
        if not isinstance(cond, dict):
            cond = _json_object(rule.get("condition_json"))
        raw_edges = rule.get("source_edge_ids")
        edge_ids = raw_edges if isinstance(raw_edges, list) else _json_list(raw_edges)
        edge_ids = [str(e) for e in edge_ids if str(e or "").strip()]
        std_ids = [str(lf.get("standard_id")) for lf in (cond or {}).get("leaves") or [] if lf.get("standard_id")]
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if edge_ids and "kg_relationships" in tables:
            ph = ",".join("?" * len(edge_ids))
            edges = {
                str(r["id"]): r for r in conn.execute(
                    f"SELECT id, status, relation_type, properties_json FROM kg_relationships WHERE id IN ({ph})",
                    edge_ids,
                )
            }
            for eid in edge_ids:
                edge = edges.get(eid)
                if edge is None:
                    reasons.append(FLAG_UPSTREAM_EDGE_MISSING)
                elif str(edge["status"] or "") != "active":
                    reasons.append(FLAG_UPSTREAM_EDGE_INACTIVE)
                elif str(edge["relation_type"] or "").upper().endswith("_BASIS"):
                    props = _json_object(edge["properties_json"])
                    if str(props.get("role") or "").strip().upper() != _REQUIRED_ROLE:
                        reasons.append(FLAG_UPSTREAM_EDGE_NOT_DIAGNOSTIC)
        if std_ids and "basis_standards" in tables:
            from app.services.basis_standard_service import BasisStandardService

            ph = ",".join("?" * len(std_ids))
            found = {
                str(r["id"]): r for r in conn.execute(
                    f"SELECT * FROM basis_standards WHERE id IN ({ph})", std_ids
                )
            }
            for sid in std_ids:
                standard = found.get(sid)
                if standard is None:
                    reasons.append(FLAG_LEAF_STANDARD_MISSING)
                elif str(standard["status"] or "") == "rejected":
                    reasons.append(FLAG_LEAF_STANDARD_REJECTED)
                elif BasisStandardService.blocking_reasons(dict(standard)):
                    reasons.append(FLAG_LEAF_STANDARD_BLOCKED)
        return list(dict.fromkeys(reasons))

    def blocking_reasons(self, rule: dict[str, Any]) -> list[str]:
        """单条规则的自动确认拦截标记。"""
        with self.db.connect() as conn:
            return self._gate_reasons(conn, rule)

    @classmethod
    def auto_confirm(cls, conn: Any, disease_codes: set[str] | None, now: str) -> dict[str, int]:
        """图谱同步前过一遍质量闸（系统自动确认的，系统也能撤回）。

        - 待审 / 待重新确认：过闸的置 active 并记 auto；被拦的保持原状、不推送；
        - 已生效且不是人工锁定的：现在过不了闸的退回待审（上游依据边变了、引用的标准被拦）。
        人工锁定（human_locked）的规则只认人的结论，这里不碰。
        """
        scope_sql = ""
        params: list[Any] = []
        if disease_codes is not None:
            scope_sql = f" AND disease_code IN ({','.join('?' * len(disease_codes))})"
            params.extend(sorted(disease_codes))
        rows = conn.execute(
            f"SELECT * FROM generated_rules WHERE human_locked = 0{scope_sql}", params
        ).fetchall()
        confirmed = blocked = revoked = 0
        for row in rows:
            reasons = cls._gate_reasons(conn, dict(row))
            status = str(row["status"] or "")
            if status in ("pending", "stale"):
                if reasons:
                    blocked += 1
                    continue
                conn.execute(
                    "UPDATE generated_rules SET status = 'active', reviewed_by = 'auto', reviewed_at = ?, "
                    "updated_at = ? WHERE id = ?",
                    (now, now, row["id"]),
                )
                confirmed += 1
            elif status == "active" and reasons:
                conn.execute(
                    "UPDATE generated_rules SET status = 'stale', reviewed_by = '', updated_at = ? WHERE id = ?",
                    (now, row["id"]),
                )
                revoked += 1
        return {"confirmed": confirmed, "blocked": blocked, "revoked": revoked}
