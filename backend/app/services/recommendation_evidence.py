"""Extract explicit recommendation markers with offsets, never infer a grade."""
import json
import re
import unicodedata

from app.services.clinical_support import decision_flags, in_source, plan_scope_missing

_MARKER = re.compile(
    r"[(（]\s*(?P<grade>Ⅱ\s*[aAbB]|II\s*[aAbB]|Ⅰ|Ⅲ|III|I)\s*"
    r"(?:类)?\s*[,，、]\s*(?P<level>[ABC])\s*(?:级)?\s*[)）]"
)
_GRADES = {"I":"Ⅰ", "IIA":"Ⅱa", "IIB":"Ⅱb", "III":"Ⅲ"}


def _grade(text):
    return _GRADES.get(re.sub(r"\s|类", "", unicodedata.normalize("NFKC", text)).upper())


def recommendation_markers(text):
    for m in _MARKER.finditer(text):
        yield {"recommendation_class": _grade(m["grade"]), "evidence_level": m["level"],
               "start": m.start(), "end": m.end(), "quote": m[0]}


# Only the trailing cells of an explicitly identified recommendation table
# can serve as a grade. Ordinary tabs, arbitrary columns and nearby prose cannot.
_GRADE_HEADER = re.compile(r"^(?:(?:适用人群|适用条件|人群|条件|亚组|分型)\t)?(?:推荐|建议)(?:意见|内容|项目|建议|措施)?\t推荐(?:类别|级别|等级|分类|强度)\t证据(?:水平|级别|等级|质量)$")
_GRADE_CELLS = re.compile(r"\t[ ]*(Ⅰ|Ⅱ[ ]*[aAbB]|Ⅲ|I|II[ ]*[aAbB]|III)(?:类)?[ ]*\t[ ]*([ABC])(?:级)?[ ]*$")
_REF = re.compile(r"[ 　]*(?:[\[［][0-9０-９,，、~～\-–— 　]{1,32}[\]］][ 　]*){0,3}")
_WRAP = re.compile(r"[ 　]*(?:\r?\n[ 　]*)?")


def _table_header(chunk):
    lines = chunk.get("content", "").split("\n", 2)
    if len(lines) < 3 or not lines[0].startswith("[TABLE]"):
        return ""
    header = re.sub(r"[ 　\r]", "", lines[1])
    return lines[1].strip() if _GRADE_HEADER.fullmatch(header) else ""


def _row_header(chunk, previous):
    header = _table_header(chunk)
    if header:
        return chunk, header
    # Only an untitled continuation with the same non-empty section can
    # inherit the schema. It cannot inherit any cell value from that table.
    title = str(chunk.get("table_section") or chunk.get("section_title") or "").strip()
    text = chunk.get("content", "")
    if (not previous or not title or title in {"表格", "正文"} or not text.startswith("[TABLE]\n")
            or title != (previous.get("table_section") or previous.get("section_title"))
            or previous.get("content", "").split("\n", 1)[0].strip() != "[TABLE] " + title
            or not previous.get("page_no")
            or int(chunk.get("page_no") or 0) - int(previous["page_no"]) not in (0, 1)):
        return None
    header = _table_header(previous)
    first = text.split("\n", 2)[1]
    if header and first.count("\t") == header.count("\t") and _GRADE_CELLS.search(first):
        return previous, header
    return None


