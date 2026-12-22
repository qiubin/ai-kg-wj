"""Draft a review-only STEMI combination from two explicit statements in one section.

A guideline edge anchors the document, never an exam code. Nothing here maps a
scalar ECG finding to measured changes in adjacent leads.
"""
import json
import re

from app.services.page_continuation import compact

DISEASE = "急性ST段抬高型心肌梗死"
BASIS = re.compile(r"(?:^|(?<=。))STEMI的(?:早期快速|初始)诊断通常是基于持续性心肌缺血症状和(?:快速)?心电图检查。")
ECG = re.compile(
    r"(?:^|(?<=。))典型的STEMI心电图诊断标准为至少2个相邻导联新出现ST段抬高"
    r"\(抬高幅度满足以下任意一条\):\(1\)相邻胸导联\(非V2~V3导联\)或肢体导联ST段抬高≥(?P<other>\d+(?:\.\d+)?)mm;"
    r"\(2\)V2~V3导联ST段抬高≥(?P<young>\d+(?:\.\d+)?)mm\(<(?P<age>\d+)岁,男性\)"
    r"或≥(?P<older>\d+(?:\.\d+)?)mm\(≥(?P=age)岁,男性\)或≥(?P<female>\d+(?:\.\d+)?)mm\(女性\)。"
)


def early_ecg_candidates(disease_name, edges):
    """Source-bound review proposals. Neither morphology substitutes for lead thresholds."""
    if disease_name != DISEASE:
        return
    patterns = {
        "st_elevation_ami": ("ST段抬高(弓背向上)", r"^STEMI的特征性心电图表现为ST段弓背向上型抬高"),
        "hyperacute_t": ("超急性T波", r"^(?:但)?STEMI早期(?:多不出现这种特征性改变,而)?表现为超急性T波"),
    }
    for i, exam in enumerate(edges, 1):
        pattern = patterns.get(exam.get("concept_family"))
        if (not pattern or exam.get("item_kind") != "exam" or not exam.get("standard_id")
                or exam.get("specificity") != "high" or exam.get("direction") != "POS"
                or exam.get("judgment") != {"kind": "direction", "direction": "POS"}
                or compact(exam["lab_name"]) != pattern[0] or not exam.get("doc_id")
                or not re.match(pattern[1], compact(exam.get("evidence_text") or ""))):
            continue
        for j, symptom in enumerate(edges, 1):
            if (symptom.get("item_kind") == "symptom" and symptom.get("explicit_typical")
                    and symptom.get("doc_id") == exam["doc_id"] and not symptom.get("associated_only")
                    and symptom.get("lab_name") == "缺血性胸痛" and symptom.get("direction") == "POS"
                    and re.match(r"^STEMI典型的缺血性胸痛为", compact(symptom.get("evidence_text") or ""))):
                yield dict(leaf_indexes=[i, j], groups=[1, 2], min_hit=2, basis="inferred",
                           reason=f"同一文献分别描述缺血性胸痛和{exam['lab_name']}。仅供早期线索复核，"
                                  "需核对时相、适用人群及完整心电图标准。")
                break


def _pair(rows):
    matches = []
    for row in rows:
        try:
            meta = json.loads(row["metadata_json"] or "{}")
        except (TypeError, ValueError):
            continue
        if not isinstance(meta, dict) or type(row["page_no"]) is not int:
            continue
        section = compact(row["section_title"] or "")
        if (meta.get("extraction_eligible") is not True or meta.get("content_type") != "text"
                or meta.get("needs_review") or not re.fullmatch(r"[\d.、]*STEMI(?:早期快速|初始)诊断", section)):
            continue
        text = compact(row["content"] or "")
        pages = meta.get("page_range") or [row["page_no"]]
        if not isinstance(pages, list) or not pages or not all(type(p) is int and p > 0 for p in pages):
            continue
        if pages not in ([row["page_no"]], [row["page_no"], row["page_no"] + 1]):
            continue
        for pattern in (BASIS, ECG):
            for hit in pattern.finditer(text):
                matches.append((section, row["chunk_index"], pages, hit))
    if len(matches) != 2:
        return
    (a, i, p, basis), (b, j, q, ecg) = matches
    if (a != b or j - i not in (0, 1) or q[0] < p[0] or q[-1] - p[0] > 1
            or basis.re != BASIS or ecg.re != ECG or (i == j and basis.end() > ecg.start())):
        return
    # This grammar is validated for this exact threshold set only. A changed
    # numeral, OCR error or newer recommendation requires a separate review.
    if ecg.groups() != ("1", "2.5", "40", "2", "1.5"):
        return
    return matches


