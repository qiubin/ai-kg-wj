"""Conservative checks on the evidence for an executable rule, independent of model grades."""
from __future__ import annotations

import json
import re
import unicodedata

from app.services.judgment import unsafe_measure, standard_requires_context


EVIDENCE_LABELS = {
    "rule_derived_measure": "缺少 Z 值或比值专用指标及适用条件",
    "diff_negative_direction": "阴性表现不能直接作为排除目标疾病的依据",
    "diff_single_finding": "单项鉴别线索缺少独立触发依据，需补充证据",
    "rule_mixed_documents": "判定条件来自不同文档，需核对适用人群与组合依据",
    "rule_combination_unverified": "未找到明确要求这些条件同时成立的共同原句",
    "rule_complex_logic_review": "分组或命中数量需对照原文人工确认",
    "diff_separate_findings": "鉴别表现分散在不同语句，需确认每一项都能独立触发",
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


def _contains_distinct_terms(sentence: str, terms: list[str]) -> bool:
    # A single surface form must not satisfy both a short and a longer label.
    for term in sorted(terms, key=len, reverse=True):
        if not term or term not in sentence:
            return False
        sentence = sentence.replace(term, "\0", 1)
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
        terms = [_compact(leaf.get("lab_name")) for leaf in leaves]
        # The simulator tests individual findings, not an AND of all findings.
        if any(_contains_distinct_terms(s, terms) for s in _shared_sentences(leaves)):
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


def execution_flags(rule, condition=None):
    """Non-overridable checks, including previously approved rule snapshots."""
    if condition is None:
        condition = rule.get("condition") or json.loads(rule.get("condition_json") or "{}")
    leaves = condition.get("leaves") or []
    flags = []
    if any(unsafe_measure(l.get("evidence_text"), l.get("lab_name"), l.get("judgment") or {}) for l in leaves):
        flags.append("rule_derived_measure")
    if rule.get("rule_category") != "differential" and condition.get("logic_mode") != "differential":
        return flags
    decisions = [l for l in leaves if l.get("leaf_role") != "SUGGEST_TEST"]
    if not decisions:
        flags.append("diff_no_decision")
    for leaf in decisions:
        source = _compact(leaf.get("evidence_text") or rule.get("diff_summary"))
        name = leaf.get("lab_name")
        exclude = leaf.get("leaf_role") == "RULE_OUT_TARGET"
        explicit = explicit_exclusion(source, name)
        if exclude and not explicit:
            flags.append("diff_negative_direction")
        if len(decisions) == 1 and not (exclude and explicit) and not flags:
            flags.append("diff_single_finding")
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
    ids = {str(l["standard_id"]) for l in condition.get("leaves", []) if l.get("standard_id")}
    if ids:
        rows = conn.execute("SELECT * FROM basis_standards WHERE id IN (SELECT value FROM json_each(?))",
                            (json.dumps(sorted(ids)),)).fetchall()
        if len(rows) != len(ids) or any(r["status"] == "rejected" for r in rows):
            return "引用的标准已被删除或驳回"
        if any(standard_requires_context(dict(r)) for r in rows):
            return EVIDENCE_LABELS["rule_derived_measure"]
    return ""
