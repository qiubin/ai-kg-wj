"""Non-destructive structural diagnostics; readability is not accuracy."""
from __future__ import annotations

from typing import Any
from collections import Counter
from dataclasses import replace
from pathlib import Path
import re

from app.parsing.cell_evidence import (matches_native_grid, reconcile_numeric_cells,
                                      positioned_words, recover_native_matrix,
                                      recover_ruled_matrix, recover_wrapped_matrix)
from app.parsing.cache import ParseCache
from app.parsing.markdown_tables import split_markdown_tables
from app.parsing.native_prose import native_reading_blocks
from app.parsing.pdf_safety import check_pdf_chunks, REVIEW_MESSAGES
from app.parsing.table_regions import add_diagram_evidence, separate_framed_figures
from app.parsing.image_tables import recover_image_table
from app.parsing.multirow import recover_multirow
from app.parsing.striped_tables import recover_striped_tables
from app.parsing.three_rule_tables import recover_three_rule_matrix


# Sparse cells can be legitimate merged cells. The remaining conditions mean
# source content or its relationships are known to be incomplete.
BLOCKING_ISSUE_CODES = frozenset({
    "missing_table_numbers", "missing_table_text", "missing_table_measurements",
    "flat_table", "ragged_table", "suspected_diagram", "image_table", "cell_position_conflict",
    "ambiguous_cell_layout", "unrecognized_scan_pages", "nested_table_unrecovered",
    *REVIEW_MESSAGES,
})


def extraction_blockers(quality: dict[str, Any]) -> list[str]:
    """Derive the gate from evidence, including legacy parse artifacts."""
    reasons: list[str] = []
    missing = sorted(set(quality.get("dropped_pages") or []) | set(quality.get("failed_pages") or []))
    if missing:
        reasons.append("缺失或未成功解析第 " + "、".join(map(str, missing)) + " 页")
    elif quality.get("coverage_ratio") is not None and float(quality["coverage_ratio"]) < 0.98:
        reasons.append("原文页覆盖率不足 98%")
    for issue in quality.get("issues") or []:
        if issue.get("code") in BLOCKING_ISSUE_CODES:
            page = issue.get("page_no")
            reasons.append((f"第 {page} 页：" if page else "") + str(issue.get("message") or issue["code"]))
    # Historical artifacts may have counts but no detailed diagnostics.
    if quality.get("flat_table_count") and not any(i.get("code") == "flat_table" for i in quality.get("issues") or []):
        reasons.append("存在行列关系未恢复的压平表格")
    return list(dict.fromkeys(reasons))


_TABLE_REFERENCE = re.compile(
    r"(?:图|表)\s*(?:[0-9０-９一二三四五六七八九十]+|中|所示)|(?:见|参照|上述|下列)[图表]"
    r"|\b(?:table|fig(?:ure)?\.?)\s*\d", re.IGNORECASE,
)


def _source_key(text: str) -> str:
    # Ignore line wrapping around CJK characters, but preserve a boundary
    # between Latin words or two numbers (e.g. two adjacent identifiers).
    text = re.sub(r"\s+", " ", text).strip()
    return re.sub(r"(?<![A-Za-z0-9]) | (?![A-Za-z0-9])", "", text)


def _matched_page(text, origin, native_text):
    key = _source_key(text)
    if not key or len(key) < 30 or key[-1] not in "。！？.!?":
        return None
    for page in sorted(origin):
        source = native_text[page]
        start = 0
        while True:
            offset = source.find(key, start)
            if offset < 0:
                break
            start = offset + 1
            # Permit a sentence boundary or a numbered subsection immediately after
            # one. An interior match in a clipped sentence is insufficient.
            before = source[:offset]
            following = source[offset + len(key):]
            if ((before and not re.search(r"(?:^|[。！？.!?])(?:\d+(?:\.\d+){1,3})?$", before))
                    or following.startswith(("但", "除外", "除非", "然而", "例外"))):
                continue
            return page
    return None


def _native_ranges(text, ids, blocks):
    """Map a verified slice back to pages without guessing where a line wrapped."""
    runs = []
    cursor = 0
    for bid in ids:
        block = blocks[bid]
        end = cursor + len(re.sub(r"\s", "", block["text"]))
        runs.append((cursor, end, block["page_no"]))
        cursor = end
    raw = re.sub(r"\s", "", "".join(blocks[bid]["text"] for bid in ids))
    key = re.sub(r"\s", "", text)
    start = raw.find(key)
    if not key or start < 0 or start != raw.rfind(key):
        return []
    offsets = [m.start() for m in re.finditer(r"\S", text)]
    pages = []
    for a,b,page in runs:
        if a >= start+len(key) or b <= start:
            continue
        if not pages or pages[-1][1] != page:
            pages.append([offsets[max(0, a-start)], page])
    return pages


