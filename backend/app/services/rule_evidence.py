"""Conservative checks on the evidence for an executable rule, independent of model grades."""
from __future__ import annotations

import json
import re
import unicodedata

from app.services.judgment import judge_from_quote, unsafe_measure, standard_requires_context, normalize_population_scope
from app.services.basis_standard_service import invalid_standard_ids
from app.services.explicit_diagnosis import missing_lead_scope, statement


EVIDENCE_LABELS = {
    "rule_inferred_review": "跨段推导组合，需人工核对联合依据、分组及人群后再启用",
    "rule_diagnostic_threshold_narrowed": "已达确诊阈值的独立定量标准不能与非必需症状或亚型特征拼接为早期疑似条件",
    "rule_single_threshold": "旧版自动单指标草稿，请保留单项标准并重新生成组合规则",
    "rule_subtype_only": "证据用于特定分型，不能直接反推原病",
    "rule_non_initial": "证据用于分期、疗效或预后评估，不能用于本病初诊",
    "diff_optional_finding": "原文仅描述可能伴随的表现，不能作为必选条件",
    "rule_structured_ecg_review": "仅供审核，当前执行端不能验证持续性症状、同次相邻导联及分层阈值",
    "rule_derived_measure": "指标或阈值缺少必要条件，请核对原文和适用范围",
    "rule_population_unconfirmed": "需确认模拟患者符合适用人群",
    "rule_population_mismatch": "规则适用人群与引用标准不一致，请分人群重建",
    "rule_standard_invalid": "引用标准或其来源已失效，请核对原文后重新选取",
    "rule_required_group": "说明中有必需项，当前命中数量允许跳过它，请改用分组条件",
    "rule_scope_incomplete": "标准未完整覆盖原句中的分支限定，需补齐具体所见后才能执行",
    "rule_alternatives_changed": "原句要求二选一，不能改成两项同时满足",
    "diff_reused_phrase": "多个鉴别条件复用了同一短语，需核实是否有独立证据",
    "diff_location_unverified": "原句未明确所映射的解剖部位，请核对原文",
    "diff_negative_direction": "阴性表现不能直接作为排除目标疾病的依据",
    "diff_single_finding": "单项鉴别线索缺少独立触发依据，需补充证据",
    "rule_mixed_documents": "判定条件来自不同文档，需核对适用人群与组合依据",
    "rule_combination_unverified": "未找到明确要求这些条件同时成立的共同原句",
    "rule_complex_logic_review": "分组或命中数量需对照原文人工确认",
    "diff_separate_findings": "缺少同时支持这些条件的原句，请按原文拆分并补证",
    "diff_duplicate_concept": "多个条件表达同一所见，不能重复计数",
    "diff_test_performance": "检查效能或待查问题不能作为已出现的阳性所见",
    "diff_threshold_mismatch": "阈值、比较符或单位与该指标的原文不符",
    "diff_unverified_finding": "该条件未在所引原文中找到，请核对指标及来源",
    "diff_scope_mismatch": "原句有分支、否定或附加前提，当前条件未完整保留",
    "diff_combination_review": "请核对原文是否要求各项同时满足，并确认适用人群",
    "diff_not_reproduced": "本轮未复现原鉴别条件，需重新选取证据",
    "diff_no_decision": "只有补查建议，缺少支持或排除依据",
}
_BOUNDARY = re.compile(r"[。！？!?；;]|(?<!\d)\.(?!\d)")
_AMBIGUOUS = re.compile(r"或|任一|任意|之一|至少|任取|不必|无需|不需|不应|不能|无须|不须|并不|不要求|非必须|未必|不一定|并非|非必需|不必须|不同时|不应当|不宜|不推荐|若|如果|仅限|仅适用|对于|除非|排除|除外|例如|比如")
_REQUIRED = re.compile(r"(?:必须|应当|需要|须|需)(?:同时|全部)(?:具备|出现|符合|满足|达到)|同时(?:具备|符合|满足|达到)(?:以下|下列)?(?:全部|所有|各项)")


def _compact(text: object) -> str:
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", str(text or "")))


def _shared_sentences(leaves: list[dict]) -> set[str]:
    common = None
    for leaf in leaves:
        sentences = set(_BOUNDARY.split(_compact(leaf.get("evidence_text"))))
        common = sentences if common is None else common & sentences
        if not common:
            return set()
    return common or set()


