"""Recover a sentence split by a bottom chart and a page boundary.

Only native rows corroborated by the independent layout blocks may be joined.
Uncertain geometry or measurements keep the original reading order.
"""
import re
import unicodedata
from collections import defaultdict


def compact(text):
    return "".join(unicodedata.normalize("NFKC", text).split())


def split_chart_footer(rows, engine):
    if any(a["page_no"] > b["page_no"] for a, b in zip(rows, rows[1:])):
        return rows, []
    by_page = defaultdict(list)
    for row in rows:
        by_page[row["page_no"]].append(row)
    originals = defaultdict(list)
    for block in engine:
        if block.get("type") != "text" or (block.get("metadata") or {}).get("needs_review"):
            continue
        originals[block.get("page_no")].append(block)

    narrative, charts = [], []
    for n, page in by_page.items():
        following = by_page.get(n + 1, [])
        split = _footer(page, following, originals[n], n) if following else None
        if split is None:
            narrative.extend(page)
            continue
        start, stop = split
        narrative.extend(page[:start])
        narrative.append({**page[start], "paragraph_start": True})
        narrative.extend(page[start + 1:stop])
        charts.append(page[stop:])
    return narrative, charts


def _footer(page, following, engine, n):
    # A caption on its own might be body text. Require a year axis and a
    # separate caption below a vertical gap, with no later prose.
    for stop in range(max(1, len(page) - 10), len(page)):
        above = page[stop - 1]
        box = above.get("metadata", {}).get("bbox")
        start_box = page[stop].get("metadata", {}).get("bbox")
        if not box or not start_box or start_box[1] - box[3] < 4 * max(1, box[3] - box[1]):
            continue
        footer = [compact(row["text"]) for row in page[stop:]]
        if not any(re.fullmatch(r"(?:(?:19|20)\d{2}){4,}", text) for text in footer):
            continue
        if not any(re.match(r"^图+\d", text) for text in footer):
            continue
        if any(not re.fullmatch(r"\d+|年份(?:\(年\))?|(?:图+\d|Figure\d).*", text) for text in footer):
            continue
        # A split lead name is a strong boundary cue. A fresh list, different
        # paragraph or missing continuation must not be joined.
        if not compact(above["text"]).endswith("导"):
            continue
        tail = next((i for i, row in enumerate(following[:4])
                     if re.match(r"^联ST段", compact(row["text"]), re.I)), None)
        if tail is None or any(not re.search(r"杂志|Journal|^[·\d.]+$", compact(b["text"]), re.I)
                               for b in following[:tail]):
            continue
        end = "".join(compact(b["text"]) for b in following[tail:tail + 5])
        if "。" not in end:
            continue
        end = end.partition("。")[0] + "。"
        continuations = [b for b in engine if b.get("metadata", {}).get("page_range") == [n, n + 1]
                         and end in compact(b["text"])]
        if len(continuations) != 1:
            continue
        for block in engine:
            original = compact(block["text"])
            if "诊断标准" not in original or not original.endswith("导"):
                continue
            for start in range(max(0, stop - 18), stop):
                if "".join(compact(r["text"]) for r in page[start:stop]) == original:
                    return start, stop
    return None
