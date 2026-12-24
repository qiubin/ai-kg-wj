"""AI 预审 —— pending 图谱节点/关系的辅助复核（LLM 只建议，不拍板）。

流水线位置：抽取落库（含结构硬闸）→ pending 条目 → 本服务批量预审 →
ai_verdict / ai_reason / ai_confidence 落列 → 人一键采纳（或抽查 uncertain）
→ active / rejected → 同步。

纪律（与 rule_generation_service 同源）：
- LLM 只对给定条目输出 verdict，理由必须落在输入给出的引句/属性上；
  id 不在本批集合内的输出一律丢弃（防幻觉），verdict 不在枚举内亦丢弃。
- 结构硬闸已拒的条目（status=rejected，direction_mismatch 等）不进预审
  ——那是代码结论，不是医学判断。
- AI 永不直接改 status：apply 由显式 API（review-batch）触发并记
  reviewed_by='ai'，出问题可整批回滚。
"""

from __future__ import annotations

import json
import logging
import time
from dataclasses import dataclass
from typing import Any, Literal

from pydantic import BaseModel, Field

from app.clients.llm_client import LLMClient
from app.db.database import Database
from app.db.schema import ensure_once
from app.services.node_review_sources import review_lookup_terms, search_review_sources
from app.services.prompt_service import (
    DEFAULT_AI_REVIEW_SYSTEM,
    DEFAULT_NODE_REVIEW_SYSTEM,
    DEFAULT_RELATION_REVIEW_SYSTEM,
    PromptService,
)

logger = logging.getLogger("zoe-cdss")

# 单次 LLM 调用审核的条目上限：过长提示词稀释注意力，审了不如不审。
_BATCH_SIZE = 20
_VERDICTS = {"approve", "reject", "uncertain"}
_DEFAULT_SYSTEM = DEFAULT_AI_REVIEW_SYSTEM

_NODE_REVIEW_SYSTEM = DEFAULT_NODE_REVIEW_SYSTEM
_REL_REVIEW_SYSTEM = DEFAULT_RELATION_REVIEW_SYSTEM

_COMMON_PROP_LABELS: dict[str, str] = {
    "aliasSynonym": "别名 / 同义词",
    "aliases": "别名",
    "diagnosticCriteria": "诊断标准",
    "symptoms": "临床表现 / 症状",
    "symptom": "症状",
    "definition": "疾病定义",
    "overview": "概述",
    "etiology": "病因",
    "pathogenesis": "发病机制",
    "complications": "并发症",
    "differentialDiagnosis": "鉴别诊断",
    "treatment": "治疗原则 / 方案",
    "treatmentPrinciple": "治疗原则",
    "medication": "用药方案",
    "examination": "检查项目",
    "laboratory": "检验项目",
    "prognosis": "预后",
    "prevention": "预防",
    "epidemiology": "流行病学",
    "classification": "分型 / 分级",
    "department": "就诊科室",
    "population": "好发人群",
    "code": "标准编码",
    "icd10": "ICD-10 编码",
    "engName": "英文名称",
    "evidence_text": "原文依据",
}

_CODE_PROP_KEYS = {"code", "icd10", "dict_term_code", "dictTermCode", "dict_code"}
_INFO_ONLY_FLAGS = {"name_only_class", "non_codable", "multi_doc_conflict", "differential_ref_node"}
_VALID_DIRECTIONS = {"HIGH", "LOW", "POS", "NEG", "ABNORMAL"}
_VALID_POLARITIES = {"POS", "NEG"}
_VALID_ROLES = {"DIAGNOSTIC", "SUPPORT", "MONITOR"}
_VALID_PRIORITIES = {"MUST_RULE_OUT", "COMMON"}
_BUILTIN_REL_EDITABLE_KEYS = {
    "direction", "polarity", "role", "strength", "evidence_text", "source_name", "reference_range",
    "priority", "overlap_points", "diff_points", "key_tests",
}


class NodeReviewFinding(BaseModel):
    area: str
    problem: str
    evidence: str = ""
    suggestion: str = ""


class NodePropertySuggestion(BaseModel):
    key: str
    label: str = ""
    action: Literal["keep", "update", "add", "clear"] = "keep"
    current_value: str = ""
    suggested_value: str = ""
    reason: str = ""
    evidence: str = ""


class NodeReviewAdvice(BaseModel):
    assessment: Literal["needs_revision", "insufficient_evidence", "no_obvious_issue"]
    summary: str
    findings: list[NodeReviewFinding] = Field(default_factory=list)
    missing_information: list[str] = Field(default_factory=list)
    property_suggestions: list[NodePropertySuggestion] = Field(default_factory=list)


class NodeReviewSource(BaseModel):
    field: str
    quote: str
    chunk_index: int
    page_no: int | None = None
    section_title: str | None = None
    doc_id: str = ""


class _SourceAssessment(BaseModel):
    source_id: str
    quote: str = ""
    supported_fields: list[str] = Field(default_factory=list)
    note: str = ""


class _ModelNodeReview(NodeReviewAdvice):
    source_assessments: list[_SourceAssessment] = Field(default_factory=list)


class NodeReviewCandidate(NodeReviewSource):
    source_id: str
    matched_term: str
    supported_fields: list[str] = Field(default_factory=list)
    supporting_quote: str = ""
    note: str = ""
    status: Literal["supported", "insufficient", "unassessed"] = "unassessed"


class NodeReviewLookup(BaseModel):
    scope: Literal["disease", "node"]
    terms: list[str]
    candidates: list[NodeReviewCandidate]


class NodeStandardizationHint(BaseModel):
    node_id: str
    label: str = ""
    current_name: str
    current_code: str = ""
    target_name: str
    target_code: str
    dict_code: str = ""
    merge_target_id: str = ""
    merge_target_name: str = ""


class NodeReviewReport(NodeReviewAdvice):
    sources: list[NodeReviewSource] = Field(default_factory=list)
    lookup: NodeReviewLookup
    field_labels: dict[str, str] = Field(default_factory=dict)
    standardization: NodeStandardizationHint | None = None


class RelationReviewItem(BaseModel):
    rel_id: str
    start_node_name: str
    end_node_name: str
    relation_type: str
    relation_name: str
    direction: Literal["outbound", "inbound"] = "outbound"
    current_status: str = "active"
    quality_flags: list[str] = Field(default_factory=list)
    current_properties: dict[str, Any] = Field(default_factory=dict)
    action: Literal["keep", "update", "delete", "uncertain"] = "uncertain"
    suggested_properties: dict[str, Any] = Field(default_factory=dict)
    reason: str = ""
    evidence: str = ""
    doc_id: str = ""
    page_no: int | None = None
    chunk_index: int | None = None
    section_title: str | None = None
    endpoint_standardization: NodeStandardizationHint | None = None


class NodeRelationsReviewReport(BaseModel):
    node_id: str
    node_name: str
    total_in_scope: int = 0
    reviewed_count: int = 0
    offset: int = 0
    has_more: bool = False
    summary: str = ""
    items: list[RelationReviewItem] = Field(default_factory=list)


class _ModelRelReviewItem(BaseModel):
    rel_id: str
    action: str = "uncertain"
    suggested_properties: dict[str, Any] = Field(default_factory=dict)
    reason: str = ""
    evidence: str = ""


class _ModelRelReview(BaseModel):
    summary: str = ""
    items: list[_ModelRelReviewItem] = Field(default_factory=list)


@dataclass(frozen=True)
class _ReviewContext:
    node: dict[str, Any]
    sources: list[dict[str, Any]]
    scope: str
    terms: list[str]
    candidates: list[dict[str, Any]]
    field_labels: dict[str, str] = None  # type: ignore[assignment]

    def __post_init__(self) -> None:
        if self.field_labels is None:
            object.__setattr__(self, "field_labels", {})


class NodeReviewChanged(Exception):
    pass


class NodeReviewUnavailable(Exception):
    pass


def _without_spaces(text: str) -> str:
    return "".join(text.split())


def _ensure_ai_columns(db: Database) -> None:
    with db.connect() as conn:
        for table in ("kg_nodes", "kg_relationships"):
            cols = {row["name"] for row in conn.execute(f"PRAGMA table_info({table})")}
            for col, ddl in (
                ("ai_verdict", "TEXT"),
                ("ai_reason", "TEXT"),
                ("ai_confidence", "REAL"),
                ("ai_reviewed_at", "TEXT"),
                ("reviewed_by", "TEXT"),
            ):
                if col not in cols:
                    conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} {ddl}")


def _shorten(value: Any, limit: int = 400) -> str:
    text = json.dumps(value, ensure_ascii=False) if not isinstance(value, str) else value
    return text if len(text) <= limit else text[:limit] + "…"


def _quotes(properties_json: str | None) -> str:
    """properties_json 里的引句字段（evidence/quote/mention）压成一段。"""
    if not properties_json:
        return ""
    try:
        props = json.loads(properties_json)
    except (ValueError, TypeError):
        return ""
    parts: list[str] = []
    for key in ("evidence_text", "quote", "evidence", "mention"):
        value = props.get(key)
        if isinstance(value, str) and value.strip():
            parts.append(value.strip())
        elif isinstance(value, list):
            parts.extend(str(v)[:200] for v in value if isinstance(v, str) and v.strip())
    return " | ".join(parts)[:1200]