def _reference_parts(text):
    """Only separate complete native paragraphs from a reference-bearing passage."""
    # Do not split a clause or detach a following exception. Treat everything
    # after the first figure/table reference as unsafe (possible diagram text).
    ref = _TABLE_REFERENCE.search(text)
    if not ref:
        return None
    ends = list(re.finditer(r"[。！？][ \t]*\n+", text[:ref.start()]))
    if not ends:
        return None
    end = ends[-1].end()
    prefix, suffix = text[:end], text[end:]
    if (len(prefix.strip()) < 35 or re.match(r"\s*(?:但|然而|除|若|如|例外|仅|否则|注意|禁忌|不适用|上述|其中)", suffix)
            or any(prefix.count(a) != prefix.count(b) for a,b in (("(",")"), ("（","）"), ("[","]")))
            or re.search(r"[☑□☐\t]|(?:^|\n)\s*(?:图|表)\s*\d", prefix)):
        return None
    return prefix, suffix


def set_chunk_extraction_scope(parsed, chunks) -> None:
    quality = parsed.get("quality") or {}
    # A rebuild must recompute findings from the current drafts, never treat
    # a previous review chunk id as a missing parser block.
    if quality.get("issues"):
        quality["issues"] = [i for i in quality["issues"] if i.get("code") not in REVIEW_MESSAGES]
    _set_source_scope(parsed, chunks)
    check_pdf_chunks(parsed, chunks)
    if parsed.get("quality"):
        update_extraction_gate(parsed["quality"])


