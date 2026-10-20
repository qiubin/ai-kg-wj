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
# 三线表定位：等宽横线组（宽 > 60% 页宽、高 < 2pt）。
_HLINE_MIN_WIDTH_RATIO = 0.6
_HLINE_MAX_HEIGHT = 2.0


@dataclass
class TableRegion:
    """One detected table area on a page, in PDF points (1-based page)."""

    page_no: int
    x0: float
    y0: float
    x1: float
    y1: float
    method: str  # "ruled" | "hlines" | "caption"


def _clean_cell(value: Any) -> str:
    if value is None:
        return ""
    return re.sub(r"\s+", " ", str(value)).strip()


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


def extract_ruled_tables(pdf_path: Path, page_no: int) -> list[list[list[str]]]:
    """Ruled tables on one page via pdfplumber lines strategy (no model)."""
    try:
        import pdfplumber
    except ImportError:
        return []
    matrices: list[list[list[str]]] = []
    try:
        with pdfplumber.open(str(pdf_path)) as pdf:
            page = pdf.pages[page_no - 1]
            for table in page.find_tables(
                {"vertical_strategy": "lines", "horizontal_strategy": "lines"}
            ):
                data = table.extract() or []
                matrix = [[_clean_cell(c) for c in row] for row in data]
                if gate_matrix(matrix):
                    matrices.append(matrix)
    except Exception as exc:
        logger.warning("pdfplumber table extract p%s failed: %s", page_no, exc)
    return matrices


def find_hline_regions(page: Any) -> list[tuple[float, float, float, float]]:
    """Group horizontal ruling lines into candidate table bands (x0,y0,x1,y1).

    Three-line tables draw 2+ full-width hairlines around the header/body;
    running text never does. Groups need >=2 lines of similar x-extent.
    """
    page_width = page.rect.width
    hlines: list[tuple[float, float, float]] = []  # (x0, x1, y)
    for drawing in page.get_drawings():
        rect = drawing.get("rect")
        if rect is None:
            continue
        if rect.height <= _HLINE_MAX_HEIGHT and rect.width >= page_width * _HLINE_MIN_WIDTH_RATIO:
            hlines.append((rect.x0, rect.x1, rect.y0))
    if len(hlines) < 2:
        return []
    hlines.sort(key=lambda h: h[2])
    groups: list[list[tuple[float, float, float]]] = [[hlines[0]]]
    for line in hlines[1:]:
        prev = groups[-1][-1]
        # 同组：x 覆盖相近（容差 12pt）且 y 间距在表内行距范围（页眉/页脚线
        # 与表区之间隔着整栏正文，间距 500pt+，断开防止整页并成一个 clip）。
        if (
            abs(line[0] - prev[0]) <= 12
            and abs(line[1] - prev[1]) <= 12
            and line[2] - prev[2] <= _HLINE_GAP_MAX
        ):
            groups[-1].append(line)
        else:
            groups.append([line])
    # 三线表常只有"顶线+表头线"两条近距线和一条远距底线（表体无行线，
    # 实测 p66 表33: 388/402/629，表头带到底线 227pt）：断组后紧随的单线
    # 是上一组的表底，收编进上一组，否则表体被截走只留表头。
    merged: list[list[tuple[float, float, float]]] = []
    for group in groups:
        if (
            len(group) == 1
            and merged
            and abs(group[0][0] - merged[-1][-1][0]) <= 12
            and abs(group[0][1] - merged[-1][-1][1]) <= 12
            and group[0][2] - merged[-1][-1][2] <= 320
        ):
            merged[-1].append(group[0])
        else:
            merged.append(group)
    groups = merged
    regions: list[tuple[float, float, float, float]] = []
    for group in groups:
        if len(group) < 2:
            continue
        x0 = min(g[0] for g in group)
        x1 = max(g[1] for g in group)
        regions.append((x0 - 2, group[0][2] - 4, x1 + 2, group[-1][2] + 4))
    return regions


class LinelessRecognizer:
    """Lazily initialized LORE + RapidOCR stack (ONNX, CPU)."""

    def __init__(self) -> None:
        self._rec = None
        self._ocr = None

    def available(self) -> bool:
        try:
            import lineless_table_rec  # noqa: F401
            import rapidocr  # noqa: F401

            return True
        except ImportError:
            return False

    def _ensure(self) -> bool:
        if self._rec is not None:
            return True
        try:
            import numpy as np
            from lineless_table_rec import LinelessTableRecognition
            from lineless_table_rec.main import LinelessTableInput
            from rapidocr import RapidOCR

            self._rec = LinelessTableRecognition(LinelessTableInput())
            self._ocr = RapidOCR()
            self._np = np
            return True
        except Exception as exc:
            logger.warning("lineless table recognizer unavailable: %s", exc)
            return False

    def recognize(self, image) -> list[list[str]] | None:
        """Image (HxWx3 uint8) -> HTML -> cell matrix; None on failure."""
        if not self._ensure():
            return None
        try:
            np = self._np
            result = self._ocr(np.ascontiguousarray(image))
            pairs = [
                [np.array(box), text, float(score)]
                for box, text, score in zip(result.boxes, result.txts, result.scores)
            ]
            out = self._rec(np.ascontiguousarray(image), ocr_result=pairs)
            html = getattr(out, "pred_html", "") or ""
            return html_to_matrix(html)
        except Exception as exc:
            logger.warning("lineless table recognition failed: %s", exc)
            return None


