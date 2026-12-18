"""Reconcile two readings of a PDF page without treating numbers as formatting."""
from __future__ import annotations

from collections import defaultdict
from dataclasses import replace
import re

from app.parsing.pdf_safety import REVIEW_MESSAGES

# Keep case (mU vs MU), decimal points, signs and unit separators. Spaces
# separating numbers must not turn adjacent values into a single number.
_SPACE = re.compile(r"(?<!\d)\s+|\s+(?!\d)")
_END = re.compile(r"(?<=[。！？!?；;])|(?<!\d\.)(?<=\.)\s+(?=[^\d])|\n+")
_UNIT_BREAK = re.compile(r"(?<=\d)[ \t]*\n\s*(?=mmHg|kPa|mmol/L|mg/dL|ng/mL|mL|mm|cm|kg|[μµu]g|mg|g\b|L\b|m²|%|％|℃|°C)")
_CRITICAL = re.compile(
    r"\b(?:no|not|never|without|except|only|unless|contraindicated)\b"
    r"|不宜|不应|禁止|禁用|禁忌|不得|不能|不可|除外|除非|仅限|不|无|未|仅"
    r"|[<>≤≥≦≧=±+\-−–—~～]*\s*\d+(?:[.,:]\d+)*"
    r"(?:\s*(?:mmHg|kPa|mmol/L|mg/dL|ng/mL|mL|mm|cm|kg|[μµu]g|mg|g|L|m²|%|％|℃|°C))?",
    re.I,
)


_PUNCT_FOLD = str.maketrans({
    "，": ",", "；": ";", "：": ":", "（": "(", "）": ")",
    "［": "[", "］": "]", "？": "?", "！": "!", "％": "%",
    "～": "~", "“": '"', "”": '"', "‘": "'", "’": "'",
})
# Pure numeric bibliography citation brackets such as [1], [16-17], [ 16 -1 7 ], [2, 73].
# Never matches decimals, comparators, or units.
_CITATION_REF = re.compile(r"\[\s*\d[\d\s\-–—~,、]{0,20}\]")


def _key(text):
    folded = str(text or "").translate(_PUNCT_FOLD)
    return _SPACE.sub("", re.sub(r"\s+", " ", folded.strip()))


def _strip_citations(text):
    return _CITATION_REF.sub("", str(text or "").translate(_PUNCT_FOLD))


def _body_key(text):
    return _key(_strip_citations(text))


def _signature(text):
    """Find possible counterparts only. Never accept text based on this key."""
    return _key(_CRITICAL.sub("", _strip_citations(text))).strip("。；;.!?！？")


def _parts(text):
    return [s.strip() for s in _END.split(_UNIT_BREAK.sub(" ", text)) if s.strip()]


def _overlaps(box, other):
    return min(box[2], other[2]) > max(box[0], other[0]) and min(box[3], other[3]) > max(box[1], other[1])


def _verified_decimal(original, rebuilt, page):
    """A font outline at the exact row can prove a lost decimal point."""
    left, right = _key(original), _key(rebuilt)
    for match in re.finditer(r"(?<=\d)\.(?=\d)", right):
        pos = match.start()
        if left != right[:pos] + right[pos+1:]:
            continue
        for block in page.get("reading_blocks", []):
            box = (block.get("metadata") or {}).get("bbox")
            if not box or right not in _key(block["text"]):
                continue
            for mark in page.get("numeric_marks", []):
                if (mark.get("kind") == "dot" and mark.get("restored")
                        and mark["pair"] == right[pos-1] + right[pos+1]
                        and box[0] <= mark["x"] <= box[2] and box[1] <= mark["y"] <= box[3]):
                    return True
    return False


def _locate_paragraph(text, page, blocks, ids, occupied):
    # Only recover an entire, independently positioned source paragraph.
    # A substring of a larger block may have dropped an exception or qualifier.
    if not text.endswith(("。", ".", "！", "？", "!", "?")) or len(_key(text)) < 20:
        return None
    matches = [b for b in page.get("text_blocks", []) if b.get("bbox") and _key(b["text"]) == _key(text)]
    if len(matches) != 1 or not page.get("reading_blocks"):
        return None
    bbox = matches[0]["bbox"]
    if any(_overlaps(bbox, box) for box in occupied):
        return None
    for bid in ids:
        block = blocks.get(bid) or {}
        meta = block.get("metadata") or {}
        if (block.get("type") == "text" and meta.get("bbox") and _overlaps(bbox, meta["bbox"])
                and not meta.get("needs_review") and _key(block["text"]) == _key(text)):
            return bid, bbox
    return None


