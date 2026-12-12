"""Document-level post-processing for parsed results (CPU-only, deterministic).

Runs after engine parsing + local table recovery and before quality gating so
the downstream chunker and extractor receive a cleaner, structurally unified
document tree:
1. PDF native TOC (bookmarks) extraction and heading level enrichment.
2. Cross-page continuation table merging (deduplicating repeated headers).
3. Cross-page broken paragraph stitching (re-joining mid-sentence page breaks).
"""

from __future__ import annotations

import logging
import re
from pathlib import Path
from typing import Any

from app.parsing.base import (
    BLOCK_HEADING,
    BLOCK_LIST,
    BLOCK_TABLE,
    BLOCK_TEXT,
    ParseBlock,
    ParseResult,
    normalize_noise,
)

logger = logging.getLogger("zoe-cdss")

# Single-line decorative page numbers / running headers that commonly sit
# between a table's bottom on page N and its continuation on page N+1.
_PAGE_NUM_RE = re.compile(r"^[-—·•]?\s*\d{1,4}\s*[-—·•]?$")
_JOURNAL_HEAD_RE = re.compile(
    r"^(?:[-—·•]\s*\d{1,4}\s*[-—·•]\s*)?"
    r"(?:[\u4e00-\u9fff]{2,}(?:杂志|期刊|学报)|Chinese\s+[A-Za-z]+\s*[A-Za-z]*)"
    r"(?:[（(][^）)]{1,16}[）)])?"
    r"\s*[，,．.:：\s]*"
    r"(?:\d{4}\s*年|Vol\.?\s*\d+|第\s*\d+\s*卷|总第\s*\d+\s*期)",
    re.IGNORECASE,
)
_CONTINUATION_HINT_RE = re.compile(
    r"(?:续表|（续）|\(续\)|（续表）|\(续表\)|continued|cont\.)",
    re.IGNORECASE,
)
_TABLE_NUM_RE = re.compile(r"^(?:续\s*)?(?:表|Table)\s*([0-9０-９]+)", re.IGNORECASE)
_FULLWIDTH_DIGITS = str.maketrans("０１２３４５６７８９", "0123456789")
_SENTENCE_END_CHARS = ("。", "！", "？", "；", "：", ".", "!", "?", ";", ":")
_CLOSING_END_RE = re.compile(r"[。！？；.!?;][\"'”’）)\]}》】]*$")
_LIST_START_RE = re.compile(
    r"^(?:[•·●▪\-—*]\s+|(?:\d{1,2}|[a-zA-Z])[.、．)）]\s+|"
    r"[（(](?:\d{1,2}|[一二三四五六七八九十])[）)]\s*)"
)
_CJK_RE = re.compile(r"[\u4e00-\u9fff]")


def _norm_key(text: str) -> str:
    return re.sub(r"\s+", "", normalize_noise(text or "")).lower()


def _table_number(caption: str) -> str | None:
    cleaned = (caption or "").translate(_FULLWIDTH_DIGITS).strip()
    m = _TABLE_NUM_RE.match(cleaned)
    return m.group(1) if m else None


def _is_ignorable_page_divider(block: ParseBlock, repeating_keys: set[str]) -> bool:
    """True when a block between two adjacent pages is just a header/footer/page number."""
    if block.type != BLOCK_TEXT:
        return False
    text = (block.text or "").strip()
    if not text:
        return True
    if "\n" in text:
        return False
    if _PAGE_NUM_RE.match(text):
        return True
    header = _JOURNAL_HEAD_RE.match(text)
    if header and not re.search(r"[\u4e00-\u9fff]", re.sub(r"[年月第卷期总]", "", text[header.end():])):
        return True
    if len(text) <= 80 and _running_key(text) in repeating_keys:
        return True
    return False


def _running_key(text: str) -> str:
    return re.sub(r"\s+", "", re.sub(r"\d+", "#", text or ""))