def complete_grade_span(chunk, span, previous_table=None):
    """Extend an aligned quotation to a literal adjacent grade, within one chunk."""
    if span.get("status") not in {"exact", "exact_ws", "citation"}:
        return None
    text = chunk.get("content") or ""
    start, end = span["start"], span["end"]
    quote = span["quote"]
    if (not quote or text[start:end] != quote or _MARKER.search(quote)
            or len(re.sub(r"\s+", "", quote)) < 8):
        return None
    if text.startswith("[TABLE]"):
        row_start = text.rfind("\n", 0, start) + 1
        context = text[row_start:start]
        if "\n" in quote:
            return None
        row_end = text.find("\n", start)
        row_end = len(text) if row_end < 0 else row_end
        row = text[row_start:row_end].rstrip("\r")
        cells = _GRADE_CELLS.search(row)
        header = _row_header(chunk, previous_table)
        if not cells or not header or row.count("\t") != header[1].count("\t"):
            return None
        if row.count("\t") == 3:
            first = row.split("\t")[0]
            if not first.strip() or context.strip() and context.rstrip(" 　") != first + "\t":
                return None
        elif context.strip():
            return None
        # Require the whole recommendation. Do not remove an exception or a
        # second clause between the quoted item and the grade.
        start = row_start
        cell_start = start + cells.start()
        if end != start + len(row) and (end > cell_start or not _REF.fullmatch(text[end:cell_start])):
            return None
        source, label = header
        marker = dict(kind="table", start=cell_start, end=start + len(row),
                      recommendation_class=_grade(cells[1]), evidence_level=cells[2],
                      header=label, header_chunk_index=source.get("chunk_index"),
                      header_page=source.get("page_no"))
    else:
        if "\t" in quote or quote.endswith(("。", "；", ";", "！", "？", "!", "?")):
            return None
        # Never turn an excerpt starting mid-clause (e.g. after 不) into
        # a complete graded statement.
        prefix = text[max(0, start-24):start].rstrip(" 　")
        if prefix and not re.search(r"(?:^|[。！？；;\n])(?:\s*\d{1,3}[.．、])?$", prefix):
            return None
        pos = _WRAP.match(text, _REF.match(text, end).end()).end()
        hit = _MARKER.match(text, pos, pos + 24)
        if not hit or "\n" in hit[0] or "\t" in hit[0]:
            return None
        if text[hit.end():].lstrip(" 　")[:1] not in ("", "。", "；", ";", ".", "\n", "\r"):
            return None
        marker = dict(kind="inline", start=pos, end=hit.end(),
                      recommendation_class=_grade(hit["grade"]), evidence_level=hit["level"])
    stop = marker["end"]
    # An offset boundary is a physical page boundary even inside one chunk.
    offsets = chunk.get("source_page_offsets") or (chunk.get("metadata") or {}).get("source_page_offsets") or []
    if any(start < off < stop for off, _ in offsets):
        return None
    marker["quote"] = text[marker["start"]:stop]
    return {**span, "start": start, "quote": text[start:stop], "end": stop, "grade_marker": marker}


def table_quote_body(text):
    """Model may serialize two trailing cells as an inline marker."""
    markers = list(_MARKER.finditer(text))
    if len(markers) != 1 or text[markers[0].end():].strip(" 。.\n"):
        return None
    m = markers[0]
    return text[:m.start()].strip(), _grade(m["grade"]), m["level"]


def other_disease_section(chunk, offset, disease, aliases):
    """A numbered subsection that defines another disease changes the subject."""
    prefix = chunk[:offset]
    headings = list(re.finditer(r"(?m)^\s*\d+(?:\.\d+)+[ \t]+([^\n]{2,45})\n", prefix))
    if not headings:
        return False
    last = headings[-1]
    title = re.sub(r"\s+", "", last[1])
    body = re.sub(r"\s+", "", chunk[last.end():])
    if not re.match(re.escape(title) + r"(?:是|为|指|系)", body):
        return False
    return not any(term and term in title for term in (disease, *aliases))


# These checks depend on the physical source, not on an LLM verdict or score.
CONTEXT_TYPES = {
    "DISEASE_HAS_IMAGEOLOGY", "DISEASE_HAS_EXAM_BASIS", "DISEASE_HAS_LAB_BASIS",
    "DISEASE_HAS_COMPLICATION", "RECOMMEND_CHECK", "RECOMMEND_LAB_CHECK",
}


