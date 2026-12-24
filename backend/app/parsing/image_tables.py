"""Read only the text columns of a ruled image, preserving photo coordinates."""
from __future__ import annotations

import logging
import re
from statistics import mean
import threading

logger = logging.getLogger(__name__)
_OCR_LOCK = threading.Lock()
_OCR_INSTANCE = None


def _get_ocr():
    global _OCR_INSTANCE
    if _OCR_INSTANCE is None:
        with _OCR_LOCK:
            if _OCR_INSTANCE is None:
                from rapidocr import RapidOCR
                _OCR_INSTANCE = RapidOCR()
    return _OCR_INSTANCE


def _axes(mask, dim):
    import cv2
    import numpy as np

    length = mask.shape[dim]
    shape = (1, length//2) if dim == 0 else (length//2, 1)
    lines = cv2.morphologyEx(mask, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_RECT, shape))
    indices = np.flatnonzero(lines.mean(axis=dim) > 150)
    if len(indices) < 3:
        return []
    width = mask.shape[1-dim]
    # A dark photograph may itself cover most of the image height. Only
    # narrow connected bands can be ruling lines.
    cuts = [int(round(band.mean())) for band in np.split(indices, np.flatnonzero(np.diff(indices) > 1)+1)
            if len(band) <= max(4, width*.012)]
    if (not 3 <= len(cuts) <= 80 or cuts[0] > .04*width or cuts[-1] < .96*width
            or min(b-a for a, b in zip(cuts, cuts[1:])) < 15):
        return []
    return cuts


def _grid(gray):
    import cv2

    mask = cv2.threshold(gray, 200, 255, cv2.THRESH_BINARY_INV)[1]
    xs, ys = _axes(mask, 0), _axes(mask, 1)
    if not xs or not ys:
        return []
    # All verticals must be intact. Support missing horizontal segments
    # only when the entire cell edge is absent (vertical merge).
    if any(mask[ys[0]:ys[-1], max(0, x-2):x+3].max(axis=1).mean() < 230 for x in xs):
        return []
    cells = []
    for ci, (x, right) in enumerate(zip(xs, xs[1:])):
        borders = []
        for i, y in enumerate(ys):
            coverage = mask[max(0, y-2):y+3, x+4:right-4].max(axis=0).mean()
            if coverage > 230:
                borders.append(i)
            elif coverage > 30:
                return []
        if borders[:2] != [0, 1] or borders[-1] != len(ys)-1:
            return []
        for i, end in zip(borders, borders[1:]):
            box = (x, ys[i], right, ys[end])
            inside = gray[ys[i]+4:ys[end]-4, x+4:right-4]
            cells.append((i, ci, end-i, box, (inside < 115).mean() > .26))
    return cells


def recover_image_table(page, region, ocr=None):
    """OCR only the text cells. Preserve photos by page coordinates."""
    import fitz

    photos = [fitz.Rect(i["bbox"]) for i in page.get_image_info()
              if (fitz.Rect(i["bbox"]) & region).get_area() > region.get_area() * .90]
    if len(photos) != 1 or page.get_text("text", clip=region).strip():
        return None
    area = photos[0]
    if area.get_area() > region.get_area()*1.12 or area.is_empty:
        return None
    try:
        first_scale = min(2.1, 1800 / max(area.width, area.height))
        if ocr is None:
            ocr = _get_ocr()
        result = _read(page, area, first_scale, ocr)
        if not result:
            return None
        second_scale = min(2.6, 2100 / max(area.width, area.height))
        try:
            other = _read(page, area, second_scale, ocr, clean=True)
            result["text_consistent"] = _agree(result, other)
            if other:
                result["second_scale"] = second_scale
                result["second_cells"] = other["cells"]
                if not result["text_consistent"]:
                    result["second_table"] = other["table"]
        except Exception as exc:
            logger.warning("Image cross-check failed on page %d: %s", page.number+1, exc)
        return result
    except Exception as exc:
        logger.warning("Optional image grid recovery failed on page %d: %s", page.number+1, exc)
        return None


