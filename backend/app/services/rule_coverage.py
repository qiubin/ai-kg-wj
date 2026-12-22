"""Read-only, disease-scoped reconciliation of graph evidence with rule drafts."""
import json
import re

from app.services.rule_evidence import non_initial_evidence

_KINDS = {
    "DISEASE_HAS_DIFFERENTIAL": "鉴别",
    "DISEASE_HAS_LAB_BASIS": "检验",
    "DISEASE_HAS_EXAM_BASIS": "检查",
    "HAS_SYMPTOM": "症状",
    "DISEASE_HAS_DANGER_SYMPTOM": "症状",
}
_LABELS = {
    "diff_endpoint_no_code": "鉴别疾病编码待核对",
    "basis_endpoint_no_code": "指标编码待核对",
    "basis_evidence_mismatch": "指标或判定与引文不完全匹配",
    "basis_evidence_unaligned": "引文未对齐",
    "general_mi_definition": "心肌梗死通用定义，需核对亚型适用性、动态变化及缺血证据",
    "ecg_morphology_missing": "缺少心电图形态限定",
    "optional_ecg_finding": "伴随表现不能作为必要条件",
    "other_disease_section": "引文所属疾病待核对",
    "basis_secondary_condition": "需核对前置条件或疾病阶段",
    "table_condition_requires_review": "需核对表格中的导联、人群或其他前置条件",
}


def _review_reason(row, quote, props, flags, eligible):
    reasons = [_LABELS[f] for f in flags if f in _LABELS]
    if ("general_mi_definition" not in flags and row["relation_type"] == "DISEASE_HAS_LAB_BASIS"
            and re.search(r"心肌梗死是指急性心肌损伤.*肌钙蛋白", re.sub(r"\s+", "", quote))):
        reasons.append(_LABELS["general_mi_definition"])
    if row["relation_type"] == "DISEASE_HAS_DIFFERENTIAL":
        if row["status"] == "active":
            reasons.append("未形成规则，请核对同一原句中的独立鉴别依据和词典映射")
    elif non_initial_evidence(quote) or props.get("role") == "MONITOR":
        reasons.append("疗效、监测或疾病阶段信息，不用于初诊")
    elif props.get("role") == "SUPPORT":
        reasons.append("辅助依据，未作为核心判定条件")
    elif row["id"] in eligible:
        reasons.append("已进入候选池，尚未被组合采用")
    if not reasons:
        reasons.append("图谱待审，请核对来源" if row["status"] == "pending" else "未进入候选池，请核对证据范围和配置")
    return "；".join(reasons)


def unused_evidence(service, code, category):
    """Report only current facts. Absence of a draft does not imply a model rejection."""
    differential = category == "differential"
    eligible = set() if differential else {
        e["edge_id"] for e in service._load_basis_edges(
            disease_code_filter=code, include_pending_standards=True, include_symptoms=True)
    }
    kinds = [k for k, v in _KINDS.items() if (v == "鉴别") == differential]
    with service.db.connect() as conn:
        used = {edge for row in conn.execute(
            "SELECT source_edge_ids FROM generated_rules WHERE disease_code=? AND rule_category=? "
            "AND status IN ('pending','active')", (code, category)
        ) for edge in json.loads(row[0] or "[]")}
        rows = conn.execute("""
            SELECT r.id, r.end_node_id, r.end_node_name, r.relation_type, r.status, r.quality_flags,
                   COALESCE(s.properties_json,r.properties_json) AS properties_json,
                   COALESCE(s.evidence_json,r.evidence_json) AS evidence_json, d.title, d.filename
            FROM kg_relationships r JOIN kg_nodes n ON n.id=r.start_node_id
            LEFT JOIN kg_rel_sources s ON s.rel_id=r.id AND s.status IN ('pending','active')
                AND r.relation_type='DISEASE_HAS_DIFFERENTIAL'
            LEFT JOIN documents d ON d.id=COALESCE(s.doc_id,r.doc_id)
            WHERE n.status!='rejected' AND r.status IN ('pending','active')
              AND r.relation_type IN (SELECT value FROM json_each(?))
              AND COALESCE(NULLIF(n.dict_term_code,''),NULLIF(n.code,''),
                    NULLIF(json_extract(n.properties_json,'$.code'),''),
                    NULLIF(json_extract(n.properties_json,'$.dictTermCode'),''),
                    json_extract(n.properties_json,'$.icd10'))=?
            ORDER BY r.relation_type, r.end_node_name, r.id, s.doc_year DESC, s.doc_id
        """, (json.dumps(kinds), code)).fetchall()
    items = {}
    for row in rows:
        if row["id"] in used:
            continue
        props = json.loads(row["properties_json"] or "{}")
        evidence = json.loads(row["evidence_json"] or "{}")
        quote = evidence.get("quote") or props.get("evidence_text") or ""
        flags = json.loads(row["quality_flags"] or "[]")
        name = row["end_node_name"]
        # Review priority only, never a decision or an exclusion predicate.
        urgent = differential and (props.get("priority") == "MUST_RULE_OUT" or bool(re.search(
            r"(?:必须|务必|须先)(?:在|先)?(?:排除|除外)" + re.escape(name), re.sub(r"\s+", "", quote)
        )))
        reason = _review_reason(row, quote, props, flags, eligible)
        key = (row["end_node_id"], row["status"], reason) if differential and row["end_node_id"] else row["id"]
        item = items.setdefault(key, dict(
            edge_id=row["id"], name=name, kind=_KINDS[row["relation_type"]], status=row["status"],
            urgent=False, sources=[], reason=reason))
        item["urgent"] |= urgent
        item["sources"].append(dict(edge_id=row["id"], quote=quote, title=row["title"] or row["filename"] or ""))
    return sorted(items.values(), key=lambda item: (not item["urgent"], item["status"] != "pending"))
