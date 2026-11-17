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
from typing import Any

from app.clients.llm_client import LLMClient
from app.db.database import Database
from app.db.schema import ensure_once

logger = logging.getLogger("zoe-cdss")

# 判定语义统一走 app.services.judgment（单一实现）；本服务只做组合。
from app.services.judgment import DIRECTIONS, judgment_text

# 依据边类型 → 方向属性键（与 knowledge_center_service.basis_edge_prop 同口径）
BASIS_EDGE_PROP = {
    "DISEASE_HAS_LAB_BASIS": "direction",
    "DISEASE_HAS_EXAM_BASIS": "polarity",
}

# 组合上限（engine v2 教训：无上限会生成几十条无意义组合）
MIN_LEAVES = 2
MAX_LEAVES = 3
# 每疾病草稿上限：防止单一疾病刷屏审核台
MAX_RULES_PER_DISEASE = 3
# 单次 LLM 调用超时（秒）
_LLM_TIMEOUT = 60

# 只认 role=DIAGNOSTIC 的边参与组合（MONITOR/SUPPORT 是随访/佐证，不构成组合判定）
_REQUIRED_ROLE = "DIAGNOSTIC"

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


def _content_hash(leaves: list[dict[str, Any]], min_hit: int, evidence_texts: list[str]) -> str:
    """Content fingerprint excluding source refs (engine metadata.py 纪律：
    溯源增长不使已审条目失效，只有判定语义变化才 stale)。"""
    payload = {
        "leaves": sorted(
            json.dumps({k: v for k, v in leaf.items() if k != "edge_id"}, ensure_ascii=False, sort_keys=True)
            for leaf in leaves
        ),
        "min_hit": min_hit,
    }
    return hashlib.sha256(
        json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf-8")
    ).hexdigest()[:32]