class AiReviewService:
    def __init__(self, db: Database, llm: LLMClient):
        self.db = db
        self.llm = llm
        self.failed_batches = 0
        ensure_once(db.path, "kg-ai-review", lambda: _ensure_ai_columns(db))

    def _system_prompt(self) -> str:
        """提示词可编辑（系统设置 → 提示词配置 ai_review_system）。"""
        return PromptService(self.db).get_config("ai_review_system") or _DEFAULT_SYSTEM

    def _node_review_prompt(self) -> str:
        """单节点属性审核的提示词可编辑（系统设置 → 提示词配置 ai_review_node_system）。"""
        return PromptService(self.db).get_config("ai_review_node_system") or _NODE_REVIEW_SYSTEM

    def _relation_review_prompt(self) -> str:
        """关系审核的提示词可编辑（系统设置 → 提示词配置 ai_review_relation_system）。"""
        return PromptService(self.db).get_config("ai_review_relation_system") or _REL_REVIEW_SYSTEM

    def _load_node_field_labels(self, conn: Any, node_label: str) -> dict[str, str]:
        """读取图谱模板中该节点类别的属性中文名，叠加内置常用属性名兜底。"""
        labels: dict[str, str] = dict(_COMMON_PROP_LABELS)
        has_tpl = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'knowledge_templates'"
        ).fetchone()
        if not has_tpl:
            return labels
        want = str(node_label or "").strip().lower()
        rows = conn.execute(
            "SELECT payload_json FROM knowledge_templates WHERE template_type = 'graph' ORDER BY id"
        ).fetchall()
        for row in rows:
            payload = self.db.json_loads(row["payload_json"], {}) or {}
            classes = payload.get("node_classes") or payload.get("nodeClasses") or []
            if not isinstance(classes, list):
                continue
            for nc in classes:
                if not isinstance(nc, dict):
                    continue
                code = str(nc.get("classCode") or nc.get("class_code") or nc.get("code") or "").strip().lower()
                if want and code and code != want:
                    continue
                for prop in nc.get("properties") or []:
                    if not isinstance(prop, dict):
                        continue
                    pkey = str(prop.get("code") or prop.get("id") or prop.get("key") or "").strip()
                    pname = str(prop.get("name") or prop.get("label") or "").strip()
                    if pkey and pname:
                        labels[pkey] = pname
        return labels

    def _node_review_context(self, node_id: str) -> _ReviewContext:
        with self.db.connect() as conn:
            node_cols = {r["name"] for r in conn.execute("PRAGMA table_info(kg_nodes)").fetchall()}
            src_col = ", source_doc_ids_json" if "source_doc_ids_json" in node_cols else ""
            row = conn.execute(
                "SELECT id, doc_id, name, label, code, dict_term_code, dict_code, quality_flags, "
                f"properties_json, evidence_json{src_col} "
                "FROM kg_nodes WHERE id = ? AND status IN ('active', 'pending')", (node_id,),
            ).fetchone()
            if row is None:
                raise KeyError(node_id)
            node = dict(row)
            evidence = self.db.json_loads(node.pop("evidence_json"), {})
            properties = self.db.json_loads(node.pop("properties_json"), {})
            raw_src_ids = self.db.json_loads(node.pop("source_doc_ids_json", None), [])
            doc_ids: list[str] = []
            for did in [node.get("doc_id"), *(raw_src_ids if isinstance(raw_src_ids, list) else [])]:
                s = str(did or "").strip()
                if s and s not in doc_ids:
                    doc_ids.append(s)
            chunks: list[dict[str, Any]] = []
            for did in doc_ids:
                chunks.extend(
                    dict(chunk)
                    for chunk in conn.execute(
                        "SELECT doc_id, chunk_index, content, page_no, section_title "
                        "FROM extraction_chunks WHERE doc_id = ? ORDER BY chunk_index",
                        (did,),
                    )
                )
            scope, disease_names, node_names = review_lookup_terms(self.db, conn, node, evidence)
            field_labels = self._load_node_field_labels(conn, str(node.get("label") or ""))

        node["properties"] = properties if isinstance(properties, dict) else {}
        spans = []
        if isinstance(evidence, dict):
            spans.append(("实体名称", evidence.get("mention") or evidence))
            if isinstance(evidence.get("properties"), dict):
                spans.extend(evidence["properties"].items())
        elif isinstance(evidence, list):
            spans.extend(("实体名称", {"quote": quote}) for quote in evidence)
        if isinstance(node["properties"].get("evidence_text"), str):
            spans.append(("原文引句", {"quote": node["properties"]["evidence_text"]}))

        normalized = [(chunk, _without_spaces(chunk["content"])) for chunk in chunks]
        sources = []
        seen = set()
        for field, span in spans:
            if not isinstance(span, dict) or not isinstance(span.get("quote"), str):
                continue
            quote = span["quote"].strip()
            probe = _without_spaces(quote)
            if len(probe) < 2 or (field, probe) in seen:
                continue
            matches = [chunk for chunk, text in normalized if probe in text]
            if not matches:
                continue
            span_doc_id = str(span.get("doc_id") or "").strip()
            chunk = next(
                (
                    match for match in matches
                    if match["chunk_index"] == span.get("chunk_index")
                    and (not span_doc_id or match.get("doc_id") == span_doc_id)
                ),
                matches[0],
            )
            seen.add((field, probe))
            content = chunk["content"]
            position = content.find(quote)
            context = content[max(0, position - 200):position + len(quote) + 400] if position >= 0 else quote
            sources.append({
                "field": field, "quote": quote, "chunk_index": chunk["chunk_index"],
                "page_no": chunk["page_no"], "section_title": chunk["section_title"],
                "doc_id": str(chunk.get("doc_id") or node.get("doc_id") or ""),
                "context": context[:1200],
            })
            if len(sources) >= 12:
                break
        candidates = search_review_sources(
            chunks, disease_names, node_names, disease_node=node["label"].lower() == "disease",
        )
        return _ReviewContext(
            node, sources, scope, list(dict.fromkeys(disease_names + node_names)),
            candidates, field_labels,
        )

    async def review_node(self, node_id: str) -> NodeReviewReport:
        context = self._node_review_context(node_id)
        if not context.sources and not context.candidates:
            return NodeReviewReport(
                assessment="insufficient_evidence",
                summary="已保存的引句未能核验，回查来源文档也未找到相关段落。",
                missing_information=["请核对节点名称、同义词及来源文档是否完整。"],
                lookup=NodeReviewLookup(scope=context.scope, terms=context.terms, candidates=[]),
                field_labels=context.field_labels,
            )

        props = context.node["properties"]
        field_ids = list(dict.fromkeys(["实体名称", "节点类型", "编码", *props]))
        template_fields = [
            {"key": k, "label": v}
            for k, v in context.field_labels.items()
            if k not in _CODE_PROP_KEYS and (k in props or k in _COMMON_PROP_LABELS)
        ][:24]
        try:
            raw = await self.llm._chat(
                self.db.json_dumps({
                    "node": context.node,
                    "field_ids": field_ids,
                    "field_labels": {k: context.field_labels.get(k, k) for k in props},
                    "template_fields": template_fields,
                    "verified_sources": context.sources,
                    "lookup_candidates": context.candidates,
                }),
                system=self._node_review_prompt(), temperature=0.1, max_tokens=3500, json_mode=True,
            )
            advice = _ModelNodeReview.model_validate_json(self.llm._extract_json(raw))
        except Exception as exc:
            logger.warning("node AI review failed (%s): %s", node_id, type(exc).__name__)
            raise NodeReviewUnavailable("模型未能返回有效审核建议，请检查模型配置或稍后重试。") from exc

        try:
            unchanged = self._node_review_context(node_id) == context
        except KeyError:
            unchanged = False
        if not unchanged:
            raise NodeReviewChanged("审核期间节点或原文有更新，请重新分析。")
        verified = [_without_spaces(src["context"]) for src in context.sources] + [
            _without_spaces(src["quote"]) for src in context.sources + context.candidates
        ]
        for finding in advice.findings:
            if not any(_without_spaces(finding.evidence) in text for text in verified):
                finding.evidence = ""

        allowed_prop_keys = (set(props.keys()) | set(context.field_labels.keys())) - _CODE_PROP_KEYS
        cleaned_suggestions: list[NodePropertySuggestion] = []
        seen_keys: set[str] = set()
        for item in advice.property_suggestions:
            key = str(item.key or "").strip()
            if not key or key in _CODE_PROP_KEYS or key not in allowed_prop_keys or key in seen_keys:
                continue
            seen_keys.add(key)
            curr_val = str(props.get(key, "") or "").strip()
            sugg_val = str(item.suggested_value or "").strip()
            action = item.action
            if action in ("update", "add"):
                if not sugg_val:
                    action = "keep" if curr_val else "add"
                    if not curr_val:
                        continue
                elif sugg_val == curr_val:
                    action = "keep"
                    sugg_val = ""
            elif action == "clear" and not curr_val:
                continue
            ev = str(item.evidence or "").strip()
            if ev and not any(_without_spaces(ev) in text for text in verified):
                ev = ""
            cleaned_suggestions.append(NodePropertySuggestion(
                key=key,
                label=context.field_labels.get(key, key),
                action=action,
                current_value=curr_val,
                suggested_value=sugg_val if action in ("update", "add") else "",
                reason=str(item.reason or "").strip(),
                evidence=ev,
            ))
        # 有修改/新增/清空建议的置顶，保持准确项在后
        action_rank = {"update": 0, "add": 1, "clear": 2, "keep": 3}
        cleaned_suggestions.sort(key=lambda x: action_rank.get(x.action, 9))

        assessments = {item.source_id: item for item in advice.source_assessments}
        candidates = []
        for source in context.candidates:
            candidate = NodeReviewCandidate(**source)
            assessment = assessments.get(candidate.source_id)
            if assessment:
                snippet = _without_spaces(assessment.quote)
                if len(snippet) >= 2 and snippet in _without_spaces(candidate.quote):
                    candidate.supported_fields = list(dict.fromkeys(
                        field for field in assessment.supported_fields if field in field_ids
                    ))
                    candidate.supporting_quote = assessment.quote.strip()
                    candidate.note = assessment.note
                    candidate.status = "supported" if candidate.supported_fields else "insufficient"
            candidates.append(candidate)
        if not context.sources and not any(candidate.status == "supported" for candidate in candidates):
            advice.assessment = "insufficient_evidence"
            advice.summary = "已回查相关段落，现有材料还不足以核验节点字段。"
        with self.db.connect() as conn:
            std_hint = self._detect_standardization_hints(conn, [context.node]).get(context.node["id"])
        return NodeReviewReport(
            assessment=advice.assessment,
            summary=advice.summary,
            findings=advice.findings,
            missing_information=advice.missing_information,
            property_suggestions=cleaned_suggestions,
            sources=[NodeReviewSource(**source) for source in context.sources],
            lookup=NodeReviewLookup(scope=context.scope, terms=context.terms, candidates=candidates),
            field_labels=context.field_labels,
            standardization=std_hint,
        )

    def _detect_standardization_hints(
        self,
        conn: Any,
        nodes: list[dict[str, Any]],
    ) -> dict[str, NodeStandardizationHint]:
        """对照最新词典与同义词表，检查哪些节点可归一成标准词名/补标准码或合并到已有标准节点。"""
        from app.services import dict_bindings
        from app.services.dict_matcher import get_dict_matcher

        if not nodes:
            return {}
        try:
            matcher = get_dict_matcher(self.db)
        except Exception:
            return {}

        inputs: list[dict[str, Any]] = []
        by_id: dict[str, dict[str, Any]] = {}
        for n in nodes:
            nid = str(n.get("id") or "").strip()
            name = str(n.get("name") or "").strip()
            label = str(n.get("label") or "").strip()
            if not nid or not name or not label or nid in by_id:
                continue
            binding = dict_bindings.binding_for(self.db, label)
            if binding is None or not binding.enabled or not binding.category:
                continue
            by_id[nid] = n
            inputs.append({"id": nid, "label": label, "name": name})
        if not inputs:
            return {}
        has_lex = bool(
            conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'nlp_lexicon_terms'"
            ).fetchone()
        )
        if not has_lex:
            return {}

        try:
            matches = matcher.match_nodes(inputs, "")
        except Exception:
            return {}
        node_cols = {r["name"] for r in conn.execute("PRAGMA table_info(kg_nodes)").fetchall()}
        not_merged = " AND COALESCE(merged_into, '') = ''" if "merged_into" in node_cols else ""

        hints: dict[str, NodeStandardizationHint] = {}
        for nid, n in by_id.items():
            dm = matches.get(nid)
            if dm is None or not dm.matched or not dm.exact or not dm.term_code or not dm.standard_term:
                continue
            label = str(n.get("label") or "").strip()
            curr_name = str(n.get("name") or "").strip()
            curr_code = str(n.get("dict_term_code") or "").strip()
            target_name = str(dm.standard_term).strip()
            target_code = str(dm.term_code).strip()
            if curr_name == target_name and curr_code == target_code:
                continue
            existing = conn.execute(
                f"SELECT id, name FROM kg_nodes WHERE id != ? AND label = ? "
                f"AND status IN ('active', 'pending'){not_merged} "
                f"AND (dict_term_code = ? OR name = ?) "
                f"ORDER BY CASE WHEN status = 'active' THEN 0 ELSE 1 END, LENGTH(name) DESC LIMIT 1",
                (nid, label, target_code, target_name),
            ).fetchone()
            hints[nid] = NodeStandardizationHint(
                node_id=nid,
                label=label,
                current_name=curr_name,
                current_code=curr_code,
                target_name=target_name,
                target_code=target_code,
                dict_code=str(dm.dict_code or ""),
                merge_target_id=str(existing["id"]) if existing else "",
                merge_target_name=str(existing["name"]) if existing else "",
            )
        return hints

    @staticmethod
    def _sanitize_suggested_rel_props(
        raw_suggested: dict[str, Any],
        current_props: dict[str, Any],
        rel_type: str,
    ) -> dict[str, Any]:
        """校验并清洗 LLM 返回的关系属性建议，剔除非法枚举和无变化字段。"""
        if not isinstance(raw_suggested, dict):
            return {}
        allowed_keys = set(_BUILTIN_REL_EDITABLE_KEYS) | set(current_props.keys())
        cleaned: dict[str, Any] = {}
        for raw_k, raw_v in raw_suggested.items():
            key = str(raw_k or "").strip()
            if not key or key not in allowed_keys or raw_v is None:
                continue
            if key == "direction":
                if rel_type == "DISEASE_HAS_EXAM_BASIS":
                    continue
                val = str(raw_v).strip().upper()
                if val not in _VALID_DIRECTIONS:
                    continue
            elif key == "polarity":
                if rel_type == "DISEASE_HAS_LAB_BASIS":
                    continue
                val = str(raw_v).strip().upper()
                if val not in _VALID_POLARITIES:
                    continue
            elif key == "role":
                val = str(raw_v).strip().upper()
                if val not in _VALID_ROLES:
                    continue
            elif key == "priority":
                val = str(raw_v).strip().upper()
                if val not in _VALID_PRIORITIES:
                    continue
            elif key == "strength":
                try:
                    num = round(max(0.0, min(1.0, float(raw_v))), 2)
                except (TypeError, ValueError):
                    continue
                val = num
            else:
                val = str(raw_v).strip()[:500]
                if not val:
                    continue
            curr = current_props.get(key)
            if str(curr if curr is not None else "").strip() == str(val).strip():
                continue
            cleaned[key] = val
        return cleaned

    async def review_node_relations(
        self,
        node_id: str,
        *,
        rel_ids: list[str] | None = None,
        scope: str = "issues",
        relation_type: str | None = None,
        offset: int = 0,
        limit: int = 20,
    ) -> NodeRelationsReviewReport:
        """按范围或指定批次对节点挂载的关系执行 AI 复核，输出可执行建议（keep/update/delete/uncertain）。"""
        capped_limit = max(1, min(int(limit or 20), 25))
        safe_offset = max(0, int(offset or 0))
        wanted_rel_ids = [str(rid).strip() for rid in (rel_ids or []) if str(rid).strip()]

        with self.db.connect() as conn:
            node_row = conn.execute(
                "SELECT id, doc_id, name, label, code, dict_term_code, properties_json, evidence_json "
                "FROM kg_nodes WHERE id = ? AND status IN ('active', 'pending')",
                (node_id,),
            ).fetchone()
            if node_row is None:
                raise KeyError(node_id)
            node = dict(node_row)
            node_props = self.db.json_loads(node.pop("properties_json"), {}) or {}
            node_ev = self.db.json_loads(node.pop("evidence_json"), {})
            _, disease_names, node_names = review_lookup_terms(self.db, conn, node, node_ev)

            rel_rows = [
                dict(r)
                for r in conn.execute(
                    """
                    SELECT r.id, r.doc_id, r.start_node_id, r.start_node_name,
                           r.end_node_id, r.end_node_name, r.relation_type, r.relation_name,
                           r.properties_json, r.evidence_json, r.quality_flags, r.status, r.created_at,
                           sn.name AS s_name, sn.label AS s_label, sn.dict_term_code AS s_code,
                           en.name AS e_name, en.label AS e_label, en.dict_term_code AS e_code
                    FROM kg_relationships r
                    LEFT JOIN kg_nodes sn ON sn.id = r.start_node_id
                    LEFT JOIN kg_nodes en ON en.id = r.end_node_id
                    WHERE r.status IN ('active', 'pending')
                      AND (r.start_node_id = ? OR r.end_node_id = ?)
                    ORDER BY r.created_at DESC
                    """,
                    (node_id, node_id),
                ).fetchall()
            ]

            def _parse_flags(raw: Any) -> list[str]:
                parsed = self.db.json_loads(raw, [])
                return [str(x) for x in parsed if x] if isinstance(parsed, list) else []

            def _has_real_issue(r: dict[str, Any], flags: list[str]) -> bool:
                return r["status"] == "pending" or any(f not in _INFO_ONLY_FLAGS for f in flags)

            enriched: list[dict[str, Any]] = []
            for r in rel_rows:
                flags = _parse_flags(r.get("quality_flags"))
                r["_flags"] = flags
                r["_has_issue"] = _has_real_issue(r, flags)
                r["_props"] = self.db.json_loads(r.get("properties_json"), {}) or {}
                r["_ev"] = self.db.json_loads(r.get("evidence_json"), {})
                enriched.append(r)

            if wanted_rel_ids:
                want_set = set(wanted_rel_ids)
                filtered = [r for r in enriched if r["id"] in want_set]
            else:
                filtered = enriched
                if scope == "issues":
                    filtered = [r for r in filtered if r["_has_issue"]]
                if relation_type and relation_type.strip():
                    rt = relation_type.strip()
                    filtered = [r for r in filtered if str(r.get("relation_type") or "") == rt]

            filtered.sort(key=lambda r: (0 if r["_has_issue"] else 1, str(r.get("created_at") or "")), reverse=False)
            total_in_scope = len(filtered)
            batch = filtered[safe_offset: safe_offset + capped_limit]
            has_more = safe_offset + len(batch) < total_in_scope

            if not batch:
                return NodeRelationsReviewReport(
                    node_id=node["id"],
                    node_name=str(node.get("name") or ""),
                    total_in_scope=total_in_scope,
                    reviewed_count=0,
                    offset=safe_offset,
                    has_more=False,
                    summary="当前范围内暂无需要审核的关联关系。",
                    items=[],
                )

            # 按 doc_id 缓存原文切片，避免重复查询 SQLite
            chunks_by_doc: dict[str, list[dict[str, Any]]] = {}
            normalized_by_doc: dict[str, list[tuple[dict[str, Any], str]]] = {}

            def _get_doc_chunks(did: str) -> tuple[list[dict[str, Any]], list[tuple[dict[str, Any], str]]]:
                if not did:
                    return [], []
                if did not in chunks_by_doc:
                    rows = [
                        dict(c)
                        for c in conn.execute(
                            "SELECT doc_id, chunk_index, content, page_no, section_title "
                            "FROM extraction_chunks WHERE doc_id = ? ORDER BY chunk_index",
                            (did,),
                        ).fetchall()
                    ]
                    chunks_by_doc[did] = rows
                    normalized_by_doc[did] = [(c, _without_spaces(c["content"])) for c in rows]
                return chunks_by_doc[did], normalized_by_doc[did]

            # 一次性检测本批关系对端节点是否命中最新同义词/标准词典
            other_nodes: list[dict[str, Any]] = []
            for r in batch:
                if r["start_node_id"] == node_id:
                    other_nodes.append({
                        "id": r["end_node_id"],
                        "label": r.get("e_label") or "",
                        "name": r.get("e_name") or r.get("end_node_name") or "",
                        "dict_term_code": r.get("e_code") or "",
                    })
                else:
                    other_nodes.append({
                        "id": r["start_node_id"],
                        "label": r.get("s_label") or "",
                        "name": r.get("s_name") or r.get("start_node_name") or "",
                        "dict_term_code": r.get("s_code") or "",
                    })
            std_hints_by_node = self._detect_standardization_hints(conn, other_nodes)

            batch_payload: list[dict[str, Any]] = []
            meta_by_id: dict[str, dict[str, Any]] = {}
            for r in batch:
                direction: Literal["outbound", "inbound"] = (
                    "outbound" if r["start_node_id"] == node_id else "inbound"
                )
                start_name = str(r.get("s_name") or r.get("start_node_name") or "")
                end_name = str(r.get("e_name") or r.get("end_node_name") or "")
                other_id = r["end_node_id"] if direction == "outbound" else r["start_node_id"]
                other_name = end_name if direction == "outbound" else start_name
                ep_hint = std_hints_by_node.get(other_id)
                doc_id = str(r.get("doc_id") or node.get("doc_id") or "").strip()
                doc_chunks, norm_chunks = _get_doc_chunks(doc_id)

                props = r["_props"] if isinstance(r["_props"], dict) else {}
                ev_obj = r["_ev"]
                ev_quote = ""
                ev_chunk_idx = None
                if isinstance(ev_obj, dict):
                    ev_quote = str(ev_obj.get("quote") or "").strip()
                    ev_chunk_idx = ev_obj.get("chunk_index")
                elif isinstance(ev_obj, list) and ev_obj:
                    ev_quote = str(ev_obj[0] or "").strip()
                primary_quote = str(props.get("evidence_text") or ev_quote or "").strip()

                snippets: list[dict[str, Any]] = []
                verified_texts: list[str] = []
                anchor_meta: dict[str, Any] = {"doc_id": doc_id, "page_no": None, "chunk_index": None, "section_title": None}

                if primary_quote and norm_chunks:
                    probe = _without_spaces(primary_quote)
                    matches = [c for c, txt in norm_chunks if len(probe) >= 2 and probe in txt]
                    if matches:
                        chunk = next((c for c in matches if c["chunk_index"] == ev_chunk_idx), matches[0])
                        content = chunk["content"]
                        pos = content.find(primary_quote)
                        ctx = content[max(0, pos - 240): pos + len(primary_quote) + 420] if pos >= 0 else content[:900]
                        snippets.append({
                            "section_title": chunk.get("section_title") or "",
                            "page_no": chunk.get("page_no"),
                            "text": ctx[:1000],
                        })
                        verified_texts.append(_without_spaces(content))
                        anchor_meta = {
                            "doc_id": doc_id,
                            "page_no": chunk.get("page_no"),
                            "chunk_index": chunk.get("chunk_index"),
                            "section_title": chunk.get("section_title"),
                        }

                if not snippets and doc_chunks:
                    hits = search_review_sources(
                        doc_chunks,
                        disease_names or node_names,
                        [other_name] if other_name else node_names,
                        disease_node=False,
                    )
                    if not hits and other_name:
                        hits = search_review_sources(doc_chunks, [], [other_name], disease_node=False)
                    for hit in hits[:2]:
                        snippets.append({
                            "section_title": hit.get("section_title") or "",
                            "page_no": hit.get("page_no"),
                            "text": str(hit.get("quote") or "")[:900],
                        })
                        verified_texts.append(_without_spaces(str(hit.get("quote") or "")))
                        if anchor_meta["chunk_index"] is None:
                            anchor_meta = {
                                "doc_id": doc_id,
                                "page_no": hit.get("page_no"),
                                "chunk_index": hit.get("chunk_index"),
                                "section_title": hit.get("section_title"),
                            }

                if primary_quote:
                    verified_texts.append(_without_spaces(primary_quote))

                meta_by_id[r["id"]] = {
                    "row": r,
                    "start_name": start_name,
                    "end_name": end_name,
                    "direction": direction,
                    "props": props,
                    "flags": r["_flags"],
                    "verified_texts": verified_texts,
                    "anchor": anchor_meta,
                    "ep_hint": ep_hint,
                }
                batch_payload.append({
                    "rel_id": r["id"],
                    "start": start_name,
                    "start_label": r.get("s_label") or "",
                    "relation_type": r["relation_type"],
                    "relation_name": r["relation_name"],
                    "end": end_name,
                    "end_label": r.get("e_label") or "",
                    "end_dict_code": r.get("e_code") or "",
                    **(
                        {
                            "endpoint_dict_standard": {
                                "target_name": ep_hint.target_name,
                                "target_code": ep_hint.target_code,
                            }
                        }
                        if ep_hint is not None
                        else {}
                    ),
                    "current_status": r["status"],
                    "quality_flags": r["_flags"],
                    "current_properties": props,
                    "context_snippets": snippets,
                })

        focus_aliases = str(node_props.get("aliasSynonym") or node_props.get("aliases") or "").strip()
        try:
            raw = await self.llm._chat(
                self.db.json_dumps({
                    "focus_node": {
                        "name": node.get("name"),
                        "label": node.get("label"),
                        "dict_term_code": node.get("dict_term_code") or node.get("code") or "",
                        "aliases": focus_aliases,
                    },
                    "relationships": batch_payload,
                }),
                system=self._relation_review_prompt(),
                temperature=0.1,
                max_tokens=4000,
                json_mode=True,
            )
            parsed = _ModelRelReview.model_validate_json(self.llm._extract_json(raw))
        except Exception as exc:
            logger.warning("node relations AI review failed (%s): %s", node_id, type(exc).__name__)
            raise NodeReviewUnavailable("模型未能返回有效的关系审核建议，请检查模型配置或稍后重试。") from exc

        model_by_id: dict[str, _ModelRelReviewItem] = {}
        for item in parsed.items:
            rid = str(item.rel_id or "").strip()
            if rid in meta_by_id and rid not in model_by_id:
                model_by_id[rid] = item

        items_out: list[RelationReviewItem] = []
        for r in batch:
            meta = meta_by_id[r["id"]]
            m = model_by_id.get(r["id"])
            if m is None:
                action: Literal["keep", "update", "delete", "uncertain"] = "uncertain"
                sugg_props: dict[str, Any] = {}
                reason = "模型未返回该条审核结果，建议点击查看原文后人工判断。"
                ev = ""
            else:
                raw_action = str(m.action or "uncertain").strip().lower()
                action = raw_action if raw_action in ("keep", "update", "delete", "uncertain") else "uncertain"  # type: ignore[assignment]
                sugg_props = self._sanitize_suggested_rel_props(
                    m.suggested_properties, meta["props"], str(r["relation_type"] or ""),
                )
                reason = str(m.reason or "").strip()
                ev = str(m.evidence or "").strip()
                if ev and not any(_without_spaces(ev) in txt for txt in meta["verified_texts"]):
                    ev = ""
                if action == "update" and not sugg_props:
                    action = "keep" if ev or not meta["flags"] else "uncertain"

            anchor = meta["anchor"]
            items_out.append(RelationReviewItem(
                rel_id=r["id"],
                start_node_name=meta["start_name"],
                end_node_name=meta["end_name"],
                relation_type=str(r["relation_type"] or ""),
                relation_name=str(r["relation_name"] or r["relation_type"] or ""),
                direction=meta["direction"],
                current_status=str(r["status"] or "active"),
                quality_flags=meta["flags"],
                current_properties=meta["props"],
                action=action,
                suggested_properties=sugg_props,
                reason=reason,
                evidence=ev,
                doc_id=anchor["doc_id"],
                page_no=anchor["page_no"],
                chunk_index=anchor["chunk_index"],
                section_title=anchor["section_title"],
                endpoint_standardization=meta["ep_hint"],
            ))

        # 排序：建议删除 → 建议修订 → 存疑 → 建议确认
        rel_rank = {"delete": 0, "update": 1, "uncertain": 2, "keep": 3}
        items_out.sort(key=lambda x: rel_rank.get(x.action, 9))

        return NodeRelationsReviewReport(
            node_id=node["id"],
            node_name=str(node.get("name") or ""),
            total_in_scope=total_in_scope,
            reviewed_count=len(items_out),
            offset=safe_offset,
            has_more=has_more,
            summary=str(parsed.summary or "").strip(),
            items=items_out,
        )

    def apply_relation_review(self, node_id: str, items: list[dict[str, Any]]) -> dict[str, Any]:
        """采纳单节点关系 AI 审核的建议，并留下 AI 血缘。

        - keep / update：关系置 active、清掉已解决的告警，reviewed_by='ai'、ai_verdict='approve'；
        - delete：不物理删除，改为驳回（reviewed_by='ai'、ai_verdict='reject'），可在「已驳回」里撤销。
          因这条关系失去挂靠的端点节点退回待审并标记「未挂接」，不连带删除。
        之后可以用「回滚 AI 批量采纳」整批撤回。
        """
        now = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        result: dict[str, Any] = {
            "confirmed": 0, "rejected": 0, "failed": [], "applied": [], "detached_nodes": [],
        }
        from app.core.config import get_settings
        from app.services.knowledge_center_service import KnowledgeCenterService

        center = KnowledgeCenterService(self.db, get_settings(), run_schema=False)
        with self.db.connect() as conn:
            docs: set[str] = set()
            endpoints: set[str] = set()
            for item in items:
                rel_id = str(item.get("rel_id") or "").strip()
                action = str(item.get("action") or "").strip().lower()
                label = str(item.get("end_node_name") or rel_id)
                row = (
                    conn.execute("SELECT * FROM kg_relationships WHERE id = ?", (rel_id,)).fetchone()
                    if rel_id else None
                )
                if (
                    row is None
                    or str(row["start_node_id"]) != str(node_id)
                    or row["status"] not in ("active", "pending")
                ):
                    result["failed"].append({
                        "rel_id": rel_id, "name": label, "error": "关系不存在、不属于该节点或状态已变化",
                    })
                    continue
                reason = str(item.get("reason") or "").strip()[:300]
                try:
                    if action == "delete":
                        conn.execute(
                            "UPDATE kg_relationships SET status = 'rejected', reviewed_by = 'ai', "
                            "ai_verdict = 'reject', ai_reason = ?, ai_reviewed_at = ?, updated_at = ? "
                            "WHERE id = ?",
                            (reason, now, now, rel_id),
                        )
                        result["rejected"] += 1
                        result["applied"].append({"rel_id": rel_id, "action": "delete"})
                        endpoints.update({str(row["start_node_id"]), str(row["end_node_id"])} - {str(node_id)})
                    elif action in ("keep", "update"):
                        props = self.db.json_loads(row["properties_json"], {}) or {}
                        if action == "update":
                            props = {**props, **(item.get("properties") or {})}
                            center._validate_relationship_properties(
                                conn, str(row["relation_type"] or ""),
                                str(row["start_node_id"]), str(row["end_node_id"]), props,
                            )
                        flags = self.db.json_loads(row["quality_flags"], []) or []
                        resolved = {
                            "basis_evidence_mismatch", "basis_negation_context",
                            "basis_treatment_context",
                            "basis_direction_contradicts_quote", "basis_evidence_unaligned",
                        }
                        if str(props.get("direction") or props.get("polarity") or "").strip():
                            resolved.add("basis_no_direction")
                        if str(props.get("evidence_text") or "").strip():
                            resolved.update({"basis_no_evidence", "no_relation_evidence"})
                        new_flags = [flag for flag in flags if flag not in resolved] if isinstance(flags, list) else []
                        # Approval is distinct from evidence verification. A changed
                        # predicate cannot inherit verification of the previous one.
                        raw_evidence = row["evidence_json"]
                        snapshot = self.db.json_loads(raw_evidence, {})
                        if (action == "update" and isinstance(snapshot, dict)
                                and snapshot.get("support_status") == "SUPPORTED"
                                and props != self.db.json_loads(row["properties_json"], {})):
                            snapshot["support_status"] = "UNVERIFIED"
                            snapshot.pop("scope", None)
                            raw_evidence = self.db.json_dumps(snapshot)
                        conn.execute(
                            "UPDATE kg_relationships SET properties_json = ?, quality_flags = ?, status = 'active', "
                            "evidence_json = ?, "
                            "reviewed_by = 'ai', ai_verdict = 'approve', ai_reason = ?, ai_reviewed_at = ?, "
                            "updated_at = ? WHERE id = ?",
                            (self.db.json_dumps(props), self.db.json_dumps(new_flags), raw_evidence, reason, now, now, rel_id),
                        )
                        result["confirmed"] += 1
                        result["applied"].append({"rel_id": rel_id, "action": action})
                    else:
                        raise ValueError(f"不支持的动作：{action or '空'}")
                except ValueError as exc:
                    result["failed"].append({"rel_id": rel_id, "name": label, "error": str(exc)})
                    continue
                if row["doc_id"]:
                    docs.add(str(row["doc_id"]))
            # 被驳回关系的端点不在这次重算里连带删除；挂不上主病种的退回待审，等人决定
            for doc_id in docs:
                # 正在审核的节点本身也受保护：它可能只有这一条关系，不能因关系被驳回而被连带删除
                center._refresh_graph_attachment(doc_id, conn, keep_ids=endpoints | {str(node_id)})
            for endpoint in sorted(endpoints):
                node_row = conn.execute(
                    "SELECT doc_id, status, quality_flags FROM kg_nodes WHERE id = ?", (endpoint,),
                ).fetchone()
                if not node_row or node_row["status"] != "active" or not node_row["doc_id"]:
                    continue
                if endpoint in center._graph_attached_ids(conn, str(node_row["doc_id"])):
                    continue
                flags = self.db.json_loads(node_row["quality_flags"], []) or []
                if "unattached" not in flags:
                    flags.append("unattached")
                conn.execute(
                    "UPDATE kg_nodes SET status = 'pending', quality_flags = ?, updated_at = ? WHERE id = ?",
                    (self.db.json_dumps(flags), now, endpoint),
                )
                result["detached_nodes"].append(endpoint)
        return result


    # ── 预审 ──

    _UNREVIEWED_CLAUSE = "(ai_verdict IS NULL OR (ai_reviewed_at IS NOT NULL AND ai_reviewed_at < updated_at))"

    def _load_pending(
        self,
        doc_id: str,
        node_limit: int,
        rel_limit: int,
        *,
        only_unreviewed: bool = False,
        exclude_node_ids: set[str] | None = None,
        exclude_rel_ids: set[str] | None = None,
    ) -> tuple[list[dict], list[dict]]:
        with self.db.connect() as conn:
            node_clauses = ["doc_id = ?", "status = 'pending'"]
            node_params: list[Any] = [doc_id]
            if only_unreviewed:
                node_clauses.append(self._UNREVIEWED_CLAUSE)
            if exclude_node_ids:
                placeholders = ",".join("?" * len(exclude_node_ids))
                node_clauses.append(f"id NOT IN ({placeholders})")
                node_params.extend(sorted(exclude_node_ids))
            node_params.append(node_limit)
            nodes = [
                dict(r) for r in conn.execute(
                    "SELECT id, label, name, properties_json, dict_code, dict_term_code, updated_at "
                    f"FROM kg_nodes WHERE {' AND '.join(node_clauses)} LIMIT ?",
                    node_params,
                )
            ]

            rel_clauses = ["doc_id = ?", "status = 'pending'"]
            rel_params: list[Any] = [doc_id]
            if only_unreviewed:
                rel_clauses.append(self._UNREVIEWED_CLAUSE)
            if exclude_rel_ids:
                placeholders = ",".join("?" * len(exclude_rel_ids))
                rel_clauses.append(f"id NOT IN ({placeholders})")
                rel_params.extend(sorted(exclude_rel_ids))
            rel_params.append(rel_limit)
            rels = [
                dict(r) for r in conn.execute(
                    "SELECT id, relation_type, start_node_name, end_node_name, properties_json, updated_at "
                    f"FROM kg_relationships WHERE {' AND '.join(rel_clauses)} LIMIT ?",
                    rel_params,
                )
            ]
        return nodes, rels

    def _count_unreviewed(self, doc_id: str) -> tuple[int, int]:
        with self.db.connect() as conn:
            rem_nodes = conn.execute(
                f"SELECT COUNT(*) AS c FROM kg_nodes WHERE doc_id = ? AND status = 'pending' AND {self._UNREVIEWED_CLAUSE}",
                (doc_id,),
            ).fetchone()["c"]
            rem_rels = conn.execute(
                f"SELECT COUNT(*) AS c FROM kg_relationships WHERE doc_id = ? AND status = 'pending' AND {self._UNREVIEWED_CLAUSE}",
                (doc_id,),
            ).fetchone()["c"]
        return int(rem_nodes or 0), int(rem_rels or 0)

    def list_pending(
        self, doc_id: str | None = None, limit: int = 200,
    ) -> dict[str, Any]:
        """待审核条目（含 AI 建议列）：GraphData 待审视图的数据源。

        回归背景：原先静默 LIMIT 200 截断，调用方无法感知还有多少待审；
        现在先 COUNT 再 LIMIT，返回 total_nodes/total_rels/has_more 供
        API 层透传提示。
        """
        node_sql = (
            "SELECT id, doc_id, label, name, code, properties_json, status, "
            "dict_term_code, quality_flags, ai_verdict, ai_reason, ai_confidence, ai_reviewed_at "
            "FROM kg_nodes WHERE status = 'pending'"
        )
        rel_sql = (
            "SELECT id, doc_id, relation_type, start_node_name, end_node_name, "
            "properties_json, status, quality_flags, ai_verdict, ai_reason, ai_confidence, ai_reviewed_at "
            "FROM kg_relationships WHERE status = 'pending'"
        )
        count_node_sql = "SELECT COUNT(*) AS c FROM kg_nodes WHERE status = 'pending'"
        count_rel_sql = "SELECT COUNT(*) AS c FROM kg_relationships WHERE status = 'pending'"
        if doc_id:
            node_sql += " AND doc_id = ?"
            rel_sql += " AND doc_id = ?"
            count_node_sql += " AND doc_id = ?"
            count_rel_sql += " AND doc_id = ?"
        with self.db.connect() as conn:
            params = [doc_id] if doc_id else []
            nodes = [dict(r) for r in conn.execute(node_sql + " LIMIT ?", [*params, limit])]
            rels = [dict(r) for r in conn.execute(rel_sql + " LIMIT ?", [*params, limit])]
            total_nodes = conn.execute(count_node_sql, params).fetchone()["c"]
            total_rels = conn.execute(count_rel_sql, params).fetchone()["c"]
        return {
            "nodes": nodes,
            "relationships": rels,
            "total_nodes": total_nodes,
            "total_rels": total_rels,
            "has_more": total_nodes > limit or total_rels > limit,
        }

    async def _review_items(self, kind: str, items: list[dict]) -> list[dict[str, Any]]:
        """One LLM call per batch; returns validated review rows."""
        self.failed_batches = 0
        accepted: list[dict[str, Any]] = []
        for start in range(0, len(items), _BATCH_SIZE):
            batch = items[start : start + _BATCH_SIZE]
            lines: list[str] = []
            for item in batch:
                if kind == "node":
                    lines.append(
                        f"- id={item['id']} 类型={item['label']} 名称={item['name']} "
                        f"属性={_shorten(item.get('properties_json'))} "
                        f"字典码={item.get('dict_term_code') or '无'} "
                        f"引句={_quotes(item.get('properties_json')) or '无'}"
                    )
                else:
                    lines.append(
                        f"起点={item['start_node_name']} 终点={item['end_node_name']} "
                        f"属性={_shorten(item.get('properties_json'))} "
                        f"引句={_quotes(item.get('properties_json')) or '无'}"
                    )
            user = (
                f"以下是待审核的图谱{'节点' if kind == 'node' else '关系'}，逐条给 verdict：\n"
                + "\n".join(lines)
                + "\n\n只输出 JSON，reviews 覆盖上面每一条。"
            )
            try:
                raw = await self.llm._chat(user, system=self._system_prompt(), temperature=0.1, json_mode=True)
                data = json.loads(self.llm._extract_json(raw))
                reviews = data.get("reviews") if isinstance(data, dict) else None
                if not isinstance(reviews, list):
                    raise ValueError("reviews 缺失")
            except Exception as exc:  # 单批失败不影响其他批
                logger.warning("ai review batch failed (%s #%d): %s", kind, start, str(exc)[:160])
                self.failed_batches += 1
                continue

            valid_versions = {item["id"]: item.get("updated_at") for item in batch}
            for row in reviews:
                if not isinstance(row, dict):
                    continue
                rid, verdict = str(row.get("id") or ""), str(row.get("verdict") or "")
                if rid not in valid_versions or verdict not in _VERDICTS:
                    continue
                # 回归：confidence=0 是有效值，用 `or` 兜底会把它吞成 0.5；
                # 只有缺字段/非法值才回退默认。
                raw_confidence = row.get("confidence")
                try:
                    confidence = (
                        0.5 if raw_confidence is None
                        else max(0.0, min(1.0, float(raw_confidence)))
                    )
                except (TypeError, ValueError):
                    confidence = 0.5
                accepted.append({
                    "id": rid,
                    "verdict": verdict,
                    "reason": str(row.get("reason") or "")[:500],
                    "confidence": confidence,
                    "expected_updated_at": valid_versions[rid],
                })
        return accepted

    def _write_reviews(self, table: str, reviews: list[dict[str, Any]]) -> int:
        """写回 AI 建议（乐观锁：送审后内容被修改的行直接丢弃旧建议）。

        复查背景：LLM 处理期间若人工修改了条目，updated_at 会前进；若写回不
        校验送审时的 updated_at 快照，旧建议会写上更新的 ai_reviewed_at 从而
        伪装成针对新内容的有效建议，被一键采纳错误放行。
        """
        if not reviews:
            return 0
        now = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        written = 0
        with self.db.connect() as conn:
            for r in reviews:
                expected = r.get("expected_updated_at")
                if expected is not None:
                    cur = conn.execute(
                        f"UPDATE {table} SET ai_verdict = ?, ai_reason = ?, ai_confidence = ?, "
                        "ai_reviewed_at = ? WHERE id = ? AND status = 'pending' AND updated_at = ?",
                        (r["verdict"], r["reason"], r["confidence"], now, r["id"], expected),
                    )
                else:
                    cur = conn.execute(
                        f"UPDATE {table} SET ai_verdict = ?, ai_reason = ?, ai_confidence = ?, "
                        "ai_reviewed_at = ? WHERE id = ? AND status = 'pending'",
                        (r["verdict"], r["reason"], r["confidence"], now, r["id"]),
                    )
                written += cur.rowcount or 0
        return written

    async def review_pending(
        self,
        doc_id: str,
        node_limit: int = 50,
        rel_limit: int = 50,
        *,
        review_all: bool = False,
        only_unreviewed: bool = False,
        max_rounds: int = 20,
    ) -> dict[str, Any]:
        """批量 AI 预审 pending 节点与关系。

        - review_all=False：单轮拉取（兼容旧调用），可配合 only_unreviewed 跳过已预审行；
        - review_all=True：自动多轮分批扫完该文档所有尚未预审（或已过期）的 pending 条目，
          每批仍保持 _BATCH_SIZE=20 防注意力稀释，同时记录 seen_ids 防止 LLM 丢条时死循环。
        """
        effective_only_unreviewed = True if review_all else bool(only_unreviewed)
        round_cap = max(1, min(int(max_rounds or 20), 50)) if review_all else 1

        total_pending_nodes = 0
        total_pending_rels = 0
        total_written_nodes = 0
        total_written_rels = 0
        total_failed_batches = 0
        all_node_reviews: list[dict[str, Any]] = []
        all_rel_reviews: list[dict[str, Any]] = []
        seen_node_ids: set[str] = set()
        seen_rel_ids: set[str] = set()
        rounds = 0

        for _ in range(round_cap):
            nodes, rels = self._load_pending(
                doc_id,
                node_limit,
                rel_limit,
                only_unreviewed=effective_only_unreviewed,
                exclude_node_ids=seen_node_ids if review_all else None,
                exclude_rel_ids=seen_rel_ids if review_all else None,
            )
            if not nodes and not rels:
                break
            rounds += 1
            total_pending_nodes += len(nodes)
            total_pending_rels += len(rels)
            seen_node_ids.update(str(n["id"]) for n in nodes)
            seen_rel_ids.update(str(r["id"]) for r in rels)

            node_reviews = await self._review_items("node", nodes)
            total_failed_batches += self.failed_batches
            rel_reviews = await self._review_items("rel", rels)
            total_failed_batches += self.failed_batches
            total_written_nodes += self._write_reviews("kg_nodes", node_reviews)
            total_written_rels += self._write_reviews("kg_relationships", rel_reviews)
            all_node_reviews.extend(node_reviews)
            all_rel_reviews.extend(rel_reviews)
            if not review_all:
                break

        rem_nodes, rem_rels = self._count_unreviewed(doc_id)
        stats = {
            "doc_id": doc_id,
            "pending_nodes": total_pending_nodes,
            "pending_relationships": total_pending_rels,
            "reviewed_nodes": total_written_nodes,
            "reviewed_relationships": total_written_rels,
            "rounds": rounds,
            "remaining_nodes": rem_nodes,
            "remaining_relationships": rem_rels,
            "failed_batches": total_failed_batches,
            "verdicts": {
                table: {
                    verdict: sum(1 for r in reviews if r["verdict"] == verdict)
                    for verdict in _VERDICTS
                }
                for table, reviews in (("nodes", all_node_reviews), ("relationships", all_rel_reviews))
            },
        }
        logger.info(
            "ai review doc=%s rounds=%d nodes=%d rels=%d rem=(%d,%d)",
            doc_id, rounds, total_written_nodes, total_written_rels, rem_nodes, rem_rels,
        )
        return stats

    def review_stats(self, doc_id: str | None = None) -> dict[str, Any]:
        """AI 预审覆盖率 + 人机一致率统计（与服务端 _UNREVIEWED_CLAUSE 新鲜度同口径）。"""
        where = "WHERE doc_id = ?" if doc_id else ""
        params = [doc_id] if doc_id else []
        pending_total = 0
        pending_reviewed = 0
        pending_stale = 0
        verdict_counts = {"approve": 0, "reject": 0, "uncertain": 0}
        ai_adopted = 0
        human_agreed = 0
        human_overridden = 0

        with self.db.connect() as conn:
            for table in ("kg_nodes", "kg_relationships"):
                rows = conn.execute(
                    f"SELECT status, ai_verdict, ai_reviewed_at, updated_at, reviewed_by FROM {table} {where}",
                    params,
                ).fetchall()
                for row in rows:
                    status = str(row["status"] or "")
                    verdict = str(row["ai_verdict"] or "")
                    ai_reviewed_at = str(row["ai_reviewed_at"] or "")
                    updated_at = str(row["updated_at"] or "")
                    reviewed_by = str(row["reviewed_by"] or "")
                    if status == "pending":
                        pending_total += 1
                        if verdict in verdict_counts:
                            # 与 _UNREVIEWED_CLAUSE 严格一致：ai_reviewed_at < updated_at 属陈旧，不计入已覆盖
                            if ai_reviewed_at and updated_at and ai_reviewed_at < updated_at:
                                pending_stale += 1
                            else:
                                pending_reviewed += 1
                                verdict_counts[verdict] += 1
                    elif status in ("active", "rejected") and verdict in ("approve", "reject"):
                        if reviewed_by == "ai":
                            ai_adopted += 1
                        elif reviewed_by == "human":
                            agreed = (
                                (verdict == "approve" and status == "active")
                                or (verdict == "reject" and status == "rejected")
                            )
                            if agreed:
                                human_agreed += 1
                            else:
                                human_overridden += 1

        human_total = human_agreed + human_overridden
        agreement_rate = round(human_agreed / human_total, 4) if human_total > 0 else None
        return {
            "doc_id": doc_id,
            "pending": {
                "total": pending_total,
                "reviewed": pending_reviewed,
                "unreviewed": max(0, pending_total - pending_reviewed),
                "stale": pending_stale,
                "verdicts": verdict_counts,
            },
            "calibration": {
                "ai_adopted": ai_adopted,
                "human_agreed": human_agreed,
                "human_overridden": human_overridden,
                "human_total": human_total,
                "agreement_rate": agreement_rate,
            },
        }

    def resolve_exam_basis_node(
        self,
        node_id: str,
        *,
        mode: str = "new",
        canonical_name: str | None = None,
        canonical_code: str | None = None,
        aliases: list[str] | None = None,
        target_term_id: str | None = None,
        activate: bool = True,
    ) -> dict[str, Any]:
        """审核页一键补 ExamBasis 本地字典 → 单事务原子重挂码并按唯一阻断原则激活。

        闭环与安全纪律：
        1. 字典写入（含归一化别名唯一归属校验）与图谱挂码/激活在同一个 SQLite 事务内完成，
           事务提交后再失效 ExamBasisDict 进程缓存，绝不留下“字典改了但图谱失败”的半态；
        2. 节点挂码同步更新 dict_code / dict_term_code / code（及 properties_json.code，若存在），
           避免业务同步载荷发出旧码；
        3. 仅自动放行**唯一阻断原因是 basis_endpoint_no_code** 的依据边（移除后 quality_flags
           必须为空，凡带 no_relation_evidence 或其他门禁标记的边一律保持 pending 留待人工）。
        """
        from app.services.exam_basis_dict import DICT_TYPE, ExamBasisDict, _norm, upsert_exam_basis_term

        now = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        matched_node_ids: list[str] = []
        updated_rel_count = 0
        activated_rel_ids: list[str] = []
        activated_node_ids: list[str] = []

        with self.db.connect() as conn:
            row = conn.execute(
                "SELECT id, doc_id, label, name, status, dict_code, dict_term_code, quality_flags "
                "FROM kg_nodes WHERE id = ?",
                (node_id,),
            ).fetchone()
            if row is None:
                raise KeyError(node_id)
            if str(row["label"] or "").strip() != "ExamBasis":
                raise ValueError("仅支持对 ExamBasis（检查依据）节点执行一键补字典")

            node_name = str(row["name"] or "").strip()
            doc_id = str(row["doc_id"] or "")
            effective_name = str(canonical_name or "").strip() or node_name
            alias_list = [str(a).strip() for a in (aliases or []) if str(a).strip()]
            term = upsert_exam_basis_term(
                self.db,
                mode=mode,
                canonical_name=effective_name if mode == "new" else None,
                canonical_code=canonical_code if mode == "new" else None,
                aliases=alias_list,
                target_term_id=target_term_id if mode == "alias" else None,
                alias_to_add=node_name,
                conn=conn,
            )

            match_norms = {_norm(node_name), _norm(term["name"])}
            for alias in term.get("aliases") or []:
                if str(alias).strip():
                    match_norms.add(_norm(str(alias)))
            match_norms.discard("")

            candidates = conn.execute(
                "SELECT id, name, status, dict_term_code, properties_json, quality_flags "
                "FROM kg_nodes WHERE doc_id = ? AND label = 'ExamBasis' AND status IN ('pending', 'active')",
                (doc_id,),
            ).fetchall()
            for cand in candidates:
                cid = str(cand["id"])
                cname = str(cand["name"] or "")
                existing_code = str(cand["dict_term_code"] or "").strip()
                if cid != node_id and (existing_code or _norm(cname) not in match_norms):
                    continue
                flags = self.db.json_loads(cand["quality_flags"], [])
                if not isinstance(flags, list):
                    flags = []
                new_flags = [f for f in flags if f != "basis_no_dict_code"]
                props = self.db.json_loads(cand["properties_json"], {})
                if isinstance(props, dict) and "code" in props:
                    props["code"] = term["code"]
                    props_json = self.db.json_dumps(props)
                else:
                    props_json = cand["properties_json"]
                conn.execute(
                    "UPDATE kg_nodes SET code = ?, dict_code = ?, dict_term_code = ?, "
                    "properties_json = ?, quality_flags = ?, updated_at = ? WHERE id = ?",
                    (term["code"], DICT_TYPE, term["code"], props_json, self.db.json_dumps(new_flags), now, cid),
                )
                matched_node_ids.append(cid)

            if matched_node_ids:
                placeholders = ",".join("?" * len(matched_node_ids))
                rel_rows = conn.execute(
                    "SELECT r.id, r.start_node_id, r.end_node_id, r.status, r.quality_flags, "
                    "       s.status AS start_status "
                    "FROM kg_relationships r "
                    "LEFT JOIN kg_nodes s ON s.id = r.start_node_id "
                    f"WHERE r.doc_id = ? AND r.end_node_id IN ({placeholders}) "
                    "AND r.relation_type = 'DISEASE_HAS_EXAM_BASIS' AND r.status = 'pending'",
                    [doc_id, *matched_node_ids],
                ).fetchall()
                for rel in rel_rows:
                    rid = str(rel["id"])
                    rflags = self.db.json_loads(rel["quality_flags"], [])
                    if not isinstance(rflags, list):
                        rflags = []
                    new_rflags = [f for f in rflags if f != "basis_endpoint_no_code"]
                    # 严格唯一阻断原则：移除 basis_endpoint_no_code 后不能残留任何其他告警
                    # （如 no_relation_evidence、basis_negation_context 等），否则绝不自动激活。
                    can_activate = (
                        activate
                        and not new_rflags
                        and str(rel["start_status"] or "") == "active"
                    )
                    if can_activate:
                        conn.execute(
                            "UPDATE kg_relationships SET status = 'active', reviewed_by = 'human', "
                            "quality_flags = ?, updated_at = ? WHERE id = ?",
                            (self.db.json_dumps(new_rflags), now, rid),
                        )
                        activated_rel_ids.append(rid)
                    else:
                        conn.execute(
                            "UPDATE kg_relationships SET quality_flags = ?, updated_at = ? WHERE id = ?",
                            (self.db.json_dumps(new_rflags), now, rid),
                        )
                    updated_rel_count += 1

                if activate:
                    active_end_rows = conn.execute(
                        "SELECT DISTINCT r.end_node_id AS nid FROM kg_relationships r "
                        "JOIN kg_nodes s ON s.id = r.start_node_id "
                        f"WHERE r.doc_id = ? AND r.end_node_id IN ({placeholders}) "
                        "AND r.status = 'active' AND s.status = 'active'",
                        [doc_id, *matched_node_ids],
                    ).fetchall()
                    active_targets = {str(r["nid"]) for r in active_end_rows}
                    for cid in matched_node_ids:
                        if cid not in active_targets:
                            continue
                        changed = conn.execute(
                            "UPDATE kg_nodes SET status = 'active', reviewed_by = 'human', "
                            "updated_at = ? WHERE id = ? AND status = 'pending'",
                            (now, cid),
                        ).rowcount
                        if changed:
                            activated_node_ids.append(cid)

        # 仅在 SQLite 事务成功提交后失效进程内词典缓存
        ExamBasisDict.invalidate()

        return {
            "term": term,
            "matched_nodes": len(matched_node_ids),
            "activated_nodes": len(activated_node_ids),
            "updated_relationships": updated_rel_count,
            "activated_relationships": len(activated_rel_ids),
        }

    # ── 采纳 / 批量人审 ──

    def review_batch(
        self,
        action: str,
        doc_id: str | None = None,
        node_ids: list[str] | None = None,
        rel_ids: list[str] | None = None,
        only_ai_verdict: str | None = None,
        reviewed_by: str = "human",
    ) -> dict[str, int]:
        """Batch status change; AI adoption goes through only_ai_verdict.

        只改 pending 条目：已 active/rejected 的状态不因重复点击被改写，
        同步出去的数据保持稳定。
        """
        if action not in ("approve", "reject"):
            raise ValueError("action 必须是 approve 或 reject")
        if only_ai_verdict is not None and only_ai_verdict not in _VERDICTS:
            raise ValueError(f"only_ai_verdict 必须是 {sorted(_VERDICTS)}")
        status = "active" if action == "approve" else "rejected"
        now = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        # 回归：显式空列表（如 node_ids=[]）是"这一边什么都不选"，
        # 不能退化成 doc 全量误伤另一边，直接 no-op。
        if (node_ids is not None and not node_ids and not rel_ids) or (
            rel_ids is not None and not rel_ids and not node_ids
        ):
            return {"nodes": 0, "relationships": 0}
        result: dict[str, int] = {"nodes": 0, "relationships": 0}
        with self.db.connect() as conn:
            for table, ids in (("kg_nodes", node_ids), ("kg_relationships", rel_ids)):
                clauses, params = ["status = 'pending'"], []
                if ids:
                    # 显式 id 列表只动该表（doc_id 作交集防串文档）。
                    placeholders = ",".join("?" * len(ids))
                    clauses.append(f"id IN ({placeholders})")
                    params.extend(ids)
                    if doc_id:
                        clauses.append("doc_id = ?")
                        params.append(doc_id)
                elif only_ai_verdict and doc_id:
                    # AI 采纳批量：doc + ai_verdict 作用于两张表。
                    clauses.append("doc_id = ?")
                    params.append(doc_id)
                elif doc_id and not only_ai_verdict and not node_ids and not rel_ids:
                    # 纯 doc 批量人审（两表都没列 ids）。
                    clauses.append("doc_id = ?")
                    params.append(doc_id)
                else:
                    # 该表未列 ids：不得被 doc_id 裸命中（调用方只想动单边）。
                    continue
                if only_ai_verdict:
                    clauses.append("ai_verdict = ?")
                    params.append(only_ai_verdict)
                    # 回归：陈旧 AI 建议不得采纳——建议生成后行又被编辑过
                    # （ai_reviewed_at 早于 updated_at）说明 verdict 针对的
                    # 不是当前内容，跳过该行留给人工/重新预审。
                    # （未预审时间戳的行按原语义处理，不额外拦截。）
                    clauses.append("(ai_reviewed_at IS NULL OR ai_reviewed_at >= updated_at)")
                updated = conn.execute(
                    f"UPDATE {table} SET status = ?, reviewed_by = ?, updated_at = ? "
                    f"WHERE {' AND '.join(clauses)}",
                    (status, reviewed_by, now, *params),
                ).rowcount
                result["nodes" if table == "kg_nodes" else "relationships"] = updated
            if action == "reject" and (result["nodes"] or result["relationships"]):
                from app.services.basis_standard_service import BasisStandardService

                # 拒绝节点或关系后，联动将依赖它们的 active 标准/规则置为 stale
                rejected_nodes = [
                    r["id"] for r in conn.execute(
                        "SELECT id FROM kg_nodes WHERE status = 'rejected' AND updated_at = ?", (now,)
                    ).fetchall()
                ] if result["nodes"] else []
                rejected_rels = [
                    r["id"] for r in conn.execute(
                        "SELECT id FROM kg_relationships WHERE status = 'rejected' AND updated_at = ?", (now,)
                    ).fetchall()
                ] if result["relationships"] else []
                BasisStandardService.invalidate_for_graph_entities(conn, rejected_nodes, rejected_rels)
        return result

    def restore_reviewed(self, node_ids: list[str] | None = None, rel_ids: list[str] | None = None) -> dict[str, Any]:
        """撤销驳回：被驳回的节点 / 关系退回待审，节点再按挂靠规则重算。

        挂得上主病种的节点直接恢复为已入图；挂不上的留在待审，在「有问题」里补关系。
        """
        now = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        result: dict[str, Any] = {"nodes": 0, "relationships": 0, "activated_nodes": 0, "unattached": []}
        restored_nodes: list[str] = []
        docs: set[str] = set()
        with self.db.connect() as conn:
            if node_ids:
                ph = ",".join("?" * len(node_ids))
                rows = conn.execute(
                    f"SELECT id, doc_id FROM kg_nodes WHERE id IN ({ph}) AND status = 'rejected'", node_ids
                ).fetchall()
                restored_nodes = [str(r["id"]) for r in rows]
                docs = {str(r["doc_id"] or "") for r in rows if r["doc_id"]}
                if restored_nodes:
                    ph = ",".join("?" * len(restored_nodes))
                    conn.execute(
                        f"UPDATE kg_nodes SET status = 'pending', reviewed_by = 'human', updated_at = ? "
                        f"WHERE id IN ({ph}) AND status = 'rejected'",
                        (now, *restored_nodes),
                    )
                result["nodes"] = len(restored_nodes)
            if rel_ids:
                ph = ",".join("?" * len(rel_ids))
                result["relationships"] = conn.execute(
                    f"UPDATE kg_relationships SET status = 'pending', reviewed_by = 'human', updated_at = ? "
                    f"WHERE id IN ({ph}) AND status = 'rejected'",
                    (now, *rel_ids),
                ).rowcount or 0
            if restored_nodes:
                from app.core.config import get_settings
                from app.services.knowledge_center_service import KnowledgeCenterService

                center = KnowledgeCenterService(self.db, get_settings(), run_schema=False)
                for doc_id in docs:
                    if doc_id:
                        center._refresh_graph_attachment(doc_id, conn, keep_ids=set(restored_nodes))
                ph = ",".join("?" * len(restored_nodes))
                still_pending = [
                    r[0] for r in conn.execute(
                        f"SELECT id FROM kg_nodes WHERE id IN ({ph}) AND status = 'pending'", restored_nodes
                    ).fetchall()
                ]
                result["activated_nodes"] = len(restored_nodes) - len(still_pending)
                result["unattached"] = still_pending
        return result

    def rollback_ai_adopted(
        self,
        doc_id: str | None = None,
        node_ids: list[str] | None = None,
        rel_ids: list[str] | None = None,
        force: bool = False,
    ) -> dict[str, Any]:
        """回滚 AI 采纳：reviewed_by='ai' 且 active 的行退回 pending。

        设计纪律（复查实报三轮收敛）：
        1. 范围——node_ids 只动节点表；rel_ids 只动关系表；都为 None 才按
           doc_id/全库扩散；**同时给 doc_id 与 ids 时取交集**（ids 还要
           属于该文档），不得撤到文档之外。
        2. 失效优先——已同步业务库的实体必须**先确认失效成功**再翻本地
           状态；失效失败时本地保持 active+ai 不动（撤回可整批重试），
           返回 invalidation_failed。旧版本地先翻状态、失效失败后二次
           点击再也匹配不到那批行，医生端永远残留旧数据。
        3. force=True 跳过失效（Oracle 长期不可用时的运维出口），响应
           标记 invalidation_skipped，由 reconcile 脚本兜底。
        """
        now = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        result: dict[str, Any] = {"nodes": 0, "relationships": 0}
        scoped: dict[str, list[str]] = {}
        with self.db.connect() as conn:
            for table, ids in (("kg_nodes", node_ids), ("kg_relationships", rel_ids)):
                clauses = ["reviewed_by = 'ai'", "status = 'active'"]
                params: list[Any] = []
                other = rel_ids if table == "kg_nodes" else node_ids
                if ids is not None:
                    if not ids:
                        continue  # 显式空列表：该表不动。
                    clauses.append(f"id IN ({','.join('?' * len(ids))})")
                    params.extend(ids)
                    if doc_id:
                        # 交集语义：显式 ids 仍受 doc_id 约束
                        clauses.append("doc_id = ?")
                        params.append(doc_id)
                elif other is not None:
                    continue
                elif doc_id:
                    clauses.append("doc_id = ?")
                    params.append(doc_id)
                # 三者皆无：显式全量回滚
                scoped[table] = [
                    r["id"] for r in conn.execute(
                        f"SELECT id FROM {table} WHERE {' AND '.join(clauses)}", params
                    )
                ]
        affected = scoped.get("kg_nodes", []) + scoped.get("kg_relationships", [])
        if not affected:
            return result

        # ── 失效优先（可重试的保证：失败时上面 SELECT 到的行保持原状态）──
        mapped = self._count_sync_mappings(affected)
        if mapped and not force:
            try:
                from app.core.config import get_settings
                from app.services.business_sync_service import BusinessSyncService

                stats = BusinessSyncService(self.db, get_settings()).invalidate_local_entities(affected) or {}
                # 复查实报：invalidate_local_entities 不抛异常，失败只体现在
                # 返回的 failed 计数（Oracle 异常内部已吞）——只查"返回非空"
                # 会把失效失败当成功，本地照样翻状态，再点撤回就匹配不到了。
                failed = int(stats.get("failed") or 0)
                if failed:
                    raise RuntimeError(f"业务库失效有 {failed} 项未确认")
            except Exception as exc:
                logger.error("ai adopt rollback invalidation failed: %s", exc)
                result["invalidation_failed"] = True
                result["invalidation_detail"] = (
                    f"{mapped} 个实体已同步业务库但失效失败（{exc}）。"
                    "本地状态未回滚，修复 Oracle 后重试本操作即可；"
                    "或用 force 模式先回滚本地、由对账脚本兜底失效"
                )
                return result
        elif mapped and force:
            result["invalidation_skipped"] = True

        # ── 失效已确认（或无映射/force）：翻本地状态 ──
        with self.db.connect() as conn:
            for table, rows in scoped.items():
                if not rows:
                    continue
                placeholders = ",".join("?" * len(rows))
                updated = conn.execute(
                    f"UPDATE {table} SET status = 'pending', reviewed_by = NULL, "
                    f"updated_at = ? WHERE id IN ({placeholders})",
                    [now, *rows],
                ).rowcount
                result["nodes" if table == "kg_nodes" else "relationships"] = updated or 0
            # 上游退回待审后，熔断依赖它们的下游 active 标准与组合规则
            from app.services.basis_standard_service import BasisStandardService

            cascaded = BasisStandardService.invalidate_for_graph_entities(
                conn, scoped.get("kg_nodes") or [], scoped.get("kg_relationships") or []
            )
            if cascaded["staled_standards"] or cascaded["staled_rules"]:
                result["staled_standards"] = cascaded["staled_standards"]
                result["staled_rules"] = cascaded["staled_rules"]
        logger.info("ai adopt rollback: %s", result)
        return result

    def _count_sync_mappings(self, local_ids: list[str]) -> int:
        """这些本地实体里有多少已同步业务库（决定失效是否必须先行）。"""
        try:
            with self.db.connect() as conn:
                has_log = conn.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='business_sync_log'"
                ).fetchone()
                if not has_log:
                    return 0
                placeholders = ",".join("?" * len(local_ids))
                return conn.execute(
                    "SELECT COUNT(*) AS n FROM business_sync_log "
                    f"WHERE entity_type IN ('kg_node','kg_relationship') AND local_id IN ({placeholders})",
                    local_ids,
                ).fetchone()["n"]
        except Exception:
            return 0