def _set_source_scope(parsed, chunks) -> None:
    """Authorize only independently located prose when table diagnostics are local."""
    q = parsed.get("quality")
    if not q:
        return
    q.pop("extraction_scope", None)
    reasons = extraction_blockers(q)
    # Resolving the last local issue must not implicitly release every
    # unrelated unverified chunk in this document.
    resolved = set()
    diagram_pages = set()
    for block in parsed.get("blocks") or []:
        meta = block.get("metadata") or {}
        if meta.get("isolated_diagram"):
            diagram_pages.add(block.get("page_no"))
        if (meta.get("isolated_diagram") or meta.get("raster_matrix")
                or any(cell.get("composition") for cell in (meta.get("native_matrix") or {}).get("cells", []))):
            resolved.add(block.get("id"))
    source = parsed.get("source_pdf") or {}
    review_pages = {p["page_no"] for p in source.get("pages", []) if p.get("review_regions")}
    diagram_pages.update(review_pages)
    if not reasons and not resolved and not review_pages:
        update_extraction_gate(q)
        return
    pages = {p["page_no"] for p in source.get("pages", [])}
    native_blocks = [b for p in source.get("pages", []) for b in p.get("reading_blocks", [])]
    blocks = {b.get("id"): b for b in [*(parsed.get("blocks") or []), *native_blocks]}
    affected = set()
    affected_ids = set()
    unsafe_pages = set()
    issues = [i for i in q.get("issues", []) if i.get("code") in BLOCKING_ISSUE_CODES]
    localized = bool(source.get("sha256") and (issues or resolved or review_pages) and q.get("coverage_ratio") == 1
                     and not q.get("dropped_pages") and not q.get("failed_pages")
                     and pages == set(range(1, (q.get("source_page_count") or 0) + 1)))
    for issue in issues:
        block = blocks.get(issue.get("block_id"))
        if not block or issue.get("page_no") not in pages:
            localized = False
            break
        meta = block.get("metadata") or {}
        affected_ids.add(issue["block_id"])
        if issue["code"] == "suspected_diagram" and meta.get("isolated_diagram") and meta.get("bbox"):
            # Native prose is clipped against the complete figure frame. Raw
            # text-layer matches alone cannot distinguish branches from prose.
            diagram_pages.add(issue["page_no"])
            affected.add(issue["page_no"])
            continue
        if block.get("type") != "table":
            localized = False
            break
        if issue["code"] == "suspected_diagram" or (not meta.get("bbox") and not meta.get("bboxes")):
            unsafe_pages.add(issue["page_no"])
        affected.add(issue["page_no"])
        affected.update(box.get("page_no") for box in meta.get("bboxes", []))
        if meta.get("page_range"):
            start, end = meta["page_range"]
            affected.update(range(start, end + 1))
    if q.get("flat_table_count") and not any(i["code"] == "flat_table" for i in issues):
        localized = False

    native_text = {
        p["page_no"]: _source_key("\n".join(b["text"] for b in p.get("text_blocks", [])))
        for p in source.get("pages", [])
    }
    eligible = 0
    partitioned = []
    for chunk in chunks:
        meta = chunk.metadata
        ids = meta.get("block_ids") or [meta.get("block_id")]
        origin = {chunk.page_no, *(box.get("page_no") for box in meta.get("bboxes", []))}
        if meta.get("page_range"):
            start, end = meta["page_range"]
            origin.update(range(start, end + 1))
        for bid in ids:
            if not meta.get("image_prose"):
                origin.add((blocks.get(bid) or {}).get("page_no"))
        is_native_prose = bool(ids) and all((blocks.get(bid, {}).get("metadata") or {}).get("native_prose") for bid in ids)
        allowed = bool(localized and origin <= pages and not origin.intersection(unsafe_pages) and not set(ids).intersection(affected_ids)
                       and chunk.content_type == "text" and not meta.get("needs_review")
                       and not meta.get("heading_only") and not meta.get("suspected_diagram")
                       and all((blocks.get(bid) or {}).get("type") in ("text", "heading", "list") for bid in ids)
                       and (is_native_prose or not _TABLE_REFERENCE.search(chunk.section_title or "")))
        table_block = blocks.get(meta.get("block_id")) or {}
        table_meta = table_block.get("metadata") or {}
        evidence_ok = (localized and origin <= pages and not origin.intersection(unsafe_pages)
                       and not set(ids).intersection(affected_ids)
                       and not table_meta.get("needs_review") and not meta.get("needs_review"))
        if evidence_ok and meta.get("image_prose") and any(
            r["text"] == chunk.content and meta.get("bboxes") == [{"page_no": chunk.page_no, "bbox": r["bbox"]}]
            for p in source.get("pages", []) if p["page_no"] == chunk.page_no
            for r in p.get("image_prose", [])
        ):
            meta.update(extraction_eligible=True, matched_source_page=chunk.page_no)
            eligible += 1
            partitioned.append(chunk)
            continue
        graph = table_meta.get("diagram_evidence") or {}
        if (evidence_ok and table_meta.get("isolated_diagram") and graph.get("relationships_verified")
                and graph.get("edges") and meta.get("diagram_evidence") == graph
                and chunk.content.startswith("[流程图] ")):
            meta["extraction_eligible"] = True
            meta.pop("exclusion_reason", None)
            meta["matched_source_page"] = chunk.page_no
            eligible += 1
            partitioned.append(chunk)
            continue
        if (evidence_ok and chunk.content_type == "table"
                and (table_meta.get("native_grid_verified")
                     or (table_meta.get("raster_matrix") or {}).get("text_consistent"))
                and chunk.content.startswith(("[TABLE] ", "[TABLE]\n")) and not table_meta.get("source_regions")
                and not table_meta.get("table_recovery_candidate")):
            meta["extraction_eligible"] = True
            meta.pop("exclusion_reason", None)
            meta["matched_source_page"] = chunk.page_no
            eligible += 1
            partitioned.append(chunk)
            continue
        if allowed and is_native_prose:
            evidence = _source_key("\n".join(blocks[bid]["text"] for bid in ids))
            if _source_key(chunk.content) in evidence:
                # Native reading blocks already clip out every table, image,
                # framed diagram, and review region by PDF geometry, and
                # unsafe_pages are excluded above; normal prose mentions of
                # "表1"/"图2" do not mix in chart text and remain extractable.
                mapping = _native_ranges(chunk.content, ids, blocks) if len(origin) > 1 else []
                if mapping:
                    meta["source_page_offsets"] = mapping
                    chunk.page_no = meta["page_no"] = mapping[0][1]
                meta["extraction_eligible"] = True
                meta.pop("exclusion_reason", None)
                meta.update(matched_source_page=chunk.page_no, native_prose=True)
                eligible += 1
                partitioned.append(chunk)
                continue
        exclusion_reason = None
        if not allowed:
            if not localized:
                exclusion_reason = "文档存在全局解析限制，暂不可用于抽取"
            elif origin.intersection(unsafe_pages):
                exclusion_reason = "所在页存在未完全恢复的表格或流程图"
            elif set(ids).intersection(affected_ids):
                exclusion_reason = "对应内容块存在待复核的解析异常"
            elif chunk.content_type == "table":
                exclusion_reason = "表格网格尚未通过原文坐标校验"
            elif meta.get("heading_only"):
                exclusion_reason = "仅包含标题，无正文内容"
            elif meta.get("suspected_diagram") or meta.get("needs_review"):
                exclusion_reason = "疑似流程图或标记为待复核区块"
            elif _TABLE_REFERENCE.search(chunk.section_title or ""):
                exclusion_reason = "章节标题含图表引用，已隔离防串入图表文字"
            else:
                exclusion_reason = "块类型或页码范围未通过原文准入校验"
        if _TABLE_REFERENCE.search(chunk.content):
            allowed = False
            exclusion_reason = exclusion_reason or "内容含图表引用，为防串入图表文字已隔离"
        if origin.intersection(diagram_pages):
            allowed = False
            exclusion_reason = exclusion_reason or "与流程图同页，已隔离防流程图文字串入"
        if allowed:
            page = _matched_page(chunk.content, origin, native_text)
            if page is not None:
                meta["matched_source_page"] = page
            else:
                # A large search window may combine multiple paragraphs. Split
                # only at a sentence ending followed by an actual paragraph break.
                # Retain every character, including excluded passages.
                parts = re.findall(r".*?[。！？.!?]\s*\n|.+$", chunk.content, flags=re.DOTALL)
                matches = [_matched_page(part, origin, native_text) for part in parts]
                if len(parts) > 1 and any(matches) and "".join(parts) == chunk.content:
                    for part, match in zip(parts, matches):
                        part_meta = dict(meta, extraction_eligible=match is not None)
                        if match is not None:
                            part_meta.pop("exclusion_reason", None)
                            part_meta["matched_source_page"] = match
                            eligible += 1
                        else:
                            part_meta["exclusion_reason"] = "段落未能与原页文字层精确对齐"
                        partitioned.append(replace(chunk, content=part, metadata=part_meta))
                    continue
                allowed = False
                exclusion_reason = "未能与原页文字层精确对齐（可能跨栏、跨页或被截断）"
        meta["extraction_eligible"] = allowed
        if allowed:
            meta.pop("exclusion_reason", None)
        elif exclusion_reason:
            meta["exclusion_reason"] = exclusion_reason
        eligible += int(allowed)
        partitioned.append(chunk)
    chunks[:] = partitioned
    for chunk in chunks:
        if chunk.metadata.get("extraction_eligible") is False:
            affected.add(chunk.page_no)
            affected.update(pair[1] for pair in chunk.metadata.get("source_page_offsets") or [])
    if eligible < len(chunks):
        q["needs_review"] = True
    total_chars = sum(len(c.content or "") for c in chunks)
    eligible_chars = sum(len(c.content or "") for c in chunks if c.metadata.get("extraction_eligible") is not False)
    q["extraction_scope"] = {"mode": "partial" if eligible else "blocked",
                             "eligible_chunks": eligible, "excluded_chunks": len(chunks) - eligible,
                             "eligible_chars": eligible_chars, "total_chars": total_chars,
                             "eligible_char_ratio": round(eligible_chars / max(total_chars, 1), 4),
                             "affected_pages": sorted(p for p in affected if p in pages)}
    update_extraction_gate(q)