def _detect_repeating_keys(blocks: list[ParseBlock]) -> set[str]:
    """Identify short text lines repeated across >= 40% of pages (>= 3 pages)."""
    pages = {b.page_no for b in blocks if b.page_no}
    if len(pages) < 3:
        return set()
    seen: dict[str, set[int]] = {}
    for b in blocks:
        if b.type not in (BLOCK_TEXT, BLOCK_LIST):
            continue
        text = (b.text or "").strip()
        if not text or len(text) > 80 or "\n" in text:
            continue
        seen.setdefault(_running_key(text), set()).add(b.page_no)
    threshold = max(3, int(len(pages) * 0.4 + 0.999))
    return {k for k, pset in seen.items() if len(pset) >= threshold}


def extract_pdf_toc(file_path: Path) -> list[dict[str, Any]]:
    """Read native PDF outline/bookmarks via PyMuPDF without loading heavy models."""
    if file_path.suffix.lower() != ".pdf":
        return []
    try:
        import fitz
    except ImportError:
        return []
    entries: list[dict[str, Any]] = []
    try:
        with fitz.open(str(file_path)) as doc:
            raw_toc = doc.get_toc(simple=True) or []
        for item in raw_toc:
            if not isinstance(item, (list, tuple)) or len(item) < 3:
                continue
            level_raw, title_raw, page_raw = item[0], item[1], item[2]
            title = normalize_noise(str(title_raw or ""))
            if not title or len(title) > 120:
                continue
            try:
                level = max(1, min(6, int(level_raw)))
                page_no = max(1, int(page_raw))
            except (TypeError, ValueError):
                continue
            entries.append({"level": level, "title": title, "page_no": page_no})
    except Exception as exc:
        logger.debug("pdf toc extraction skipped (%s): %s", file_path.name, exc)
    return entries


def apply_pdf_toc(
    blocks: list[ParseBlock], toc: list[dict[str, Any]]
) -> int:
    """Enrich heading levels (and promote missed exact TOC lines) from PDF bookmarks.

    Returns the number of blocks updated.
    """
    if not toc or not blocks:
        return 0
    # Index TOC entries by (page_no, normalized_title) and by normalized_title alone.
    by_page_key: dict[tuple[int, str], int] = {}
    by_key: dict[str, int] = {}
    for item in toc:
        key = _norm_key(item.get("title", ""))
        if len(key) < 2:
            continue
        lvl = max(1, min(6, int(item.get("level") or 1)))
        page_no = int(item.get("page_no") or 0)
        if page_no > 0:
            by_page_key.setdefault((page_no, key), lvl)
        by_key.setdefault(key, lvl)

    updated = 0
    for block in blocks:
        if block.type == BLOCK_TABLE:
            continue
        text = (block.text or "").strip()
        if not text or "\n" in text or len(text) > 120:
            continue
        key = _norm_key(text)
        matched_level = by_page_key.get((block.page_no, key))
        if matched_level is None and block.type == BLOCK_HEADING:
            matched_level = by_key.get(key)
        if matched_level is None:
            continue
        if block.type != BLOCK_HEADING:
            block.type = BLOCK_HEADING
            block.level = matched_level
            block.metadata = dict(block.metadata or {})
            block.metadata["content_type"] = "heading"
            block.metadata["toc_promoted"] = True
            updated += 1
        elif block.level != matched_level:
            block.level = matched_level
            block.metadata = dict(block.metadata or {})
            block.metadata["toc_level"] = matched_level
            updated += 1
    return updated


def _rows_similar(row_a: list[str], row_b: list[str]) -> bool:
    """Only exact normalized headers are safe to remove as duplicates."""
    if len(row_a) != len(row_b) or not row_a:
        return False
    norm_a = [_norm_key(c) for c in row_a]
    norm_b = [_norm_key(c) for c in row_b]
    return norm_a == norm_b and any(norm_a)


