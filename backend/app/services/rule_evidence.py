"""Conservative checks on the evidence for an executable rule, independent of model grades."""
from __future__ import annotations

import re
import unicodedata


EVIDENCE_LABELS = {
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
