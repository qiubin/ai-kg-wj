"""Source passages for manual comparison. Never used as executable rules."""
import json
import re

# Keep the exact list and its minimum together. No inference across chunks,
# and no flattening of nested alternatives into independent findings.
_COUNT = re.compile(
    r"诊断标准[：:\-—，, ]*(?:必须|应)?至少(?:具备|符合|满足)以下"
    r"([2-9２-９])(?:条|项)(?:标准|条件)?中(?:的)?([1-9１-９])(?:条|项)[：:]"
)
_NUMBERS = "①②③④⑤⑥⑦⑧⑨"
_CONTEXT = re.compile(
    r"(?:(?:初始|早期快速)诊断(?:通常)?(?:是)?基于|心电图诊断标准为至少)"
)


def _excerpt(text, start, end):
    left = max(text.rfind(mark, 0, start) for mark in "。！？；")
    return text[max(start - 30, left + 1):end]


def review_passages(content, eligible):
    """Strip layout whitespace only. Retain source qualifiers and numerals."""
    text = re.sub(r"\s+", "", content)
    for match in _COUNT.finditer(text):
        total, minimum = map(int, match.groups())
        tail = text[match.end():match.end() + 650]
        sentence = re.match(r"[^。！？]{1,640}。", tail)
        if not sentence or minimum > total:
            continue
        parts = re.split("[；;]", sentence[0][:-1])
        if (len(parts) != total or any(not part.startswith(_NUMBERS[i]) or len(part) < 2
                                     or any(mark in part[1:] for mark in _NUMBERS)
                                     for i, part in enumerate(parts))
                or tail[sentence.end():].startswith(tuple(_NUMBERS))):
            continue
        yield {"kind": "count" if eligible else "blocked",
               "quote": _excerpt(text, match.start(), match.end() + sentence.end()),
               "items": [part[1:] for part in parts] if eligible else [],
               "minimum": minimum if eligible else None}
    for match in _CONTEXT.finditer(text):
        end = text.find("。", match.end(), match.end() + 240)
        complete = eligible and end != -1
        # Only locate damaged clauses. Do not present partial numeric criteria.
        yield {"kind": "context" if complete else "blocked",
               "quote": _excerpt(text, match.start(), end + 1 if complete else match.end()),
               "items": [], "minimum": None}


def document_criteria_review(conn, doc_id):
    """Non-executable, document-level result, kept out of standards and publishing."""
    cols = {r[1] for r in conn.execute("PRAGMA table_info(chunks)")}
    if not {"doc_id", "chunk_index", "content", "page_no", "metadata_json"} <= cols:
        return []
    results = []
    for index, page, content, metadata in conn.execute(
        "SELECT chunk_index, page_no, content, metadata_json FROM chunks WHERE doc_id=? ORDER BY chunk_index",
        (doc_id,),
    ):
        try:
            meta = json.loads(metadata or "{}")
        except (TypeError, ValueError):
            meta = {}
        eligible = isinstance(meta, dict) and meta.get("extraction_eligible") is True
        for item in review_passages(content or "", eligible):
            record = {**item, "page_no": page, "chunk_index": index, "review_only": True}
            if eligible and meta.get("source_page_offsets"):
                # Offsets refer to untrimmed source text, while the review removes whitespace.
                positions = [i for i, char in enumerate(content) if not char.isspace()]
                text = "".join(content[i] for i in positions)
                quote = item["quote"]
                start = text.find(quote)
                if quote and start >= 0 and text.count(quote) == 1:
                    offsets = [v for v in meta["source_page_offsets"] if isinstance(v, list)
                               and len(v) == 2 and all(type(x) is int for x in v)]
                    for key, pos in (("page_no", start), ("page_end", start + len(quote) - 1)):
                        record[key] = max((v for v in offsets if v[0] <= positions[pos]), default=(0, page))[1]
            results.append(record)
    return results