def _has_partial_scope(quality):
    scope = quality.get("extraction_scope") or {}
    return (scope.get("mode") == "partial" and scope.get("eligible_chunks", 0) > 0
            and quality.get("coverage_ratio") == 1 and not quality.get("dropped_pages")
            and not quality.get("failed_pages")
            and not quality.get("unrecognized_scan_pages"))


def update_extraction_gate(quality: dict[str, Any]) -> None:
    reasons = extraction_blockers(quality)
    quality["extraction_blocked"] = bool(reasons) and not _has_partial_scope(quality)
    quality["blocking_reasons"] = reasons
    quality["score_kind"] = "readability_not_accuracy"


def require_extractable_document(doc: dict[str, Any]) -> None:
    status = str(doc.get("status") or "").strip()
    if status and status != "parsed":
        raise ValueError(f"文档 {doc.get('filename') or doc.get('id')} 状态为 {status}（需 parsed），请先完成/修复解析再抽取")
    quality = dict(doc.get("parse_quality") or {})
    if doc.get("dropped_pages"):
        quality["dropped_pages"] = doc["dropped_pages"]
    reasons = extraction_blockers(quality)
    if reasons and not _has_partial_scope(quality):
        name = doc.get("filename") or doc.get("id") or "文档"
        raise ValueError(
            f"文档 {name} 解析结果暂不可用于抽取：{'；'.join(reasons)}。"
            "请重新解析；若仍有异常，请上传内容完整、表格结构清晰的 PDF/DOCX 或结构化文本。"
        )


_MEASUREMENT_RE = re.compile(
    r"(?<![\d.])(?:[≤≥<>±]|<=|>=)?\s*\d+(?:\.\d+)?\s*"
    r"(?:mmol\s*/\s*L|mg\s*/\s*dL|mmHg|m\s*/\s*s|kPa|mm|[µμu]g|mg|kg|mL|ml|g|L|%|°C|U\s*/\s*L)(?![A-Za-z])",
    re.IGNORECASE,
)


_FULLWIDTH_DIGITS = str.maketrans("０１２３４５６７８９", "0123456789")
_ROMAN_CLASS_MAP = {
    "I": "Ⅰ", "II": "Ⅱ", "III": "Ⅲ", "IV": "Ⅳ", "V": "Ⅴ",
    "VI": "Ⅵ", "VII": "Ⅶ", "VIII": "Ⅷ", "IX": "Ⅸ", "X": "Ⅹ",
}
_ROMAN_CLASS_RE = re.compile(r"(?<![A-Za-z])([IVX](?:\s*[IVX]){0,3})\s*类")


