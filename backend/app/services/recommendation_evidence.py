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


_SUBSECTION_HEADING_RE = re.compile(
    r"(?m)^\s*(?:"
    r"\d+(?:\.\d+)+[ \t]+"
    r"|\d+[.．、][ \t]*"
    r"|[（(][一二三四五六七八九十\d]+[）)][ \t]*"
    r"|[一二三四五六七八九十]+、[ \t]*"
    r")([^\n]{2,48})$"
)
_SECTION_TITLE_PREFIX_RE = re.compile(
    r"^\s*(?:"
    r"\d+(?:\.\d+)*[.．、]?[ \t]*"
    r"|[（(][一二三四五六七八九十\d]+[）)][ \t]*"
    r"|[一二三四五六七八九十]+、[ \t]*"
    r")"
)
_DIFF_SECTION_RE = re.compile(
    r"(?:鉴别诊断|鉴别要点|需鉴别的疾病|需要鉴别的疾病|鉴别疾病|拟表型|differential\s+diagnosis)",
    re.IGNORECASE,
)
_STANDARD_SECTION_RE = re.compile(
    r"^(?:摘要|前言|引言|概述|定义|总论|背景|结论|更新要点|推荐意见|参考文献|致谢|附件\d*|"
    r"流行病学|病因|发病机制|病理|病理生理|分型|分类|临床分型|临床表现|症状|体征|并发症|"
    r"诊断|诊断标准|诊断流程|辅助检查|检查|检验|实验室检查|基因检测|遗传学检测|遗传筛查|筛查|家系筛查|"
    r"心电图|动态心电图|超声|超声心动图|经胸超声心动图|心脏磁共振|心脏磁共振成像|影像学|影像学检查|"
    r"核医学|核素|冠状动脉造影|有创检查|功能检查|运动负荷试验|心肌活检|"
    r"治疗|治疗原则|药物治疗|介入治疗|手术治疗|外科治疗|器械治疗|非药物治疗|终末期治疗|"
    r"风险评估|危险分层|风险分层|预后|预防|随访|术后随访|管理|长期管理|康复|生活管理|运动康复|运动处方|饮食|心理|妊娠|多学科|护理|监测)$"
)
_DIFF_BODY_CUE_RE = re.compile(
    r"(?:需与.{0,16}鉴别|应与.{0,16}鉴别|与.{0,16}相?鉴别|区别于|不同于|可模拟|拟表型|"
    r"停止(?:训练|运动)后.{0,12}(?:减轻|消退|逆转|恢复)|停药后.{0,12}(?:减轻|消退|逆转|恢复))"
)
_SUBJECT_SUFFIX_RE = re.compile(r"(?:因素|相关|诱发|所致|引起)$")
_SUBJECT_PREFIX_RE = re.compile(r"^(?:强化|长期|反复|过度|继发性|原发性|药物性|生理性|特发性|先天性|获得性)")


def _extract_heading_title(raw_title: str) -> str:
    return re.sub(r"\s+", "", _SECTION_TITLE_PREFIX_RE.sub("", str(raw_title or "").strip()))