def reconcile_prose(candidates, retained, prose, diagrams, source_pages, engine_blocks, is_noise, chunk_size):
    """Recover unique verified omissions, isolate differences and skip exact duplicates."""
    pages = {p["page_no"]: p for p in source_pages}
    blocks = {b.get("id"): b for b in engine_blocks}
    texts = defaultdict(list)
    occupied = defaultdict(list)
    counterparts = defaultdict(list)
    native_by_id = {b["id"]: b for page in source_pages for b in page.get("reading_blocks", [])}
    for draft in [*retained, *prose]:
        for box in draft.metadata.get("bboxes") or []:
            if box.get("bbox"):
                occupied[box.get("page_no") or draft.page_no].append(box["bbox"])
    for draft in retained:
        texts[draft.page_no].append(_key(draft.content))
    for draft in prose:
        per_page = defaultdict(list)
        if draft.metadata.get("page_range"):
            for bid in draft.metadata.get("block_ids", []):
                if block := native_by_id.get(bid):
                    per_page[block["page_no"]].append(block["text"])
        if not per_page:
            per_page[draft.page_no].append(draft.content)
        for n, lines in per_page.items():
            content = "\n".join(lines)
            texts[n].append(_key(content))
            for part in _parts(content):
                counterparts[n, _signature(part)].append((part, draft))
    for diag in diagrams:
        texts[diag["page_no"]].append(_key(diag["text"]))
        if box := diag["metadata"].get("bbox"):
            occupied[diag["page_no"]].append(box)
    for n, page in pages.items():
        occupied[n].extend(page.get("image_boxes") or [])
        for region in [*page.get("review_regions", []), *page.get("image_prose", [])]:
            texts[n].append(_key(region["text"]))
            occupied[n].append(region["bbox"])

    surviving = {n: "".join(parts) for n, parts in texts.items()}
    surviving_no_cite = {n: _body_key(val) for n, val in surviving.items()}
    output = []
    seen = set()
    for draft in candidates:
        n = draft.page_no
        if n not in pages:
            continue
        current = surviving.get(n, "")
        current_no_cite = surviving_no_cite.get(n, "")
        ids = draft.metadata.get("block_ids") or [draft.metadata.get("block_id")]
        missing = []
        for part in _parts(draft.content):
            key = _key(part)
            body_key = _body_key(part)
            if (not key or (n, key) in seen
                    or re.fullmatch(r"[。；;.!?！？]+|\d{1,3}[.、)）]", key)):
                continue
            signature = _signature(part)
            peers = counterparts[n, signature]
            if any(
                _key(other) == key
                or (_body_key(other) == body_key and bool(body_key))
                or _verified_decimal(part, other, pages[n])
                for other, _ in peers
            ):
                continue
            # An exact substring alone is not sufficient: "推荐..." also
            # occurs in "不推荐...", and "5 mg" may occur in "15 mg".
            # The same text may continue onto another line before its
            # unit. Compare complete values, not an arbitrary line prefix.
            critical = [_key(t) for t in _CRITICAL.findall(_strip_citations(part))]
            conflicting = []
            for other, peer in peers:
                values = [_key(t) for t in _CRITICAL.findall(_strip_citations(other))]
                if critical == values or not (signature or critical and values):
                    continue
                if key in current and _key(other) in key and key.startswith(_key(other)):
                    continue
                if key in _key(other) and _key(other) in _key(draft.content):
                    continue
                if signature and not re.search(r"[\w]", signature):
                    continue
                conflicting.append(peer)
            if conflicting and (signature or len(peers) == 1):
                for peer in conflicting:
                    peer.metadata.update(review_region="prose_conflict", needs_review=True,
                                         conflict_page=n, extraction_eligible=False)
            elif key in current or (body_key and body_key in current_no_cite):
                continue
            elif not _CRITICAL.search(part) and (
                len(key) < 6 or is_noise(part)
            ):
                continue
            elif location := _locate_paragraph(part, pages[n], blocks, ids, occupied[n]):
                bid, bbox = location
                meta = dict(draft.metadata, block_id=bid, block_ids=[bid],
                            bboxes=[{"page_no": n, "bbox": bbox}], recovered_from_source=True)
                output.append(replace(draft, content=part, metadata=meta))
                occupied[n].append(bbox)
                seen.add((n, key))
                continue
            seen.add((n, key))
            missing.append(part)
        if missing:
            code = "native_prose_unmatched"
            meta = dict(draft.metadata, needs_review=True, extraction_eligible=False,
                        review_region=code, exclusion_reason=REVIEW_MESSAGES[code])
            # Keep consecutive quarantined fragments together, separate from
            # any recovered sentence. They must never create duplicate facts.
            text = "\n".join(missing)
            prev = output[-1] if output else None
            if (prev and prev.page_no == n and prev.metadata.get("review_region") == code
                    and prev.section_title == draft.section_title
                    and len(prev.content) + len(text) < chunk_size):
                prev.content += "\n" + text
                for key in ("block_ids", "bboxes"):
                    prev.metadata[key] = [*prev.metadata.get(key, []), *meta.get(key, [])]
            else:
                output.append(replace(draft, content="[原解析正文保留待复核]\n" + text, metadata=meta))
    return output
