"""Independent checks for PDF regions and measurements before extraction."""
from __future__ import annotations

from io import BytesIO
import logging
import re

from app.parsing.table_rec import _row_text, _rule_lines, find_caption_lines
from app.parsing.vector_graph import arrow_head


logger = logging.getLogger("zoe-cdss")


def _glyph_kind(font, gid):
    """Classify a space's actual TrueType outline. Never infer a point from spacing."""
    glyph = font["glyf"][font.getGlyphName(gid)]
    if not glyph.numberOfContours:
        return "blank"
    em = font["head"].unitsPerEm
    width, height = glyph.xMax - glyph.xMin, glyph.yMax - glyph.yMin
    if (glyph.numberOfContours == 1 and .06*em <= height <= .18*em
            and .85*height <= width <= 1.15*height and -.04*em <= glyph.yMin
            and glyph.yMax <= .30*em and len(glyph.coordinates) >= 8):
        # A round point, not a comma, dash, digit or rectangular placeholder.
        cx, cy = (glyph.xMin + glyph.xMax)/2, (glyph.yMin + glyph.yMax)/2
        if all(.65 <= ((x-cx)*2/width)**2 + ((y-cy)*2/height)**2 <= 1.45
               for x, y in glyph.coordinates):
            return "dot"
    return "unknown"


def numeric_marks(page):
    """Inspect encoded spaces between adjacent digits on the same baseline."""
    chars = [(chr(c), gid, x, y, s["size"], s["font"]) for s in page.get_texttrace()
             if s["dir"] == (1., 0.) for c, gid, (x, y), _ in s["chars"] if 0 <= c <= 0x10ffff]
    kinds, fonts, marks = {}, {}, []
    for left, middle, right in zip(chars, chars[1:], chars[2:]):
        char, gid, x, y, size, name = middle
        if not (char == " " and left[0].isdigit() and right[0].isdigit()
                and left[2] < x < right[2] < left[2] + 1.6*size
                and max(abs(left[3]-y), abs(right[3]-y)) <= .25*size):
            continue
        key = (name, gid)
        if key not in kinds and fonts.get(name) is False:
            kinds[key] = "unknown"
        if key not in kinds:
            try:
                from fontTools.ttLib import TTFont
                if name not in fonts:
                    refs = {item[0] for item in page.get_fonts()
                            if item[3].split("+")[-1] == name and item[1] == "ttf"}
                    fonts[name] = (TTFont(BytesIO(page.parent.extract_font(refs.pop())[3]))
                                   if len(refs) == 1 else None)
                kinds[key] = _glyph_kind(fonts[name], gid) if fonts[name] else "unknown"
            except Exception as exc:
                # Report one failure per font on this page. Keep marking suspect
                # pairs as uncertain even when the optional font decoder fails.
                logger.warning(
                    "PDF numeric glyph verification unavailable (font=%s, %s)", name, type(exc).__name__
                )
                fonts[name] = False
                kinds[key] = "unknown"
        if kinds[key] != "blank":
            marks.append({"x": x, "y": y, "kind": kinds[key], "pair": left[0]+right[0]})
    return marks


