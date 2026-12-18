"""Parse quality self-check.

Scores a parsed document so the router can decide whether to retry with a
stronger engine (e.g. OCR) or surface a human-readable warning. All metrics
are additive to the legacy `quality` dict.
"""

from __future__ import annotations

import re
from typing import Any

from app.parsing.base import BLOCK_HEADING, BLOCK_TABLE, ParseBlock

# Replacement char / control chars / mojibake markers.
_GARBLED_PATTERN = re.compile(r"[\ufffd\u0000-\u0008\u000b\u000c\u000e-\u001f]")
# Private Use Area (U+E000..U+EFFF): missing-ToUnicode CMap glyphs in CJK PDFs
# frequently land here; U+F020..U+F0FF is excluded because Wingdings/Symbol bullets live there.
_PUA_PATTERN = re.compile(r"[\ue000-\uefff]")
# Visible CJK / Latin / digit characters (content that is clearly text).
_VISIBLE_PATTERN = re.compile(r"[\u4e00-\u9fff\u3040-\u30ff\uac00-\ud7afA-Za-z0-9]")


def _text_of(blocks: list[ParseBlock]) -> str:
    """Collect readable text across both prose and table blocks.

    Table-only clinical documents (scoring tables, dosing tables) carry all
    their readable text inside `block.table`; excluding tables caused them to
    score 0.2 and hard-fail the quality gate despite clean extraction.
    """
    parts: list[str] = []
    for b in blocks:
        if b.type == BLOCK_TABLE:
            if b.text and b.text != "表格":
                parts.append(b.text)
            if b.table:
                for row in b.table:
                    row_text = " ".join(str(cell).strip() for cell in row if str(cell).strip())
                    if row_text:
                        parts.append(row_text)
        elif b.text:
            parts.append(b.text)
    return "\n".join(parts)


def _block_pages(block: ParseBlock) -> set[int]:
    """All 1-based page numbers covered by a block (including cross-page merges)."""
    pages: set[int] = set()
    if block.page_no:
        pages.add(int(block.page_no))
    meta = block.metadata or {}
    merged = meta.get("merged_from_pages")
    if isinstance(merged, list):
        for p in merged:
            try:
                pages.add(int(p))
            except (TypeError, ValueError):
                pass
    page_range = meta.get("page_range")
    if isinstance(page_range, (list, tuple)) and len(page_range) == 2:
        try:
            start_p, end_p = int(page_range[0]), int(page_range[1])
            if 1 <= start_p <= end_p:
                pages.update(range(start_p, end_p + 1))
        except (TypeError, ValueError):
            pass
    return pages