def _is_other_disease_context(
    content: str,
    offset: int,
    quote: str,
    disease: str,
    aliases=(),
    section_title: str = "",
) -> bool:
    """Detect when a finding is extracted from a differential/other-disease subsection."""
    prefix = content[:offset] if content else ""
    heading_matches = list(_SUBSECTION_HEADING_RE.finditer(prefix))
    last_heading = heading_matches[-1] if heading_matches else None
    raw_heading = last_heading.group(1) if last_heading else ""
    sec_title = str(section_title or "").strip()

    own = {re.sub(r"\s+", "", str(term)).casefold() for term in (disease, *(aliases or ())) if term}
    compact_quote = re.sub(r"\s+", "", str(quote or ""))

    # 1) Explicit differential section title (covers split chunks whose heading is only in section_title)
    if sec_title and _DIFF_SECTION_RE.search(sec_title) and not last_heading:
        if not any(term and term in compact_quote.casefold() for term in own):
            return True

    title = _extract_heading_title(raw_heading or sec_title)
    if not title or _STANDARD_SECTION_RE.match(title) or _DIFF_SECTION_RE.search(title):
        return False

    subject = re.split(r"和|与|及|、", title)[0]
    if len(subject) < 2:
        return False
    subj_low = subject.casefold()
    if subj_low in own or any(term in subj_low for term in own):
        return False

    if last_heading is not None:
        tail = content[last_heading.end():offset] if compact_quote else content[last_heading.end():]
        section_lead = re.sub(r"\s+", "", tail) + compact_quote
    else:
        tail = prefix if compact_quote else content
        section_lead = re.sub(r"\s+", "", tail) + compact_quote
    if not section_lead:
        return False

    subject_forms: list[str] = [subject]
    stripped_suf = _SUBJECT_SUFFIX_RE.sub("", subject)
    if stripped_suf and len(stripped_suf) >= 2 and stripped_suf not in subject_forms:
        subject_forms.append(stripped_suf)
    stripped_pre = _SUBJECT_PREFIX_RE.sub("", subject)
    if stripped_pre and len(stripped_pre) >= 2 and stripped_pre not in subject_forms:
        subject_forms.append(stripped_pre)
    if subject.endswith(("病", "症")) and len(subject) >= 3:
        stem = subject[:-1]
        if stem not in subject_forms:
            subject_forms.append(stem)

    for form in subject_forms:
        if re.match(
            r"(?:长期|反复|过度)?(?:使用|服用|应用|进行)?(?:一些|某些)?"
            + re.escape(form)
            + r"(?:[^。；;]{0,30}(?:可以|可|常|多|易)?(?:所致|导致|引起|诱发|可致)|(?:患者|人群|多见|常见|多有|常有|多表现|主要表现|临床表现|中|是|为|指|系))",
            section_lead,
        ):
            return True

    # Non-standard subsection heading + explicit differential/reversibility cue in the same section
    if _DIFF_BODY_CUE_RE.search(section_lead[:240]) and not any(
        term and re.match(r"^(?:对|在)?" + re.escape(term), compact_quote.casefold()) for term in own
    ):
        return True
    return False


def other_disease_section(chunk, offset, disease, aliases, section_title=""):
    """A numbered subsection that defines another disease changes the subject."""
    return _is_other_disease_context(chunk or "", offset, "", disease, aliases, section_title=section_title)


# These checks depend on the physical source, not on an LLM verdict or score.
CONTEXT_TYPES = {
    "DISEASE_HAS_IMAGEOLOGY", "DISEASE_HAS_EXAM_BASIS", "DISEASE_HAS_LAB_BASIS",
    "DISEASE_HAS_COMPLICATION", "RECOMMEND_CHECK", "RECOMMEND_LAB_CHECK", "HAS_SYMPTOM",
}


# 切片可能从上一段末尾开始，没有“鉴别诊断”标题。只看引句开头的明确主语，
# 不因同一切片后文提到了当前病种就把鉴别对象的表现转给主病。
_FINDING_SUBJECT = re.compile(
    r"^(?:但|而|对于)?(?P<subject>[\u4e00-\u9fffA-Za-z0-9]{2,22}?(?:炎|病|综合征|栓塞|夹层|心肌梗死|气胸))"
    r"(?:患者|患儿|(?:可|常|多|主要|可以)?表现为|的诊断标准)"
)


def _finding_scope_issue(quote, disease, aliases):
    if not disease:
        return False  # 实体清洗阶段尚未绑定主病，待关系构建时再检查归属。
    match = _FINDING_SUBJECT.match(quote)
    if not match:
        return False
    subject = match["subject"].casefold()
    names = {re.sub(r"\s+", "", str(s)).casefold() for s in (disease, *aliases) if s}
    return subject not in names and not any(subject.endswith(s) for s in names if s)


