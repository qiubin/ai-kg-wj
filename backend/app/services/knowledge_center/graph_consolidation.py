"""Global canonical KG consolidation & reversible per-document source snapshots.

Design:
- Single-document extraction still runs cleanly per document (isolated LLM
  context, cacheable, accurate provenance).
- `kg_nodes` and `kg_relationships` store ONE canonical row per logical entity
  / edge:
    - Node identity: (lower(label), dict_term_code) when coded, else
      (lower(label), normalized_name) without ever merging two distinct non-empty
      dictionary codes.
    - Edge identity: (start_node_id, relation_type, end_node_id).
- `kg_node_sources` and `kg_rel_sources` store each document's raw extraction
  snapshot. Any per-document mutation (new extract, re-extract, detached purge,
  document deletion) updates ONLY that document's source rows and deterministically
  reduces the affected canonical rows. Deleting one document never deletes a
  canonical node still backed by other documents, and never invalidates its
  CDSS business record prematurely.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
from collections import defaultdict
from typing import Any

from app.db.database import Database, utc_now

logger = logging.getLogger("zoe-cdss")

_YEAR_RE = re.compile(r"(?<!\d)(199\d|20[0-3]\d)(?!\d)")
_SPLIT_ITEMS_RE = re.compile(r"[；;、,，\n]+")
_NORM_SPACE_RE = re.compile(r"\s+")

# Properties whose values across documents should be union-merged rather than
# treated as scalar conflicts.
_UNION_PROP_KEYS = frozenset({
    "aliasSynonym",
    "aliases",
    "别名/同义词",
    "commonSymptoms",
    "highRiskFactor",
    "contraindicatedPhysiology",
    "indication",
    "indication2",
    "relatedOpDisease",
})

# 仅承载单文档/单病种原文出处的溯源字段：跨病种共享依据节点（ExamBasis/LabBasis）在
# 不同指南里引句和章节天然不同（病种专属出处已落在依据边上），不应计入全局属性冲突。
_PROVENANCE_NON_CONFLICT_KEYS = frozenset({
    "evidence_text",
    "source_name",
})

# 强病种语境属性：当非 Disease 共享实体（Drug/Complication/Check/Treatment/ExamBasis/LabBasis 等）
# 同时被多个不同病种（如 HCM 与 STEMI/AMI）引用时，这类属性承载的是某个特定病种的用法、
# 剂量、警示窗、适应证描述或出处，绝不能跨病种互相覆写到全局 kg_nodes.properties_json，
# 而应保存在各文档的 kg_node_sources 快照中，在专病视图按当前病种文档投影展示。
DISEASE_CONTEXTUAL_PROP_KEYS = frozenset({
    "examPlanDesc",
    "warningWindow",
    "clinicalManifestation",
    "typicalManifestation",
    "indication",
    "contraindication",
    "usageNote",
    "condition",
    "population",
    "recommendation_class",
    "evidence_level",
    "singleDoseMin",
    "singleDoseMax",
    "singleDoseDefault",
    "singleDoseRange",
    "freqCode",
    "route",
    "doseUnit",
    "treatmentPrinciple",
    "treatmentDescribe",
    "drugTreatment",
    "evidence_text",
    "source_name",
})

_ICD10_CAT_RE = re.compile(r"^([A-Za-z]\d{2})(?:\.|$)")
_DOC_TITLE_NOISE_RE = re.compile(
    r"(?:^\d+[_\-\s]*|(?:19|20)\d{2}(?:版|年)?|[（(][^（）()]{0,24}[）)]|"
    r"中国(?:成人|儿童)?|中华心血管病杂志|诊断[与和]治疗指南|诊疗指南|专家共识|溶栓治疗|指南|共识|历史|·|_|\s+)"
)

# 病种/文档专属的容器型节点（无标准字典码）：如「介入治疗」「随访推荐」「常规心电图检查方案」。
# 不同病种的指南经常出现同名章节（例如急性心梗与肥厚型心肌病都有「介入治疗」），
# 若按纯名称跨文档全局合并，会把心梗的 PTCA / CABG / IABP 污染到肥厚型心肌病名下。
# 因此这类无码容器节点必须限定在同一文档（doc_id）内归并，绝不跨病种合并。
DOC_SCOPED_CONTAINER_LABELS = frozenset({
    "treatment_paln",
    "treatmentplan",
    "exam_plan",
    "treatment_management",
})


def normalize_entity_name(name: str | None) -> str:
    return _NORM_SPACE_RE.sub("", str(name or "").strip()).casefold()


def infer_doc_year(title: str | None = "", filename: str | None = "") -> int:
    """Extract the newest publication year (1990..2039) from title/filename."""
    years: list[int] = []
    for text in (title or "", filename or ""):
        for match in _YEAR_RE.findall(str(text)):
            try:
                years.append(int(match))
            except ValueError:
                continue
    return max(years) if years else 0


def _json_loads(raw: Any, default: Any) -> Any:
    if raw is None or raw == "":
        return default
    if isinstance(raw, (dict, list)):
        return raw
    try:
        parsed = json.loads(raw)
        return parsed if parsed is not None else default
    except (TypeError, ValueError):
        return default


def _json_dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False)


def load_doc_meta_map(conn: Any) -> dict[str, dict[str, Any]]:
    """Return {doc_id: {title, filename, year}} for all known documents."""
    meta: dict[str, dict[str, Any]] = {}
    try:
        rows = conn.execute("SELECT id, title, filename FROM documents").fetchall()
    except Exception:
        return meta
    for row in rows:
        did = str(row["id"])
        title = str(row["title"] or "").strip()
        filename = str(row["filename"] or "").strip()
        display = title or filename.rsplit(".", 1)[0] or did
        meta[did] = {
            "doc_id": did,
            "title": display,
            "filename": filename,
            "year": infer_doc_year(title, filename),
        }
    return meta


def ensure_source_tables_exist(conn: Any) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'kg_node_sources'"
    ).fetchone()
    return row is not None


def _is_published(conn: Any, entity_type: str, entity_id: str) -> bool:
    try:
        from app.services.publish_service import PublishService

        return bool(PublishService.published_entity_ids(conn, entity_type, [entity_id]))
    except Exception:
        return False


def find_canonical_node(
    conn: Any,
    label: str,
    name: str,
    dict_term_code: str = "",
    doc_id: str | None = None,
) -> dict[str, Any] | None:
    """Locate the unique canonical kg_nodes row for (label, code/name).

    Priority:
    1. Exact (lower(label), dict_term_code) among active/pending unmerged nodes.
    2. Normalized (lower(label), norm(name)) among active/pending unmerged nodes,
       refusing to merge two nodes that carry DIFFERENT non-empty dict_term_codes.
    3. Legacy same-doc exact match (e.g. a rejected row being re-extracted).
    """
    lbl_low = str(label or "").strip().lower()
    code_clean = str(dict_term_code or "").strip()
    norm_name = normalize_entity_name(name)

    if code_clean:
        row = conn.execute(
            "SELECT * FROM kg_nodes "
            "WHERE lower(label) = ? AND trim(dict_term_code) = ? "
            "  AND status IN ('active', 'pending') AND COALESCE(merged_into, '') = '' "
            "ORDER BY CASE WHEN status = 'active' THEN 0 ELSE 1 END, source_count DESC, created_at ASC "
            "LIMIT 1",
            (lbl_low, code_clean),
        ).fetchone()
        if row is not None:
            return dict(row)

    if norm_name:
        if lbl_low in DOC_SCOPED_CONTAINER_LABELS and not code_clean and doc_id:
            # 优先同文档匹配；若无则仅在拥有明确相同 ICD-10 三位类目（如 icd:I42）的同病种指南间归并，
            # 跨病种指南（如 icd:I42 vs icd:I21）与无明确 ICD 分组的文档仍严格隔离。
            allowed_doc_ids: list[str] = [doc_id]
            try:
                doc_meta = load_doc_meta_map(conn)
                cur_group = _infer_doc_disease_groups(conn, [doc_id], doc_meta).get(doc_id, "")
                if cur_group.startswith("icd:"):
                    other_doc_rows = conn.execute(
                        "SELECT DISTINCT doc_id FROM kg_nodes "
                        "WHERE lower(label) = ? AND status IN ('active', 'pending') "
                        "  AND COALESCE(merged_into, '') = '' AND doc_id != ?",
                        (lbl_low, doc_id),
                    ).fetchall()
                    other_dids = [str(r["doc_id"]) for r in other_doc_rows if r["doc_id"]]
                    if other_dids:
                        other_groups = _infer_doc_disease_groups(conn, other_dids, doc_meta)
                        for odid, ogrp in other_groups.items():
                            if ogrp == cur_group and odid not in allowed_doc_ids:
                                allowed_doc_ids.append(odid)
            except Exception:
                pass
            ph = ",".join("?" * len(allowed_doc_ids))
            candidates = conn.execute(
                f"SELECT * FROM kg_nodes "
                f"WHERE doc_id IN ({ph}) AND lower(label) = ? AND status IN ('active', 'pending') "
                f"  AND COALESCE(merged_into, '') = '' "
                f"ORDER BY CASE WHEN doc_id = ? THEN 0 ELSE 1 END, "
                f"  CASE WHEN status = 'active' THEN 0 ELSE 1 END, source_count DESC, created_at ASC",
                (*allowed_doc_ids, lbl_low, doc_id),
            ).fetchall()
        else:
            candidates = conn.execute(
                "SELECT * FROM kg_nodes "
                "WHERE lower(label) = ? AND status IN ('active', 'pending') "
                "  AND COALESCE(merged_into, '') = '' "
                "ORDER BY CASE WHEN status = 'active' THEN 0 ELSE 1 END, source_count DESC, created_at ASC",
                (lbl_low,),
            ).fetchall()
        for cand in candidates:
            if normalize_entity_name(cand["name"]) != norm_name:
                continue
            cand_code = str(cand["dict_term_code"] or "").strip()
            if code_clean and cand_code and cand_code != code_clean:
                continue
            return dict(cand)

    if doc_id:
        row = conn.execute(
            "SELECT * FROM kg_nodes WHERE doc_id = ? AND lower(label) = ? AND name = ? LIMIT 1",
            (doc_id, lbl_low, name),
        ).fetchone()
        if row is not None:
            return dict(row)
    return None


def find_canonical_rel(
    conn: Any,
    start_node_id: str,
    relation_type: str,
    end_node_id: str,
) -> dict[str, Any] | None:
    """Locate the unique canonical kg_relationships row for (start, type, end)."""
    if not start_node_id or not end_node_id or not relation_type:
        return None
    row = conn.execute(
        "SELECT * FROM kg_relationships "
        "WHERE start_node_id = ? AND relation_type = ? AND end_node_id = ? "
        "ORDER BY CASE WHEN status = 'active' THEN 0 WHEN status = 'pending' THEN 1 ELSE 2 END, "
        "         source_count DESC, created_at ASC "
        "LIMIT 1",
        (start_node_id, relation_type, end_node_id),
    ).fetchone()
    return dict(row) if row is not None else None


def upsert_node_source(
    conn: Any,
    *,
    node_id: str,
    doc_id: str,
    name: str,
    label: str,
    code: str = "",
    dict_code: str = "",
    dict_name: str = "",
    dict_term_code: str = "",
    properties: dict[str, Any] | None = None,
    evidence: dict[str, Any] | str | None = None,
    status: str = "active",
    quality_score: float = 1.0,
    quality_flags: list[str] | str | None = None,
    score_detail: dict[str, Any] | str | None = None,
    confidence: float = 0.0,
    source_section: str = "",
    doc_year: int = 0,
    now: str | None = None,
) -> None:
    now = now or utc_now()
    props_json = _json_dumps(properties or {}) if not isinstance(properties, str) else properties
    ev_json = (
        evidence
        if isinstance(evidence, str)
        else (_json_dumps(evidence) if evidence else "")
    )
    flags_json = (
        quality_flags
        if isinstance(quality_flags, str)
        else _json_dumps(quality_flags or [])
    )
    detail_json = (
        score_detail
        if isinstance(score_detail, str)
        else _json_dumps(score_detail or {})
    )
    conn.execute(
        """
        INSERT INTO kg_node_sources(
            node_id, doc_id, name, label, code, dict_code, dict_name, dict_term_code,
            properties_json, evidence_json, status, quality_score, quality_flags,
            score_detail_json, confidence, source_section, doc_year, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(node_id, doc_id) DO UPDATE SET
            name = excluded.name,
            label = excluded.label,
            code = excluded.code,
            dict_code = excluded.dict_code,
            dict_name = excluded.dict_name,
            dict_term_code = excluded.dict_term_code,
            properties_json = excluded.properties_json,
            evidence_json = excluded.evidence_json,
            status = excluded.status,
            quality_score = excluded.quality_score,
            quality_flags = excluded.quality_flags,
            score_detail_json = excluded.score_detail_json,
            confidence = excluded.confidence,
            source_section = excluded.source_section,
            doc_year = excluded.doc_year,
            updated_at = excluded.updated_at
        """,
        (
            node_id, doc_id, str(name or ""), str(label or ""), str(code or ""),
            str(dict_code or ""), str(dict_name or ""), str(dict_term_code or ""),
            props_json, ev_json, str(status or "active"), float(quality_score or 0.0),
            flags_json, detail_json, float(confidence or 0.0), str(source_section or ""),
            int(doc_year or 0), now,
        ),
    )


def upsert_rel_source(
    conn: Any,
    *,
    rel_id: str,
    doc_id: str,
    relation_name: str = "",
    properties: dict[str, Any] | str | None = None,
    evidence: dict[str, Any] | str | None = None,
    status: str = "active",
    quality_score: float = 1.0,
    quality_flags: list[str] | str | None = None,
    confidence: float = 0.0,
    source_section: str = "",
    doc_year: int = 0,
    now: str | None = None,
) -> None:
    now = now or utc_now()
    props_json = _json_dumps(properties or {}) if not isinstance(properties, str) else properties
    ev_json = (
        evidence
        if isinstance(evidence, str)
        else (_json_dumps(evidence) if evidence else "")
    )
    flags_json = (
        quality_flags
        if isinstance(quality_flags, str)
        else _json_dumps(quality_flags or [])
    )
    conn.execute(
        """
        INSERT INTO kg_rel_sources(
            rel_id, doc_id, relation_name, properties_json, evidence_json,
            status, quality_score, quality_flags, confidence, source_section,
            doc_year, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(rel_id, doc_id) DO UPDATE SET
            relation_name = excluded.relation_name,
            properties_json = excluded.properties_json,
            evidence_json = excluded.evidence_json,
            status = excluded.status,
            quality_score = excluded.quality_score,
            quality_flags = excluded.quality_flags,
            confidence = excluded.confidence,
            source_section = excluded.source_section,
            doc_year = excluded.doc_year,
            updated_at = excluded.updated_at
        """,
        (
            rel_id, doc_id, str(relation_name or ""), props_json, ev_json,
            str(status or "active"), float(quality_score or 0.0), flags_json,
            float(confidence or 0.0), str(source_section or ""), int(doc_year or 0), now,
        ),
    )


def _merge_union_value(values: list[Any]) -> Any:
    """Merge collection-like property values (list or delimited string) preserving order."""
    is_list = any(isinstance(v, list) for v in values)
    seen: dict[str, str] = {}
    for raw in values:
        if isinstance(raw, list):
            parts = [str(item).strip() for item in raw if str(item or "").strip()]
        else:
            parts = [p.strip() for p in _SPLIT_ITEMS_RE.split(str(raw or "")) if p.strip()]
        for part in parts:
            key = normalize_entity_name(part)
            if key and key not in seen:
                seen[key] = part
    ordered = list(seen.values())
    if is_list:
        return ordered
    return "；".join(ordered)


def _norm_compare(value: Any) -> str:
    return re.sub(r"[\s,，;；。\.、：:（）()\[\]［］“”\"'‘’《》]+", "", str(value or "").strip()).casefold()


def conflict_signature(entries: list[dict[str, Any]]) -> str:
    """Deterministic fingerprint of a property's distinct multi-doc candidate set."""
    pairs = sorted(
        (str(e.get("doc_id") or "").strip(), _norm_compare(e.get("value")))
        for e in (entries or [])
        if str(e.get("value") or "").strip()
    )
    raw = json.dumps(pairs, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:16]


def _has_conflict_resolutions_col(conn: Any) -> bool:
    try:
        cols = {row["name"] for row in conn.execute("PRAGMA table_info(kg_nodes)").fetchall()}
        return "conflict_resolutions_json" in cols
    except Exception:
        return False


def _source_rank(src: dict[str, Any], doc_meta: dict[str, dict[str, Any]]) -> tuple:
    did = str(src.get("doc_id") or "")
    year = int(src.get("doc_year") or 0) or int((doc_meta.get(did) or {}).get("year") or 0)
    is_active = 1 if src.get("status") == "active" else 0
    has_code = 1 if str(src.get("dict_term_code") or "").strip() else 0
    score = float(src.get("quality_score") or 0.0)
    updated = str(src.get("updated_at") or "")
    return (is_active, year, has_code, score, updated)


def _disease_group_from_code_or_name(code: str, name: str) -> str:
    c = str(code or "").strip().upper()
    m = _ICD10_CAT_RE.match(c)
    if m:
        return f"icd:{m.group(1)}"
    if c:
        return f"code:{c}"
    norm = normalize_entity_name(name)
    return f"name:{norm}" if norm else ""


def _infer_doc_disease_groups(
    conn: Any,
    doc_ids: list[str],
    doc_meta: dict[str, dict[str, Any]],
) -> dict[str, str]:
    """推断每篇文档所属的主病种分组（以 ICD-10 三位类目优先，如 I42 vs I21）。

    同病种多篇指南（如 HCM 2017/2023/儿童2019，或 STEMI 2019/AMI 2001/溶栓 2024）落入
    同一分组，保持正常的同病种多文档合并与冲突检测；跨不同病种分组的共享实体则自动隔离
    强病种语境属性，防止 A 病种文案/剂量覆写污染 B 病种。
    """
    groups: dict[str, str] = {}
    unique_ids = [d for d in dict.fromkeys(doc_ids) if d]
    if not unique_ids:
        return groups

    # 1) 优先取每篇文档在 kg_relationships 中出度最大的主 Disease 节点
    try:
        ph = ",".join("?" * len(unique_ids))
        rows = conn.execute(
            f"SELECT r.doc_id, n.dict_term_code, n.code, n.name, COUNT(*) AS deg "
            f"FROM kg_relationships r "
            f"JOIN kg_nodes n ON n.id = r.start_node_id "
            f"WHERE r.doc_id IN ({ph}) AND r.status IN ('active', 'pending') "
            f"  AND lower(n.label) = 'disease' "
            f"GROUP BY r.doc_id, n.id "
            f"ORDER BY r.doc_id, deg DESC, n.source_count DESC",
            tuple(unique_ids),
        ).fetchall()
        for row in rows:
            did = str(row["doc_id"] or "")
            if did and did not in groups:
                g = _disease_group_from_code_or_name(
                    str(row["dict_term_code"] or row["code"] or ""),
                    str(row["name"] or ""),
                )
                if g:
                    groups[did] = g
    except Exception:
        pass

    # 2) 退化到 kg_node_sources 中该文档非鉴别引用的高分 Disease 节点（应对首轮节点先于关系落库）
    missing = [d for d in unique_ids if d not in groups]
    if missing:
        try:
            ph = ",".join("?" * len(missing))
            rows = conn.execute(
                f"SELECT doc_id, dict_term_code, code, name, quality_flags, quality_score "
                f"FROM kg_node_sources "
                f"WHERE doc_id IN ({ph}) AND lower(label) = 'disease' "
                f"  AND status IN ('active', 'pending') "
                f"ORDER BY doc_id, CASE WHEN trim(COALESCE(dict_term_code, '')) <> '' THEN 1 ELSE 0 END DESC, "
                f"  quality_score DESC",
                tuple(missing),
            ).fetchall()
            for row in rows:
                did = str(row["doc_id"] or "")
                if not did or did in groups:
                    continue
                if "differential_ref_node" in str(row["quality_flags"] or ""):
                    continue
                g = _disease_group_from_code_or_name(
                    str(row["dict_term_code"] or row["code"] or ""),
                    str(row["name"] or ""),
                )
                if g:
                    groups[did] = g
        except Exception:
            pass

    # 3) 若文档在 documents 表中有标题元数据，再用文档标题主题兜底
    for did in unique_ids:
        if did in groups:
            continue
        meta = doc_meta.get(did) or {}
        raw_title = str(meta.get("title") or meta.get("filename") or "").strip()
        if raw_title:
            topic = normalize_entity_name(_DOC_TITLE_NOISE_RE.sub("", raw_title))
            if len(topic) >= 2:
                groups[did] = f"doc_topic:{topic}"
    return groups


def reduce_node(
    conn: Any,
    node_id: str,
    doc_meta: dict[str, dict[str, Any]] | None = None,
    now: str | None = None,
    allow_delete: bool = False,
    clear_ai_review: bool = False,
) -> str:
    """Recompute canonical kg_nodes row from its kg_node_sources snapshots.

    Returns one of: 'updated', 'deleted', 'missing'.
    """
    node_row = conn.execute("SELECT * FROM kg_nodes WHERE id = ?", (node_id,)).fetchone()
    if node_row is None:
        return "missing"
    node = dict(node_row)
    now = now or utc_now()
    if doc_meta is None:
        doc_meta = load_doc_meta_map(conn)

    raw_sources = [
        dict(r)
        for r in conn.execute(
            "SELECT * FROM kg_node_sources WHERE node_id = ? AND status IN ('active', 'pending')",
            (node_id,),
        ).fetchall()
    ]

    if not raw_sources:
        if allow_delete:
            conn.execute("DELETE FROM kg_node_sources WHERE node_id = ?", (node_id,))
            conn.execute("DELETE FROM kg_nodes WHERE id = ?", (node_id,))
            return "deleted"
        res_sql = ", conflict_resolutions_json = '{}'" if _has_conflict_resolutions_col(conn) else ""
        conn.execute(
            f"UPDATE kg_nodes SET status = 'rejected', source_doc_ids_json = '[]', "
            f"source_count = 0, conflicts_json = '{{}}'{res_sql}, updated_at = ? WHERE id = ?",
            (now, node_id),
        )
        return "updated"

    sources = sorted(raw_sources, key=lambda s: _source_rank(s, doc_meta), reverse=True)
    primary = sources[0]

    source_doc_ids: list[str] = []
    for s in sources:
        did = str(s.get("doc_id") or "").strip()
        if did and did not in source_doc_ids:
            source_doc_ids.append(did)
    source_count = len(source_doc_ids)

    # 检测共享非疾病节点是否跨越多个不同病种：若是，强病种语境属性保留在
    # kg_node_sources 中按专病视图投影，不写入全局节点避免 A 病种覆写污染 B 病种。
    lbl_low = str(primary.get("label") or node.get("label") or "").strip().lower()
    is_cross_disease = False
    if lbl_low != "disease" and source_count >= 2:
        doc_groups = _infer_doc_disease_groups(conn, source_doc_ids, doc_meta)
        distinct_groups = {g for g in doc_groups.values() if g}
        is_cross_disease = len(distinct_groups) >= 2

    # Merge properties & collect scalar conflicts across documents.
    merged_props: dict[str, Any] = {}
    prop_owner: dict[str, str] = {}  # prop_key -> winning doc_id
    scalar_values: dict[str, list[dict[str, Any]]] = defaultdict(list)
    union_values: dict[str, list[Any]] = defaultdict(list)

    parsed_props_by_doc: dict[str, dict[str, Any]] = {}
    parsed_ev_by_doc: dict[str, dict[str, Any]] = {}
    for s in sources:
        did = str(s.get("doc_id") or "")
        props = _json_loads(s.get("properties_json"), {})
        if not isinstance(props, dict):
            props = {}
        parsed_props_by_doc[did] = props
        ev = _json_loads(s.get("evidence_json"), {})
        parsed_ev_by_doc[did] = ev if isinstance(ev, dict) else {}

        meta = doc_meta.get(did) or {}
        year = int(s.get("doc_year") or 0) or int(meta.get("year") or 0)
        doc_title = meta.get("title") or did

        for key, value in props.items():
            if value is None:
                continue
            if is_cross_disease and key in DISEASE_CONTEXTUAL_PROP_KEYS:
                continue
            if isinstance(value, list):
                if not [x for x in value if str(x or "").strip()]:
                    continue
                union_values[key].append(value)
                prop_owner.setdefault(key, did)
                continue
            text_val = str(value).strip()
            if not text_val:
                continue
            if key in _UNION_PROP_KEYS:
                union_values[key].append(text_val)
                prop_owner.setdefault(key, did)
            else:
                if key not in merged_props:
                    merged_props[key] = text_val
                    prop_owner[key] = did
                if key not in _PROVENANCE_NON_CONFLICT_KEYS:
                    scalar_values[key].append({
                        "doc_id": did,
                        "doc_title": doc_title,
                        "doc_year": year,
                        "value": text_val,
                    })

    for key, vals in union_values.items():
        merged_props[key] = _merge_union_value(vals)

    has_resolutions_col = _has_conflict_resolutions_col(conn)
    existing_resolutions = (
        _json_loads(node.get("conflict_resolutions_json"), {}) if has_resolutions_col else {}
    )
    if not isinstance(existing_resolutions, dict):
        existing_resolutions = {}

    conflicts: dict[str, list[dict[str, Any]]] = {}
    kept_resolutions: dict[str, dict[str, Any]] = {}
    for key, entries in scalar_values.items():
        distinct: dict[str, dict[str, Any]] = {}
        for entry in entries:
            norm = _norm_compare(entry["value"])
            if norm and norm not in distinct:
                distinct[norm] = entry
        if len(distinct) >= 2:
            distinct_list = list(distinct.values())
            sig = conflict_signature(distinct_list)
            res = existing_resolutions.get(key)
            if isinstance(res, dict) and str(res.get("signature") or "") == sig:
                decision = str(res.get("decision") or "").strip().lower()
                res_val = str(res.get("value") or "").strip()
                if decision in ("select", "merge", "human") and (res_val or decision == "human"):
                    if res_val:
                        merged_props[key] = res_val
                    primary_doc = str(res.get("primary_doc_id") or "").strip()
                    if primary_doc:
                        prop_owner[key] = primary_doc
                    kept_resolutions[key] = res
                    continue
                if decision == "unresolved":
                    kept_resolutions[key] = res
            conflicts[key] = distinct_list

    # Merge evidence: primary mention + per-property best span + multi-doc summary.
    merged_ev: dict[str, Any] = {}
    doc_mentions: list[dict[str, Any]] = []
    merged_aliases: set[str] = set()
    primary_mention: dict[str, Any] | None = None
    for s in sources:
        did = str(s.get("doc_id") or "")
        ev = parsed_ev_by_doc.get(did) or {}
        for a in ev.get("aliases") or []:
            if str(a or "").strip():
                merged_aliases.add(str(a).strip())
        if str(s.get("name") or "").strip() and s.get("name") != primary.get("name"):
            merged_aliases.add(str(s["name"]).strip())
        mention = ev.get("mention")
        if isinstance(mention, dict) and str(mention.get("quote") or "").strip():
            entry = dict(mention)
            entry["doc_id"] = did
            entry["doc_title"] = (doc_meta.get(did) or {}).get("title") or did
            doc_mentions.append(entry)
            if primary_mention is None:
                primary_mention = dict(entry)
    if primary_mention is not None:
        merged_ev["mention"] = primary_mention
    if doc_mentions:
        merged_ev["doc_mentions"] = doc_mentions
    if merged_aliases:
        merged_ev["aliases"] = sorted(merged_aliases)
    if is_cross_disease:
        merged_ev["cross_disease_scoped"] = True

    merged_prop_spans: dict[str, Any] = {}
    for prop_key in merged_props:
        owner_did = prop_owner.get(prop_key)
        chosen: dict[str, Any] | None = None
        if owner_did:
            owner_spans = (parsed_ev_by_doc.get(owner_did) or {}).get("properties")
            if isinstance(owner_spans, dict) and isinstance(owner_spans.get(prop_key), dict):
                chosen = dict(owner_spans[prop_key])
                chosen.setdefault("doc_id", owner_did)
        if chosen is None:
            for s in sources:
                did = str(s.get("doc_id") or "")
                spans = (parsed_ev_by_doc.get(did) or {}).get("properties")
                if isinstance(spans, dict) and isinstance(spans.get(prop_key), dict):
                    chosen = dict(spans[prop_key])
                    chosen.setdefault("doc_id", did)
                    break
        if chosen is not None:
            merged_prop_spans[prop_key] = chosen
    if merged_prop_spans:
        merged_ev["properties"] = merged_prop_spans

    # Pick authoritative dictionary code & display name.
    dict_code = ""
    dict_name = ""
    dict_term_code = ""
    code = ""
    for s in sources:
        if not dict_term_code and str(s.get("dict_term_code") or "").strip():
            dict_term_code = str(s["dict_term_code"]).strip()
            dict_code = str(s.get("dict_code") or "").strip()
            dict_name = str(s.get("dict_name") or "").strip()
        if not code and str(s.get("code") or "").strip():
            code = str(s["code"]).strip()

    best_score_src = max(sources, key=lambda s: (float(s.get("quality_score") or 0.0), _source_rank(s, doc_meta)))
    quality_score = float(best_score_src.get("quality_score") or 0.0)
    quality_flags = _json_loads(best_score_src.get("quality_flags"), [])
    score_detail = _json_loads(best_score_src.get("score_detail_json"), {})
    if not isinstance(quality_flags, list):
        quality_flags = []
    if conflicts and "multi_doc_conflict" not in quality_flags:
        quality_flags = [*quality_flags, "multi_doc_conflict"]
    elif not conflicts and "multi_doc_conflict" in quality_flags:
        quality_flags = [f for f in quality_flags if f != "multi_doc_conflict"]
    resolved_section = next(
        (str(s.get("source_section") or "").strip() for s in sources if str(s.get("source_section") or "").strip()),
        "",
    )
    confidence = max(float(s.get("confidence") or 0.0) for s in sources)
    new_status = "active" if any(s.get("status") == "active" for s in sources) else "pending"

    # Protect human-reviewed or already-published nodes from automated overwrite
    # of curated attributes, while still keeping provenance & conflicts fresh.
    locked = (
        str(node.get("reviewed_by") or "").strip().lower() == "human"
        or _is_published(conn, "kg_node", node_id)
    )
    if locked:
        existing_props = _json_loads(node.get("properties_json"), {}) or {}
        if isinstance(existing_props, dict):
            # Only backfill blank properties; never clobber curated values.
            for k, v in merged_props.items():
                if str(v or "").strip() and not str(existing_props.get(k) or "").strip():
                    existing_props[k] = v
            merged_props = existing_props
        if has_resolutions_col:
            conn.execute(
                "UPDATE kg_nodes SET doc_id = ?, source_doc_ids_json = ?, source_count = ?, "
                "conflicts_json = ?, conflict_resolutions_json = ?, properties_json = ?, "
                "evidence_json = ?, updated_at = ? WHERE id = ?",
                (
                    primary["doc_id"],
                    _json_dumps(source_doc_ids),
                    source_count,
                    _json_dumps(conflicts),
                    _json_dumps(kept_resolutions),
                    _json_dumps(merged_props),
                    _json_dumps(merged_ev) if merged_ev else "",
                    now,
                    node_id,
                ),
            )
        else:
            conn.execute(
                "UPDATE kg_nodes SET doc_id = ?, source_doc_ids_json = ?, source_count = ?, "
                "conflicts_json = ?, properties_json = ?, evidence_json = ?, updated_at = ? "
                "WHERE id = ?",
                (
                    primary["doc_id"],
                    _json_dumps(source_doc_ids),
                    source_count,
                    _json_dumps(conflicts),
                    _json_dumps(merged_props),
                    _json_dumps(merged_ev) if merged_ev else "",
                    now,
                    node_id,
                ),
            )
        return "updated"

    ai_reset = (
        ", ai_verdict = NULL, ai_reason = NULL, ai_confidence = NULL, "
        "ai_reviewed_at = NULL, reviewed_by = NULL"
        if clear_ai_review
        else ""
    )
    if has_resolutions_col:
        conn.execute(
            f"UPDATE kg_nodes SET doc_id = ?, name = ?, code = ?, dict_code = ?, dict_name = ?, "
            f"dict_term_code = ?, properties_json = ?, evidence_json = ?, status = ?, "
            f"quality_score = ?, quality_flags = ?, score_detail_json = ?, confidence = ?, "
            f"source_section = ?, source_doc_ids_json = ?, source_count = ?, conflicts_json = ?, "
            f"conflict_resolutions_json = ?, updated_at = ?{ai_reset} WHERE id = ?",
            (
                primary["doc_id"],
                str(primary.get("name") or node.get("name") or ""),
                code or str(node.get("code") or ""),
                dict_code or str(node.get("dict_code") or ""),
                dict_name or str(node.get("dict_name") or ""),
                dict_term_code or str(node.get("dict_term_code") or ""),
                _json_dumps(merged_props),
                _json_dumps(merged_ev) if merged_ev else "",
                new_status,
                quality_score,
                _json_dumps(quality_flags),
                _json_dumps(score_detail if isinstance(score_detail, dict) else {}),
                confidence,
                resolved_section,
                _json_dumps(source_doc_ids),
                source_count,
                _json_dumps(conflicts),
                _json_dumps(kept_resolutions),
                now,
                node_id,
            ),
        )
    else:
        conn.execute(
            f"UPDATE kg_nodes SET doc_id = ?, name = ?, code = ?, dict_code = ?, dict_name = ?, "
            f"dict_term_code = ?, properties_json = ?, evidence_json = ?, status = ?, "
            f"quality_score = ?, quality_flags = ?, score_detail_json = ?, confidence = ?, "
            f"source_section = ?, source_doc_ids_json = ?, source_count = ?, conflicts_json = ?, "
            f"updated_at = ?{ai_reset} WHERE id = ?",
            (
                primary["doc_id"],
                str(primary.get("name") or node.get("name") or ""),
                code or str(node.get("code") or ""),
                dict_code or str(node.get("dict_code") or ""),
                dict_name or str(node.get("dict_name") or ""),
                dict_term_code or str(node.get("dict_term_code") or ""),
                _json_dumps(merged_props),
                _json_dumps(merged_ev) if merged_ev else "",
                new_status,
                quality_score,
                _json_dumps(quality_flags),
                _json_dumps(score_detail if isinstance(score_detail, dict) else {}),
                confidence,
                resolved_section,
                _json_dumps(source_doc_ids),
                source_count,
                _json_dumps(conflicts),
                now,
                node_id,
            ),
        )
    return "updated"


def _review_sources(rel, evidence, props, sources, doc_meta, locked, now):
    """Keep independent claims atomic, including when the preferred source changes."""
    from app.services.clinical_support import scope_details, support_status, therapeutic

    kind = rel["relation_type"]
    if not therapeutic(kind) and kind not in {"RECOMMEND_CHECK", "RECOMMEND_LAB_CHECK"}:
        return False
    if not isinstance(props, dict):
        evidence["support_status"] = "UNVERIFIED"
        return True
    owner = rel["doc_id"] if locked else sources[0]["doc_id"]
    evidence.setdefault("doc_id", owner)

    def identity(quote, fields):
        content = {k: v for k, v in fields.items() if k not in {"evidence_text", "source_name"}}
        return str(quote or "").strip(), json.dumps(content, sort_keys=True, ensure_ascii=False)

    original = identity(evidence.get("quote"), props)
    live_docs = {s["doc_id"] for s in sources}
    known = {original}
    choices = []
    # Rebuild alternatives from live snapshots. Retain the previous decision
    # only for claims that are unchanged and still come from the same document.
    reviewed = set()
    for claim in evidence.get("other_statements") or []:
        did = (claim.get("span") or {}).get("doc_id") or owner
        reviewed.add((did, identity(claim.get("quote"), claim.get("properties") or {})))
    pending = False
    match = None
    for src in sources:
        did = src["doc_id"]
        ev = _json_loads(src["evidence_json"], {})
        fields = _json_loads(src["properties_json"], {})
        if not isinstance(ev, dict) or not isinstance(fields, dict):
            continue
        if (locked and therapeutic(kind) and did == owner and rel["status"] == src["status"] == "active"
                and "support_status" not in evidence and evidence.get("quote") == ev.get("quote")
                and evidence.get("doc_id") == did and fields == props and ev.get("status") == "exact"
                and ev.get("doc_id", did) == did and support_status(ev, kind) == "SUPPORTED"
                and all(isinstance(ev.get(k), int) for k in ("chunk_index", "start", "end"))
                and 0 <= ev["start"] < ev["end"]
                and not _json_loads(src["quality_flags"], []) and not _json_loads(rel["quality_flags"], [])
                and all(evidence.get(k) is None or evidence[k] == ev.get(k)
                        for k in ("page_no", "chunk_index", "start", "end", "section_title"))):
            match = ev

        def collect(span, properties, flags, status):
            nonlocal pending
            key = identity(span.get("quote"), properties)
            if key in known:
                return
            known.add(key)
            pending |= (did, key) not in reviewed
            details = {k: v for k, v in span.items()
                       if k not in ("review_history", "unreviewed_claims", "other_statements", "sources")}
            details.update(doc_id=did, doc_title=(doc_meta.get(did) or {}).get("title") or did)
            choices.append({"quote": span.get("quote"), "properties": properties, "span": details,
                            "scope": scope_details(properties), "flags": flags, "support_status": status})

        collect(ev, fields, _json_loads(src["quality_flags"], []), support_status(ev, kind))
        for claim in ev.get("unreviewed_claims") or []:
            collect(claim.get("span") or {"quote": claim.get("quote")}, claim.get("properties") or {},
                    claim.get("flags") or [], claim.get("support_status") or "UNVERIFIED")

    evidence.pop("other_statements", None)
    evidence.pop("unreviewed_claims", None)
    if choices:
        evidence["unreviewed_claims" if pending else "other_statements"] = choices
    if pending and choices:
        if evidence.get("support_status") not in ("CONFLICTED", "INSUFFICIENT"):
            evidence["support_status"] = "PARTIALLY_SUPPORTED"
        return True
    if locked and owner not in live_docs:
        evidence["support_status"] = "UNVERIFIED"
    if match and len(sources) == 1 and not pending and not choices:
        # Identical locked legacy statement, freshly checked at the same location.
        # Never replace the human's payload or approval; retain the original evidence.
        previous = {k: v for k, v in evidence.items() if k != "sources"}
        evidence.update(match)
        evidence["legacy_recheck"] = {"at": now, "doc_id": owner, "previous": previous}
    return False


def reduce_rel(
    conn: Any,
    rel_id: str,
    doc_meta: dict[str, dict[str, Any]] | None = None,
    now: str | None = None,
    allow_delete: bool = False,
    clear_ai_review: bool = False,
) -> str:
    """Recompute canonical kg_relationships row from its kg_rel_sources snapshots."""
    rel_row = conn.execute("SELECT * FROM kg_relationships WHERE id = ?", (rel_id,)).fetchone()
    if rel_row is None:
        return "missing"
    rel = dict(rel_row)
    now = now or utc_now()
    if doc_meta is None:
        doc_meta = load_doc_meta_map(conn)

    raw_sources = [
        dict(r)
        for r in conn.execute(
            "SELECT * FROM kg_rel_sources WHERE rel_id = ? AND status IN ('active', 'pending')",
            (rel_id,),
        ).fetchall()
    ]

    if not raw_sources:
        if allow_delete:
            conn.execute("DELETE FROM kg_rel_sources WHERE rel_id = ?", (rel_id,))
            conn.execute("DELETE FROM kg_relationships WHERE id = ?", (rel_id,))
            return "deleted"
        conn.execute(
            "UPDATE kg_relationships SET status = 'rejected', source_doc_ids_json = '[]', "
            "source_count = 0, updated_at = ? WHERE id = ?",
            (now, rel_id),
        )
        return "updated"

    sources = sorted(raw_sources, key=lambda s: _source_rank(s, doc_meta), reverse=True)
    primary = sources[0]

    source_doc_ids: list[str] = []
    for s in sources:
        did = str(s.get("doc_id") or "").strip()
        if did and did not in source_doc_ids:
            source_doc_ids.append(did)
    source_count = len(source_doc_ids)

    # A claim is atomic. Mixing conditions, grades or thresholds across
    # documents can manufacture a claim supported by none of the citations.
    primary_props = _json_loads(primary.get("properties_json"), {})
    if not isinstance(primary_props, dict):
        primary_props = {}

    primary_ev = _json_loads(primary.get("evidence_json"), {})
    if not isinstance(primary_ev, dict):
        primary_ev = {}
    ev_sources: list[dict[str, Any]] = []
    for s in sources:
        did = str(s.get("doc_id") or "")
        ev = _json_loads(s.get("evidence_json"), {})
        if isinstance(ev, dict) and str(ev.get("quote") or "").strip():
            item = {
                "doc_id": did,
                "doc_title": (doc_meta.get(did) or {}).get("title") or did,
                "quote": ev.get("quote") or "",
                "page_no": ev.get("page_no"),
                "section_title": ev.get("section_title") or "",
                "chunk_index": ev.get("chunk_index"),
                "source_status": s.get("status"),
                "status": ev.get("status"),
            }
            ev_sources.append(item)
            if s is primary:
                primary_ev = dict(ev)
                primary_ev["doc_id"] = did
    if ev_sources:
        primary_ev["sources"] = ev_sources

    primary_score = float(primary.get("quality_score") or 0.0)
    flags = _json_loads(primary.get("quality_flags"), [])
    if not isinstance(flags, list):
        flags = []
    confidence = float(primary.get("confidence") or 0.0)
    new_status = primary["status"]

    locked = (
        str(rel.get("reviewed_by") or "").strip().lower() == "human"
        or _is_published(conn, "kg_relationship", rel_id)
    )
    if locked:
        # Preserve the provenance of the reviewed claim, including its quote.
        reviewed_ev = _json_loads(rel.get("evidence_json"), {})
        if not isinstance(reviewed_ev, dict):
            reviewed_ev = {}
        reviewed_ev["sources"] = ev_sources
        _review_sources(rel, reviewed_ev, _json_loads(rel["properties_json"], {}),
                        sources, doc_meta, True, now)
        conn.execute(
            "UPDATE kg_relationships SET source_doc_ids_json = ?, source_count = ?, "
            "evidence_json = ?, updated_at = ? WHERE id = ?",
            (
                _json_dumps(source_doc_ids),
                source_count,
                _json_dumps(reviewed_ev),
                now,
                rel_id,
            ),
        )
        return "updated"

    ai_reset = (
        ", ai_verdict = NULL, ai_reason = NULL, ai_confidence = NULL, "
        "ai_reviewed_at = NULL, reviewed_by = NULL"
        if clear_ai_review
        else ""
    )
    if _review_sources(rel, primary_ev, primary_props, sources, doc_meta, False, now):
        new_status = "pending"
        if "multiple_claims" not in flags:
            flags.append("multiple_claims")
    resolved_section = str(primary.get("source_section") or primary_ev.get("section_title") or "").strip()
    conn.execute(
        f"UPDATE kg_relationships SET doc_id = ?, relation_name = ?, properties_json = ?, "
        f"evidence_json = ?, status = ?, quality_score = ?, quality_flags = ?, confidence = ?, "
        f"source_section = ?, source_doc_ids_json = ?, source_count = ?, updated_at = ?{ai_reset} "
        f"WHERE id = ?",
        (
            primary["doc_id"],
            str(primary.get("relation_name") or rel.get("relation_name") or ""),
            _json_dumps(primary_props),
            _json_dumps(primary_ev) if primary_ev else "",
            new_status,
            primary_score,
            _json_dumps(flags),
            confidence,
            resolved_section,
            _json_dumps(source_doc_ids),
            source_count,
            now,
            rel_id,
        ),
    )
    return "updated"


def remove_doc_sources_and_reduce(
    conn: Any,
    doc_id: str,
    now: str | None = None,
) -> dict[str, list[str]]:
    """Remove `doc_id`'s contribution from canonical KG tables and re-reduce.

    Canonical nodes/edges still backed by other documents survive with their
    merged attributes/evidence recalculated; only nodes/edges whose source
    count drops to 0 are physically deleted and returned for business-DB
    invalidation.
    """
    now = now or utc_now()
    doc_meta = load_doc_meta_map(conn)

    affected_rel_ids = {
        str(r["rel_id"])
        for r in conn.execute("SELECT rel_id FROM kg_rel_sources WHERE doc_id = ?", (doc_id,)).fetchall()
    }
    legacy_rel_ids = {
        str(r["id"])
        for r in conn.execute("SELECT id FROM kg_relationships WHERE doc_id = ?", (doc_id,)).fetchall()
    }
    affected_rel_ids |= legacy_rel_ids

    affected_node_ids = {
        str(r["node_id"])
        for r in conn.execute("SELECT node_id FROM kg_node_sources WHERE doc_id = ?", (doc_id,)).fetchall()
    }
    legacy_node_ids = {
        str(r["id"])
        for r in conn.execute("SELECT id FROM kg_nodes WHERE doc_id = ?", (doc_id,)).fetchall()
    }
    affected_node_ids |= legacy_node_ids

    conn.execute("DELETE FROM kg_rel_sources WHERE doc_id = ?", (doc_id,))
    conn.execute("DELETE FROM kg_node_sources WHERE doc_id = ?", (doc_id,))

    deleted_rels: list[str] = []
    updated_rels: list[str] = []
    for rel_id in sorted(affected_rel_ids):
        outcome = reduce_rel(conn, rel_id, doc_meta=doc_meta, now=now, allow_delete=True)
        if outcome == "deleted":
            deleted_rels.append(rel_id)
        elif outcome == "updated":
            updated_rels.append(rel_id)

    deleted_nodes: list[str] = []
    updated_nodes: list[str] = []
    for node_id in sorted(affected_node_ids):
        outcome = reduce_node(conn, node_id, doc_meta=doc_meta, now=now, allow_delete=True)
        if outcome == "deleted":
            deleted_nodes.append(node_id)
        elif outcome == "updated":
            updated_nodes.append(node_id)

    # Clean up any dangling relationships whose endpoint was just deleted.
    if deleted_nodes:
        ph = ",".join("?" * len(deleted_nodes))
        extra_rels = [
            str(r["id"])
            for r in conn.execute(
                f"SELECT id FROM kg_relationships WHERE start_node_id IN ({ph}) OR end_node_id IN ({ph})",
                (*deleted_nodes, *deleted_nodes),
            ).fetchall()
        ]
        if extra_rels:
            rph = ",".join("?" * len(extra_rels))
            conn.execute(f"DELETE FROM kg_rel_sources WHERE rel_id IN ({rph})", extra_rels)
            conn.execute(f"DELETE FROM kg_relationships WHERE id IN ({rph})", extra_rels)
            for rid in extra_rels:
                if rid not in deleted_rels:
                    deleted_rels.append(rid)

    return {
        "deleted_nodes": deleted_nodes,
        "updated_nodes": updated_nodes,
        "deleted_rels": deleted_rels,
        "updated_rels": updated_rels,
    }


def backfill_sources_if_missing(conn: Any, doc_meta: dict[str, dict[str, Any]] | None = None) -> int:
    """Idempotently populate kg_node_sources / kg_rel_sources for legacy rows."""
    if doc_meta is None:
        doc_meta = load_doc_meta_map(conn)
    now = utc_now()
    added = 0

    rows = conn.execute(
        "SELECT n.* FROM kg_nodes n "
        "WHERE n.status IN ('active', 'pending') AND COALESCE(n.merged_into, '') = '' "
        "AND NOT EXISTS (SELECT 1 FROM kg_node_sources s WHERE s.node_id = n.id)"
    ).fetchall()
    for r in rows:
        did = str(r["doc_id"] or "").strip()
        if not did:
            continue
        year = int((doc_meta.get(did) or {}).get("year") or 0)
        upsert_node_source(
            conn,
            node_id=r["id"],
            doc_id=did,
            name=r["name"],
            label=r["label"],
            code=r["code"] or "",
            dict_code=r["dict_code"] or "",
            dict_name=r["dict_name"] or "",
            dict_term_code=r["dict_term_code"] or "",
            properties=r["properties_json"] or "{}",
            evidence=r["evidence_json"] or "",
            status=r["status"] or "active",
            quality_score=float(r["quality_score"] or 0.0),
            quality_flags=r["quality_flags"] or "[]",
            score_detail=r["score_detail_json"] or "{}",
            confidence=float(r["confidence"] or 0.0),
            source_section=r["source_section"] or "",
            doc_year=year,
            now=r["updated_at"] or now,
        )
        conn.execute(
            "UPDATE kg_nodes SET source_doc_ids_json = ?, source_count = 1 WHERE id = ? "
            "AND (source_doc_ids_json = '[]' OR source_doc_ids_json = '')",
            (_json_dumps([did]), r["id"]),
        )
        added += 1

    rel_rows = conn.execute(
        "SELECT r.* FROM kg_relationships r "
        "WHERE r.status IN ('active', 'pending') "
        "AND NOT EXISTS (SELECT 1 FROM kg_rel_sources s WHERE s.rel_id = r.id)"
    ).fetchall()
    for r in rel_rows:
        did = str(r["doc_id"] or "").strip()
        if not did:
            continue
        year = int((doc_meta.get(did) or {}).get("year") or 0)
        upsert_rel_source(
            conn,
            rel_id=r["id"],
            doc_id=did,
            relation_name=r["relation_name"] or "",
            properties=r["properties_json"] or "{}",
            evidence=r["evidence_json"] or "",
            status=r["status"] or "active",
            quality_score=float(r["quality_score"] or 0.0),
            quality_flags=r["quality_flags"] or "[]",
            confidence=float(r["confidence"] or 0.0),
            source_section=r["source_section"] or "",
            doc_year=year,
            now=r["updated_at"] or now,
        )
        conn.execute(
            "UPDATE kg_relationships SET source_doc_ids_json = ?, source_count = 1 WHERE id = ? "
            "AND (source_doc_ids_json = '[]' OR source_doc_ids_json = '')",
            (_json_dumps([did]), r["id"]),
        )
        added += 1
    return added


def consolidate_existing_graph(db: Database) -> dict[str, int]:
    """One-time idempotent consolidation of cross-doc duplicate KG nodes & edges."""
    now = utc_now()
    stats = {
        "backfilled_sources": 0,
        "merged_node_groups": 0,
        "folded_nodes": 0,
        "folded_rels": 0,
        "removed_self_loops": 0,
    }
    with db.connect() as conn:
        if not ensure_source_tables_exist(conn):
            return stats
        doc_meta = load_doc_meta_map(conn)
        stats["backfilled_sources"] = backfill_sources_if_missing(conn, doc_meta)

        # Load synced ids so already-synced rows win target selection.
        synced_nodes: set[str] = set()
        synced_rels: set[str] = set()
        try:
            for row in conn.execute("SELECT local_id, entity_type FROM business_sync_log").fetchall():
                if row["entity_type"] == "kg_node":
                    synced_nodes.add(str(row["local_id"]))
                elif row["entity_type"] == "kg_relationship":
                    synced_rels.add(str(row["local_id"]))
        except Exception:
            pass

        nodes = [
            dict(r)
            for r in conn.execute(
                "SELECT * FROM kg_nodes WHERE status IN ('active', 'pending') "
                "AND COALESCE(merged_into, '') = ''"
            ).fetchall()
        ]

        # Group first by (lower(label), dict_term_code), then fold uncoded same-name nodes
        # into matching coded or uncoded canonical groups without merging distinct codes.
        by_code: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
        uncoded: list[dict[str, Any]] = []
        for n in nodes:
            lbl = str(n["label"] or "").strip().lower()
            code = str(n["dict_term_code"] or "").strip()
            if code:
                by_code[(lbl, code)].append(n)
            else:
                uncoded.append(n)

        # Map (lbl, norm_name) -> unique coded key if unambiguous
        coded_name_to_key: dict[tuple[str, str], list[tuple[str, str]]] = defaultdict(list)
        for key, group in by_code.items():
            for n in group:
                nm = normalize_entity_name(n["name"])
                if nm and key not in coded_name_to_key[(key[0], nm)]:
                    coded_name_to_key[(key[0], nm)].append(key)

        by_name: dict[tuple[str, ...], list[dict[str, Any]]] = defaultdict(list)
        for n in uncoded:
            lbl = str(n["label"] or "").strip().lower()
            nm = normalize_entity_name(n["name"])
            if lbl in DOC_SCOPED_CONTAINER_LABELS:
                # 病种容器类节点绝不跨文档合并，仅允许同文档内去重
                did = str(n.get("doc_id") or "")
                if nm:
                    by_name[(lbl, did, nm)].append(n)
                continue
            matched_keys = coded_name_to_key.get((lbl, nm), [])
            if len(matched_keys) == 1:
                by_code[matched_keys[0]].append(n)
            elif nm:
                by_name[(lbl, nm)].append(n)

        all_groups = [g for g in (*by_code.values(), *by_name.values()) if len(g) > 1]

        def target_rank(n: dict[str, Any]) -> tuple:
            did = str(n.get("doc_id") or "")
            year = int((doc_meta.get(did) or {}).get("year") or 0)
            return (
                1 if n["id"] in synced_nodes else 0,
                1 if str(n.get("reviewed_by") or "").lower() == "human" else 0,
                1 if n.get("status") == "active" else 0,
                year,
                1 if str(n.get("dict_term_code") or "").strip() else 0,
                float(n.get("quality_score") or 0.0),
                str(n.get("created_at") or ""),
            )

        has_basis_table = bool(
            conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'basis_standards'"
            ).fetchone()
        )
        has_sync_table = bool(
            conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'business_sync_log'"
            ).fetchone()
        )

        touched_nodes: set[str] = set()
        for group in all_groups:
            ordered = sorted(group, key=target_rank, reverse=True)
            target = ordered[0]
            target_id = target["id"]
            target_name = str(target["name"] or "")
            stats["merged_node_groups"] += 1
            touched_nodes.add(target_id)

            for src in ordered[1:]:
                src_id = src["id"]
                # Move source snapshots onto target_id
                src_snaps = conn.execute(
                    "SELECT * FROM kg_node_sources WHERE node_id = ?", (src_id,)
                ).fetchall()
                for snap in src_snaps:
                    upsert_node_source(
                        conn,
                        node_id=target_id,
                        doc_id=snap["doc_id"],
                        name=snap["name"],
                        label=snap["label"],
                        code=snap["code"],
                        dict_code=snap["dict_code"],
                        dict_name=snap["dict_name"],
                        dict_term_code=snap["dict_term_code"],
                        properties=snap["properties_json"],
                        evidence=snap["evidence_json"],
                        status=snap["status"],
                        quality_score=float(snap["quality_score"] or 0.0),
                        quality_flags=snap["quality_flags"],
                        score_detail=snap["score_detail_json"],
                        confidence=float(snap["confidence"] or 0.0),
                        source_section=snap["source_section"],
                        doc_year=int(snap["doc_year"] or 0),
                        now=snap["updated_at"] or now,
                    )
                conn.execute("DELETE FROM kg_node_sources WHERE node_id = ?", (src_id,))

                # Rewrite relationships to point at canonical target_id
                conn.execute(
                    "UPDATE kg_relationships SET start_node_id = ?, start_node_name = ?, updated_at = ? "
                    "WHERE start_node_id = ?",
                    (target_id, target_name, now, src_id),
                )
                conn.execute(
                    "UPDATE kg_relationships SET end_node_id = ?, end_node_name = ?, updated_at = ? "
                    "WHERE end_node_id = ?",
                    (target_id, target_name, now, src_id),
                )
                # Keep business_sync_log 1:1 on target_id
                if has_sync_table:
                    conn.execute(
                        "DELETE FROM business_sync_log WHERE local_id = ? AND entity_type = 'kg_node'",
                        (src_id,),
                    )
                # Remove duplicate physical row (its provenance lives in kg_node_sources)
                conn.execute("DELETE FROM kg_nodes WHERE id = ?", (src_id,))
                stats["folded_nodes"] += 1

        # Remove self-loops introduced by consolidation
        self_loops = [
            r["id"]
            for r in conn.execute(
                "SELECT id FROM kg_relationships WHERE start_node_id = end_node_id"
            ).fetchall()
        ]
        if self_loops:
            ph = ",".join("?" * len(self_loops))
            conn.execute(f"DELETE FROM kg_rel_sources WHERE rel_id IN ({ph})", self_loops)
            conn.execute(f"DELETE FROM kg_relationships WHERE id IN ({ph})", self_loops)
            stats["removed_self_loops"] = len(self_loops)

        # Deduplicate edges sharing (start_node_id, relation_type, end_node_id)
        rel_groups: dict[tuple[str, str, str], list[dict[str, Any]]] = defaultdict(list)
        for row in conn.execute(
            "SELECT * FROM kg_relationships WHERE status IN ('active', 'pending')"
        ).fetchall():
            r = dict(row)
            rel_groups[(r["start_node_id"], r["relation_type"], r["end_node_id"])].append(r)

        touched_rels: set[str] = set()
        for _key, rgroup in rel_groups.items():
            if len(rgroup) <= 1:
                continue
            rgroup.sort(
                key=lambda r: (
                    1 if r["id"] in synced_rels else 0,
                    1 if str(r.get("reviewed_by") or "").lower() == "human" else 0,
                    1 if r.get("status") == "active" else 0,
                    int((doc_meta.get(str(r.get("doc_id") or "")) or {}).get("year") or 0),
                    float(r.get("quality_score") or 0.0),
                ),
                reverse=True,
            )
            tgt_rel = rgroup[0]
            tgt_rid = tgt_rel["id"]
            touched_rels.add(tgt_rid)
            for src_rel in rgroup[1:]:
                src_rid = src_rel["id"]
                for snap in conn.execute(
                    "SELECT * FROM kg_rel_sources WHERE rel_id = ?", (src_rid,)
                ).fetchall():
                    upsert_rel_source(
                        conn,
                        rel_id=tgt_rid,
                        doc_id=snap["doc_id"],
                        relation_name=snap["relation_name"],
                        properties=snap["properties_json"],
                        evidence=snap["evidence_json"],
                        status=snap["status"],
                        quality_score=float(snap["quality_score"] or 0.0),
                        quality_flags=snap["quality_flags"],
                        confidence=float(snap["confidence"] or 0.0),
                        source_section=snap["source_section"],
                        doc_year=int(snap["doc_year"] or 0),
                        now=snap["updated_at"] or now,
                    )
                conn.execute("DELETE FROM kg_rel_sources WHERE rel_id = ?", (src_rid,))
                if has_basis_table:
                    conn.execute(
                        "UPDATE OR IGNORE basis_standards SET edge_id = ? WHERE edge_id = ?",
                        (tgt_rid, src_rid),
                    )
                if has_sync_table:
                    conn.execute(
                        "DELETE FROM business_sync_log WHERE local_id = ? AND entity_type = 'kg_relationship'",
                        (src_rid,),
                    )
                conn.execute("DELETE FROM kg_relationships WHERE id = ?", (src_rid,))
                stats["folded_rels"] += 1

        for nid in touched_nodes:
            reduce_node(conn, nid, doc_meta=doc_meta, now=now)
        for rid in touched_rels:
            reduce_rel(conn, rid, doc_meta=doc_meta, now=now)

    return stats