def review_regions(page, known, rows):
    """Find missed tables and figure frames independently of engine block types."""
    import fitz
    existing = [fitz.Rect(box) for box in known]
    regions = []

    def add(rect, code, caption):
        if any((rect & prev).get_area() >= .8 * rect.get_area() for prev in existing):
            return
        text = page.get_text("text", clip=rect, sort=True).strip()
        if text:
            regions.append({"bbox": list(rect), "code": code, "caption": caption, "text": text})
            existing.append(rect)

    captions = find_caption_lines(page, rows)
    rules = sorted(_rule_lines(page), key=lambda r: r[1]) if captions else []
    for x0, y0, x1, y1, caption in captions:
        top = next((r for r in rules if -2 <= r[1]-y1 <= 16 and r[0] <= (x0+x1)/2 <= r[2]), None)
        if not top:
            continue
        left, start, right, _ = top
        limit = min((c[1] for c in captions if c[1] > start and left < (c[0]+c[2])/2 < right),
                    default=page.rect.y1)
        bottoms = [y for a,y,b,_ in rules if start+30 < y < limit
                   and abs(a-left) < 4 and abs(b-right) < 4]
        if not bottoms:
            continue
        end = max(bottoms)
        # Keep footnotes with the table, stopping at the first paragraph gap.
        note = False
        bottom = end
        for row in rows:
            if not (left-4 <= row["x0"] < right and row["y0"] >= bottom-2):
                continue
            if row["y0"] >= limit or row["y0"]-end > (6 if note else 12):
                break
            if not note and not re.match(r"^(?:注[：:]|Note:)", _row_text(row)):
                break
            note = True
            end = max(end, row["y1"])
        add(fitz.Rect(left-3, y0-1, right+3, end+1), "unresolved_table", caption)

    # Keep multi-line image captions together (including wrapped measurements).
    # A gap before the next normal paragraph ends the caption.
    images = [fitz.Rect(i["bbox"]) for i in page.get_image_info()]
    for idx, row in enumerate(rows):
        title = _row_text(row).strip()
        if not (re.match(r"^(?:图|Fig(?:ure)?\.?)\s*\d+", title, re.I)
                and row["x1"]-row["x0"] > page.rect.width*.6 and any(
                    box.width > page.rect.width*.55 and 0 <= row["y0"]-box.y1 <= 14 for box in images)):
            continue
        bottom = row["y1"]
        for following in rows[idx+1:]:
            if following["y0"] - bottom > 5:
                break
            bottom = max(bottom, following["y1"])
        add(fitz.Rect(page.rect.x0, row["y0"]-1, page.rect.x1, bottom+1),
            "unresolved_figure", title[:48])

    drawings = page.get_drawings()
    for draw in drawings:
        box = draw["rect"]
        if not (draw["type"] == "s" and len(draw["items"]) == 1 and draw["items"][0][0] == "re"
                and box.width > 100 and box.height > 70 and box.get_area() < .88*page.rect.get_area()):
            continue
        captions = [b[4].strip() for b in page.get_text("blocks", clip=box)
                    if b[6] == 0 and b[1] > box.y0 + .65*box.height
                    and re.match(r"^(?:图|Fig(?:ure)?\.?)\s*\d+", b[4].strip(), re.I)]
        if captions:
            add(box, "unresolved_figure", captions[-1])

    # Some diagrams have separate node rectangles but no enclosing border.
    # Walk up from the caption only while consecutive node bands are close.
    for row in rows:
        title = _row_text(row).strip()
        if not re.match(r"^(?:图|Fig(?:ure)?\.?)\s*\d+.*(?:流程|路径|算法|flow\s*chart)", title, re.I):
            continue
        if any(r.contains(fitz.Point(row["x0"], row["y0"])) for r in existing):
            continue
        nodes = sorted((d["rect"] for d in drawings if len(d["items"]) == 1
                        and d["items"][0][0] == "re" and d["rect"].width > 12
                        and d["rect"].height > 8 and d["rect"].y1 <= row["y0"]+1),
                       key=lambda rect: -rect.y1)
        area = fitz.Rect(row["x0"], row["y0"], row["x1"], row["y1"])
        count = 0
        for node in nodes:
            if area.y0 - node.y1 > 32:
                break
            area |= node
            count += 1
        if count >= 3 and sum(1 for d in drawings if d["type"] == "f"
                              and area.contains(d["rect"]) and arrow_head(d["items"])) >= 2:
            add(area + (-1,-1,1,1), "unresolved_figure", title)
    return regions


REVIEW_MESSAGES = {
    "unresolved_table": "表格行列未验证，整表及表注已隔离",
    "unresolved_figure": "图示或图注的对应关系未验证，已隔离待复核",
    "image_overlay_text": "图片区域重叠文字未自动并入正文，已隔离待复核",
    "chart_footer": "图表坐标轴及图注，已从跨页正文中单独隔离",
    "native_prose_unmatched": "原解析正文与原生文字层重建存在差异，已保留并隔离待复核",
    "prose_conflict": "原解析和文字层的数值、单位或限定条件不一致，冲突内容已隔离",
    "image_ocr_uncertain": "图片文字或阅读顺序未能可靠确认，已隔离",
    "numeric_uncertain": "数字标点、比例或单位存在疑点，需核对原页",
}

_OVER_100_PCT_RE = re.compile(r"(?<![\d.])(?:10[1-9]|1[1-9]\d|[2-9]\d\d|\d{4,})\s*[%％]")
_TRUNCATED_MMHG_RE = re.compile(r"\d\s*mmH(?![A-Za-z])")
# Legitimate clinical contexts where percentages above 100% are expected
# (e.g. predicted value %, upper limit of normal, relative increase/change, target HR).
_LEGIT_OVER_100_PREFIX_RE = re.compile(
    r"(?:"
    r"预计值|预测值|正常值上限|正常上限|参考值上限|参考上限|标准体重|理想体重|目标心率|最大心率|基线|"
    r"增加|升高|增长|提高|上升|增至|升至|扩大|"
    r"\bULN\b|predicted|baseline|upper\s+limit|increase[ds]?(?:\s+(?:by|to))?|ris(?:e[sn]?|ing)(?:\s+(?:by|to))?|"
    r"of\s+(?:target|normal|expected)"
    r")[\s的为达至到约><≥≤~～±\-—:：()（）]{0,10}$",
    re.IGNORECASE,
)
_LEGIT_OVER_100_SUFFIX_RE = re.compile(
    r"^[\s的为()（）]{0,4}(?:"
    r"预计值|预测值|正常值上限|正常上限|参考值上限|参考上限|标准体重|理想体重|基线|"
    r"(?:of\s+)?(?:ULN|predicted|baseline|upper\s+limit|normal|target|expected)\b"
    r")",
    re.IGNORECASE,
)