def differential_terms(leaf: dict) -> tuple[str, ...]:
    return tuple(dict.fromkeys(_compact(leaf.get(k)).casefold()
                               for k in ("lab_name", "source_phrase") if _compact(leaf.get(k))))


def differential_sentence(leaves: list[dict]) -> str:
    """A shared quote must contain distinct spans for the decision items."""
    terms = [differential_terms(leaf) for leaf in leaves]
    return next((part for s in sorted(_shared_sentences(leaves))
                 for part in differential_clauses(s)
                 if _contains_distinct_terms(part.casefold(), terms)), "")


def differential_clauses(text: str) -> list[str]:
    return re.split(r"[。！？；;]|[,，](?:此外|另外|然而|相反|但(?:是)?|而)", text)


def differential_measure(leaf: dict) -> dict | None:
    """Parse only the clause containing the item, never a neighbouring measurement."""
    terms = differential_terms(leaf)
    for clause in re.split(r"[,;。！？、]|以及|及|和|与", _compact(leaf.get("evidence_text"))):
        if not any(t in clause.casefold() for t in terms):
            continue
        if not re.search(r"(?:[<>]=?|[≤≥]|(?:大于|小于|高于|低于|超过|不超过|不低于))\d", clause):
            continue
        return judge_from_quote(clause, "POS", item_name=leaf.get("lab_name") or "",
                                item_kind=leaf.get("item_kind") or "exam", aliases=terms)
    return None


def non_initial_evidence(quote: object) -> bool:
    """Check the cited finding itself, even if the section is just 正文."""
    return bool(re.search(
        r"进展至.{0,16}终末期|终末期.{0,45}(?:诊断标准|表现为|移植指征)|"
        r"(?:溶栓|再灌注)(?:治疗)?成功的(?:标志|标准)|峰值提前至|"
        r"(?:术后|治疗后).{0,12}(?:疗效判定|疗效评价)|(?:预测|评估).{0,8}(?:死亡率|死亡风险|预后)",
        _compact(quote),
    ))


def subtype_only(quote: object, disease: str) -> bool:
    """Keep a threshold for a named subtype out of its parent disease."""
    target = _compact(disease)
    if not target:
        return False
    text = _compact(quote)
    return bool(re.search(
        r"(?:判断为|诊断为|确诊为|判定为)[\u4e00-\u9fffA-Za-z0-9]{1,12}(?:型|性)"
        + re.escape(target) + r"(?:$|[;,。(\[])", text,
    ))


def differential_finding_issue(leaf: dict) -> str:
    """Shared by drafting and release, including saved rules from older models."""
    source = _compact(leaf.get("evidence_text"))
    judgment = leaf.get("judgment") or {}
    terms = differential_terms(leaf)
    if leaf.get("leaf_role") == "SUPPORT_TARGET" and re.search(
        r"[阴阳]性预测值|灵敏度|敏感度|特异度|是否存在|能否检出", source
    ):
        return "diff_test_performance"
    if (not source and leaf.get("edge_id")) or (source and terms and not any(t in source.casefold() for t in terms)):
        return "diff_unverified_finding"
    if leaf.get("leaf_role") == "SUPPORT_TARGET":
        name = _compact(leaf.get("lab_name")).casefold()
        phrase = _compact(leaf.get("source_phrase")).casefold()
        # A source phrase can pass lexical matching and still lose laterality.
        local = phrase or name
        for side in ("心室", "心房"):
            if "双" + side in local and any(k + side in name for k in ("左", "右")):
                return "diff_location_unverified"
            if any(a + side in local and b + side in name for a, b in (("左", "右"), ("右", "左"))):
                return "diff_location_unverified"
        if local and (re.search(r"可(?:合并|伴有?)|部分患者可", local)
                      or re.search(r"(?:可合并|可伴有?|部分患者可(?:闻及|出现|见)?)"
                                   r"[^,;。]{0,10}" + re.escape(local), source.casefold())):
            return "diff_optional_finding"
        if (re.search(r"伴(?:有)?[^,;。]{2,20}(?:多提示|则倾向|时提示|时支持)", phrase)
                and "伴" not in name):
            return "diff_scope_mismatch"
        if judgment.get("direction") == "POS" and name and re.search(
            r"(?:未见|无明显|不伴有?|未发现|未出现|不出现)(?:明显的?)?" + re.escape(name), source.casefold()
        ):
            return "diff_scope_mismatch"
    parsed = differential_measure(leaf)
    if judgment.get("kind") == "absolute" or (parsed and parsed.get("kind") == "absolute"):
        if not parsed or any(parsed.get(k) != judgment.get(k) for k in ("operator", "value", "unit")):
            return "diff_threshold_mismatch"
    return ""