def _canonicalize_for_conservation(text: str) -> str:
    """Normalize lossless display equivalents before source-conservation checks.

    Keeps digits, operators, and units exact while neutralizing parser-induced
    equivalences (ASCII 'I类' -> 'Ⅰ类', U+00B5 'µ' -> U+03BC 'μ', U+2212 '−' -> '-',
    and fullwidth digits) so clean tables are never false-blocked.
    """
    normalized = str(text or "").translate(_FULLWIDTH_DIGITS)
    normalized = normalized.replace("µ", "μ").replace("−", "-")
    def _replace_roman(match: re.Match[str]) -> str:
        roman = re.sub(r"\s+", "", match.group(1))
        return (_ROMAN_CLASS_MAP[roman] + "类") if roman in _ROMAN_CLASS_MAP else match.group(0)
    return _ROMAN_CLASS_RE.sub(_replace_roman, normalized)


def _row_norm(row: list[Any]) -> list[str]:
    return [re.sub(r"\s+", "", _canonicalize_for_conservation(str(c))).lower() for c in row]


def _measurements(text: str) -> Counter:
    # Preserve number/unit/operator associations, not just their character bag.
    canonical = _canonicalize_for_conservation(text)
    return Counter(re.sub(r"\s+", "", m).lower() for m in _MEASUREMENT_RE.findall(canonical))