def source_context_flags(kind, start, end, props, evidence, content="", aliases=()):
    if kind not in CONTEXT_TYPES:
        return []
    quote = re.sub(r"\s+", "", str(evidence.get("quote") or props.get("evidence_text") or ""))
    if not quote:
        return []
    offset = evidence.get("start")
    if not isinstance(offset, int) or not 0 <= offset <= len(content):
        offset = max(0, content.find(str(evidence.get("quote") or "")))
    prefix = content[:offset]
    flags = []
    if kind in {"RECOMMEND_CHECK", "RECOMMEND_LAB_CHECK"}:
        label = re.sub(r"\s+", "", end or "")
        if (quote.rstrip(":：。") == label or quote.endswith(("方法:", "方法：", "结果:", "结果："))
                or re.search(r"□是□否|□有□无", quote)
                or re.search(r"能力评价表|诊疗能力[\t ]|设备配置表|报告模板|空白表单", prefix[:220])):
            flags.append("non_clinical_recommendation")
    elif kind == "DISEASE_HAS_COMPLICATION":
        headings = re.findall(r"(?m)^\s*\d+(?:\.\d+)+[ \t]+([^\n]{2,48})$", prefix)
        if re.search(r"(?:手术|术后|介入|治疗|操作)(?:相关|的)?并发症", headings[-1] if headings else ""):
            flags.append("treatment_complication_attribution")
    else:
        # A comparison may mention the focus disease *after* the finding.
        # Match its grammatical subject right after the numbered heading (using
        # match.end(), never rfind() which breaks when the body repeats the heading).
        heading_matches = list(re.finditer(r"(?m)^\s*\d+(?:\.\d+)+[ \t]+([^\n]{2,48})$", prefix))
        last_heading = heading_matches[-1] if heading_matches else None
        title = re.sub(r"\s+", "", last_heading.group(1)) if last_heading else ""
        subject = re.split(r"和|与|及|、", title)[0]
        own = {re.sub(r"\s+", "", str(term)).casefold() for term in (start, *aliases) if term}
        section_lead = (
            re.sub(r"\s+", "", content[last_heading.end():offset]) + quote
            if last_heading is not None
            else quote
        )
        subject_forms = [subject]
        if subject.endswith("因素") and len(subject) >= 4:
            subject_forms.append(subject[:-2])
        if subject.startswith("强化") and len(subject) >= 4:
            subject_forms.append(subject[2:])
        other_subj_hit = False
        if (len(subject) >= 2 and subject.casefold() not in own
                and not any(term in subject.casefold() for term in own)):
            for form in subject_forms:
                if not form:
                    continue
                if re.match(
                    r"(?:长期(?:使用|服用|应用)(?:一些|某些)?)?"
                    + re.escape(form)
                    + r"(?:[^。；;]{0,30}(?:可以|可|常|多|易)?(?:所致|导致|引起|诱发)|(?:患者|多见|中|常见|是|为|指|系))",
                    section_lead,
                ):
                    other_subj_hit = True
                    break
        if other_subj_hit:
            flags.append("other_disease_section")
        elif kind == "DISEASE_HAS_IMAGEOLOGY":
            if (re.search(r"而(?:该病|" + re.escape(start or "") + r"|[A-Z]{2,8})患者", quote)
                    and re.search(r"(?:中|患者|所致|导致).{0,100}(?:≥|≤|＞|＜|<|>)", quote.split("而")[0])):
                flags.append("image_secondary_cause")
        if kind == "DISEASE_HAS_IMAGEOLOGY":
            if (not str(props.get("condition") or "").strip()
                    and re.search(r"基因.{0,8}阳性者|家系成员|仅限于|有家族史者", quote)
                    and re.search(r"[≥≤<>＞＜]\d", quote)):
                flags.append("image_condition_missing")
    return flags