def _contains_distinct_terms(sentence: str, terms: list[str] | list[tuple[str, ...]]) -> bool:
    # A single surface form must not satisfy both a short and a longer label.
    norm_groups: list[tuple[str, ...]] = []
    for item in terms:
        if isinstance(item, tuple):
            opts = tuple(dict.fromkeys(t for t in item if t))
        else:
            opts = (item,) if item else ()
        if not opts:
            return False
        norm_groups.append(opts)
    for opts in sorted(norm_groups, key=lambda g: max(len(x) for x in g), reverse=True):
        hit = next((t for t in sorted(opts, key=len, reverse=True) if t in sentence), None)
        if hit is None:
            return False
        sentence = sentence.replace(hit, "\0", 1)
    return True


def _explicit_list(text: str, leaves: list[dict]) -> bool:
    """Only accept a complete simple list. Never silently drop a prerequisite."""
    parts = re.split(r"[,、]|以及|并且|和|且|与|及", text.lstrip(":"))
    if len(parts) != len(leaves):
        return False
    suffix = {"HIGH": ("升高", "增高", "偏高"), "LOW": ("降低", "减低", "偏低"),
              "POS": ("阳性", ""), "NEG": ("阴性",)}
    remaining = list(parts)
    for leaf in leaves:
        name = _compact(leaf.get("lab_name"))
        judgment = leaf.get("judgment") or {}
        if not name or not isinstance(judgment, dict):
            return False
        if judgment.get("kind") == "direction":
            options = suffix.get(judgment.get("direction"), ())
        elif judgment.get("kind") == "percentile":
            percentile = str(judgment.get("percentile") or "")
            if not percentile.isdigit() or len(percentile) > 2 or int(percentile) < 1:
                return False
            options = (f"高于参考上限第{percentile}百分位", f">参考上限第{percentile}百分位")
        else:
            return False
        match = next((name + tail for tail in options if name + tail in remaining), None)
        if match is None:
            return False
        remaining.remove(match)
    return not remaining


def rule_evidence_flag(condition: dict, category: str) -> str:
    """A missing proof holds a draft for review. It does not discard the leaves."""
    differential = category == "differential" or condition.get("logic_mode") == "differential"
    leaves = [leaf for leaf in condition.get("leaves") or [] if isinstance(leaf, dict)
              and (not differential or leaf.get("leaf_role") != "SUGGEST_TEST")]
    if not leaves and differential:
        return "diff_no_decision"
    if len(leaves) < 2:
        return ""
    docs = {str(leaf["source_doc_id"]) for leaf in leaves if leaf.get("source_doc_id") is not None}
    if len(docs) > 1:
        return "rule_mixed_documents"
    if differential:
        if differential_sentence(leaves):
            return ""
        return "diff_separate_findings"
    if condition.get("logic_mode") == "all_groups" or str(condition.get("min_hit")) != str(len(leaves)):
        return "rule_complex_logic_review"
    for sentence in _shared_sentences(leaves):
        marker = _REQUIRED.search(sentence)
        if not marker or _AMBIGUOUS.search(sentence):
            continue
        if _explicit_list(sentence[marker.end():], leaves):
            return ""
    return "rule_combination_unverified"


def explicit_exclusion(text, name):
    """Only a local exclusion statement can authorize a rule-out leaf."""
    term = _compact(name)
    if not term:
        return False
    for sentence in _BOUNDARY.split(_compact(text)):
        if term not in sentence or re.search(r"不能|不可|不应|不宜|难以|未能|不足以|无法|尚不能|需排除|待排除", sentence):
            continue
        if re.search(re.escape(term) + r"[^,。;]{0,12},?(?:可|可以|能|有助于|可辅助|可协助|支持)(?:排除|除外)", sentence):
            return True
    return False