def assess_quality(
    blocks: list[ParseBlock],
    char_count: int | None = None,
    source_page_count: int | None = None,
    processed_page_count: int | None = None,
    failed_pages: list[int] | None = None,
    dropped_pages: list[int] | None = None,
    image_heavy_pages: list[int] | None = None,
    blank_pages: list[int] | None = None,
    page_numbers_known: bool | None = None,
    embedded_image_count: int | None = None,
) -> dict[str, Any]:
    """Compute quality metrics for a parsed document.

    Returns a dict compatible with the legacy `quality` block plus:
    - garbled_ratio: ratio of replacement/control chars in visible text
    - empty_page_ratio: ratio of pages with no extractable text
    - score: 0..1 overall readability score

    dropped_pages：降级路径（docling 不可用）按设计丢弃的失败页。
    回归：router 注释曾声称 fitz 双栏失败页 "dropped by design"，但
    is_low_quality 的 coverage_ratio<0.98 一票否决让这类文档整档硬失败，
    与注释意图矛盾。丢弃页计入 effective_coverage_ratio（覆盖+有意丢弃），
    豁免一票否决；coverage_ratio 本身保持诚实口径不篡改。
    """
    text = _text_of(blocks)
    if char_count is None:
        char_count = len(text)

    garbled_ctrl = len(_GARBLED_PATTERN.findall(text))
    pua_chars = len(_PUA_PATTERN.findall(text))
    garbled = garbled_ctrl + pua_chars
    visible = len(_VISIBLE_PATTERN.findall(text))
    garbled_ratio = round(garbled / max(len(text), 1), 4)

    page_nos: set[int] = set()
    pages_with_text: set[int] = set()
    page_visible_chars: dict[int, int] = {}
    for b in blocks:
        b_pages = _block_pages(b)
        page_nos.update(b_pages)
        block_text = _text_of([b])
        block_visible = len(_VISIBLE_PATTERN.findall(block_text))
        if b.text.strip() or (b.type == BLOCK_TABLE and b.table):
            pages_with_text.update(b_pages)
        if block_visible > 0:
            for p in b_pages:
                page_visible_chars[p] = page_visible_chars.get(p, 0) + block_visible
    observed_page_count = max(page_nos, default=0)
    effective_page_count = source_page_count or observed_page_count
    if processed_page_count is None:
        processed_page_count = observed_page_count
    coverage_ratio = round(
        processed_page_count / max(source_page_count, 1), 4
    ) if source_page_count else 1.0
    content_page_count = len(pages_with_text)
    content_coverage_ratio = round(
        content_page_count / max(effective_page_count, 1), 4
    )
    empty_page_ratio = round(
        1 - content_page_count / max(effective_page_count, 1), 4
    )

    table_count = sum(1 for b in blocks if b.type == BLOCK_TABLE)
    flat_table_count = sum(
        1
        for b in blocks
        if b.type == BLOCK_TABLE
        and b.table
        and len(b.table) == 1
        and len(b.table[0]) == 1
    )
    heading_count = sum(1 for b in blocks if b.type == BLOCK_HEADING)

    # 长文本块重复率（检测局部回补未替换原页等结构性重复异常）。
    long_keys: list[str] = []
    for b in blocks:
        if b.type == BLOCK_TABLE:
            continue
        compact = re.sub(r"\s+", "", b.text or "")
        if len(compact) >= 40:
            long_keys.append(compact[:80])
    duplicate_blocks = len(long_keys) - len(set(long_keys))
    duplicate_block_ratio = round(duplicate_blocks / max(len(long_keys), 1), 4) if long_keys else 0.0
    img_pages = sorted({int(p) for p in (image_heavy_pages or [])})

    # 有意丢弃页（降级路径）计入有效覆盖：coverage_ratio 保持诚实，
    # effective_coverage_ratio = 覆盖 + 丢弃，用于一票否决豁免与奖励项。
    dropped = sorted({int(p) for p in (dropped_pages or [])})
    dropped_set = set(dropped)
    blank = sorted({
        int(p) for p in (blank_pages or [])
        if int(p) not in pages_with_text and int(p) not in img_pages
    })
    unrecognized_scan_pages = sorted({
        p for p in img_pages
        if p not in dropped_set and page_visible_chars.get(p, 0) < 20
    })
    effective_coverage = coverage_ratio
    if dropped and source_page_count:
        dropped_ratio = min(
            len(set(dropped) & set(range(1, source_page_count + 1)))
            / max(source_page_count, 1),
            1.0,
        )
        effective_coverage = round(min(1.0, coverage_ratio + dropped_ratio), 4)

    # Readability score: content presence, structure, noise.
    score = 0.0
    if visible > 0:
        score += 0.5
    if char_count >= 200:
        score += 0.2
    if table_count > 0 or heading_count > 1:
        score += 0.2
    if empty_page_ratio <= 0.3 and effective_coverage >= 0.98:
        score += 0.1
    # 回归：mojibake 曾只通过 +0.1 奖励项间接影响得分，乱码文档仍能拿高分
    # 绕过质量闸。乱码惩罚权重提升到 0.3（0.1 → 0.3）。
    if garbled_ratio > 0.02:
        score = round(max(score - 0.3, 0.0), 2)
    # 空页占比超过 30% 时按比例连续扣分（避免大半空页仍拿 0.9 高分绕过 OCR 重试）。
    if effective_page_count >= 2 and empty_page_ratio > 0.3:
        empty_penalty = round(min(0.45, (empty_page_ratio - 0.3) * 0.7), 2)
        score = round(max(score - empty_penalty, 0.0), 2)
    # 退化 1×1 表格或明显重复页时按比例扣分，避免坏产物依然拿高分。
    if table_count > 0 and flat_table_count > 0:
        flat_ratio = flat_table_count / table_count
        if flat_ratio >= 0.5:
            flat_penalty = round(min(0.3, flat_ratio * 0.3), 2)
            score = round(max(score - flat_penalty, 0.0), 2)
    if duplicate_block_ratio >= 0.2:
        dup_penalty = round(min(0.35, duplicate_block_ratio * 0.6), 2)
        score = round(max(score - dup_penalty, 0.0), 2)
    score = round(min(score, 1.0), 2)
    # 回归：is_garbled 此前全仓零调用（死代码）；明确乱码直接判低质，
    # 触发 router 的 OCR 重试 / 硬失败路径。
    if is_garbled({"garbled_ratio": garbled_ratio}):
        score = min(score, 0.1)

    result: dict[str, Any] = {
        "page_count": effective_page_count,
        "source_page_count": source_page_count or effective_page_count,
        "processed_page_count": processed_page_count,
        "content_page_count": content_page_count,
        "coverage_ratio": coverage_ratio,
        "content_coverage_ratio": content_coverage_ratio,
        "effective_coverage_ratio": effective_coverage,
        "dropped_pages": dropped,
        "failed_pages": sorted(set(failed_pages or [])),
        "blank_pages": blank,
        "unrecognized_scan_pages": unrecognized_scan_pages,
        "block_count": len(blocks),
        "text_block_count": sum(1 for b in blocks if b.type != BLOCK_TABLE),
        "table_count": table_count,
        "flat_table_count": flat_table_count,
        "duplicate_block_ratio": duplicate_block_ratio,
        "image_heavy_pages": img_pages,
        "char_count": char_count,
        "has_text": visible > 0,
        "has_tables": table_count > 0,
        "garbled_ratio": garbled_ratio,
        "pua_char_count": pua_chars,
        "empty_page_ratio": empty_page_ratio,
        "score": score,
    }
    if page_numbers_known is not None:
        result["page_numbers_known"] = bool(page_numbers_known)
    if embedded_image_count:
        result["embedded_image_count"] = int(embedded_image_count)
    return result


