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
# Visible CJK / Latin / digit characters (content that is clearly text).
_VISIBLE_PATTERN = re.compile(r"[\u4e00-\u9fff\u3040-\u30ff\uac00-\ud7afA-Za-z0-9]")


def _text_of(blocks: list[ParseBlock]) -> str:
    return "\n".join(b.text for b in blocks if b.type != BLOCK_TABLE)


def assess_quality(
    blocks: list[ParseBlock],
    char_count: int | None = None,
    source_page_count: int | None = None,
    processed_page_count: int | None = None,
    failed_pages: list[int] | None = None,
) -> dict[str, Any]:
    """Compute quality metrics for a parsed document.

    Returns a dict compatible with the legacy `quality` block plus:
    - garbled_ratio: ratio of replacement/control chars in visible text
    - empty_page_ratio: ratio of pages with no extractable text
    - score: 0..1 overall readability score
    """
    text = _text_of(blocks)
    if char_count is None:
        char_count = len(text)

    garbled = len(_GARBLED_PATTERN.findall(text))
    visible = len(_VISIBLE_PATTERN.findall(text))
    garbled_ratio = round(garbled / max(len(text), 1), 4)

    page_nos = {b.page_no for b in blocks}
    pages_with_text = {b.page_no for b in blocks if (b.text.strip() or (b.type == BLOCK_TABLE and b.table))}
    observed_page_count = max(page_nos, default=0)
    effective_page_count = source_page_count or observed_page_count
    if processed_page_count is None:
        processed_page_count = observed_page_count
    coverage_ratio = round(
        processed_page_count / max(source_page_count, 1), 4
    ) if source_page_count else 1.0
    empty_page_ratio = round(
        1 - len(pages_with_text) / max(effective_page_count, 1), 4
    )

    table_count = sum(1 for b in blocks if b.type == BLOCK_TABLE)
    heading_count = sum(1 for b in blocks if b.type == BLOCK_HEADING)

    # Readability score: content presence, structure, noise.
    score = 0.0
    if visible > 0:
        score += 0.5
    if char_count >= 200:
        score += 0.2
    if table_count > 0 or heading_count > 1:
        score += 0.2
    if garbled_ratio <= 0.02 and empty_page_ratio <= 0.3 and coverage_ratio >= 0.98:
        score += 0.1
    score = round(min(score, 1.0), 2)

    return {
        "page_count": effective_page_count,
        "source_page_count": source_page_count or effective_page_count,
        "processed_page_count": processed_page_count,
        "coverage_ratio": coverage_ratio,
        "failed_pages": sorted(set(failed_pages or [])),
        "block_count": len(blocks),
        "text_block_count": sum(1 for b in blocks if b.type != BLOCK_TABLE),
        "table_count": table_count,
        "char_count": char_count,
        "has_text": visible > 0,
        "has_tables": table_count > 0,
        "garbled_ratio": garbled_ratio,
        "empty_page_ratio": empty_page_ratio,
        "score": score,
    }


def is_garbled(quality: dict[str, Any], threshold: float = 0.05) -> bool:
    """True when the document is likely a scanned/encoded mess."""
    return float(quality.get("garbled_ratio") or 0) > threshold


def is_low_quality(quality: dict[str, Any], threshold: float = 0.3) -> bool:
    """True when the overall readability score is below the threshold."""
    coverage = quality.get("coverage_ratio")
    if coverage is not None and float(coverage) < 0.98:
        return True
    return float(quality.get("score") or 0) < threshold