def _can_merge_tables(prev: ParseBlock, nxt: ParseBlock) -> bool:
    """Decide whether `nxt` on page N+1 is a continuation of `prev` on page N."""
    if prev.type != BLOCK_TABLE or nxt.type != BLOCK_TABLE:
        return False
    # Each vector grid has its own page-local cell coordinates and review
    # status. Concatenating rows would detach them from that evidence.
    if any((b.metadata or {}).get("native_matrix") for b in (prev, nxt)):
        return False
    if not prev.table or not nxt.table:
        return False
    prev_end_page = int((prev.metadata or {}).get("end_page_no") or prev.page_no or 0)
    if nxt.page_no != prev_end_page + 1:
        return False

    # Require multi-column matrices with matching column count.
    prev_cols = max((len(r) for r in prev.table), default=0)
    nxt_cols = max((len(r) for r in nxt.table), default=0)
    if prev_cols < 2 or prev_cols != nxt_cols:
        return False
    if prev.section_title and nxt.section_title and prev.section_title != nxt.section_title:
        return False

    prev_cap = (prev.text or "").strip()
    nxt_cap = (nxt.text or "").strip()
    if prev_cap == "表格":
        prev_cap = ""
    if nxt_cap == "表格":
        nxt_cap = ""

    # Explicit continuation marker ("续表", "表3（续）", "Table 3 (continued)").
    if nxt_cap and _CONTINUATION_HINT_RE.search(nxt_cap):
        prev_num = _table_number(prev_cap)
        nxt_num = _table_number(nxt_cap)
        if prev_num and nxt_num and prev_num != nxt_num:
            return False
        return True

    # Same table number repeated on the next page.
    prev_num = _table_number(prev_cap)
    nxt_num = _table_number(nxt_cap)
    if prev_num and nxt_num and prev_num == nxt_num:
        return True

    # A brand new caption with a different table number is a distinct table.
    if nxt_cap:
        return False

    # Without an explicit caption, require both matching headers and aligned
    # table columns. Matching column counts alone also match unrelated tables.
    prev_box = (prev.metadata or {}).get("bbox")
    next_box = (nxt.metadata or {}).get("bbox")
    if not prev_box or not next_box:
        return False
    aligned = abs(prev_box[0] - next_box[0]) <= 12 and abs(prev_box[2] - next_box[2]) <= 12
    return aligned and _rows_similar(prev.table[0], nxt.table[0])