def is_garbled(quality: dict[str, Any], threshold: float = 0.05) -> bool:
    """True when the document is likely a scanned/encoded mess."""
    return float(quality.get("garbled_ratio") or 0) > threshold


def is_low_quality(quality: dict[str, Any], threshold: float = 0.3) -> bool:
    """True when the overall readability score is below the threshold."""
    return bool(explain_low_quality(quality, threshold))


def explain_low_quality(quality: dict[str, Any], threshold: float = 0.3) -> list[str]:
    """Return human-readable reasons why `quality` failed the gate (empty = pass)."""
    reasons: list[str] = []
    # 回归：一票否决用 effective_coverage_ratio——降级路径按设计丢弃的页
    # （dropped_pages）不应再把整档打成低质硬失败。
    coverage = quality.get("effective_coverage_ratio", quality.get("coverage_ratio"))
    if coverage is not None and float(coverage) < 0.98:
        raw_cov = quality.get("coverage_ratio")
        failed = quality.get("failed_pages") or []
        reasons.append(
            f"有效页覆盖率不足（effective={coverage}，raw={raw_cov}，要求 ≥ 0.98，失败页 {failed}）"
        )
    # 回归（复查实报）：10 页只读到 1 页时 coverage 0.1 + dropped 0.9，
    # effective 被丢弃页补到 1.0 照样过闸——丢弃占比超 20% 属灾难性缺页
    # （复查复现 10 页读 7 页=30% 仍放行），必须硬失败；小幅丢弃豁免的
    # 初衷只覆盖零星双栏/表格页。
    dropped = quality.get("dropped_pages") or []
    source_pages = int(quality.get("source_page_count") or 0)
    if dropped and source_pages and len(dropped) / source_pages > 0.2:
        ratio_pct = round(len(dropped) / source_pages * 100, 1)
        reasons.append(
            f"缺失/丢弃页占比过高（{len(dropped)}/{source_pages} 页 = {ratio_pct}%，上限 20%，丢弃页 {dropped}）"
        )
    score = float(quality.get("score") or 0)
    if is_garbled(quality):
        reasons.append(
            f"乱码率过高（garbled_ratio={quality.get('garbled_ratio')} > 0.05）"
        )
    elif score < threshold:
        reasons.append(f"可读性评分低于阈值（score={score} < {threshold}）")
    return reasons