def _ocr_key(text):
    # Ignore spaces at a CJK boundary, never between numbers or Latin words.
    return re.sub(r"(?<=[\u3400-\u9fff]) +| +(?=[\u3400-\u9fff])", "", text)


def _agree(first, other):
    """Two independent renderings with the same OCR model. No fuzzy text matching."""
    if not other or other["scale"] < first["scale"]*1.1 or len(first["cells"]) != len(other["cells"]):
        return False
    photos = [c for c in first["cells"] if c["kind"] == "image"]
    if (not photos or len({c["column"] for c in photos}) != 1
            or [c["row"] for c in photos] != list(range(1, len(first["table"])))
            or any(c["rowspan"] != 1 for c in photos)):
        return False
    title = first["table"][0][photos[0]["column"]]
    if not re.fullmatch(r"图像|图片|照片|影像|示意图|images?|photos?", title.strip(), re.I):
        return False
    for a, b in zip(first["cells"], other["cells"]):
        if any(a[k] != b[k] for k in ("row", "column", "rowspan", "kind")):
            return False
        if max(abs(x-y) for x,y in zip(a["bbox"], b["bbox"])) > 1.5:
            return False
        if a["kind"] == "image":
            continue
        if (not a["text"].strip() or _ocr_key(a["text"]) != _ocr_key(b["text"])
                or not all(.90 <= (cell["min_score"] or 0) <= cell["score"] <= 1 and cell["score"] >= .97
                           for cell in (a, b))):
            return False
    return True


def _read(page, area, scale, ocr, clean=False):
    import cv2
    import fitz
    import numpy as np

    pix = page.get_pixmap(matrix=fitz.Matrix(scale, scale), clip=area, colorspace=fitz.csRGB)
    rgb = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, 3).copy()
    cells = _grid(cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY))
    if not cells or not any(c[4] for c in cells):
        return None
    for _, _, _, (x, y, x1, y1), photo in cells:
        if photo:
            rgb[y+2:y1-2, x+2:x1-2] = 255
    if clean:
        # Suppress faint watermarks on the second pass only. Any missing
        # text relative to the unmodified reading disqualifies the table.
        rgb[rgb.min(axis=2) > 185] = 255
    result = ocr(rgb)
    if result.boxes is None or not result.txts or result.scores is None:
        return None
    if not len(result.boxes) == len(result.txts) == len(result.scores):
        return None
    tokens = {}
    for box, text, score in zip(result.boxes, result.txts, result.scores):
        cx, cy = np.asarray(box).mean(axis=0)
        matches = [(r, c) for r, c, _, (x, y, x1, y1), photo in cells
                   if x < cx < x1 and y < cy < y1 and not photo]
        if len(matches) != 1:
            return None
        tokens.setdefault(matches[0], []).append((float(cy), float(cx), text, float(score)))
    matrix = [[""] * (max(c[1] for c in cells)+1) for _ in range(max(c[0]+c[2] for c in cells))]
    evidence = []
    for ri, ci, span, (x, y, right, bottom), photo in cells:
        parts = sorted(tokens.get((ri, ci), []))
        value = "[图像]" if photo else "\n".join(line[2] for line in parts)
        matrix[ri][ci] = value
        evidence.append(dict(row=ri, column=ci, rowspan=span, text=value, page_no=page.number+1,
                             min_score=min(t[3] for t in parts) if parts else None,
                             kind="image" if photo else "ocr", score=mean(t[3] for t in parts) if parts else None,
                             bbox=[(pix.x+x)/scale, (pix.y+y)/scale, (pix.x+right)/scale, (pix.y+bottom)/scale]))
    if not all(matrix[0]) or any(c[4] for c in cells if c[0] == 0):
        return None
    return {"scale": scale, "table": matrix, "cells": evidence, "method": "raster_ruled_ocr"}
