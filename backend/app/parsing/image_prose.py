"""Read raster inserts on electronic PDF pages, separately from the page OCR path."""
from __future__ import annotations

import logging
import re
from threading import Lock

from app.parsing.image_tables import _get_ocr, _ocr_key

logger = logging.getLogger("zoe-cdss")
_RUN_LOCK = Lock()


def _read(page, rect, scale):
    import fitz
    import numpy as np

    pix = page.get_pixmap(matrix=fitz.Matrix(scale, scale), clip=rect,
                          colorspace=fitz.csRGB, alpha=False)
    rgb = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, 3)
    if np.ptp(rgb) < 12:
        return []
    with _RUN_LOCK:
        result = _get_ocr()(rgb[:, :, ::-1].copy())
    if not result.txts:
        return []
    rows = []
    for text, score, box in zip(result.txts, result.scores, result.boxes, strict=True):
        coords = np.asarray(box)
        left, top = coords.min(axis=0)
        right, bottom = coords.max(axis=0)
        rows.append((str(text).strip(), float(score), [
            float((left + pix.x) / scale), float((top + pix.y) / scale),
            float((right + pix.x) / scale), float((bottom + pix.y) / scale),
        ]))
    return sorted(rows, key=lambda row: row[2][1])


def _plain_prose(rows):
    """Reject parallel columns, diagram labels and low-confidence fragments."""
    if not rows or any(not (0.94 <= score <= 1) for _, score, _ in rows):
        return False
    for (_, _, first), (_, _, second) in zip(rows, rows[1:]):
        if second[1] < first[3] - (first[3] - first[1]) * 0.25:
            return False
    text = "".join(row[0] for row in rows)
    return (len(text) >= 20 and text.endswith(("。", ".", "！", "!", "？", "?"))
            and not re.search(r"→|↓|↑|←|[|│\t]|(?:^|\n)(?:图|表|Table|Fig)\s*\d", text, re.I))


def recover_image_prose(page, source, known, *, retry_pages=()):
    """Two renderings must agree before a standalone prose insert is usable."""
    import fitz

    if not source["image_boxes"] or not source["text_blocks"] or page.number + 1 in retry_pages:
        return
    occupied = [fitz.Rect(b) for b in known]
    occupied.extend(fitz.Rect(r["bbox"]) for r in source.get("review_regions", []))
    for box in source["image_boxes"]:
        area = fitz.Rect(box) & page.rect
        # Skip icons, full-page scans, known tables and previously read inserts.
        if (area.width < 60 or area.height < 18 or area.get_area() < .005 * page.rect.get_area()
                or area.get_area() >= .88 * page.rect.get_area()
                or any((area & old).get_area() >= .8 * area.get_area() for old in occupied)):
            continue
        occupied.append(area)
        # An image may be covered by a searchable text layer. Never append
        # that same layer a second time as an OCR-generated fact.
        existing = page.get_text("text", clip=area).strip()
        rows = []
        other = []
        failed = False
        try:
            scale = min(2.0, 1500 / max(area.width, area.height))
            rows = _read(page, area, scale)
            other = _read(page, area, scale * 1.35)
        except Exception as exc:
            logger.warning("Image OCR failed on page %s: %s", page.number + 1, type(exc).__name__)
            failed = True
        if not rows and not other and not failed:
            continue
        text = "\n".join(row[0] for row in rows or other)
        if text and re.sub(r"\s+", "", text) in re.sub(r"\s+", "", existing):
            continue
        region = {"bbox": list(area), "text": text, "method": "rapidocr_region"}
        if (not existing and _plain_prose(rows) and _plain_prose(other)
                and [_ocr_key(row[0]) for row in rows] == [_ocr_key(row[0]) for row in other]):
            region["min_confidence"] = min(row[1] for row in rows + other)
            source.setdefault("image_prose", []).append(region)
        else:
            region.update(code="image_ocr_uncertain", caption="图片文字识别失败" if failed else "图片文字或版面不确定")
            if rows and other:
                region["alternate_text"] = "\n".join(row[0] for row in other)
            source.setdefault("review_regions", []).append(region)