def standard_link_flags(rule, condition, standards, invalid):
    """Compare saved leaves to current standards, even for locked legacy rules."""
    declared = normalize_population_scope(rule.get("population_scope") or condition.get("population_scope"))
    scopes = {declared, normalize_population_scope(condition.get("population_scope"))}
    flags = []
    for leaf in condition.get("leaves") or []:
        scopes.add(normalize_population_scope(leaf.get("population_scope")))
        sid = leaf.get("standard_id")
        if not sid:
            continue
        std = standards.get(sid)
        if std is None:
            flags.append("rule_standard_invalid")
            continue
        scopes.add(normalize_population_scope(std["population_scope"]))
        if standard_requires_context(dict(std)):
            flags.append("rule_scope_incomplete" if missing_lead_scope(std["evidence_text"], std["item_name"])
                         else "rule_standard_invalid")
        if (sid in invalid or std["status"] == "rejected"
                or (leaf.get("edge_id") and leaf["edge_id"] != std["edge_id"])
                or (leaf.get("source_doc_id") and leaf["source_doc_id"] != std["doc_id"])
                or (rule.get("disease_code") and rule["disease_code"] != std["disease_code"])
                or (leaf.get("lab_code") and leaf["lab_code"] != std["item_code"])
                or (leaf.get("item_kind") and leaf["item_kind"] != std["item_kind"])
                or (leaf.get("judgment") and leaf["judgment"] != json.loads(std["judgment_json"]))):
            flags.append("rule_standard_invalid")
    if scopes - {"", declared}:
        flags.insert(0, "rule_population_mismatch")
    return list(dict.fromkeys(flags))


def live_link_flags(conn, rule, condition):
    ids = {l["standard_id"] for l in condition.get("leaves", []) if l.get("standard_id")}
    standards = {}
    if ids:
        standards = {r["id"]: r for r in conn.execute(
            "SELECT * FROM basis_standards WHERE id IN (SELECT value FROM json_each(?))",
            (json.dumps(sorted(ids)),)
        )}
    return standard_link_flags(rule, condition, standards, invalid_standard_ids(conn, ids))