def attach_source_evidence(parsed: dict[str, Any], file_path: Path, *, image_ocr: bool = False) -> None:
    """Keep the native region text if reconstructed cells lost numeric tokens.

    This is a conservation check, not proof that cells are correctly aligned.
    The original region remains separate from the proposed cell structure.
    """
    if file_path.suffix.lower() != ".pdf":
        return
    import fitz
    from app.parsing.table_rec import extract_pdf_vector_tokens
    with fitz.open(file_path) as doc:
        # Keep the native text before normalization, noise filtering or table
        # replacement. Image-only regions remain addressable in the original PDF.
        parsed["source_pdf"] = {
            "sha256": ParseCache.content_hash(file_path),
            "pages": [
                {"page_no": page.number + 1,
                 "text_blocks": [{"bbox": list(b[:4]), "text": b[4]}
                                 for b in page.get_text("blocks") if b[6] == 0],
                 "image_boxes": [list(info["bbox"]) for info in page.get_image_info()]}
                for page in doc
            ],
        }
        striped = recover_striped_tables(parsed, doc)
        separate_framed_figures(parsed, doc)
        for block in parsed.get("blocks") or []:
            if block.get("type") != "table":
                continue
            meta = block.setdefault("metadata", {})
            meta.pop("cell_position_conflicts", None)
            meta.pop("native_grid_verified", None)
            for key in ("source_numbers_missing", "source_characters_missing", "source_measurements_missing", "source_regions", "contains_images", "suspected_diagram"):
                meta.pop(key, None)
            boxes = meta.get("bboxes") or [{"page_no": block.get("page_no"), "bbox": meta.get("bbox")}]
            sources = []
            for item in boxes:
                page_no, bbox = item.get("page_no"), item.get("bbox")
                if not bbox or not page_no or not 1 <= page_no <= len(doc):
                    continue
                page = doc[page_no - 1]
                region = fitz.Rect(bbox)
                rows = block.get("table") or []
                if len(boxes) == 1 and len(rows) == 1 and len(rows[0]) == 1:
                    # A layout box can cut through the first line of a footnote.
                    # Extend only an explicit note already touching this box.
                    from app.parsing.table_rec import _visual_rows, _row_text
                    visual = _visual_rows(page)
                    notes = [row for row in visual if _row_text(row).startswith(("注：", "注:", "Note:"))
                             and region.y1 - 2 <= row["y0"] <= region.y1
                             and row["x0"] >= region.x0 - 2 and row["x1"] <= region.x1 + 2]
                    if len(notes) == 1:
                        first = notes[0]
                        tail = [row for row in visual if first["y0"] <= row["y0"] <= first["y0"] + 14
                                and row["x0"] >= region.x0 - 2 and row["x1"] <= region.x1 + 2]
                        if tail and len(tail) <= 2:
                            meta.setdefault("original_bbox", list(bbox))
                            meta["table_footnote"] = "\n".join(_row_text(row) for row in tail)
                            region.y1 = max(row["y1"] for row in tail) + 1
                            bbox = [region.x0, region.y0, region.x1, region.y1]
                            meta["bbox"] = bbox
                text = page.get_text("text", clip=region)
                # PDF text often stores "1995" as four separate lines. Use
                # geometry to reconstruct tokens before comparing numbers;
                # keep the original region text unchanged as evidence.
                tokens = extract_pdf_vector_tokens(page, region, int(region.width + 1), int(region.height + 1), dpi=72)
                comparison = "\n".join(t[1] for t in tokens) if tokens else text
                sources.append({"page_no": page_no, "text": text, "bbox": bbox, "comparison_text": comparison})
                nearby = page.get_text("text", clip=fitz.Rect(region.x0 - 20, region.y0, region.x1 + 20, region.y1 + 90))
                if not str(block.get("text") or "").strip().startswith(("表", "Table")) or block.get("text") == "表格":
                    if re.search(r"(?:图|Figure)\s*\d+\s*[^\n]{0,120}(?:流程|路径|算法)", nearby):
                        meta["suspected_diagram"] = True
                if any((fitz.Rect(i["bbox"]) & region).get_area() > region.get_area() * 0.08 for i in page.get_image_info()):
                    meta["contains_images"] = True
                if (len(boxes) == 1 and meta.get("contains_images") and not meta.get("suspected_diagram")
                        and len(rows) == 1 and len(rows[0]) == 1):
                    raster = recover_image_table(page, region)
                    if raster:
                        meta.setdefault("original_table", rows)
                        block["table"] = raster.pop("table")
                        meta["raster_matrix"] = raster
                if block.get("id") in striped:
                    # Numeric spans can be split at every decimal point. The
                    # ruled grid restores their order directly from glyphs.
                    sources[-1]["comparison_text"] = striped[block["id"]]
                    if not meta["native_matrix"].get("uncertain_cells"):
                        meta["native_grid_verified"] = True
                    continue
                if len(boxes) == 1 and not (meta.get("contains_images") or meta.get("suspected_diagram")):
                    offset = (region.x0, region.y0)
                    if meta.get("table_method") == "native_parallel_grid":
                        recovered = recover_three_rule_matrix(block, page, region)
                    else:
                        recovered = recover_native_matrix(block, tokens, page_no, offset)
                    if recovered is None:
                        recovered = recover_wrapped_matrix(block, page, region, tokens)
                    if recovered is None and meta.get("table_method") == "ruled":
                        recovered = recover_ruled_matrix(block, page, region)
                    if recovered is None and meta.get("table_method") == "local-model":
                        recovered = recover_three_rule_matrix(block, page, region)
                        if recovered is None:
                            recovered = recover_multirow(block, page, region)
                            if recovered and "bbox" in recovered:
                                meta.setdefault("original_bbox", meta["bbox"])
                                meta["bbox"] = recovered["bbox"]
                                sources[-1].update(bbox=meta["bbox"], text=page.get_text(
                                    "text", clip=fitz.Rect(meta["bbox"])))
                            if recovered and recovered.get("footnote"):
                                meta.setdefault("original_footnote", meta.get("table_footnote", ""))
                                meta["table_footnote"] = recovered["footnote"]
                    if recovered is not None and recovered.get("source_text"):
                        sources[-1]["unstructured_comparison_text"] = sources[-1]["comparison_text"]
                        sources[-1]["comparison_text"] = recovered["source_text"]
                        sources[-1]["comparison_method"] = recovered["method"]
                    if recovered is not None:
                        if recovered["table"] != block.get("table"):
                            meta.setdefault("original_table", block.get("table"))
                            block["table"] = recovered["table"]
                        meta["native_matrix"] = {key:value for key,value in recovered.items() if key != "table"}
                    corrected_words = positioned_words(tokens, offset) if tokens else page.get_text("words", clip=region)
                    repaired, conflicts = [], []
                    if recovered is None or recovered["method"] not in {
                        "native_wrapped_rows", "native_ruled_grid", "native_column_lists", "native_three_rule",
                        "native_parallel_grid", "native_shared_values", "native_wrapped_records",
                        "native_group_headers", "native_note_rows",
                    }:
                        repaired, conflicts = reconcile_numeric_cells(
                            block.get("table") or [], corrected_words, page_no,
                        )
                    if repaired:
                        meta.setdefault("cell_repairs", []).extend(repaired)
                    if ((recovered is not None or (meta.get("table_method") and meta.get("table_caption"))) and not conflicts
                            and all(str(block.get("text") or "").count(a) == str(block.get("text") or "").count(b)
                                    for a, b in (("(", ")"), ("（", "）")))
                            and (matches_native_grid(block.get("table") or [], tokens) or recovered is not None)):
                        meta["native_grid_verified"] = True
                    if conflicts:
                        meta["cell_position_conflicts"] = conflicts
            rows = block.get("table") or []
            rendered_parts = []
            block_caption = str(block.get("text") or "").strip()
            if block_caption and block_caption != "表格":
                rendered_parts.append(block_caption)
            footnote = str(meta.get("table_footnote") or "").strip()
            if footnote:
                rendered_parts.append(footnote)
            # Reverse only compositions proven by this grid's source glyphs,
            # and only for comparison. A different or missing cell must still fail.
            original_cells = {}
            if block.get("id") in striped:
                for cell in meta["native_matrix"]["cells"]:
                    if repair := cell.get("composition"):
                        original_cells[cell["row"], cell["column"]] = (cell["text"], repair["original"])
            for ri, row in enumerate(rows):
                for ci, value in enumerate(row):
                    pair = original_cells.get((ri, ci))
                    rendered_parts.append(pair[1] if pair and pair[0] == value else str(value))
            # Cross-page continuation merges drop repeated headers (and continuation
            # captions) from page N+1. Count at most one verified duplicate of the
            # surviving header row per continuation page so conservation stays exact.
            max_continuations = max(0, len(boxes) - 1)
            if max_continuations and rows:
                header_sig = _row_norm(rows[0])
                verified_dups = [
                    r for r in (meta.get("deduped_headers") or [])
                    if isinstance(r, list) and _row_norm(r) == header_sig
                ][:max_continuations]
                for dup_row in verified_dups:
                    rendered_parts.extend(str(c) for c in dup_row)
                for cap in (meta.get("merged_captions") or [])[:max_continuations]:
                    if str(cap).strip():
                        rendered_parts.append(str(cap).strip())
            rendered_text = _canonicalize_for_conservation("\n".join(rendered_parts))
            numbers = lambda text: Counter(re.findall(r"(?<![\d.])\d+(?:\.\d+)?(?![\d.])", text))
            original_comp = _canonicalize_for_conservation("\n".join(s["comparison_text"] for s in sources))
            original = numbers(original_comp)
            cells = numbers(rendered_text)
            missing = original - cells
            glyphs = lambda text: Counter(re.findall(r"[\w√≤≥<>±%μⅠⅡⅢⅣⅤⅥⅦⅧⅨⅩ+-]", text.lower()))
            original_text = _canonicalize_for_conservation("\n".join(s["text"] for s in sources))
            missing_text = glyphs(original_text) - glyphs(rendered_text)
            missing_measurements = _measurements(original_comp) - _measurements(rendered_text)
            if missing:
                meta["source_numbers_missing"] = list(missing.elements())
            if missing_text:
                meta["source_characters_missing"] = dict(missing_text)
            if missing_measurements:
                meta["source_measurements_missing"] = list(missing_measurements.elements())
            if missing or missing_text or missing_measurements or meta.get("cell_position_conflicts") or meta.get("cell_repairs"):
                meta["source_regions"] = sources

        add_diagram_evidence(parsed, doc)
        table_boxes = {}
        for block in parsed.get("blocks") or []:
            if block.get("type") != "table" and not (block.get("metadata") or {}).get("isolated_diagram"):
                continue
            meta = block.get("metadata") or {}
            for box in meta.get("bboxes") or [{"page_no": block.get("page_no"), "bbox": meta.get("bbox")}]:
                if box.get("bbox"):
                    table_boxes.setdefault(box["page_no"], []).append(box["bbox"])
        from app.parsing.image_prose import recover_image_prose
        metadata = parsed.get("metadata") or {}
        for page, source in zip(doc, parsed["source_pdf"]["pages"]):
            known = table_boxes.get(page.number + 1, [])
            source["reading_blocks"] = native_reading_blocks(page, known, source=source)
            if image_ocr:
                recover_image_prose(page, source, known, retry_pages=metadata.get("ocr_recovered_pages") or [])