def merge_cross_page_tables(blocks: list[ParseBlock]) -> tuple[list[ParseBlock], int]:
    """Merge continuation tables spanning consecutive pages.

    Returns (new_blocks, merge_count). Preserves reading order and records
    `page_range` + `end_page_no` + `merged_from_pages` on merged table blocks.
    """
    if len(blocks) < 2:
        return blocks, 0
    repeating_keys = _detect_repeating_keys(blocks)
    out: list[ParseBlock] = []
    merges = 0
    idx = 0
    while idx < len(blocks):
        blk = blocks[idx]
        if blk.type != BLOCK_TABLE or not blk.table:
            out.append(blk)
            idx += 1
            continue

        # Look ahead past ignorable page dividers (page numbers / running heads).
        merged_blk = blk
        j = idx + 1
        while j < len(blocks):
            dividers: list[ParseBlock] = []
            k = j
            while k < len(blocks) and _is_ignorable_page_divider(blocks[k], repeating_keys):
                dividers.append(blocks[k])
                k += 1
            if k >= len(blocks) or not _can_merge_tables(merged_blk, blocks[k]):
                break
            nxt = blocks[k]
            prev_rows = [list(r) for r in (merged_blk.table or [])]
            nxt_rows = [list(r) for r in (nxt.table or [])]
            # Deduplicate repeated header row(s) at the top of the continuation table.
            drop_rows = 0
            if prev_rows and nxt_rows and _rows_similar(prev_rows[0], nxt_rows[0]):
                drop_rows = 1
                # Never infer that row two is another header: it may be a
                # repeated but legitimate medication/dose row.
            merged_blk.table = prev_rows + nxt_rows[drop_rows:]
            meta = dict(merged_blk.metadata or {})
            if drop_rows:
                deduped = list(meta.get("deduped_headers") or [])
                deduped.extend(nxt_rows[:drop_rows])
                meta["deduped_headers"] = deduped
            nxt_cap = (nxt.text or "").strip()
            if nxt_cap and nxt_cap != "表格" and nxt_cap != (merged_blk.text or "").strip():
                merged_caps = list(meta.get("merged_captions") or [])
                if nxt_cap not in merged_caps:
                    merged_caps.append(nxt_cap)
                meta["merged_captions"] = merged_caps
            start_page = int(meta.get("start_page_no") or merged_blk.page_no)
            prev_pages = list(meta.get("merged_from_pages") or [start_page])
            if nxt.page_no not in prev_pages:
                prev_pages.append(nxt.page_no)
            meta["start_page_no"] = start_page
            meta["end_page_no"] = nxt.page_no
            meta["page_range"] = [start_page, nxt.page_no]
            meta["merged_from_pages"] = prev_pages

            # Carry over table footnote from the continuation tail if present.
            nxt_fn = str((nxt.metadata or {}).get("table_footnote") or "").strip()
            if nxt_fn:
                cur_fn = str(meta.get("table_footnote") or "").strip()
                if not cur_fn:
                    meta["table_footnote"] = nxt_fn
                elif nxt_fn not in cur_fn:
                    meta["table_footnote"] = f"{cur_fn}\n{nxt_fn}"

            # Preserve multi-page bboxes for provenance highlighting.
            bboxes = list(meta.get("bboxes") or [])
            if not bboxes and meta.get("bbox"):
                bboxes.append({"page_no": merged_blk.page_no, "bbox": meta["bbox"]})
            nxt_bbox = (nxt.metadata or {}).get("bbox")
            if nxt_bbox:
                bboxes.append({"page_no": nxt.page_no, "bbox": nxt_bbox})
            if bboxes:
                meta["bboxes"] = bboxes

            merged_blk.metadata = meta
            merges += 1
            j = k + 1

        out.append(merged_blk)
        idx = j

    return out, merges


def _should_stitch_paragraphs(prev: ParseBlock, nxt: ParseBlock) -> bool:
    """True when `prev` (end of page N) and `nxt` (start of page N+1) are one broken paragraph."""
    if prev.type != BLOCK_TEXT or nxt.type != BLOCK_TEXT:
        return False
    prev_end_page = int((prev.metadata or {}).get("end_page_no") or prev.page_no or 0)
    if nxt.page_no != prev_end_page + 1:
        return False
    prev_text = (prev.text or "").strip()
    nxt_text = (nxt.text or "").strip()
    if len(prev_text) < 20 or len(nxt_text) < 10:
        return False
    # If prev clearly ended a sentence, it's a normal paragraph boundary.
    if prev_text.endswith(_SENTENCE_END_CHARS) or _CLOSING_END_RE.search(prev_text):
        return False
    # List items or numbered sections starting on next page should not be glued.
    if _LIST_START_RE.match(nxt_text):
        return False
    # Avoid gluing across different explicit sections.
    if prev.section_title and nxt.section_title and prev.section_title != nxt.section_title:
        return False
    # A missed numbered heading is still a boundary, even without whitespace.
    if re.match(r"^(?:\d+(?:\.\d+)+\s*|第[一二三四五六七八九十\d]+[章节]|[一二三四五六七八九十]+[、．])", nxt_text):
        return False
    prev_box = (prev.metadata or {}).get("bbox")
    next_box = (nxt.metadata or {}).get("bbox")
    if not prev_box or not next_box:
        return False
    if abs(prev_box[0] - next_box[0]) > 24:
        return False
    return True


