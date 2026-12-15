"""Local table-structure recovery for text-layer PDFs.

Two zero/low-cost extractors replace the "1x1 flat table" output of the
text fast path and the heavy Docling layout retry:

1. Ruled tables (vector lines)  -> pdfplumber ``lines`` strategy, no model.
2. Borderless / three-line tables -> region crop (vector hline groups or
   caption anchors) rendered at 200 dpi -> LORE (lineless_table_rec, ONNX)
   + RapidOCR. Never fed a whole page: the model would treat running text
   as table rows.

Every matrix passes a gate (>=2 rows, >=2 cols, non-empty, whitespace
sanity); a failed gate keeps the page's original text blocks instead of
producing garbage. Scanned pages never reach this module (they go to the
OCR engine directly).
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from app.parsing.base import normalize_noise

logger = logging.getLogger("zoe-cdss")

# 行首「表12 / Table 3」锚点：表格 caption，也是无框线表的区域线索。
TABLE_CAPTION_RE = re.compile(r"^\s*(?:表|Table)\s*([0-9０-９]+)", re.IGNORECASE | re.MULTILINE)

_MIN_TABLE_ROWS = 2
_MIN_TABLE_COLS = 2
_MAX_TABLE_ROWS = 40
#
# 相邻横线的 y 间距上限：页眉线（y≈64）与表格区首线之间隔着整页前言正文
# （实测 p1: 64→590=526pt），真实表内相邻线距 ≤ 表头高+行高 ≈ 100pt；
# 超过即断开分带，防止整页被并成一个 clip 让 LORE 把双栏正文拉平成伪矩阵。
_HLINE_GAP_MAX = 120.0
_MAX_EMPTY_RATIO = 0.8
_MIN_CELL_DENSITY = 1.5
# 三线表定位：横线只做长度下限（排除下划线），不要求全宽——双栏页里的
# 栏宽表（实测 p2 表3 仅 241pt = 40% 页宽）同样是真表。同组判定改用
# 两条线的 x 覆盖重合率，全宽线与栏宽线自然分到两组。
_HLINE_MIN_WIDTH = 30.0
_HLINE_OVERLAP_RATIO = 0.6
_HLINE_MAX_HEIGHT = 2.0
# caption 与表体的最大垂直间距：caption 紧贴表格顶线（实测 ≤ 12pt），
# 留 40pt 容差覆盖"表N"与顶线之间夹一行小字的情况。kern 会把 caption 拆成
# 多行，合并后的 bbox 常压到表格顶线上（实测 -7.7pt），故下界放宽。
_CAPTION_GAP_MAX = 40.0
_CAPTION_OVERLAP_MAX = 15.0
# 行内出现的句末标点说明这是正文提到"表3)"，不是 caption。
_CAPTION_SENTENCE_PUNCT = "。！？；;!?"
_CAPTION_MAX_LEN = 40
# 表注（注: a为患病粗率）与表底线的最大间距。
_FOOTNOTE_GAP_MAX = 36.0
_FOOTNOTE_PREFIX = ("注", "說明", "说明", "Note", "NOTE", "Note:")


@dataclass
class TableRegion:
    """One detected table area on a page, in PDF points (1-based page)."""

    page_no: int
    x0: float
    y0: float
    x1: float
    y1: float
    method: str  # "ruled" | "hlines" | "caption"


_ROMAN_CELL_RE = re.compile(r"^([IVX]{1,4})\s*类$")
_ROMAN_CN = {
    "I": "Ⅰ", "II": "Ⅱ", "III": "Ⅲ", "IV": "Ⅳ", "V": "Ⅴ",
    "VI": "Ⅵ", "VII": "Ⅶ", "VIII": "Ⅷ", "IX": "Ⅸ", "X": "Ⅹ",
}


def _clean_cell(value: Any) -> str:
    if value is None:
        return ""
    text = re.sub(r"\s+", " ", str(value)).strip()
    # 医学指南的推荐类别用 CJK 罗马数字（Ⅰ类/Ⅱ类），OCR 常把 Ⅰ 读成 ASCII
    # "I"，同一文档表格与正文就分裂成两种写法、检索词命不中；只在整格就是
    # "I类/II类/III类" 时归一。
    match = _ROMAN_CELL_RE.match(text)
    if match and match.group(1) in _ROMAN_CN:
        return _ROMAN_CN[match.group(1)] + "类"
    return text


def gate_matrix(matrix: list[list[str]]) -> bool:
    """Accept only matrices that look like real tables, not artifacts."""
    if len(matrix) < _MIN_TABLE_ROWS:
        return False
    widths = {len(row) for row in matrix}
    if len(widths) > 1:
        # 行宽不一致先补齐再判（span 展开前常见）。
        width = max(widths)
        matrix = [row + [""] * (width - len(row)) for row in matrix]
    width = len(matrix[0]) if matrix else 0
    if width < _MIN_TABLE_COLS:
        return False
    # 行数封顶：区域终止线失效时 LORE 会把整页正文当表（实测 33-36 行"表"，
    # 真实医学表格极少超过 40 数据行；更长的多半是跨页续表，应交给续表逻辑）。
    if len(matrix) > _MAX_TABLE_ROWS:
        return False
    cells = [c for row in matrix for c in row]
    non_empty = [c for c in cells if c]
    if not non_empty:
        return False
    if (len(cells) - len(non_empty)) / len(cells) > _MAX_EMPTY_RATIO:
        return False
    # 密度下限：平均每格 <1.5 字符的"表"多为把正文行拉平的伪矩阵。
    if sum(len(c) for c in non_empty) / len(cells) < _MIN_CELL_DENSITY:
        return False
    # 正文伪表：LORE 把双栏正文切成两列时会把整句整句地填进单元格，且同一
    # 行两列内容完全重复（实测 p11 2×6，6 行里 5 行是同一句话）。真表即便
    # 有长"定义"列也不会有这种重复，故两个条件同时成立才拒收。
    long_cells = [c for c in non_empty if len(c) >= 20]
    prose_ratio = len(long_cells) / len(non_empty)
    duplicated = 0
    data_rows = 0
    for row in matrix:
        values = [c for c in row if len(c) >= 10]
        if not values:
            continue
        data_rows += 1
        if len(values) != len(set(values)):
            duplicated += 1
    if prose_ratio > 0.75 and data_rows and duplicated / data_rows >= 0.3:
        return False
    # 空列过滤：整页正文被 LORE 拉平的伪矩阵特征是"多数列几乎全空"
    # （p1 实测 33x3 中第 2、3 列空率 >90%）；真表每列都承载内容。
    # 要求至少 2 列非空率 >= 50%，否则拒收。
    col_nonempty = [
        sum(1 for row in matrix if i < len(row) and row[i].strip())
        for i in range(width)
    ]
    if sum(1 for n in col_nonempty if n >= len(matrix) * 0.5) < _MIN_TABLE_COLS:
        return False
    return True


def extract_ruled_tables(
    pdf_path: Path, page_no: int
) -> list[tuple[tuple[float, float, float, float], list[list[str]]]]:
    """Ruled tables on one page via pdfplumber lines strategy (no model).

    Each result pairs the table's bbox with its matrix: the bbox is what
    lets the caller replace just the table area instead of the whole page.
    """
    try:
        import pdfplumber
    except ImportError:
        return []
    tables: list[tuple[tuple[float, float, float, float], list[list[str]]]] = []
    try:
        with pdfplumber.open(str(pdf_path)) as pdf:
            page = pdf.pages[page_no - 1]
            for table in page.find_tables(
                {"vertical_strategy": "lines", "horizontal_strategy": "lines"}
            ):
                data = table.extract() or []
                matrix = [[_clean_cell(c) for c in row] for row in data]
                if gate_matrix(matrix):
                    x0, y0, x1, y1 = (float(v) for v in table.bbox)
                    tables.append(((x0, y0, x1, y1), matrix))
    except Exception as exc:
        logger.warning("pdfplumber table extract p%s failed: %s", page_no, exc)
    return tables


def _rule_lines(page: Any) -> list[tuple[float, float, float, float]]:
    """Horizontal vector rules as (x0, y0, x1, y1), any width."""
    rules: list[tuple[float, float, float, float]] = []
    for drawing in page.get_drawings():
        rect = drawing.get("rect")
        if rect is None or rect.height > _HLINE_MAX_HEIGHT:
            continue
        if rect.width < _HLINE_MIN_WIDTH:
            continue
        rules.append((float(rect.x0), float(rect.y0), float(rect.x1), float(rect.y0)))
    return rules


def _overlap_ratio(a: tuple[float, float, float, float], b: tuple[float, float, float, float]) -> float:
    """Share of the narrower line covered by the wider one (x-axis)."""
    inner = min(a[2], b[2]) - max(a[0], b[0])
    narrower = min(a[2] - a[0], b[2] - b[0])
    if narrower <= 0:
        return 0.0
    return inner / narrower


def _caption_between(
    captions: list[tuple[float, float, float, float, str]],
    upper: tuple[float, float, float, float],
    lower: tuple[float, float, float, float],
) -> bool:
    """True when a table caption sits between two rules (adjacent tables)."""
    for cx0, cy0, cx1, _cy1, _text in captions:
        if cy0 <= upper[1] + 1 or cy0 >= lower[1]:
            continue
        if _overlap_ratio((cx0, cy0, cx1, cy0), upper) > 0:
            return True
    return False


def find_hline_regions(
    page: Any,
    captions: list[tuple[float, float, float, float, str]] | None = None,
) -> list[tuple[float, float, float, float]]:
    """Group horizontal ruling lines into per-table bands (x0,y0,x1,y1).

    Mirrors MinerU's layout contract: one bbox per table, not per page.
    Two rules belong to the same table when their x-extent overlaps
    (``_HLINE_OVERLAP_RATIO``), the vertical gap stays within the header
    +row bound, and no 表N caption sits between them — the caption is the
    hard boundary between two stacked tables (实测 p1 表1 底线 668 与表2
    顶线 698 只隔 30pt，靠 x/y 分不开，只有 caption 能切开).
    """
    rules = _rule_lines(page)
    if len(rules) < 2:
        return []
    captions = captions or []
    rules.sort(key=lambda r: (r[1], r[0]))
    groups: list[list[tuple[float, float, float, float]]] = [[rules[0]]]
    for line in rules[1:]:
        prev = groups[-1][-1]
        same_span = _overlap_ratio(line, prev) >= _HLINE_OVERLAP_RATIO
        in_band = line[1] - prev[1] <= _HLINE_GAP_MAX
        if same_span and in_band and not _caption_between(captions, prev, line):
            groups[-1].append(line)
        else:
            groups.append([line])
    # 三线表常只有"顶线+表头线"两条近距线和一条远距底线（表体无行线，
    # 实测 p66 表33: 388/402/629，表头带到底线 227pt）：断组后紧随的单线
    # 是上一组的表底，收编进上一组，否则表体被截走只留表头。
    merged: list[list[tuple[float, float, float, float]]] = []
    for group in groups:
        if (
            len(group) == 1
            and merged
            and _overlap_ratio(group[0], merged[-1][-1]) >= _HLINE_OVERLAP_RATIO
            and group[0][1] - merged[-1][-1][1] <= 320
            and not _caption_between(captions, merged[-1][-1], group[0])
        ):
            merged[-1].append(group[0])
        else:
            merged.append(group)
    regions: list[tuple[float, float, float, float]] = []
    for group in merged:
        if len(group) < 2:
            continue
        x0 = min(g[0] for g in group)
        x1 = max(g[2] for g in group)
        regions.append((x0 - 2, group[0][1] - 4, x1 + 2, group[-1][1] + 4))
    return regions


class LinelessRecognizer:
    """Lazily initialized LORE + RapidOCR stack (ONNX, CPU).

    For digital text-layer PDFs, callers can supply exact PDF vector text
    tokens via `ocr_result` so RapidOCR is bypassed completely (faster on CPU
    and zero OCR typos on dosages/numbers/Greek letters). RapidOCR is loaded
    lazily only when a region lacks a usable text layer (scanned/image tables).
    """

    def __init__(self) -> None:
        self._rec = None
        self._ocr = None
        self._np = None

    def available(self) -> bool:
        try:
            import lineless_table_rec  # noqa: F401

            return True
        except ImportError:
            return False

    def _ensure_rec(self) -> bool:
        if self._rec is not None:
            return True
        try:
            import numpy as np
            from lineless_table_rec import LinelessTableRecognition
            from lineless_table_rec.main import LinelessTableInput

            self._rec = LinelessTableRecognition(LinelessTableInput())
            self._np = np
            return True
        except Exception as exc:
            logger.warning("lineless table recognizer unavailable: %s", exc)
            return False

    def _ensure_ocr(self) -> bool:
        if self._ocr is not None:
            return True
        try:
            from rapidocr import RapidOCR

            self._ocr = RapidOCR()
            return True
        except Exception as exc:
            logger.warning("rapidocr unavailable for lineless table fallback: %s", exc)
            return False

    def recognize(
        self,
        image,
        ocr_result: list[list[Any]] | None = None,
    ) -> list[list[str]] | None:
        """Image (HxWx3 uint8) -> HTML -> cell matrix; None on failure."""
        if not self._ensure_rec():
            return None
        try:
            np = self._np
            contiguous = np.ascontiguousarray(image)
            if ocr_result is not None:
                pairs = ocr_result
            else:
                if not self._ensure_ocr():
                    return None
                result = self._ocr(contiguous)
                # 空白区域（误检出的纯线条/纯图带）OCR 返回 None，RapidOCR 直接
                # 给 (None, None, None)，zip 会 TypeError；按"无单元格"处理。
                boxes = getattr(result, "boxes", None)
                texts = getattr(result, "txts", None)
                scores = getattr(result, "scores", None)
                boxes = [] if boxes is None else boxes
                texts = [] if texts is None else texts
                scores = [] if scores is None else scores
                pairs = [
                    [np.array(box), text, float(score)]
                    for box, text, score in zip(boxes, texts, scores)
                ]
            if not pairs:
                return None
            out = self._rec(contiguous, ocr_result=pairs)
            html = getattr(out, "pred_html", "") or ""
            return html_to_matrix(html)
        except Exception as exc:
            logger.warning("lineless table recognition failed: %s", exc)
            return None


_TR_ROW_RE = re.compile(r"<tr[^>]*>(.*?)</tr>", re.S | re.I)
_TR_CELL_FULL_RE = re.compile(r"<t([dh])([^>]*)>(.*?)</t\1>", re.S | re.I)
_SPAN_RE = re.compile(r"(rowspan|colspan)\s*=\s*[\"']?(\d+)", re.I)
_TAG_RE = re.compile(r"<[^>]+>")


def html_to_matrix(html: str) -> list[list[str]]:
    """HTML table -> dense cell matrix, expanding rowspan/colspan.

    Table-structure models (LORE/RapidTable, MinerU's TSR) emit merged
    header cells as ``rowspan``/``colspan`` attributes. Dropping them
    shifts every following column left and leaves holes in header rows,
    so the span is materialised: the anchor cell's text is repeated into
    the covered grid positions.
    """
    import html as html_lib

    grid: list[list[str]] = []
    carry: dict[tuple[int, int], str] = {}
    for row_index, row_html in enumerate(_TR_ROW_RE.findall(html or "")):
        row: list[str] = []
        col = 0
        for _tag, attrs, cell_html in _TR_CELL_FULL_RE.findall(row_html):
            while (row_index, col) in carry:
                row.append(carry[(row_index, col)])
                col += 1
            text = _clean_cell(html_lib.unescape(_TAG_RE.sub("", cell_html)))
            span = {key.lower(): int(value) for key, value in _SPAN_RE.findall(attrs)}
            rowspan = max(1, span.get("rowspan", 1))
            colspan = max(1, span.get("colspan", 1))
            for offset in range(colspan):
                row.append(text)
                for depth in range(1, rowspan):
                    carry[(row_index + depth, col + offset)] = text
            col += colspan
        while (row_index, col) in carry:
            row.append(carry[(row_index, col)])
            col += 1
        if any(cell for cell in row):
            grid.append(row)
    return grid


_VECTOR_GARBLED_RE = re.compile(r"[\ufffd\u0000-\u0008\u000b\u000c\u000e-\u001f]")


def _fragmented_numeric_cells(matrix: list[list[str]]) -> bool:
    """Detect broken numeric runs, distinct from ordinary thousands grouping."""
    broken = 0
    for row in matrix:
        for cell in row:
            for match in re.finditer(r"\d+(?: +\d+)+", str(cell)):
                groups = match.group().split()
                if len(groups) >= 3 and any(len(group) != 3 for group in groups[1:]):
                    broken += 1
            if re.search(r"\d\s*\.\s*[A-Za-z]\d", str(cell)):
                broken += 1
    return broken >= 2


def extract_pdf_vector_tokens(
    page: Any,
    rect: Any,
    img_width: int,
    img_height: int,
    dpi: int = 200,
) -> list[list[Any]] | None:
    """Extract PDF embedded text spans inside `rect` as LORE pixel-space tokens.

    Returns ``[[box_4x2_ndarray, text, 1.0], ...]`` in the cropped image's pixel
    coordinates, or ``None`` when the region lacks a clean vector text layer
    (e.g. raster/scanned table image or garbled ToUnicode CMap).
    """
    try:
        import numpy as np
    except ImportError:
        return None
    try:
        data = page.get_text("dict", clip=rect)
    except Exception:
        return None

    scale = float(dpi) / 72.0
    rx0, ry0 = float(rect.x0), float(rect.y0)
    raw_spans: list[tuple[float, float, float, float, float, str]] = []
    for block in data.get("blocks", []):
        if block.get("type") != 0:
            continue
        for line in block.get("lines", []):
            for span in line.get("spans", []):
                text = span.get("text") or ""
                if not text.strip():
                    continue
                bbox = span.get("bbox")
                if not bbox or len(bbox) < 4:
                    continue
                size = float(span.get("size") or 9.0)
                x0, y0, x1, y1 = (float(v) for v in bbox[:4])
                origin = span.get("origin")
                # Some embedded CJK fonts report a box >2 font sizes tall
                # for digits/Roman numerals. Such boxes cross adjacent rows,
                # causing LORE to drop labels or assign them to the wrong row.
                if origin and y1 - y0 > size * 1.6:
                    baseline = float(origin[1])
                    y0, y1 = baseline - size * 0.9, baseline + size * 0.2
                raw_spans.append(
                    (x0, y0, x1, y1, size, text)
                )

    if not raw_spans:
        return None

    full_text = "".join(s[5] for s in raw_spans)
    compact_len = len(re.sub(r"\s+", "", full_text))
    if compact_len < 8:
        return None
    garbled = len(_VECTOR_GARBLED_RE.findall(full_text))
    if garbled / max(len(full_text), 1) > 0.05:
        return None

    # Sort by baseline (y0) then x0, and merge horizontally contiguous spans on
    # the same visual line (e.g. kerned digits "0" + "." + "25") WITHOUT fusing
    # adjacent table columns (which have a larger horizontal gap).
    # Font-specific ascenders give punctuation/digits different y0 values on
    # one visual line. Group first, then sort by x; sorting only by y0 can
    # reorder "1995" or move all slashes to the end of a sentence.
    visual_lines: list[list[Any]] = []
    for span in sorted(raw_spans, key=lambda s: ((s[1] + s[3]) / 2, s[0])):
        center = (span[1] + span[3]) / 2
        if visual_lines:
            last = visual_lines[-1]
            line_center = sum((s[1] + s[3]) / 2 for s in last) / len(last)
            if abs(center - line_center) <= max(2.0, span[4] * 0.3):
                last.append(span)
                continue
        visual_lines.append([span])
    merged: list[list[Any]] = []
    for line in visual_lines:
        previous = None
        previous_x = None
        for x0, y0, x1, y1, size, text in sorted(line, key=lambda s: s[0]):
            # Some subset fonts give every digit a full-em bounding box but
            # advance it only half an em. A fixed -2pt overlap limit skipped
            # the middle digit, then appended it after the rest of the number.
            if previous is not None:
                gap = x0 - previous[2]
                if x0 > previous_x and -0.65 * size <= gap <= max(size * 0.6, 4.5):
                    if gap > 1.5 and previous[5][-1].isascii() and text[0].isascii():
                        previous[5] += " "
                    previous[5] += text
                    previous[1] = min(previous[1], y0)
                    previous[2] = max(previous[2], x1)
                    previous[3] = max(previous[3], y1)
                    previous_x = x0
                    continue
            previous = [x0, y0, x1, y1, size, text]
            previous_x = x0
            merged.append(previous)

    pairs: list[list[Any]] = []
    max_w = float(img_width)
    max_h = float(img_height)
    for x0, y0, x1, y1, _size, text in merged:
        cleaned = normalize_noise(text)
        if not cleaned:
            continue
        px0 = max(0.0, min(max_w, (x0 - rx0) * scale))
        py0 = max(0.0, min(max_h, (y0 - ry0) * scale))
        px1 = max(0.0, min(max_w, (x1 - rx0) * scale))
        py1 = max(0.0, min(max_h, (y1 - ry0) * scale))
        if px1 <= px0 + 0.5 or py1 <= py0 + 0.5:
            continue
        box = np.array(
            [[px0, py0], [px1, py0], [px1, py1], [px0, py1]],
            dtype=np.float32,
        )
        pairs.append([box, cleaned, 1.0])

    return pairs if len(pairs) >= 4 else None


def _clip_has_raster_image(page: Any, rect: Any) -> bool:
    """True when an embedded raster image intersects `rect` on `page`."""
    try:
        for info in page.get_image_info(xrefs=False):
            bbox = info.get("bbox")
            if not bbox or len(bbox) < 4:
                continue
            ix0, iy0, ix1, iy1 = (float(v) for v in bbox[:4])
            if ix1 > float(rect.x0) and ix0 < float(rect.x1) and iy1 > float(rect.y0) and iy0 < float(rect.y1):
                return True
    except Exception:
        return True
    return False


def extract_lineless_tables(
    pdf_path: Path,
    page_no: int,
    recognizer: LinelessRecognizer,
    clip: tuple[float, float, float, float],
    use_vector_text: bool = True,
) -> list[list[list[str]]]:
    """Render one region and recognize it as a borderless table.

    When `use_vector_text` is enabled and the clip contains a clean PDF text
    layer, exact PDF text spans are fed into LORE's cell matcher instead of
    running RapidOCR (zero OCR typos on numbers/units and faster on CPU).
    Falls back to RapidOCR only when the region is a raster/scanned table
    (no clean vector text layer, or an embedded image is present) or when LORE
    returned None on vector tokens. Blank decorative line bands with neither
    vector text nor raster images skip OCR entirely.
    """
    try:
        import fitz
        import numpy as np
    except ImportError:
        return []
    try:
        dpi = 200
        vector_tokens: list[list[Any]] | None = None
        has_image = False
        has_raw_text = False
        with fitz.open(str(pdf_path)) as doc:
            page = doc.load_page(page_no - 1)
            rect = fitz.Rect(*clip) & page.rect
            if rect.is_empty or rect.height < 8 or rect.width < 40:
                return []
            if use_vector_text:
                has_raw_text = bool((page.get_text("text", clip=rect) or "").strip())
                has_image = _clip_has_raster_image(page, rect)
                if not has_raw_text and not has_image:
                    # Pure decorative rule band with no text and no image:
                    # skip bitmap rendering and RapidOCR completely.
                    return []
            pix = page.get_pixmap(dpi=dpi, clip=rect)
            image = np.frombuffer(pix.samples, dtype=np.uint8).reshape(
                pix.height, pix.width, pix.n
            )
            if pix.n == 4:
                image = image[:, :, :3]
            if use_vector_text and has_raw_text and not has_image:
                vector_tokens = extract_pdf_vector_tokens(
                    page, rect, pix.width, pix.height, dpi=dpi
                )
        if vector_tokens:
            matrix = recognizer.recognize(image, ocr_result=vector_tokens)
            if matrix is not None:
                matrix = _trim_lineless_matrix(matrix)
                if gate_matrix(matrix) and not _fragmented_numeric_cells(matrix):
                    return [matrix]
            # Invalid vector matching still deserves the OCR recovery path.
        # Fallback to RapidOCR (scanned/image tables or broken text layer).
        matrix = recognizer.recognize(image)
        if matrix is None:
            return []
        matrix = _trim_lineless_matrix(matrix)
        return [matrix] if gate_matrix(matrix) else []
    except Exception as exc:
        logger.warning("lineless table extract p%s failed: %s", page_no, exc)
        return []


def _visual_rows(page: Any, *, retain_part_ends: bool = False, marks=()) -> list[dict[str, Any]]:
    """Text lines merged into visual rows (kerned fragments re-joined)."""
    data = page.get_text("dict")
    points = {(round(m["x"], 2), round(m["y"], 2)): m for m in marks if m["kind"] == "dot"}
    spans = []
    for block in data.get("blocks", []):
        for line in block.get("lines", []):
            for span in line.get("spans", []):
                text = span.get("text") or ""
                if text == " " and points and "origin" in span:
                    point = points.get(tuple(round(v, 2) for v in span["origin"]))
                    if point:
                        text = "."
                        point["restored"] = True
                if not text.strip():
                    continue
                x0, y0, x1, y1 = span["bbox"]
                baseline = span.get("origin", (x0, y1))[1]
                size = span.get("size") or (y1 - y0)
                if y1 - y0 > size * 1.6:
                    y0, y1 = baseline - size * .9, baseline + size * .2
                spans.append((baseline, x0, y0, x1, y1, text, size))

    # Group by actual writing baseline before sorting horizontally. Grouping
    # by glyph-box tops can separate an entire unit from its caption.
    bands = []
    for span in sorted(spans):
        if not bands or span[0] - bands[-1][0][0] > min(3.0, span[6] * .35):
            # Superscripts or smaller type in another column can shift the
            # band anchor. Check the local baseline before detaching a suffix.
            if (retain_part_ends and bands and span[0] - bands[-1][0][0] < span[6]*.55
                    and any(abs(prev[3]-span[1]) < span[6]*.5
                            and abs(prev[6]-span[6]) < span[6]*.2
                            and abs(prev[0]-span[0]) < span[6]*.2 for prev in bands[-1])):
                bands[-1].append(span)
                continue
            bands.append([])
        bands[-1].append(span)
    visual = []
    for band in bands:
        row = None
        for _, x0, y0, x1, y1, text, _ in sorted(band, key=lambda span: span[1]):
            if row is None or x0 - row["x1"] >= 12:
                row = {"x0": x0, "y0": y0, "x1": x1, "y1": y1, "parts": []}
                visual.append(row)
            row["y0"] = min(row["y0"], y0)
            row["x1"] = max(row["x1"], x1)
            row["y1"] = max(row["y1"], y1)
            row["parts"].append((x0, text))
            if retain_part_ends:
                row.setdefault("part_ends", []).append(x1)
    visual.sort(key=lambda row: (row["y0"], row["x0"]))
    return visual


def _row_text(row: dict[str, Any]) -> str:
    return "".join(text for _, text in row["parts"])


_FULLWIDTH_DIGITS = str.maketrans("０１２３４５６７８９", "0123456789")
_BARE_CAPTION_RE = re.compile(r"^(?:表|Table)\s*\d+$", re.IGNORECASE)
_DUP_CAPTION_PREFIX_RE = re.compile(r"^(表\s*\d+|Table\s*\d+)\s*\1\b", re.IGNORECASE)
_CAPTION_NUM_RE = re.compile(r"^(?:表|Table)\s*(\d+)", re.IGNORECASE)


def _compact_caption(text: str) -> str:
    """Join kerned caption fragments into one readable line ("表3 全国…")."""
    joined = str(text).translate(_FULLWIDTH_DIGITS)
    joined = re.sub(r"\s+", " ", joined).strip()
    joined = re.sub(r"(表|Table)\s+(?=\d)", r"\1", joined, flags=re.IGNORECASE)
    # 假加粗双层渲染会把 "表1" 重叠输出两次（"表1表1 STEMI…"）。
    joined = _DUP_CAPTION_PREFIX_RE.sub(r"\1", joined)
    return normalize_noise(joined)


def caption_number(text: str) -> str | None:
    """Return the table number from a normalized caption ("表3 …" -> "3")."""
    m = _CAPTION_NUM_RE.match((text or "").translate(_FULLWIDTH_DIGITS).strip())
    return m.group(1) if m else None


def _trim_lineless_matrix(matrix: list[list[str]]) -> list[list[str]]:
    """Strip caption/footnote lines that LORE occasionally absorbs as table rows."""
    out = [row for row in matrix]
    while len(out) >= 3:
        non_empty = [c.strip() for c in out[0] if c.strip()]
        if len(non_empty) == 1 and re.match(r"^(?:表|Table)\s*\d+\b", non_empty[0], re.IGNORECASE):
            out = out[1:]
            continue
        break
    while len(out) >= 3:
        non_empty = [c.strip() for c in out[-1] if c.strip()]
        if non_empty and len(set(non_empty)) == 1 and non_empty[0].startswith(_FOOTNOTE_PREFIX):
            out = out[:-1]
            continue
        break
    return out


def _caption_text(row: dict[str, Any]) -> str | None:
    """Caption string for a visual row, or None when it is body text.

    Prose that mentions a table lands in the same visual shape ("（表8、",
    "表9)。影响…"): a caption is a standalone line starting with 表N whose
    remainder is a title — never punctuation, never a sentence tail.
    """
    text = _row_text(row)
    compact = re.sub(r"\s+", "", text).translate(_FULLWIDTH_DIGITS)
    match = re.match(r"^(?:表|Table)\s*([0-9]+)", compact, re.IGNORECASE)
    if not match:
        return None
    if len(compact) > _CAPTION_MAX_LEN:
        return None
    rest = compact[match.end():]
    if rest and rest[0] in "、，。；;,.）)]】:：":
        return None
    if any(punct in text for punct in _CAPTION_SENTENCE_PUNCT):
        return None
    return _compact_caption(text)


def find_caption_lines(
    page: Any,
    rows: list[dict[str, Any]] | None = None,
) -> list[tuple[float, float, float, float, str]]:
    """Table captions on a page as visual rows (x0,y0,x1,y1,text).

    MinerU emits these as ``table_caption`` blocks; the router binds each
    one to the table whose top edge sits beneath it. Two-line web-print
    captions ("表1" on one line + "Killip心功能分级法" right below it)
    are joined into a single caption entry with their union bbox.
    """
    visual = rows if rows is not None else _visual_rows(page)
    out: list[tuple[float, float, float, float, str]] = []
    idx = 0
    while idx < len(visual):
        row = visual[idx]
        caption = _caption_text(row)
        if not caption:
            idx += 1
            continue
        x0, y0, x1, y1 = row["x0"], row["y0"], row["x1"], row["y1"]
        if _BARE_CAPTION_RE.match(caption) and idx + 1 < len(visual):
            nxt = visual[idx + 1]
            nxt_text = _compact_caption(_row_text(nxt))
            gap = nxt["y0"] - y1
            if (
                nxt_text
                and 0 <= gap <= 25.0
                and len(nxt_text) <= _CAPTION_MAX_LEN
                and not _caption_text(nxt)
                and not any(p in nxt_text for p in _CAPTION_SENTENCE_PUNCT)
                and _overlap_ratio((x0, y0, x1, y0), (nxt["x0"], nxt["y0"], nxt["x1"], nxt["y0"])) > 0
            ):
                caption = f"{caption} {nxt_text}"
                x0 = min(x0, nxt["x0"])
                y0 = min(y0, nxt["y0"])
                x1 = max(x1, nxt["x1"])
                y1 = max(y1, nxt["y1"])
                idx += 1
        elif idx + 1 < len(visual) and hasattr(page, "get_drawings"):
            # A centered second title line can touch the table's top rule.
            # Only join text entirely above that rule in the same column.
            nxt = next((r for r in visual[idx+1:] if r["x1"] > x0 and r["x0"] < x1), None)
            if (nxt and 0 <= nxt["y0"] - y1 <= 5
                    and abs(nxt["x0"] + nxt["x1"] - x0 - x1) <= 4
                    and not _caption_text(nxt)):
                tail = _compact_caption(_row_text(nxt))
                if (tail and len(tail) + len(caption) <= _CAPTION_MAX_LEN
                        and not any(p in tail for p in _CAPTION_SENTENCE_PUNCT)
                        and any(r[0] <= min(x0, nxt["x0"]) and r[2] >= max(x1, nxt["x1"])
                                and 0 <= r[1] - nxt["y1"] <= 6 for r in _rule_lines(page))):
                    caption = _compact_caption(caption + " " + tail)
                    x0, x1, y1 = min(x0, nxt["x0"]), max(x1, nxt["x1"]), nxt["y1"]
        out.append((x0, y0, x1, y1, caption))
        idx += 1
    return out


def bind_caption(
    captions: list[tuple[float, float, float, float, str]],
    region: tuple[float, float, float, float],
) -> tuple[float, float, float, float, str] | None:
    """Caption directly above a table region (nearest wins, same column).

    When a Chinese journal prints bilingual captions ("表5 …" right above
    "Table 5 …"), prefer the Chinese caption as the display label.
    """
    candidates: list[tuple[float, float, float, float, str]] = []
    for caption in captions:
        cx0, cy0, cx1, cy1, _text = caption
        gap = region[1] - cy1
        if gap < -_CAPTION_OVERLAP_MAX or gap > _CAPTION_GAP_MAX:
            continue
        if _overlap_ratio((cx0, cy0, cx1, cy0), region) <= 0:
            continue
        candidates.append(caption)
    if not candidates:
        return None
    nearest = max(candidates, key=lambda c: c[3])
    # 双语表题（英文 Table N 紧贴表顶、中文 表N 在其正上方）优先取中文。
    if nearest[4].lower().startswith("table"):
        num = caption_number(nearest[4])
        cn_matches = [
            c for c in captions
            if c[4].startswith("表")
            and caption_number(c[4]) == num
            and 0 <= nearest[1] - c[3] <= 30.0
            and _overlap_ratio((c[0], c[1], c[2], c[1]), region) > 0
        ]
        if cn_matches:
            return max(cn_matches, key=lambda c: c[3])
    return nearest


def find_table_footnote(
    page: Any,
    region: tuple[float, float, float, float],
    rows: list[dict[str, Any]] | None = None,
) -> tuple[float, float, float, float, str] | None:
    """Table footnote ("注: a为患病粗率") directly under a table band."""
    for row in rows if rows is not None else _visual_rows(page):
        text = _row_text(row).strip()
        if not text:
            continue
        gap = row["y0"] - region[3]
        if gap < -2 or gap > _FOOTNOTE_GAP_MAX:
            continue
        if _overlap_ratio(
            (row["x0"], row["y0"], row["x1"], row["y0"]), region
        ) <= 0:
            continue
        if text.startswith(_FOOTNOTE_PREFIX):
            return (row["x0"], row["y0"], row["x1"], row["y1"], _compact_caption(text))
    return None


def find_caption_regions(page: Any) -> list[tuple[float, float, float, float]]:
    """Borderless-table bands anchored at a caption line (表N / Table N).

    Kerned caption lines arrive shredded ("表" / "7" / "…标准" as separate
    lines), so same-baseline lines are merged by y-overlap and re-ordered
    by x before matching. The caption marks the table's top edge; the band
    ends at the next prose-like line (wide, margin-aligned) or the page
    bottom margin.
    """
    page_rect = page.rect
    mid = page_rect.width / 2
    visual = _visual_rows(page)

    caption_bands: list[tuple[float, float, float, float]] = []
    for row in visual:
        if _caption_text(row):
            caption_bands.append((row["x0"], row["y0"], row["x1"], row["y1"]))

    body_x0s = [float(r["x0"]) for r in visual if float(r["x0"]) >= 0.0]
    body_x1s = [float(r["x1"]) for r in visual if float(r["x1"]) <= page_rect.width]
    left_margin = max(4.0, min(36.0, min(body_x0s) - 2.0)) if body_x0s else 36.0
    right_margin = (
        min(page_rect.width - 4.0, max(page_rect.width - 36.0, max(body_x1s) + 2.0))
        if body_x1s
        else page_rect.width - 36.0
    )

    bands: list[tuple[float, float, float, float]] = []
    for cx0, cy0, cx1, _cy1 in sorted(caption_bands, key=lambda c: (c[1], c[0])):
        caption_row = next((r for r in visual if abs(r["y0"] - cy0) < 1 and abs(r["x0"] - cx0) < 1), None)
        # caption 所在栏（左/右半页）近似为表格横向范围；使用页面实际内容边距，
        # 避免窄边距期刊（文本起点 x≈8pt）被硬编码 36pt 切掉左侧字符。
        if cx1 <= mid + 20:
            x0, x1 = left_margin, mid - 8
        elif cx0 >= mid - 20:
            x0, x1 = mid + 8, right_margin
        else:
            x0, x1 = left_margin, right_margin
        y_max = page_rect.height * 0.92
        # 表格行 vs 正文行判别：表格数据行的同 baseline 上有多个独立片段
        #（单元格起点 308/347/485/491…）；正文行只有 1-2 个连续片段。表头行
        # 虽满宽但片段数也多。终止线 = 连续两行"满宽且片段 ≤2"的真段落。
        prev_full_y: float | None = None
        pending_y: float | None = None
        # 下一个 caption 行（同栏更靠下的 表N/Table N）是本表的硬终止线：
        # 同栏两表相邻时正文终止启发式挡不住，会把表2 并进表1 的区域。
        next_caption_y = min(
            (
                row["y0"] - 3
                for row in visual
                if row is not caption_row
                and row["y0"] > cy0 + 4
                and ((row["x0"] + row["x1"]) / 2 < mid) == ((cx0 + cx1) / 2 < mid)
                and re.match(r"^(?:表|Table)\d+", re.sub(r"\s+", "", "".join(t for _, t in sorted(row["parts"]))), re.IGNORECASE)
                and len(re.sub(r"\s+", "", "".join(t for _, t in sorted(row["parts"])))) <= 60
            ),
            default=None,
        )
        if next_caption_y is not None:
            y_max = min(y_max, next_caption_y)
        for row in visual:
            py = row["y0"]
            if py <= cy0 + 4:
                continue
            row_center = (row["x0"] + row["x1"]) / 2
            if (row_center < mid) != ((cx0 + cx1) / 2 < mid):
                continue  # 另一栏的行不是本栏表格的终止线
            row_width = row["x1"] - row["x0"]
            is_full_width = row["x0"] <= x0 + 14 and row_width >= (x1 - x0) * 0.55
            if is_full_width and len(row["parts"]) <= 2:
                consecutive = prev_full_y is not None and (py - prev_full_y) <= 24
                if consecutive and pending_y is not None:
                    y_max = pending_y  # 连续两行满宽正文 → 表格在此前结束
                    break
                pending_y = py - 3
                prev_full_y = py
            else:
                # 表格行（多片段/短行）重置连续正文计数。
                prev_full_y = None
                pending_y = None
        if y_max - cy0 >= 30:
            bands.append((x0, max(0.0, cy0 - 3), x1, y_max))
    bands.sort(key=lambda b: (b[1], b[0]))
    deduped: list[tuple[float, float, float, float]] = []
    for band in bands:
        if deduped:
            last = deduped[-1]
            if band[1] < last[3] and abs(band[0] - last[0]) <= 12:
                continue
        deduped.append(band)
    return deduped