def _has_suspicious_measurement(text: str) -> bool:
    """Detect truncated mmHg units or >100% values lacking legitimate clinical context."""
    if _TRUNCATED_MMHG_RE.search(text):
        return True
    for match in _OVER_100_PCT_RE.finditer(text):
        prefix = text[max(0, match.start() - 32):match.start()]
        suffix = text[match.end():match.end() + 28]
        if not (_LEGIT_OVER_100_PREFIX_RE.search(prefix) or _LEGIT_OVER_100_SUFFIX_RE.search(suffix)):
            return True
    return False


def check_pdf_chunks(parsed, chunks):
    """Apply to ordinary PDFs too, even if no table diagnostics triggered partial mode."""
    pages = (parsed.get("source_pdf") or {}).get("pages")
    if not pages:
        return
    q = parsed.setdefault("quality", {})
    regions = {p["page_no"]: p.get("review_regions", []) for p in pages}
    marks = {p["page_no"]: p.get("numeric_marks", []) for p in pages}
    issues = [i for i in q.get("issues", []) if i.get("code") not in REVIEW_MESSAGES]
    affected = set((q.get("extraction_scope") or {}).get("affected_pages", []))
    findings = []
    for chunk in chunks:
        meta = chunk.metadata
        code = meta.get("review_region")
        text = chunk.content
        if not meta.get("bboxes"):
            # No geometry means a fallback block cannot disprove overlap.
            if regions.get(chunk.page_no):
                code = code or regions[chunk.page_no][0]["code"]
            elif marks.get(chunk.page_no):
                code = code or "numeric_uncertain"
        if _has_suspicious_measurement(text):
            code = code or "numeric_uncertain"
        for item in meta.get("bboxes") or []:
            page, box = item.get("page_no"), item.get("bbox")
            if not box:
                continue
            x0,y0,x1,y1 = box
            for region in regions.get(page, []):
                l,t,r,b = region["bbox"]
                if min(r,x1) > max(l,x0)+1 and min(b,y1) > max(t,y0)+1:
                    code = code or region["code"]
            for mark in marks.get(page, []):
                if x0 <= mark["x"] <= x1 and y0 <= mark["y"] <= y1:
                    if (mark["kind"] != "dot" or not mark.get("restored")
                            or ".".join(mark["pair"]) not in text or chunk.content_type == "table"):
                        code = code or "numeric_uncertain"
        if not code:
            continue
        meta.update(needs_review=True, extraction_eligible=False)
        meta.setdefault("exclusion_reason", REVIEW_MESSAGES[code])
        meta["review_reasons"] = sorted(set(meta.get("review_reasons", [])) | {code})
        issue_page = meta.get("conflict_page") or chunk.page_no
        affected.add(issue_page)
        findings.append({"code": code, "message": REVIEW_MESSAGES[code], "page_no": issue_page,
                         "block_id": meta.get("block_id")})
    if not findings:
        return
    eligible = 0
    eligible_chars = 0
    total_chars = 0
    for chunk in chunks:
        chunk_len = len(chunk.content or "")
        total_chars += chunk_len
        is_ok = bool(chunk.metadata.setdefault("extraction_eligible", not q.get("extraction_blocked")))
        eligible += int(is_ok)
        if is_ok:
            eligible_chars += chunk_len
    q.update(needs_review=True, issues=issues+findings,
             review_block_count=len({i.get("block_id") for i in issues+findings if i.get("block_id") is not None}),
             extraction_scope={"mode": "partial" if eligible else "blocked",
                               "eligible_chunks": eligible, "excluded_chunks": len(chunks)-eligible,
                               "eligible_chars": eligible_chars, "total_chars": total_chars,
                               "eligible_char_ratio": round(eligible_chars / max(total_chars, 1), 4),
                               "affected_pages": sorted(p for p in affected if p)})
    q["extraction_blocked"] = not eligible