_TR_ROW_RE = re.compile(r"<tr[^>]*>(.*?)</tr>", re.S | re.I)
_TR_CELL_RE = re.compile(r"<t[dh][^>]*>(.*?)</t[dh]>", re.S | re.I)
_TAG_RE = re.compile(r"<[^>]+>")


def html_to_matrix(html: str) -> list[list[str]]:
    import html as html_lib

    rows: list[list[str]] = []
    for row_html in _TR_ROW_RE.findall(html or ""):
        cells = []
        for cell in _TR_CELL_RE.findall(row_html):
            text = _TAG_RE.sub("", cell)
            cells.append(_clean_cell(html_lib.unescape(text)))
        if any(cells):
            rows.append(cells)
    return rows


def extract_lineless_tables(
    pdf_path: Path,
    page_no: int,
    recognizer: LinelessRecognizer,
    clip: tuple[float, float, float, float],
) -> list[list[list[str]]]:
    """Render one region and recognize it as a borderless table."""
    try:
        import fitz
        import numpy as np
    except ImportError:
        return []
    try:
        with fitz.open(str(pdf_path)) as doc:
            page = doc.load_page(page_no - 1)
            rect = fitz.Rect(*clip) & page.rect
            if rect.is_empty or rect.height < 8 or rect.width < 40:
                return []
            pix = page.get_pixmap(dpi=200, clip=rect)
            image = np.frombuffer(pix.samples, dtype=np.uint8).reshape(
                pix.height, pix.width, pix.n
            )
            if pix.n == 4:
                image = image[:, :, :3]
        matrix = recognizer.recognize(image)
        if matrix is None:
            return []
        return [matrix] if gate_matrix(matrix) else []
    except Exception as exc:
        logger.warning("lineless table extract p%s failed: %s", page_no, exc)
        return []


def find_caption_regions(page: Any) -> list[tuple[float, float, float, float]]:
    """Borderless-table bands anchored at a caption line (表N / Table N).

    Kerned caption lines arrive shredded ("表" / "7" / "…标准" as separate
    lines), so same-baseline lines are merged by y-overlap and re-ordered
    by x before matching. The caption marks the table's top edge; the band
    ends at the next prose-like line (wide, margin-aligned) or the page
    bottom margin.
    """
    data = page.get_text("dict")
    page_rect = page.rect
    lines: list[tuple[float, float, float, float, str]] = []
    for block in data.get("blocks", []):
        if block.get("type") != 0:
            continue
        for line in block.get("lines", []):
            text = "".join(s.get("text", "") for s in line.get("spans", [])).strip()
            if not text:
                continue
            bbox = line.get("bbox") or (0, 0, 0, 0)
            lines.append((bbox[0], bbox[1], bbox[2], bbox[3], text))

    # 同 baseline（y 重叠 ≥50%）且同栏（x 中心同侧）合并为视觉行，x 排序拼接
    # 还原被 kern 拆开的 caption；跨栏同高行是不同视觉行，不能合并。
    mid = page_rect.width / 2
    lines.sort(key=lambda l: (l[1], l[0]))
    visual: list[dict[str, Any]] = []
    for x0, y0, x1, y1, text in lines:
        y_center = (y0 + y1) / 2
        # 同 baseline 且水平相邻/重叠（x 间隙 < 12pt）的行合并：栏中线判定在
        # caption 骑跨中线时失效（'证据等级' center 恰好过 mid），改为看
        # 片段之间是否真的有空档 —— 双栏之间的空隙通常 > 20pt。
        target = None
        for row in reversed(visual[-4:]):
            gap_x = max(row["x0"], x0) - min(row["x1"], x1)
            if gap_x < 12:
                target = row
                break
        if target is not None:
            overlap = min(target["y1"], y1) - max(target["y0"], y0)
            min_h = min(target["y1"] - target["y0"], y1 - y0)
            target_y_center = (target["y0"] + target["y1"]) / 2
            # y 重叠 ≥50% 或基线中心距 < 4pt（kern 抖动）都算同一视觉行。
            if (
                min_h > 0
                and (overlap / min_h >= 0.5 or abs(y_center - target_y_center) < 4)
            ):
                target["x0"] = min(target["x0"], x0)
                target["x1"] = max(target["x1"], x1)
                target["y0"] = min(target["y0"], y0)
                target["y1"] = max(target["y1"], y1)
                target["parts"].append((x0, text))
                continue
        visual.append({"x0": x0, "y0": y0, "x1": x1, "y1": y1, "parts": [(x0, text)]})
    visual.sort(key=lambda r: (r["y0"], r["x0"]))

    caption_bands: list[tuple[float, float, float, float]] = []
    for row in visual:
        row["parts"].sort()
        compact = re.sub(r"\s+", "", "".join(t for _, t in row["parts"]))
        if re.match(r"^(?:表|Table)\d+", compact, re.IGNORECASE) and len(compact) <= 60:
            caption_bands.append((row["x0"], row["y0"], row["x1"], row["y1"]))

    bands: list[tuple[float, float, float, float]] = []
    for cx0, cy0, cx1, _cy1 in sorted(caption_bands, key=lambda c: (c[1], c[0])):
        caption_row = next((r for r in visual if abs(r["y0"] - cy0) < 1 and abs(r["x0"] - cx0) < 1), None)
        # caption 所在栏（左/右半页）近似为表格横向范围。
        if cx1 <= mid + 20:
            x0, x1 = 36.0, mid - 8
        elif cx0 >= mid - 20:
            x0, x1 = mid + 8, page_rect.width - 36
        else:
            x0, x1 = 36.0, page_rect.width - 36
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