def _stemi_finding_flags(kind, disease, finding, quote, prefix):
    if not re.search(r"ST段抬高型心肌梗死|^STEMI$", disease or "", re.I) or "非ST" in disease:
        return []
    def norm(s):
        return "".join(unicodedata.normalize("NFKC", s).split())

    text, label = norm(quote), norm(finding or "")
    # A subtype heading does not change the subject of a definition in its body.
    sentence = re.split(r"[。！？]", norm(prefix[-350:]))[-1] + text
    if re.search(r"(?<!型)心肌梗死(?:是指|定义为)|(?<![A-Za-z])AMI是指|有助于心肌梗死的诊断", sentence):
        return ["general_mi_definition"]
    if kind == "DISEASE_HAS_EXAM_BASIS":
        if "弓背向上" in label and "弓背向上" not in text:
            return ["ecg_morphology_missing"]
        if "ST段抬高" in label and "相邻" in sentence and re.search(r"≥[0-9.]+m[mV]", sentence):
            return ["ecg_lead_scope"]
        for token in ("病理性Q波", "R波", "Q波"):
            if token in label and token in sentence and re.search(
                r"伴或不伴[^。，；;]*" + token + "|" + token + r"[^。，；;]*非必需", sentence
            ):
                return ["optional_ecg_finding"]
    return []


def source_context_flags(kind, start, end, props, evidence, content="", aliases=(), section_title=""):
    if kind not in CONTEXT_TYPES:
        return []
    quote = re.sub(r"\s+", "", str(evidence.get("quote") or props.get("evidence_text") or ""))
    if not quote:
        return []
    offset = evidence.get("start")
    if not isinstance(offset, int) or not 0 <= offset <= len(content):
        offset = max(0, content.find(str(evidence.get("quote") or "")))
    prefix = content[:offset]
    sec_title = str(section_title or evidence.get("section_title") or "").strip()
    flags = []
    if kind in {"HAS_SYMPTOM", "DISEASE_HAS_EXAM_BASIS", "DISEASE_HAS_LAB_BASIS"}:
        if _finding_scope_issue(quote, start, aliases or ()):
            return ["other_disease_section"]
        if kind == "HAS_SYMPTOM" and re.search(r"(?:观察|询问|评估|检查)[^。；;]{0,25}有无", quote):
            return ["symptom_checklist"]
        if kind in {"DISEASE_HAS_EXAM_BASIS", "DISEASE_HAS_LAB_BASIS"}:
            issues = _stemi_finding_flags(kind, start, end, quote, prefix)
            if issues:
                return issues
            # “敏感性高于其他指标”不是检测值偏高。只拦截没有独立判定信息的性能描述。
            if (re.search(r"特异[性度]|敏感[性度]|灵敏度", quote)
                    and not re.search(r"阳性|升高|增高|降低|下降|超过|高于(?:正常|参考)|[≥≤><]|诊断标准为", quote)):
                return ["test_performance_only"]
            if re.search(r"^.{2,22}(?:破裂|穿孔)引起.{1,30}时.{0,30}临床表现为", quote):
                return ["complication_finding"]
        if kind == "DISEASE_HAS_EXAM_BASIS" and str(props.get("polarity") or "").upper() == "POS":
            label = re.sub(r"\s+", "", end or "")
            if label and re.search(r"(?:不出现|未见|未发现|不存在)[^。；;，,]{0,48}" + re.escape(label), quote):
                return ["positive_exam_negated"]
    if kind in {"RECOMMEND_CHECK", "RECOMMEND_LAB_CHECK"}:
        label = re.sub(r"\s+", "", end or "")
        # Only inspect negation within the relevant action, not unrelated advice.
        for sentence in re.split(r"[。；;！？]", quote):
            if not label or label not in sentence:
                continue
            for clause in re.split(r"[，,]", sentence):
                if not re.search(r"不推荐|不建议|不应(?:进行|行|采用)|不作为推荐", clause):
                    continue
                stem = re.sub(r"(?:负荷试验|激发试验|检测|检查)$", "", label)
                if label in clause or (len(stem) >= 2 and stem in clause):
                    flags.append("positive_recommendation_negated")
            action = re.search(r"(?:应|建议|推荐|需要)(?:进一步)?(?:进行|行|做|采用)", sentence)
            if (action and label + "异常" in sentence[:action.start()]
                    and label not in sentence[action.end():]):
                flags.append("check_is_premise")
        if (quote.rstrip(":：。") == label or quote.endswith(("方法:", "方法：", "结果:", "结果："))
                or re.search(r"□是□否|□有□无", quote)
                or re.search(r"能力评价表|诊疗能力[\t ]|设备配置表|报告模板|空白表单", prefix[:220])):
            flags.append("non_clinical_recommendation")
    elif kind == "HAS_SYMPTOM":
        if (str(props.get("condition") or "").strip() in ("", "通用")
                and re.search(r"(?:吸入|注射|服用|给药|用药|负荷试验)[^。；;]{0,30}后[^。；;]{0,45}出现", quote)):
            flags.append("provoked_symptom")
    elif kind == "DISEASE_HAS_COMPLICATION":
        headings = _SUBSECTION_HEADING_RE.findall(prefix)
        heading_text = headings[-1] if headings else sec_title
        if re.search(r"(?:手术|术后|介入|治疗|操作)(?:相关|的)?并发症", heading_text):
            flags.append("treatment_complication_attribution")
    else:
        if _is_other_disease_context(content, offset, quote, start, aliases=aliases, section_title=sec_title):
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
    section_title = str(evidence.get("section_title") or "").strip()
    index = evidence.get("chunk_index")
    if isinstance(index, int) and doc_id:
        try:
            row = conn.execute("SELECT content, section_title FROM chunks WHERE doc_id=? AND chunk_index=?",
                               (doc_id, index)).fetchone()
        except Exception:
            row = conn.execute("SELECT content FROM chunks WHERE doc_id=? AND chunk_index=?",
                               (doc_id, index)).fetchone()
        if not row:
            return ["relation_source_missing"]
        content = row[0] or ""
        if len(row) > 1 and row[1]:
            section_title = str(row[1]).strip()
        if evidence.get("status") in ("exact", "exact_ws"):
            left, right = evidence.get("start"), evidence.get("end")
            if (not isinstance(left, int) or not isinstance(right, int) or not 0 <= left < right <= len(content)
                    or content[left:right] != evidence.get("quote")):
                return ["relation_source_missing"]
    return source_context_flags(kind, start, end, props, evidence, content, section_title=section_title)