def _leaf_label(leaf: dict[str, Any]) -> str:
    """叶子的判定语义 → 人读文本（判定来自依据标准快照 judgment）。"""
    return f"{leaf.get('lab_name') or leaf.get('lab_code')} {judgment_text(leaf.get('judgment') or {})}"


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

    # ── 数据加载：已审依据边（唯一数据来源，全部现成） ─────────────────

    def _load_basis_edges(self, doc_id: str | None = None) -> list[dict[str, Any]]:
        """Load approved (active) basis edges with endpoint codes.

        叶子材料 = 依据边本身：lab_code 取 LabBasis/ExamBasis 节点 code
        （已锚字典域，与患者 LIS 归一同域），direction/polarity、role、
        strength、evidence_text 取边属性。
        """
        # 只取「依据标准已 active」的边：判定口径的唯一权威源是 basis_standards，
        # 标准未审的边不参与组合（宁缺毋错，与码域闸同哲学）。
        sql = (
            "SELECT r.id AS edge_id, r.doc_id, r.relation_type, r.properties_json, "
            "       s.name AS disease_name, s.code AS disease_code, s.properties_json AS sprops, "
            "       e.name AS lab_name, e.code AS lab_code, e.properties_json AS eprops, "
            "       b.id AS standard_id, b.judgment_json AS standard_judgment, "
            "       b.evidence_text AS standard_evidence, b.source_name AS standard_source "
            "FROM kg_relationships r "
            "JOIN kg_nodes s ON s.id = r.start_node_id "
            "JOIN kg_nodes e ON e.id = r.end_node_id "
            "JOIN basis_standards b ON b.edge_id = r.id AND b.status = 'active' "
            "WHERE r.status = 'active' "
            "AND r.relation_type IN ('DISEASE_HAS_LAB_BASIS', 'DISEASE_HAS_EXAM_BASIS')"
        )
        params: list[Any] = []
        if doc_id:
            sql += " AND r.doc_id = ?"
            params.append(doc_id)
        rows: list[dict[str, Any]] = []
        with self.db.connect() as conn:
            for r in conn.execute(sql, params).fetchall():
                rel = dict(r)
                props = json.loads(rel.get("properties_json") or "{}")
                direction = str(
                    props.get(BASIS_EDGE_PROP.get(rel["relation_type"], "direction")) or ""
                ).strip().upper()
                if direction not in DIRECTIONS:
                    continue  # 无方向依据不参与组合（与同步闸同口径）
                if str(props.get("role") or "").strip().upper() != _REQUIRED_ROLE:
                    continue
                # 码域闸（与同步器同口径）：节点 code 列优先，回落节点属性里的
                # 疾病 icd10 / 依据节点属性 code；两处都没有则拦截。
                sprops = json.loads(rel.get("sprops") or "{}")
                eprops = json.loads(rel.get("eprops") or "{}")
                disease_code = str(
                    rel.get("disease_code")
                    or sprops.get("code")
                    or sprops.get("dictTermCode")
                    or sprops.get("icd10")
                    or ""
                ).strip()
                # 依据节点码回落：无 code 属性时用「节点名去空白+小写」——
                # 与 ExamBasis 生产码域同构（归一化所见名，如 st段抬高）。
                # LabBasis 演示数据未锚 K_LAB_SUBITEM_DICT 时也能成码；
                # 执行端按 (code,dir) 对码，错码不命中，不会产生误报。
                lab_code = str(
                    rel.get("lab_code")
                    or eprops.get("code")
                    or eprops.get("dictTermCode")
                    or _normalize_term_code(str(rel.get("lab_name") or ""))
                ).strip()
                if not disease_code or not lab_code:
                    continue
                judgment = json.loads(rel.get("standard_judgment") or "{}")
                rows.append(
                    {
                        "edge_id": rel["edge_id"],
                        "doc_id": rel["doc_id"],
                        "disease_code": disease_code,
                        "disease_name": str(rel.get("disease_name") or disease_code),
                        "lab_code": lab_code,
                        "lab_name": str(rel.get("lab_name") or lab_code),
                        "direction": direction,
                        "strength": float(props.get("strength") or 0.8),
                        "evidence_text": str(rel.get("standard_evidence") or props.get("evidence_text") or "").strip(),
                        "source_name": str(rel.get("standard_source") or "").strip(),
                        "standard_id": rel["standard_id"],
                        "judgment": judgment,
                    }
                )
        return rows

    # ── LLM 起草层 ────────────────────────────────────────────────────

    def _build_prompt(
        self, disease_code: str, disease_name: str, edges: list[dict[str, Any]]
    ) -> tuple[str, str]:
        lines = []
        for i, e in enumerate(edges, start=1):
            quote = (e["evidence_text"] or "（无引句）")[:120]
            lines.append(
                f"{i}. lab_code={e['lab_code']}（{e['lab_name']}）"
                f"判定口径={judgment_text(e.get('judgment') or {})} "
                f"strength={e['strength']} 引句：{quote}"
            )
        system = (
            "你是临床指南知识编辑。任务：把某疾病的诊断依据边组合成候选组合规则"
            "（供医生端疑似疾病推荐加权使用）。只依据给定依据边，禁止引入外部知识、"
            "禁止编造 lab_code。只输出 JSON。"
        )
        user = (
            f"疾病：{disease_name}（{disease_code}）\n"
            f"可用依据边：\n" + "\n".join(lines) + "\n\n"
            "请挑选临床上适合**同时满足**才构成强信号的 2-3 条依据边组成一条候选规则。\n"
            "要求：\n"
            "- 叶子只能从上面列表选（序号即为叶子，判定口径已由依据标准确定，不要改写）\n"
            "- 只组合同时满足才有意义的依据（如 心肌标志物异常+心电图改变）；"
            "如果没有任何两条适合组合，返回空数组\n"
            "返回格式：\n"
            '{"candidates":[{"leaf_indexes":[1,2],"min_hit":2,"reason":"一句话理由"}]}\n'
            "leaf_indexes 是上面列表的序号（1 起）。只返回 JSON。"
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
            result_text = await asyncio.wait_for(
                self.llm._chat(
                    user,
                    system=system,
                    temperature=0.0,
                    max_tokens=1024,
                    json_mode=True,
                ),
                timeout=_LLM_TIMEOUT,
            )
            data = json.loads(self.llm._extract_json(result_text))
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
    ) -> dict[str, Any] | None:
        """Validate one LLM candidate against the real edges; None = rejected."""
        # 幻觉闸：叶子序号必须指向真实输入边，且不重复
        try:
            idx = [int(i) for i in leaf_indexes]
        except (TypeError, ValueError):
            return None
        if len(idx) < MIN_LEAVES or len(idx) > MAX_LEAVES or len(set(idx)) != len(idx):
            return None
        if any(i < 1 or i > len(edges) for i in idx):
            return None
        # min_hit 闸：2 <= min_hit <= 叶子数
        try:
            mh = int(min_hit)
        except (TypeError, ValueError):
            mh = len(idx)
        if mh < MIN_LEAVES or mh > len(idx):
            mh = len(idx)

        picked = [edges[i - 1] for i in idx]
        leaves: list[dict[str, Any]] = []
        for e in picked:
            # 判定口径来自依据标准（唯一权威源）；叶子只引用 standard_id，
            # 并带 judgment 快照用于展示与 stale 指纹。标准缺失/未审批的边
            # 在 _load_basis_edges 已过滤，这里再守一道。
            judgment = e.get("judgment") or {}
            if not e.get("standard_id") or not judgment.get("kind"):
                return None
            leaves.append(
                {
                    "lab_code": e["lab_code"],
                    "lab_name": e["lab_name"],
                    "edge_id": e["edge_id"],
                    "standard_id": e["standard_id"],
                    "judgment": judgment,
                }
            )
        evidence_texts = [e["evidence_text"] for e in picked if e["evidence_text"]]
        doc_ids = {e["doc_id"] for e in picked if e["doc_id"]}
        return {
            "doc_id": sorted(doc_ids)[0] if doc_ids else None,
            "disease_code": disease["disease_code"],
            "disease_name": disease["disease_name"],
            "rule_type": "combination",
            "leaves": leaves,
            "min_hit": mh,
            "source_edge_ids": [e["edge_id"] for e in picked],
            "evidence_texts": evidence_texts,
            "llm_reason": str(reason or "").strip()[:500] or None,
            "test_case": self._build_test_case(disease, leaves),
        }

    def _build_test_case(
        self, disease: dict[str, Any], leaves: list[dict[str, Any]]
    ) -> dict[str, Any]:
        """Positive sample: hypothetical findings that must hit every leaf.

        示例数据（参考范围是假想值，仅供审核看形状，不是标准配置）。
        """
        findings = []
        for leaf in leaves:
            finding: dict[str, Any] = {"code": leaf["lab_code"], "name": leaf["lab_name"]}
            judgment = leaf.get("judgment") or {}
            kind = judgment.get("kind")
            if kind in ("uln_multiplier", "percentile"):
                finding.update({"value": 0.13, "unit": "示例单位", "ref_upper": 0.04, "dir": "HIGH"})
            elif kind == "direction":
                direction = judgment.get("direction")
                if direction == "HIGH":
                    finding.update({"value": 9.5, "unit": "示例单位", "ref_upper": 0.04, "dir": "HIGH"})
                elif direction == "LOW":
                    finding.update({"value": 1.2, "unit": "示例单位", "ref_lower": 3.5, "dir": "LOW"})
                elif direction == "POS":
                    finding.update({"value": "阳性", "dir": "POS"})
                elif direction == "NEG":
                    finding.update({"value": "阴性", "dir": "NEG"})
            elif kind == "absolute":
                finding.update({"value": judgment.get("value"), "unit": judgment.get("unit") or "示例单位",
                                "dir": "HIGH"})
            findings.append(finding)
        return {
            "disclaimer": "示例数据：数值为假想值，仅供审核确认规则可触发",
            "expected": f"命中 {disease['disease_name']}（{disease['disease_code']}）组合规则",
            "findings": findings,
        }

    def _persist(
        self, rule: dict[str, Any]
    ) -> str:
        """Idempotent insert/update; returns action taken."""
        now = _utc_now()
        leaves = rule["leaves"]
        condition = {"type": "and", "leaves": leaves, "min_hit": rule["min_hit"]}
        dedup = _dedup_key(rule["disease_code"], leaves)
        content = _content_hash(leaves, rule["min_hit"], rule["evidence_texts"])
        with self.db.connect() as conn:
            existing = conn.execute(
                "SELECT id, status, content_hash FROM generated_rules WHERE dedup_key = ?",
                (dedup,),
            ).fetchone()
            if existing:
                if existing["content_hash"] == content and existing["status"] in (
                    "pending",
                    "active",
                ):
                    return "skipped"
                # 依据边语义变化（或此前被拒后重新生成）：置 stale 复审
                conn.execute(
                    "UPDATE generated_rules SET condition_json = ?, min_hit = ?, "
                    "evidence_texts = ?, llm_reason = ?, test_case_json = ?, "
                    "source_edge_ids = ?, status = 'stale', content_hash = ?, "
                    "updated_at = ? WHERE id = ?",
                    (
                        json.dumps(condition, ensure_ascii=False),
                        rule["min_hit"],
                        json.dumps(rule["evidence_texts"], ensure_ascii=False),
                        rule["llm_reason"],
                        json.dumps(rule["test_case"], ensure_ascii=False),
                        json.dumps(rule["source_edge_ids"], ensure_ascii=False),
                        content,
                        now,
                        existing["id"],
                    ),
                )
                return "staled"
            conn.execute(
                "INSERT INTO generated_rules(id, doc_id, disease_code, disease_name, "
                "rule_type, condition_json, min_hit, dedup_key, source_edge_ids, "
                "evidence_texts, llm_reason, test_case_json, status, content_hash, "
                "created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'pending', ?, ?, ?)",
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
                    now,
                    now,
                ),
            )
            return "created"

    # ── 对外入口 ──────────────────────────────────────────────────────

    async def generate_for_doc(self, doc_id: str) -> dict[str, int]:
        """Generate (idempotently) rule drafts for one document's basis edges."""
        edges = self._load_basis_edges(doc_id)
        return await self._generate(edges)

    async def generate_all(self) -> dict[str, int]:
        """Regenerate drafts across every document (manual trigger)."""
        edges = self._load_basis_edges()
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
            disease_edges = sorted(
                disease["edges"], key=lambda x: (-x["strength"], x["lab_code"])
            )
            if len(disease_edges) < MIN_LEAVES:
                continue
            # 只留 strength 头部若干条进提示，防 prompt 过长 + 垃圾组合
            disease_edges = disease_edges[:8]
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

    # ── 查询 / 审批 ───────────────────────────────────────────────────

    def list_rules(
        self,
        doc_id: str | None = None,
        status: str | None = None,
        page: int = 1,
        page_size: int = 20,
    ) -> dict[str, Any]:
        where, params = [], []
        if doc_id:
            where.append("doc_id = ?")
            params.append(doc_id)
        if status:
            where.append("status = ?")
            params.append(status)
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
        items = []
        for r in rows:
            item = dict(r)
            item["condition"] = json.loads(item.pop("condition_json") or "{}")
            item["source_edge_ids"] = json.loads(item.pop("source_edge_ids") or "[]")
            item["evidence_texts"] = json.loads(item.pop("evidence_texts") or "[]")
            item["test_case"] = json.loads(item.pop("test_case_json") or "null")
            # 叶子展示：判定口径文本逐叶渲染（规则详情页"规则也有依据"）
            for leaf in item["condition"].get("leaves", []):
                leaf["judgment_text"] = judgment_text(leaf.get("judgment") or {})
            item["condition_text"] = " 且 ".join(
                _leaf_label(l) for l in item["condition"].get("leaves", [])
            )
            items.append(item)
        return {"total": total, "page": page, "page_size": page_size, "items": items}

    def approve_rule(
        self, rule_id: str, min_hit: int | None = None, drop_leaf_index: int | None = None
    ) -> dict[str, Any]:
        """Approve a draft. 允许删减叶子/调 min_hit；不允许加条件（保血缘）。"""
        now = _utc_now()
        with self.db.connect() as conn:
            row = conn.execute(
                "SELECT * FROM generated_rules WHERE id = ?", (rule_id,)
            ).fetchone()
            if not row:
                return {"ok": False, "error": "rule not found"}
            if row["status"] not in ("pending", "stale"):
                return {"ok": False, "error": f"status {row['status']} not approvable"}
            condition = json.loads(row["condition_json"] or "{}")
            leaves = condition.get("leaves") or []
            if drop_leaf_index is not None:
                if not (0 <= drop_leaf_index < len(leaves)):
                    return {"ok": False, "error": "leaf index out of range"}
                leaves = [l for i, l in enumerate(leaves) if i != drop_leaf_index]
                if len(leaves) < MIN_LEAVES:
                    return {"ok": False, "error": "至少保留 2 个叶子；更少请直接拒绝"}
            mh = int(min_hit) if min_hit else int(condition.get("min_hit") or MIN_LEAVES)
            mh = max(MIN_LEAVES, min(mh, len(leaves)))
            condition["leaves"] = leaves
            condition["min_hit"] = mh
            conn.execute(
                "UPDATE generated_rules SET condition_json = ?, min_hit = ?, "
                "status = 'active', updated_at = ? WHERE id = ?",
                (json.dumps(condition, ensure_ascii=False), mh, now, rule_id),
            )
        return {"ok": True}

    def reject_rule(self, rule_id: str, reason: str = "") -> dict[str, Any]:
        now = _utc_now()
        with self.db.connect() as conn:
            updated = conn.execute(
                "UPDATE generated_rules SET status = 'rejected', reject_reason = ?, "
                "updated_at = ? WHERE id = ? AND status IN ('pending', 'stale')",
                (reason.strip()[:500], now, rule_id),
            ).rowcount or 0
        return {"ok": bool(updated)}