def live_context_flags(conn, kind, doc_id, start, end, raw, properties):
    """Recheck old rows without rewriting the evidence or its review history."""
    if kind not in CONTEXT_TYPES:
        return []
    try:
        evidence = json.loads(raw or "{}") if isinstance(raw, str) else raw or {}
        props = json.loads(properties or "{}") if isinstance(properties, str) else properties or {}
    except ValueError:
        return ["relation_source_missing"]
    if isinstance(evidence, list):
        evidence = {"quote": evidence[0] if evidence else ""}
    if not isinstance(evidence, dict) or not isinstance(props, dict):
        return ["relation_source_missing"]
    content = ""
    index = evidence.get("chunk_index")
    if isinstance(index, int) and doc_id:
        row = conn.execute("SELECT content FROM chunks WHERE doc_id=? AND chunk_index=?",
                           (doc_id, index)).fetchone()
        if not row:
            return ["relation_source_missing"]
        content = row[0] or ""
        if evidence.get("status") in ("exact", "exact_ws"):
            left, right = evidence.get("start"), evidence.get("end")
            if (not isinstance(left, int) or not isinstance(right, int) or not 0 <= left < right <= len(content)
                    or content[left:right] != evidence.get("quote")):
                return ["relation_source_missing"]
    return source_context_flags(kind, start, end, props, evidence, content)


SCOPE_FLAGS = {
    "non_clinical_recommendation": "报告字段、能力表或检查名称不能单独证明检查推荐",
    "image_condition_missing": "影像阈值缺少适用人群或遗传背景条件",
    "truncated_source_scope": "引句可能截掉前提、否定或例外，需核对完整原文",
    "verifier_partial": "独立复核仅支持部分陈述",
    "verifier_conflict": "独立复核发现原文矛盾",
    "verifier_unknown": "独立复核未能确认",
    "table_row_scope_unverified": "表格首列限定条件缺失或未保留",
    "diagram_branch_unverified": "流程图分支需要核对完整路径",
    "ambiguous_source_scope": "同一引句出现在不同章节或不同表格行",
    "scope_logic_mismatch": "原文与条件的且、或关系或分组不一致",
    "scope_logic_ambiguous": "同一层混用且、或，需核对分组",
    "scope_exception_mismatch": "排除条件与原文不一致",
    "scope_bound_mismatch": "阈值、单位或所属指标与原文不一致",
    "scope_interval_mismatch": "区间或时间窗与原文不一致",
    "positive_recommendation_negated": "引文否定了正向推荐",
    "recommendation_uncertain": "疗效不确定或仅提示慎用",
    "population_unverified": "适用人群缺少原文依据",
    "condition_unverified": "条件中的范围或阈值缺少依据",
    "multiple_condition_scopes": "多组适用条件需分别核对",
    "intervention_unverified": "引句未出现推荐对象或其别名",
    "multiple_grade_scopes": "同一引句含不同等级，需逐项核对",
    "multiple_claims": "该关系存在多条独立陈述",
    "polarity_conflict": "正反推荐适用范围可能重叠",
    "plan_phase_unverified": "引文未明确方案所限定的诊疗阶段",
    "plan_prevention_unverified": "引文未明确该操作或治疗属于所述预防方案",
    "recommendation_condition_missing": "引文以适用前提开头，但推荐关系未记录该条件",
    "relation_source_split": "引文跨越两处原文，请分别核对衔接与适用范围",
    "multiple_dose_scopes": "原文涉及多种剂量和不同适用条件，需核对具体剂量",
    "preoperative_evaluation_only": "原文建议术前评估，不能直接作为手术推荐",
    "drug_is_precondition": "用药是引文中的前提，需核对是否为适应证",
    "drug_is_risk_prevention": "引文描述治疗期间的风险预防，需核对适应证",
    "image_secondary_cause": "引文可能描述其他原因导致的影像表现",
    "plan_strategy_mismatch": "引文中的控制策略与方案不一致",
    "operation_as_context": "引文描述操作期间的注意事项，需核对操作推荐",
    "operation_plan_scope": "药物方案与操作推荐的归属需核对",
}