def draft(rows, doc_id, edge_id, code):
    pair = _pair(rows)
    if not pair:
        return
    ecg = pair[1][-1]
    measurement = {
        "kind": "structured_ecg", "same_exam": True, "new_onset": True,
        "minimum_adjacent_leads": 2, "unit": "mm", "operator": ">=",
        "other_limb_or_chest_except_v2_v3": float(ecg["other"]),
        "v2_v3": {"male_age_cutoff": int(ecg["age"]), "male_below": float(ecg["young"]),
                  "male_at_or_above": float(ecg["older"]), "female": float(ecg["female"])},
    }
    terms = [("symptom", "持续性心肌缺血症状", {"kind": "persistent_ischemia"}),
             ("exam", "新出现ST段抬高（相邻导联及分层阈值）", measurement)]
    leaves = []
    for no, ((kind, name, judgment), (section, idx, pages, hit)) in enumerate(zip(terms, pair), 1):
        leaves.append(dict(item_kind=kind, lab_code="", lab_name=name, group_no=no,
                           judgment=judgment, edge_id=edge_id, source_doc_id=doc_id,
                           source_role="guideline", source_pages=pages, chunk_index=idx,
                           section=section, evidence_text=hit.group()))
    return dict(doc_id=doc_id, disease_code=code, disease_name=DISEASE, rule_type="combination",
                rule_category="suspected", logic_mode="k_of_n", tier="early", boost_score=0,
                leaves=leaves, min_hit=2, source_edge_ids=[edge_id],
                evidence_texts=[leaf["evidence_text"] for leaf in leaves],
                llm_reason="同节初诊依据与典型心电图标准组合推导，仅供审核。需确认症状持续性、同次新发改变、相邻导联及适用人群。",
                quality_flags=["rule_structured_ecg_review"], test_case={})


def guideline_drafts(db, docs=None, codes=None, edge_ids_by_doc=None):
    if (docs is not None and not docs) or (codes is not None and not codes):
        return
    with db.connect() as conn:
        sql = (
            "SELECT r.doc_id, r.id, s.dict_term_code FROM kg_relationships r "
            "JOIN kg_nodes s ON r.start_node_id=s.id "
            "WHERE s.name=? AND r.status='active' AND s.status='active' "
            "AND r.relation_type='DISEASE_HAS_CLINICAL_GUIDELINES' "
            "AND kg_supported(r.evidence_json,r.relation_type,r.doc_id,r.start_node_name,r.end_node_name,r.properties_json)"
        )
        params = [DISEASE]
        if docs is not None:
            sql += " AND r.doc_id IN (SELECT value FROM json_each(?))"
            params.append(json.dumps(list(docs)))
        anchors = {}
        for doc_id, edge, code in conn.execute(sql, params):
            if not code or (codes is not None and code not in codes):
                continue
            if edge_ids_by_doc is not None and edge not in edge_ids_by_doc.get(doc_id, ()):
                continue
            anchors.setdefault(doc_id, []).append((edge, code))
        for doc_id, valid in anchors.items():
            if len(valid) != 1:
                continue
            rows = conn.execute("SELECT * FROM chunks WHERE doc_id=? ORDER BY chunk_index", (doc_id,))
            rule = draft(rows, doc_id, *valid[0])
            if rule:
                yield rule
