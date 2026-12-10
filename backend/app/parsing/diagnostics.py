"""Non-destructive structural diagnostics; readability is not accuracy."""
from __future__ import annotations

from typing import Any
from collections import Counter
from pathlib import Path
import re


def attach_source_evidence(parsed: dict[str, Any], file_path: Path) -> None:
    """Keep the native region text if reconstructed cells lost numeric tokens.

    This is a conservation check, not proof that cells are correctly aligned.
    The original region remains separate from the proposed cell structure.
    """
    if file_path.suffix.lower() != ".pdf":
        return
    import fitz
    from app.parsing.table_rec import extract_pdf_vector_tokens
    with fitz.open(file_path) as doc:
        for block in parsed.get("blocks") or []:
            if block.get("type") != "table":
                continue
            meta = block.setdefault("metadata", {})
            for key in ("source_numbers_missing", "source_characters_missing", "source_regions", "contains_images", "suspected_diagram"):
                meta.pop(key, None)
            boxes = meta.get("bboxes") or [{"page_no": block.get("page_no"), "bbox": meta.get("bbox")}]
            sources = []
            for item in boxes:
                page_no, bbox = item.get("page_no"), item.get("bbox")
                if not bbox or not page_no or not 1 <= page_no <= len(doc):
                    continue
                page = doc[page_no - 1]
                region = fitz.Rect(bbox)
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
            numbers = lambda text: Counter(re.findall(r"(?<![\d.])\d+(?:\.\d+)?(?![\d.])", text))
            original = numbers("\n".join(s["comparison_text"] for s in sources))
            cells = numbers("\n".join(str(c) for r in block.get("table") or [] for c in r))
            missing = original - cells
            glyphs = lambda text: Counter(re.findall(r"[\w√≤≥<>±%µμⅠⅡⅢⅣⅤⅥⅦⅧⅨⅩ+−-]", text.lower()))
            original_text = "\n".join(s["text"] for s in sources)
            rendered_text = str(block.get("text") or "") + "\n" + "\n".join(str(c) for r in block.get("table") or [] for c in r)
            missing_text = glyphs(original_text) - glyphs(rendered_text)
            if missing:
                meta["source_numbers_missing"] = list(missing.elements())
            if missing_text:
                meta["source_characters_missing"] = dict(missing_text)
            if missing or missing_text:
                meta["source_regions"] = sources


def annotate_parse_issues(parsed: dict[str, Any]) -> list[dict[str, Any]]:
    issues: list[dict[str, Any]] = []
    for block in parsed.get("blocks") or []:
        if block.get("type") != "table":
            continue
        rows = block.get("table") or []
        width = max((len(r) for r in rows), default=0)
        reasons = []
        if meta := block.get("metadata"):
            if meta.get("suspected_diagram"):
                reasons.append(("suspected_diagram", "疑似流程图局部，已保留文字，箭头及分支关系未恢复"))
            if meta.get("source_numbers_missing"):
                reasons.append(("missing_table_numbers", "表格数值与文字层存在差异，已附原始区域文字，请对照原页复核"))
            elif meta.get("source_characters_missing"):
                reasons.append(("missing_table_text", "表格文字与区域原文存在差异，已附原始区域文字供复核"))
            if meta.get("contains_images"):
                reasons.append(("image_table", "表格包含图片，图像含义及文字需对照原页复核"))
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
    tables = [b.get("table") or [] for b in parsed.get("blocks") or [] if b.get("type") == "table"]
    quality["table_count"] = len(tables)
    quality["flat_table_count"] = sum(len(t) == 1 and len(t[0]) == 1 for t in tables)
    quality["issues"] = issues
    quality["needs_review"] = bool(issues or quality.get("dropped_pages"))
    quality["review_block_count"] = len({i["block_id"] for i in issues})
    quality["score_kind"] = "readability_not_accuracy"
    return issues