RELATION_REVIEW_FLAGS = frozenset({
    *SCOPE_FLAGS,
    "quote_not_sentence", "drug_edge_negated_in_quote", "polarity_reversed_in_quote",
    "reaction_endpoint_not_in_quote", "reaction_may_be_precondition",
    "grade_conflicts_with_quote", "relation_source_missing", "relation_source_fuzzy",
    "grade_not_in_quote", "other_disease_section", "treatment_complication_attribution",
    "contraindication_not_explicit", "image_value_not_in_quote",
    "basis_secondary_condition", "plan_population_unverified",
    "table_condition_requires_review",
})


def plan_population_unverified(rel_type, start, end, nodes, citation, properties):
    """Check the plan's subgroup on its incoming and outgoing links alike."""
    if not citation:
        return False
    if rel_type in {"DISEASE_HAS_TREATMENT_PALN", "DISEASE_HAS_TREATMENT_PLAN"}:
        plan = end
    elif rel_type.startswith(("TREATMENT_PALN_", "TREATMENT_PLAN_")):
        plan = start
    else:
        return False
    subtype = str((nodes.get(plan) or {}).get("applicableDiseaseSubtype") or "")
    if plan_scope_missing(subtype, citation):
        return True
    # Plan names sometimes contain the only explicit stratum. Treat them as
    # requirements to verify, never as source evidence.
    strata = re.findall(r"非梗阻性|梗阻性|儿童|成人|老年|终末期|妊娠期?|亚临床房颤|室率控制|节律控制", plan)
    return any(not in_source(term, citation) for term in strata)


def _scope_flags(rel_type: str, text: str, start: str, end: str) -> list[str]:
    flags = []
    if ("REGIMEN" in rel_type or rel_type.endswith("_HAS_DRUG")) and "低剂量" in text and "高剂量" in text:
        flags.append("multiple_dose_scopes")
    if (rel_type == "RECOMMEND_OPERATION" or rel_type.endswith("_HAS_OPERATION")) and end:
        if end + "前评估" in text and text.count(end) == 1:
            flags.append("preoperative_evaluation_only")
    if rel_type in {"DISEASE_HAS_INDICATED_DRUG", "TREATMENT_PALN_HAS_DRUG", "TREATMENT_PLAN_HAS_DRUG"}:
        use = re.match(r"^(?:若|如|如果|当)(?:已|正|正在)?(?:服用|使用|应用|选用)([^,，。；;]{2,30})[,，]", text)
        drug = use[1].rstrip("时者") if use else ""
        if use and drug and drug in end and re.search(r"监测|维持|检测|调整", text[use.end():]):
            flags.append("drug_is_precondition")
        if re.search(r"治疗期间[^。；;]{0,60}(?:预防|降低|减少)[^。；;]{1,16}风险", text):
            flags.append("drug_is_risk_prevention")
    if rel_type == "DISEASE_HAS_IMAGEOLOGY" and re.search(
        r"(?:药物|服用|用药|术后|手术|放疗|化疗)[^。；;]{0,85}(?:导致|所致|引起|诱发)", text
    ):
        flags.append("image_secondary_cause")
    if rel_type.startswith(("TREATMENT_PALN_HAS_", "TREATMENT_PLAN_HAS_")):
        plan = re.sub(r"\s+", "", start)
        # A relative time (e.g. before a procedure) does not establish
        # whether an intervention took place before or after admission.
        phase = re.match(r"院前|院内|入院前|入院后|出院后|术前|术后", plan)
        if phase:
            term = r"(?<![出转离])院前" if phase[0] == "院前" else phase[0]
            if not re.search(term, text):
                flags.append("plan_phase_unverified")
        if (plan.endswith("预防") and rel_type.endswith(("_HAS_OPERATION", "_HAS_TREATMENT"))
                and not re.search(r"预防|防止|防范|降低[^，。；]{1,18}风险", text)):
            flags.append("plan_prevention_unverified")
        strategy = re.search(r"(?:采用|采取|接受|选择)([\u4e00-\u9fff]{1,8}控制)策略", text)
        if strategy and "控制" in plan and strategy[1] not in plan and plan not in text:
            flags.append("plan_strategy_mismatch")
        if rel_type.endswith("_HAS_OPERATION"):
            if end and end + "时" in text and re.search(r"应避免|须避免|应注意", text):
                flags.append("operation_as_context")
            if plan.endswith(("药物治疗", "药物方案")) and not re.search(r"药物|用药|服用|联合", text):
                flags.append("operation_plan_scope")
    return flags


