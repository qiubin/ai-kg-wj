"""Conservative reading shortlist. Never changes approvals or publication status."""
from __future__ import annotations

import re
import unicodedata

from app.services.recommendation_evidence import relation_support_flags


REQUIRED_CODED_LABELS = frozenset({"Disease", "LabBasis", "ExamBasis"})
_SPACES = re.compile(r"\s+")


def _literal(value: object) -> str:
    # Preserve comparators, decimal points, polarity and case-sensitive units.
    return _SPACES.sub("", unicodedata.normalize("NFKC", str(value))).strip("。；;，,")


def _contains(text: str, value: str) -> bool:
    if not value or value not in text:
        return False
    # A short threshold such as 5 mg is not evidence for or from 15 mg.
    left = r"(?<![0-9.])" if value[0].isdigit() else ""
    right = r"(?![0-9]|\.[0-9])" if value[-1].isdigit() else ""
    if left or right:
        return bool(re.search(left + re.escape(value) + right, text))
    return True


def _mentioned(node: dict, aliases: object, text: str) -> bool:
    names = [node.get("name")]
    if isinstance(aliases, list):
        names.extend(aliases)
    for name in names:
        if not isinstance(name, str):
            continue
        term = _literal(name)
        if not _contains(text, term):
            continue
        if term.isascii() and term.isalnum():
            if not re.search(r"(?<![A-Za-z0-9])" + re.escape(term) + r"(?![A-Za-z0-9])", text):
                continue
        return True
    return False


def screen_relation(
    relation: dict, start: dict | None, end: dict | None, evidence: dict, properties: dict,
    start_aliases: object = None, end_aliases: object = None,
) -> str:
    """Return the first reason to keep this claim out of the literal-evidence view."""
    if relation.get("status") != "active" or relation.get("has_issue"):
        return "关系待核对"
    for endpoint in (start, end):
        if not endpoint or endpoint.get("status") != "active":
            return "端点缺失或待核对"
        if endpoint.get("label") in REQUIRED_CODED_LABELS and not str(endpoint.get("dict_term_code") or "").strip():
            return "强匹配端点缺少字典编码"
    if not isinstance(evidence, dict) or evidence.get("status") not in ("exact", "exact_ws"):
        return "缺少精确对齐的引文"
    quote = evidence.get("quote")
    if not isinstance(quote, str) or not quote.strip():
        return "缺少引文"
    if evidence.get("doc_id") and evidence["doc_id"] != relation.get("doc_id"):
        return "引文和关系文档不一致"
    if evidence.get("unreviewed_claims"):
        return "同一关系还有其他陈述待核对"
    if not isinstance(properties, dict):
        return "关系属性格式异常"
    text = _literal(quote)
    if not _mentioned(start, start_aliases, text) or not _mentioned(end, end_aliases, text):
        return "引文未同时出现两个端点的名称或节点别名"
    if properties.get("role") == "MONITOR":
        return "监测指标需单独核对用途"
    if relation_support_flags(
        str(relation.get("relation_type") or ""), quote, str(start.get("name") or ""),
        str(end.get("name") or ""), properties, grade_marker=evidence.get("grade_marker"), aliases=end_aliases,
    ):
        return "引文与关系属性需要核对"
    # Check free-text qualifications even on custom templates. Categorical
    # metadata and derived labels are not validated by literal matching.
    for key in ("condition", "population", "usage_note", "reference_range", "key_tests",
                "diff_points", "overlap_points"):
        value = properties.get(key)
        if value and not _contains(text, _literal(value)):
            return "限定条件或补充说明未逐字出现"
    return ""


def citation_key(relation: dict, evidence: object) -> tuple:
    """Group only identical spans, never collapse the underlying claims."""
    fallback = ("single", relation["id"])
    doc = relation.get("doc_id")
    if not doc or not isinstance(evidence, dict):
        return fallback
    if evidence.get("status") not in ("exact", "exact_ws", "citation"):
        return fallback
    if evidence.get("doc_id") and evidence["doc_id"] != doc:
        return fallback
    quote = evidence.get("quote")
    if not isinstance(quote, str) or not quote.strip():
        return fallback
    chunk, start, end = (evidence.get(k) for k in ("chunk_index", "start", "end"))
    if not all(isinstance(v, int) and v >= 0 for v in (chunk, start, end)) or end <= start:
        return fallback
    return ("span", doc, str(evidence.get("page_no")), chunk, start, end, quote)