def merge_cross_page_paragraphs(blocks: list[ParseBlock]) -> tuple[list[ParseBlock], int]:
    """Stitch paragraphs split mid-sentence across consecutive page boundaries."""
    if len(blocks) < 2:
        return blocks, 0
    repeating_keys = _detect_repeating_keys(blocks)
    out: list[ParseBlock] = []
    stitched = 0
    idx = 0
    while idx < len(blocks):
        blk = blocks[idx]
        if blk.type != BLOCK_TEXT:
            out.append(blk)
            idx += 1
            continue

        cur = blk
        j = idx + 1
        while j < len(blocks):
            k = j
            while k < len(blocks) and _is_ignorable_page_divider(blocks[k], repeating_keys):
                k += 1
            if k >= len(blocks) or not _should_stitch_paragraphs(cur, blocks[k]):
                break
            nxt = blocks[k]
            left = cur.text.rstrip()
            right = nxt.text.lstrip()
            sep = " " if (left and right and left[-1].isascii() and right[0].isascii()) else ""
            # Remove only a word-wrap hyphen, never a range/sign ("5-10mg").
            if re.search(r"[A-Za-z]{2}-$", left) and right and right[0].isascii() and right[0].islower():
                cur.text = left[:-1] + right
            else:
                cur.text = left + sep + right

            meta = dict(cur.metadata or {})
            start_page = int(meta.get("start_page_no") or cur.page_no)
            meta["start_page_no"] = start_page
            meta["end_page_no"] = nxt.page_no
            meta["page_range"] = [start_page, nxt.page_no]
            bboxes = list(meta.get("bboxes") or [])
            if not bboxes and meta.get("bbox"):
                bboxes.append({"page_no": cur.page_no, "bbox": meta["bbox"]})
            nxt_bbox = (nxt.metadata or {}).get("bbox")
            if nxt_bbox:
                bboxes.append({"page_no": nxt.page_no, "bbox": nxt_bbox})
            if bboxes:
                meta["bboxes"] = bboxes
            cur.metadata = meta
            stitched += 1
            j = k + 1

        out.append(cur)
        idx = j

    return out, stitched


def postprocess_parse_result(
    result: ParseResult,
    file_path: Path | None = None,
    *,
    merge_tables: bool = True,
    merge_paragraphs: bool = True,
) -> dict[str, int]:
    """Run all document-level post-processing passes in place on `result`.

    Returns a compact stats dict recorded into `result.metadata["postprocess"]`.
    """
    stats = {"toc_entries": 0, "toc_updated": 0, "merged_tables": 0, "stitched_paragraphs": 0}
    metadata = dict(result.metadata or {})

    if file_path is not None and file_path.suffix.lower() == ".pdf":
        toc = extract_pdf_toc(file_path)
        if toc:
            metadata["toc"] = toc
            stats["toc_entries"] = len(toc)
            stats["toc_updated"] = apply_pdf_toc(result.blocks, toc)

    if merge_tables:
        result.blocks, stats["merged_tables"] = merge_cross_page_tables(result.blocks)

    if merge_paragraphs:
        result.blocks, stats["stitched_paragraphs"] = merge_cross_page_paragraphs(result.blocks)

    # Refresh sequential order and section_title propagation after merges/promotions.
    current_section = ""
    for order, block in enumerate(result.blocks, start=1):
        block.order = order
        block.metadata = dict(block.metadata or {})
        previous_id = block.metadata.get("block_id")
        if previous_id:
            block.metadata.setdefault("engine_block_id", previous_id)
        block.metadata["block_id"] = f"block_{order}"
        if block.type == BLOCK_HEADING and block.text:
            current_section = block.text
        else:
            block.section_title = current_section

    metadata["postprocess"] = stats
    result.metadata = metadata
    return stats