def relation_support_flags(rel_type, quote, start_name, end_name, properties, *, grade_marker=None, heading="", aliases=None):
    """Check local consistency only. A match cannot establish medical truth."""
    compact = re.sub(r"\s+", "", quote)
    flags = _scope_flags(rel_type, compact, start_name, end_name)
    flags.extend(decision_flags(rel_type, quote, properties, heading, end_name, aliases))
    # Keep an explicitly conditional recommendation out of unconditional
    # graph queries. Do not infer or populate a template field from prose.
    if ((properties.get("recommendation_class") or properties.get("evidence_level"))
            and not str(properties.get("condition") or "").strip()
            and re.match(r"^(?:如无|若无|若有|如有|如果没有|仅当|仅限于?|除非)[^，,。；;]{1,80}[，,]", compact)):
        flags.append("recommendation_condition_missing")
    if rel_type == "DISEASE_HAS_COMPLICATION" and re.search(
        r"(?:治疗|手术|术后|用药|介入|溶栓)(?:的|后|所致|相关|主要){0,3}(?:风险|并发症|不良反应)", compact
    ):
        flags.append("treatment_complication_attribution")
    if "CONTRAINDICATED" in rel_type and compact and not re.search(
        r"禁忌|禁用|禁止|严禁|不得|不应(?:使用|给予|采用|应用|行)|不可使用",
        re.sub(r"(?:无|没有|不存在|并非|不是)(?:明确|相关|绝对|明显)?禁忌证?", "", compact)
    ):
        flags.append("contraindication_not_explicit")
    if rel_type == "DISEASE_HAS_IMAGEOLOGY":
        quantities = re.findall(r"[≥≤<>]?\d+(?:\.\d+)?(?:%|mm|cm|mL|毫升|毫米)", end_name)
        if any(q not in compact for q in quantities):
            flags.append("image_value_not_in_quote")
    if rel_type == "DRUG_HAS_ADVERSE_REACTION" and compact:
        # Distinguish a prerequisite/contraindication from an observed reaction.
        target = re.sub(r"\s+", "", end_name)
        drug = re.sub(r"^(盐酸|硫酸)|(?:片|胶囊|注射液)$", "", re.sub(r"\s+", "", start_name))
        if not target or target not in compact or not drug or drug not in compact:
            flags.append("reaction_endpoint_not_in_quote")
        elif re.search(re.escape(target) + r"(?:等)?(?:时|者|患者|情况下)", compact):
            flags.append("reaction_may_be_precondition")
    grades = list(recommendation_markers(quote))
    if isinstance(grade_marker, dict) and grade_marker.get("kind") == "table":
        cells = _GRADE_CELLS.search(quote)
        if cells and cells[0] == grade_marker.get("quote") and quote.count("\t") == str(grade_marker.get("header") or "").count("\t"):
            grades.append({"recommendation_class": _grade(cells[1]), "evidence_level": cells[2]})
    rc = str(properties.get("recommendation_class") or "").strip()
    level = str(properties.get("evidence_level") or "").strip()
    if (rc or level) and not grades and compact:
        flags.append("grade_not_in_quote")
    if grades and (rc or level) and not any(
        (not rc or _grade(rc) == g["recommendation_class"]) and
        (not level or level.upper().removesuffix("级") == g["evidence_level"]) for g in grades
    ):
        flags.append("grade_conflicts_with_quote")
    elif len({(g["recommendation_class"], g["evidence_level"]) for g in grades}) > 1:
        flags.append("multiple_grade_scopes")
    return list(dict.fromkeys(flags))
