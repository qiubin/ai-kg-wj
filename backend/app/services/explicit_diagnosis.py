"""Recognize only complete two-branch diagnostic statements in a source sentence."""
from __future__ import annotations

import re
import unicodedata
from typing import NamedTuple


def compact(text: str) -> str:
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", text or ""))


class Statement(NamedTuple):
    left: str
    operator: str
    right: str
    target: str


def statement(quote: str) -> Statement | None:
    # Never infer a connective from co-occurrence, lists, or a model explanation.
    text = compact(quote).rstrip("。;")
    match = re.fullmatch(
        r"(?:如果|若)([^,;。]{2,36}?),?(或者|或|伴有|伴)([^,;。]{2,36}),?"
        r"则(?:倾向诊断|应考虑|提示为)([\u4e00-\u9fffA-Za-z0-9-]{2,30})(?:\[\d+\])?", text,
    )
    if not match:
        return None
    left, op, right, target = match.groups()
    if re.search(r"或|伴|并且|除外|除非|排除|不|未|无|否认|、|[()]", left + right + target):
        return None
    if left == right:
        return None
    return Statement(left, "or" if op.startswith("或") else "and", right, target)


def anchored_statements(content: str, anchors: list[str]):
    """An explicit differential lead-in governs only its own sentence."""
    names = {compact(n).casefold() for n in anchors if n}
    for sentence in re.split(r"[。！？]", content):
        parts = re.split(r"[；;]", sentence)
        lead = compact(parts[0]).casefold()
        if not any(lead.startswith((name + "鉴别诊断", "对" + name + "鉴别诊断")) for name in names):
            continue
        for part in parts:
            quote = re.sub(r"^.*?鉴别诊断[^,，；;。]{0,16}[,，]\s*", "", part.strip(), flags=re.S)
            parsed = statement(quote)
            if parsed:
                yield parsed, quote


def differential_statements(content: str, anchors: list[str]):
    names = {compact(n).casefold() for n in anchors if n}
    for parsed, quote in anchored_statements(content, anchors):
        if parsed.operator == "and" and parsed.target.casefold() not in names:
            yield parsed, quote


def lead_finding(phrase: str) -> str:
    return re.sub(r"^(?:同一|[\u4e00-\u9fff]{1,5})导联(?:出现)?", "", phrase)


def missing_lead_scope(quote: str, name: str) -> bool:
    if "导联" not in compact(quote):
        return False
    parsed = statement(quote)
    return bool(parsed and parsed.operator == "or"
                and any(lead_finding(p) != p for p in (parsed.left, parsed.right))
                and compact(name) not in (parsed.left, parsed.right))