def annotate_parse_issues(parsed: dict[str, Any]) -> list[dict[str, Any]]:
    issues: list[dict[str, Any]] = []
    # Embedded Markdown tables need the same pre-extraction gate as native tables.
    expanded = []
    for block in parsed.get("blocks") or []:
        if (block.get("metadata") or {}).get("isolated_diagram"):
            meta = block["metadata"]
            graph = meta.get("diagram_evidence") or {}
            if graph.get("relationships_verified") and graph.get("edges"):
                meta.update(needs_review=False, review_reasons=[])
                meta.pop("suspected_diagram", None)
                expanded.append(block)
                continue
            meta["needs_review"] = True
            meta["review_reasons"] = ["suspected_diagram"]
            issues.append({"code": "suspected_diagram", "message": "已分离流程图文字，箭头及分支关系需对照原页复核",
                           "block_id": block["id"], "page_no": block["page_no"], "bbox": meta["bbox"]})
            expanded.append(block)
        elif block.get("type") == "text":
            expanded.extend(split_markdown_tables(block))
        else:
            expanded.append(block)
    parsed["blocks"] = expanded
    for block in parsed.get("blocks") or []:
        if block.get("type") != "table":
            continue
        rows = block.get("table") or []
        width = max((len(r) for r in rows), default=0)
        reasons = []
        if meta := block.get("metadata"):
            if (meta.get("native_matrix") or {}).get("uncertain_cells"):
                reasons.append(("ambiguous_cell_layout", "单元格存在叠字或基线歧义，请按单元格坐标核对原页"))
            if meta.get("cell_position_conflicts"):
                reasons.append(("cell_position_conflict", "表格数值与原页对应行列不一致，已保留原始位置"))
            if meta.get("suspected_diagram"):
                reasons.append(("suspected_diagram", "疑似流程图局部，已保留文字，箭头及分支关系未恢复"))
            if meta.get("source_numbers_missing"):
                reasons.append(("missing_table_numbers", "表格数值与文字层存在差异，已附原始区域文字，请对照原页复核"))
            elif meta.get("source_characters_missing"):
                reasons.append(("missing_table_text", "表格文字与区域原文存在差异，已附原始区域文字供复核"))
            if meta.get("contains_images") and not (meta.get("raster_matrix") or {}).get("text_consistent"):
                reasons.append(("image_table", "表格包含图片，图像含义及文字需对照原页复核"))
            if meta.get("source_measurements_missing"):
                reasons.append(("missing_table_measurements", "表格中的数值、单位或比较符号与原文对应不一致，已保留原始区域文字"))
            if meta.get("nested_table_unrecovered"):
                reasons.append(("nested_table_unrecovered", "包含多层嵌套或无法可靠恢复结构的内层表格，已隔离待复核"))
        if len(rows) == 1 and width == 1:
            reasons.append(("flat_table", "表格已压平，行列对应尚未恢复"))
        elif rows and width:
            empty = sum(not str(c).strip() for r in rows for c in r)
            missing = sum(width - len(r) for r in rows)
            if (empty + missing) / (len(rows) * width) >= 0.5:
                reasons.append(("sparse_table", "表格空格较多，可能是合并单元格、流程图或识别不完整"))
            if any(len(r) != width for r in rows):
                reasons.append(("ragged_table", "表格各行列数不一致"))
        meta = block.setdefault("metadata", {})
        meta["needs_review"] = bool(reasons)
        meta["review_reasons"] = [code for code, _ in reasons]
        for code, message in reasons:
            issues.append({"code": code, "message": message,
                           "block_id": block.get("id"), "page_no": block.get("page_no"),
                           "bbox": meta.get("bbox")})
    quality = parsed.setdefault("quality", {})
    parsed_meta = parsed.get("metadata") or {}
    if parsed_meta.get("page_numbers_known") is not None:
        quality["page_numbers_known"] = bool(parsed_meta["page_numbers_known"])
    unrecognized_scan = sorted({
        int(p)
        for p in (quality.get("unrecognized_scan_pages") or parsed_meta.get("unrecognized_scan_pages") or [])
    })
    if unrecognized_scan:
        quality["unrecognized_scan_pages"] = unrecognized_scan
        issues.append({
            "code": "unrecognized_scan_pages",
            "message": (
                f"第 {'、'.join(map(str, unrecognized_scan))} 页为扫描图片页且未能识别出有效正文，"
                "请使用「强制全文 OCR 重扫」或对照原页复核"
            ),
            "block_id": None,
            "page_no": unrecognized_scan[0] if len(unrecognized_scan) == 1 else None,
            "bbox": None,
        })
    embedded_images = int(parsed_meta.get("embedded_image_count") or quality.get("embedded_image_count") or 0)
    if embedded_images > 0:
        quality["embedded_image_count"] = embedded_images
        issues.append({
            "code": "docx_embedded_images",
            "message": f"文档包含 {embedded_images} 处内嵌图片（可能含流程图或截图表格），图片内文字未参与解析，请对照原文核对",
            "block_id": None,
            "page_no": None,
            "bbox": None,
        })
    nested_tables = int(parsed_meta.get("nested_table_count") or quality.get("nested_table_count") or 0)
    if nested_tables > 0:
        quality["nested_table_count"] = nested_tables
        issues.append({
            "code": "docx_nested_tables",
            "message": f"文档包含 {nested_tables} 处嵌套表格，内层表格已递归提取并展平入外层单元格（保留结构元数据），请对照原文核对",
            "block_id": None,
            "page_no": None,
            "bbox": None,
        })
    tables = [b.get("table") or [] for b in parsed.get("blocks") or [] if b.get("type") == "table"]
    candidate_tables = sum(
        1 for b in parsed.get("blocks") or []
        if b.get("type") == "table" and (b.get("metadata") or {}).get("table_recovery_candidate")
    )
    quality["table_count"] = len(tables)
    quality["block_count"] = len(expanded)
    quality["text_block_count"] = len(expanded) - len(tables)
    quality["has_tables"] = bool(tables)
    quality["flat_table_count"] = sum(len(t) == 1 and len(t[0]) == 1 for t in tables)
    if candidate_tables:
        quality["table_recovery_candidate_count"] = candidate_tables
    else:
        quality.pop("table_recovery_candidate_count", None)
    quality.pop("extraction_scope", None)
    quality["issues"] = issues
    quality["needs_review"] = bool(issues or quality.get("dropped_pages"))
    quality["review_block_count"] = len({i["block_id"] for i in issues if i.get("block_id") is not None})
    quality["score_kind"] = "readability_not_accuracy"
    update_extraction_gate(quality)
    return issues