SCOPE_FLAGS = {
    "general_mi_definition": "通用心梗定义未指明当前分型，需复核依据归属",
    "optional_ecg_finding": "原文说明该表现可缺如，不能作为独立触发条件",
    "ecg_morphology_missing": "原文未明确支持映射后的心电图形态",
    "ecg_lead_scope": "需保留相邻导联及分层阈值，不能按单项阳性执行",
    "test_performance_only": "引文描述检测性能，未给出本项判定依据",
    "complication_finding": "引文描述并发情形，需核实能否用于主病判断",
    "symptom_checklist": "原文要求核对有无该表现，需核实症状归属",
    "positive_exam_negated": "引句否定了检查所见，不能直接作为阳性依据",
    "check_is_premise": "检查异常是前提，未确认其为推荐对象",
    "provoked_symptom": "症状发生在干预或试验后，需核对疾病归属",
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
    "hcm_claim_review": "指南补抽的 HCM 规则条件，需逐句复核",
    "provocation_emergency_isolated": "检查操作中的急救复苏处置，与疾病常规长期治疗隔离",
}


RELATION_REVIEW_FLAGS = frozenset({
    *SCOPE_FLAGS,
    "quote_not_sentence", "drug_edge_negated_in_quote", "polarity_reversed_in_quote",
    "reaction_endpoint_not_in_quote", "reaction_may_be_precondition",
    "grade_conflicts_with_quote", "relation_source_missing", "relation_source_fuzzy",
    "grade_not_in_quote", "other_disease_section", "treatment_complication_attribution",
    "contraindication_not_explicit", "image_value_not_in_quote",
    "basis_secondary_condition", "plan_population_unverified",
    "table_condition_requires_review", "diff_endpoint_no_code",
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