def execution_flags(rule, condition=None):
    """Non-overridable checks, including previously approved rule snapshots."""
    if condition is None:
        condition = rule.get("condition") or json.loads(rule.get("condition_json") or "{}")
    leaves = condition.get("leaves") or []
    flags = []
    if any((leaf.get("judgment") or {}).get("kind") in ("structured_ecg", "persistent_ischemia")
           or leaf.get("source_role") == "guideline" for leaf in leaves):
        flags.append("rule_structured_ecg_review")
    if any(unsafe_measure(l.get("evidence_text"), l.get("lab_name"), l.get("judgment") or {}) for l in leaves):
        flags.append("rule_derived_measure")
    if rule.get("rule_category") != "differential" and condition.get("logic_mode") != "differential":
        if len(leaves) == 1 and "指南原文明确给出单条件定量判定标准" in str(rule.get("llm_reason") or ""):
            flags.append("rule_single_threshold")
        if any(subtype_only(l.get("evidence_text"), rule.get("disease_name")) for l in leaves):
            flags.append("rule_subtype_only")
        if any(non_initial_evidence(l.get("evidence_text")) for l in leaves):
            flags.append("rule_non_initial")
        if (
            len(leaves) >= 2
            and (
                condition.get("logic_mode") == "all_groups"
                or int(condition.get("min_hit") or rule.get("min_hit") or len(leaves)) >= 2
            )
            and not _shared_sentences(leaves)
            and (condition.get("basis") == "inferred" or any(l.get("item_kind") == "symptom" for l in leaves))
            and any(
                (l.get("judgment") or {}).get("kind") == "absolute"
                and re.search(r"可确诊|即可确诊|即可诊断|临床诊断标准为", _compact(l.get("evidence_text")))
                for l in leaves
            )
        ):
            flags.append("rule_diagnostic_threshold_narrowed")
        if condition.get("basis") == "inferred":
            groups = {leaf.get("group_no") for leaf in leaves}
            required = len(groups) if condition.get("logic_mode") == "all_groups" else len(leaves)
            if required < 2 or int(condition.get("min_hit") or 0) != required:
                flags.append("rule_required_group")
        if any(missing_lead_scope(l.get("evidence_text"), l.get("lab_name")) for l in leaves):
            flags.append("rule_scope_incomplete")
        if len(leaves) == 2 and all(l.get("item_kind") == "exam" for l in leaves):
            quotes = {_compact(l.get("evidence_text")) for l in leaves}
            parsed = statement(next(iter(quotes))) if len(quotes) == 1 else None
            if parsed and parsed.operator == "or":
                if condition.get("logic_mode") != "k_of_n" or condition.get("min_hit") != 1:
                    flags.append("rule_alternatives_changed")
                if ("rule_scope_incomplete" not in flags
                        and {_compact(l.get("lab_name")) for l in leaves} != {parsed.left, parsed.right}):
                    flags.append("rule_scope_incomplete")
        # "A 联合 B 或 C" cannot be represented by an arbitrary 2-of-3 count.
        reason = _compact(rule.get("llm_reason"))
        if (condition.get("logic_mode", "k_of_n") == "k_of_n"
                and 1 < int(condition.get("min_hit") or rule.get("min_hit") or 1) < len(leaves)
                and re.search(r"(?:联合|合并|同时具备|同时满足).{1,80}或", reason)
                and not re.search(r"任意|任选|任[一二两三四]|至少.{0,3}项", reason)):
            flags.append("rule_required_group")
        return flags
    decisions = [l for l in leaves if l.get("leaf_role") != "SUGGEST_TEST"]
    stored = rule.get("quality_flags") or rule.get("_stored_flags") or []
    if isinstance(stored, str):
        stored = json.loads(stored)
    if isinstance(stored, list) and "diff_not_reproduced" in stored:
        flags.append("diff_not_reproduced")
    if not decisions:
        flags.append("diff_no_decision")
    phrases = set()
    concepts = set()
    for leaf in decisions:
        phrase = _compact(leaf.get("source_phrase"))
        if phrase and phrase in phrases:
            flags.append("diff_reused_phrase")
        if phrase:
            phrases.add(phrase)
        concept = _compact(leaf.get("lab_name")).casefold()
        if concept in {"心电图低电压", "肢体导联低电压"}:
            concept = "low_voltage"
        if concept and concept in concepts:
            flags.append("diff_duplicate_concept")
        if concept:
            concepts.add(concept)
        if leaf.get("lab_name") == "左心室增大" and phrase in {"心腔扩大", "心腔扩张", "心脏增大"}:
            flags.append("diff_location_unverified")
        source = _compact(leaf.get("evidence_text") or rule.get("diff_summary"))
        name = leaf.get("lab_name")
        exclude = leaf.get("leaf_role") == "RULE_OUT_TARGET"
        explicit = explicit_exclusion(source, name)
        if exclude and not explicit:
            flags.append("diff_negative_direction")
        if len(decisions) == 1 and not (exclude and explicit) and not flags:
            flags.append("diff_single_finding")
        issue = differential_finding_issue(leaf)
        # A single support is already blocked. Optionality is a combination error.
        if issue and not (issue == "diff_optional_finding" and len(decisions) == 1):
            flags.append(issue)
    # An attached graph quote is not interchangeable with an unrelated sentence
    # elsewhere in the same document. Keep legacy free-form manual rules separate.
    support = [l for l in decisions if l.get("leaf_role") != "RULE_OUT_TARGET"]
    if len(support) > 1 and any(l.get("edge_id") for l in support):
        sentence = differential_sentence(support)
        docs = {l["source_doc_id"] for l in support if l.get("source_doc_id")}
        if not sentence or len(docs) > 1:
            flags.append("diff_separate_findings")
        elif any(re.search(r"或(?:者)?|二选一|任选", _compact(l.get("source_phrase")))
                 and "或" not in _compact(l.get("lab_name")) for l in support
                 if _compact(l.get("lab_name")) in _compact(l.get("source_phrase"))):
            flags.append("diff_scope_mismatch")
        elif any(re.search(re.escape(a) + r"(?:或(?:者)?|和\(或\))" + re.escape(b), sentence.casefold())
                 for left in support for right in support if left is not right
                 for a in differential_terms(left) for b in differential_terms(right)):
            flags.append("diff_scope_mismatch")
    return list(dict.fromkeys(flags))


def activation_error(conn, rule, condition):
    flags = execution_flags(rule, condition)
    if flags:
        return EVIDENCE_LABELS[flags[0]]
    edges = {str(l["edge_id"]) for l in condition.get("leaves", []) if l.get("edge_id")}
    if edges:
        count = conn.execute(
            "SELECT COUNT(*) FROM kg_relationships WHERE id IN (SELECT value FROM json_each(?)) "
            "AND status='active' AND kg_supported(evidence_json,relation_type,doc_id,start_node_name,"
            "end_node_name,properties_json)", (json.dumps(sorted(edges)),)
        ).fetchone()[0]
        if count != len(edges):
            return "上游依据边缺失或未通过证据检查"
    risks = live_link_flags(conn, rule, condition)
    return EVIDENCE_LABELS[risks[0]] if risks else ""
