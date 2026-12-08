"""Text-layer PDF engine based on PyMuPDF (fitz).

Extracts the embedded text layer directly — no layout/OCR model inference —
so text-based PDFs (guidelines, papers) parse in seconds instead of the
10x-slower docling CPU layout pass. Output matches the normalized ParseResult
contract so chunk_service and extraction see the same document tree.

Safety boundaries (the router enforces them):
- Only PDFs whose text layer probe passes are routed here; scanned/complex
  documents still go to Docling.
- Two-column pages cannot be reconstructed reliably from the text layer;
  the engine raises FitzUnsuitableError and the router falls back to Docling.
- The quality gate still runs on this engine's output; a low-quality result
  falls back to Docling + OCR exactly like the docling path.
"""

from __future__ import annotations

import logging
import re
import statistics
from pathlib import Path
from typing import Any

from app.parsing.base import (
    BLOCK_HEADING,
    BLOCK_TABLE,
    BLOCK_TEXT,
    ParseBlock,
    ParseEngine,
    ParseResult,
    infer_heading_level,
    normalize_noise,
    table_block_to_markdown,
    table_block_to_text,
)

logger = logging.getLogger("zoe-cdss")

# Paragraph-numbered items that behave like headings in medical docs
# (mirrors docx_engine; requires a CJK/letter label after the number so
# bare numbers like "0.8" are not treated as headings). Each dot-separated
# component is capped at two digits: real section numbers are "1.3.10" /
# "5.2.2.4", while text-layer fragments from tables and references read
# "75523.2b(27.9a)" / "2045.1a" / "719.e8." and must stay body text.
_CN_HEADING_PATTERN = re.compile(
    r"^(?:第[一二三四五六七八九十百\d]+[章节条部]|"
    r"[一二三四五六七八九十]+[、．.]|"
    r"[（(][一二三四五六七八九十]+[）)]|"
    r"[0-9]{1,2}(?:[.、．][0-9]{1,2})*[.、．]?)\s*[\u4e00-\u9fff\u3040-\u30ffA-Za-z]"
)
_WEB_PRINT_NOISE = {"点击查看表格", "点击查看大图", "查看原图"}
_MAX_HEADING_LEN = 60
# Block font size >= page median * this ratio is treated as a heading.
_HEADING_FONT_RATIO = 1.2
# Sentence-final punctuation inside a line marks body text ("…MM)。"),
# never a heading.
_SENTENCE_PUNCT_RE = re.compile(r"[。！？；;]")
# A heading never ends with a continuation mark; "vera," / "1123431844.htm."
# are body fragments split across lines.
_TRAILING_CONTINUATION = (",", "，", "、", ".", "：", ":")
# Any letter or CJK character marks real content; "15" / "15%" / "5~7" / "2,"
# are table or figure leftovers.
_WORD_CHAR_RE = re.compile(r"[\u4e00-\u9fff\u3040-\u30ffA-Za-z]")
_CJK_RE = re.compile(r"[\u4e00-\u9fff\u3040-\u30ff]")
# Lines whose baselines are within this many points belong to the same
# visual line (digit spans carry a small baseline offset from the body
# font, e.g. "100" extracted as "1"@y+1.7 + "0多万人…"@y).
_BASELINE_TOLERANCE = 6.0
# Share of pages that may be two-column before the whole document is
# considered unsuitable for the text-layer fast path. Below the bound the
# dropped pages are almost always reference/committee sections (their
# content is filtered by the chunker anyway); a truly two-column body
# exceeds the bound and falls back to Docling.
_MAX_TWO_COLUMN_PAGES_RATIO = 0.3
# Bare number immediately followed by CJK/letter ("0多万人因烟草失去生
# 命,10预计…", "204a5.1") marks a text-layer fragment, not a numbered
# heading; real headings separate number from label ("1.3.5 过量饮酒",
# "1 生活方式干预", "第三章 诊断").
_BARE_DIGIT_CJK_RE = re.compile(r"^[0-9]+[\u4e00-\u9fff\u3040-\u30ffA-Za-z]")


class FitzUnsuitableError(RuntimeError):
    """Document layout cannot be extracted reliably from the text layer."""


class FitzEngine(ParseEngine):
    name = "fitz-text"

    SUPPORTED_SUFFIXES = {".pdf"}

    def __init__(
        self,
        file_path: Path,
        mime_type: str | None = None,
        ocr: bool = False,
        timeout_seconds: int = 300,
    ):
        super().__init__(file_path, mime_type)
        # Kept for router compatibility (docling engines expose the same flag).
        self.ocr = ocr
        self.timeout_seconds = timeout_seconds
        # Router attaches the text-layer probe result here; parse() consumes
        # per-page signals (e.g. table_like_pages) from it.
        self.probe_result: dict = {}

    def parse(self) -> ParseResult:
        try:
            import fitz
        except ImportError as exc:
            raise self._fail(
                "pymupdf is not installed. Run: pip install pymupdf"
            ) from exc

        blocks: list[ParseBlock] = []
        order = 0
        current_section = ""
        source_page_count = 0
        two_column_pages: list[int] = []
        try:
            with fitz.open(str(self.file_path)) as document:
                source_page_count = int(document.page_count)
                for page_no in range(1, source_page_count + 1):
                    page = document.load_page(page_no - 1)
                    data = page.get_text("dict")
                    page_blocks = self._page_blocks(
                        data, page_no, current_section, order
                    )
                    if page_blocks is None:
                        two_column_pages.append(page_no)
                        continue
                    for block in page_blocks:
                        order += 1
                        if block.type == BLOCK_HEADING and block.text:
                            current_section = block.text
                        blocks.append(block)
                if (
                    len(two_column_pages) / max(source_page_count, 1)
                    > _MAX_TWO_COLUMN_PAGES_RATIO
                ):
                    raise FitzUnsuitableError(
                        f"two-column layout on {len(two_column_pages)}/{source_page_count} pages"
                    )
        except FitzUnsuitableError:
            raise
        except Exception as exc:
            raise self._fail(f"fitz extraction failed: {exc}") from exc

        if not blocks:
            raise self._fail("no extractable content found (empty document)")

        text = self._blocks_to_text(blocks)
        result = ParseResult(
            title=self.file_path.stem,
            blocks=blocks,
            file_name=self.file_path.name,
            parser_name=self.name,
            markdown=self._blocks_to_markdown(blocks),
            text=text,
            pages=self._build_pages(blocks, source_page_count),
            metadata={
                "file_name": self.file_path.name,
                "parser": self.name,
                "ocr": self.ocr,
                "source_page_count": source_page_count,
                # Two-column pages are skipped by the text-layer fast path
                # (reading order is unrecoverable); they surface as failed
                # pages so the chunker/quality layers can account for them.
                "processed_page_count": source_page_count - len(two_column_pages),
                "failed_pages": sorted(two_column_pages),
            },
        )
        return result

    def _page_blocks(
        self,
        data: dict[str, Any],
        page_no: int,
        current_section: str,
        order: int,
        skip_two_column_check: bool = False,
    ) -> list[ParseBlock] | None:
        """Extract blocks for one page; None marks a two-column page."""
        raw_out = self._extract_unmerged_blocks(
            data, page_no, current_section, order,
            skip_two_column_check=skip_two_column_check,
        )
        if raw_out is None:
            return None
        return self._merge_paragraphs(raw_out)

    @classmethod
    def _extract_unmerged_blocks(
        cls,
        data: dict[str, Any],
        page_no: int,
        current_section: str,
        order: int,
        skip_two_column_check: bool = False,
    ) -> list[ParseBlock] | None:
        """Extract pre-merge text/heading blocks with exact per-block bboxes."""
        raw_blocks: list[dict[str, Any]] = [
            b for b in data.get("blocks", []) if b.get("type") == 0
        ]
        if not raw_blocks:
            return []
        if not skip_two_column_check and cls._is_two_column(raw_blocks, data):
            return None

        sizes = [
            span.get("size", 0.0)
            for block in raw_blocks
            for line in block.get("lines", [])
            for span in line.get("spans", [])
            if span.get("text", "").strip()
        ]
        page_median = statistics.median(sizes) if sizes else 12.0

        out: list[ParseBlock] = []
        for raw in raw_blocks:
            text, block_median = cls._block_text(raw, page_median)
            stripped = text.strip()
            if not stripped or len(stripped) < 2 or stripped in _WEB_PRINT_NOISE:
                continue
            is_heading = (
                block_median >= page_median * _HEADING_FONT_RATIO
                and cls._looks_like_heading(stripped)
            )
            if not is_heading:
                # Numbered items ("1.3.5 过量饮酒", "（一）直接PCI适应证") the font ratio missed.
                first_line = stripped.split("\n", 1)[0]
                is_heading = (
                    len(first_line) <= _MAX_HEADING_LEN
                    and cls._is_numbered_heading(first_line)
                )
            heading_level = infer_heading_level(stripped, default=1) if is_heading else 0
            out.append(
                ParseBlock(
                    type=BLOCK_HEADING if is_heading else BLOCK_TEXT,
                    text=stripped,
                    page_no=page_no,
                    section_title=current_section,
                    level=heading_level,
                    order=order + len(out) + 1,
                    metadata={
                        "block_id": f"block_{order + len(out) + 1}",
                        "content_type": "heading" if is_heading else "text",
                        "bbox": [round(float(v), 2) for v in (raw.get("bbox") or (0, 0, 0, 0))],
                    },
                )
            )
        return out

    @classmethod
    def extract_page_blocks_with_tables(
        cls,
        page: Any,
        page_no: int,
        tables: list[dict[str, Any]],
        cover_fn: Any,
        current_section: str = "",
    ) -> list[ParseBlock]:
        """Re-extract a page, dropping raw blocks inside table rects BEFORE merging.

        Running table removal on pre-merge blocks avoids the case where
        `_merge_paragraphs` glues a pre-table line, table rows, and a
        post-table heading into one oversized block whose bbox misses the
        table region.
        """
        data = page.get_text("dict")
        raw_blocks = cls._extract_unmerged_blocks(
            data, page_no, current_section, 0, skip_two_column_check=True
        )
        if not raw_blocks:
            return [entry["block"] for entry in tables]

        inserted = [False] * len(tables)
        spliced: list[ParseBlock] = []
        for block in raw_blocks:
            hit = None
            for idx, entry in enumerate(tables):
                if any(cover_fn(block, rect) for rect in entry["drop"]):
                    hit = idx
                    break
            if hit is None:
                spliced.append(block)
                continue
            if not inserted[hit]:
                inserted[hit] = True
                spliced.append(tables[hit]["block"])
        for idx, entry in enumerate(tables):
            if not inserted[idx]:
                table_y0 = float(entry["rect"][1])
                pos = len(spliced)
                for i, blk in enumerate(spliced):
                    bb = (blk.metadata or {}).get("bbox")
                    if bb and len(bb) >= 4 and float(bb[1]) > table_y0:
                        pos = i
                        break
                spliced.insert(pos, entry["block"])
        return cls._merge_paragraphs(spliced)

    @staticmethod
    def _merge_paragraphs(blocks: list[ParseBlock]) -> list[ParseBlock]:
        """Merge consecutive text fragments of one paragraph into one block.

        Producers of this PDF split every 1-2 visual lines into separate
        text blocks (~180/page vs ~20 real paragraphs). Two consecutive
        TEXT blocks belong to the same paragraph when they share a column
        (x0 within tolerance), the vertical gap stays within ~1.6 line
        heights, and the earlier fragment does NOT end a sentence — a
        sentence-final punctuation mark is the strongest paragraph boundary
        signal and is never merged across. Headings and tables always break
        the run, and the merged block's bbox is updated to the union box.
        """
        if len(blocks) < 2:
            return blocks
        # bbox 直接取自 block.metadata（_page_blocks 已为每个输出块附带）。
        out: list[ParseBlock] = []

        run: list[ParseBlock] = []
        run_bbox: tuple[float, float, float, float] | None = None

        def flush() -> None:
            nonlocal run, run_bbox
            if not run:
                return
            if len(run) == 1:
                out.append(run[0])
            else:
                head = run[0]
                text = ""
                for member in run:
                    part = member.text.strip()
                    if not part:
                        continue
                    # CJK 接排不加空格；Latin 尾词与次行首词之间补一个。
                    if text and text[-1].isascii() and part[0].isascii():
                        text += " "
                    text += part
                head.text = text
                if run_bbox is not None and isinstance(head.metadata, dict):
                    head.metadata["bbox"] = [round(float(v), 2) for v in run_bbox]
                out.append(head)
            run = []
            run_bbox = None

        for block in blocks:
            bbox = block.metadata.get("bbox") if isinstance(block.metadata, dict) else None
            if block.type != BLOCK_TEXT or not bbox:
                flush()
                out.append(block)
                continue
            if run:
                prev = run[-1]
                # 同栏判定用横向重叠（续行常有缩进，x0 不对齐）；页眉页脚
                # (y 差 > 阈值) 自然被 gap 条件排除。
                x_overlap = bool(run_bbox) and (
                    min(run_bbox[2], float(bbox[2])) - max(run_bbox[0], float(bbox[0])) > 8.0
                )
                gap = float(bbox[1]) - run_bbox[3] if run_bbox else 999.0
                prev_bbox = prev.metadata.get("bbox") if isinstance(prev.metadata, dict) else None
                prev_y0 = float(prev_bbox[1]) if prev_bbox else (run_bbox[1] if run_bbox else 0.0)
                line_height = max(6.0, float(bbox[3] - bbox[1]) / max(1, block.text.count("\n") + 1))
                # Prevent backward Y jumps (e.g. a top-of-page running header
                # stored at the end of the PDF stream, where gap is -700pt)
                # from gluing into the bottom paragraph of the page.
                in_vertical_flow = (
                    float(bbox[1]) >= prev_y0 - 4.0
                    and -max(line_height * 1.25, 28.0) <= gap <= line_height * 1.6
                )
                ends_sentence = bool(_SENTENCE_PUNCT_RE.search(prev.text.strip()[-2:] if prev.text.strip() else "")) or prev.text.strip().endswith(("。", "；", "！", "？", "：", ".", ";", "!", "?", ":", ")"))
                if x_overlap and in_vertical_flow and not ends_sentence:
                    run.append(block)
                    if run_bbox:
                        run_bbox = (
                            min(run_bbox[0], float(bbox[0])),
                            min(run_bbox[1], float(bbox[1])),
                            max(run_bbox[2], float(bbox[2])),
                            max(run_bbox[3], float(bbox[3])),
                        )
                    continue
                flush()
            run = [block]
            run_bbox = tuple(float(v) for v in bbox) if bbox else None
        flush()
        return out

    @staticmethod
    def _block_text(
        raw: dict[str, Any], page_median: float
    ) -> tuple[str, float]:
        """Join lines/spans of one text block preserving line breaks.

        Text-layer spacing artifacts are normalized ("1 . 3 . 5" -> "1.3.5")
        so downstream heading detection and retrieval see clean text.
        Cover/DOI/header areas often break one visual line into many
        single-character lines ("2\n0\n2\n4年修订版"). Lines whose
        baselines are within tolerance are clustered into one visual line
        and re-ordered by x, so kerned digit runs keep their reading order
        instead of being appended in y-order.
        Returns (text, block_median_font_size). Empty text yields ("", 0).
        """
        lines = raw.get("lines", [])
        raw_lines: list[tuple[float, float, str, float]] = []
        sizes: list[float] = []
        for line in lines:
            spans = line.get("spans", [])
            line_parts: list[str] = []
            line_sizes: list[float] = []
            for span in spans:
                span_text = span.get("text", "")
                if not span_text or not span_text.strip():
                    continue
                line_parts.append(span_text)
                size = span.get("size", 0.0)
                if size > 0:
                    line_sizes.append(size)
            if not line_parts:
                continue
            bbox = line.get("bbox") or (0, 0, 0, 0)
            raw_lines.append(
                (float(bbox[1]), float(bbox[0]), "".join(line_parts), line_sizes)
            )
            sizes.extend(line_sizes)
        if not raw_lines:
            return "", 0.0
        raw_lines.sort(key=lambda item: (item[0], item[1]))
        # Cluster lines into visual lines by baseline, then restore the
        # within-line reading order by x position: kerned digit runs carry
        # a small baseline offset ("100" extracted as "1"@x44 + "0"@x49 +
        # "0多万人…"@x54) and would otherwise be appended in y-order,
        # corrupting the text ("0多万人…,10预计…" instead of "100多万人…").
        clusters: list[list[tuple[float, float, str]]] = []
        for baseline, x0, text, _ in raw_lines:
            if clusters and abs(baseline - clusters[-1][-1][0]) <= _BASELINE_TOLERANCE:
                clusters[-1].append((baseline, x0, text))
            else:
                clusters.append([(baseline, x0, text)])
        merged: list[str] = []
        for cluster in clusters:
            cluster.sort(key=lambda item: (item[1], item[0]))
            line_text = "".join(item[2] for item in cluster)
            if line_text.strip():
                merged.append(normalize_noise(line_text))
        block_median = statistics.median(sizes) if sizes else page_median
        return "\n".join(part for part in merged if part), block_median

    @staticmethod
    def _looks_like_heading(text: str) -> bool:
        """Guard the font-size heading path against body/figure fragments.

        A larger-than-body font alone is not enough: figure axis labels and
        table cells are also set larger (`mmHg`, `15%`), and the English
        abstract's wrapped lines come out as lowercase fragments (`tissue`,
        `kinase`). Real headings are short, free of sentence-final
        punctuation, and (in a Latin run) capitalised.
        """
        stripped = text.strip()
        if not stripped or len(stripped) > _MAX_HEADING_LEN:
            return False
        if _SENTENCE_PUNCT_RE.search(stripped):
            return False
        if stripped.endswith(_TRAILING_CONTINUATION):
            return False
        if not _WORD_CHAR_RE.search(stripped):
            return False
        # No CJK: a genuine heading is Title Case / ALL CAPS; lowercase
        # fragments are wrapped body text.
        if not _CJK_RE.search(stripped) and not stripped[0].isupper():
            return False
        return True

    @staticmethod
    def _is_numbered_heading(line: str) -> bool:
        """`1.3.5 过量饮酒` / `（一）直接PCI适应证` style label, guarded against fragments."""
        if not line:
            return False
        # Bare "0多万人…" fragments start mid-sentence, not with a real label.
        if _BARE_DIGIT_CJK_RE.match(line):
            return False
        if _SENTENCE_PUNCT_RE.search(line):
            return False
        if line.endswith((",", "，", "、", ";", "；")):
            return False
        # A digit-led line with a clause comma is a sentence ("50.9岁)的分析
        # 显示,与正常血压相比…"), not a numbered label.
        if line[0].isdigit() and ("," in line or "，" in line):
            return False
        return bool(_CN_HEADING_PATTERN.match(line))

    @staticmethod
    def _is_two_column(
        raw_blocks: list[dict[str, Any]], data: dict[str, Any]
    ) -> bool:
        """Heuristic: two text columns on the same baseline.

        PyMuPDF keeps the two columns of a visual line as separate lines
        inside one block (same y0, disjoint x ranges) — but it also splits
        digit runs ("2015年") into per-character lines and tables into
        per-cell lines, so lines on the same baseline are clustered first
        (within 6px, x-contiguous only) and the check runs on the merged
        clusters. A page is two-column only when the same-baseline gaps
        span most of the page height: tables (cells on one baseline) live
        in a small band, while real columns run from top to bottom.
        Running heads split left/right on one baseline, so the top/bottom
        10% of the page is excluded.
        """
        width = float(data.get("width") or 0)
        height = float(data.get("height") or 0)
        if width <= 0 or height <= 0:
            return False
        gap_threshold = width * 0.25
        baseline_tolerance = 8.0
        merge_tolerance = 6.0
        header_band = height * 0.1
        footer_band = height * 0.9
        trigger_ys: list[float] = []
        for block in raw_blocks:
            lines: list[tuple[float, float, float, float]] = []
            for line in block.get("lines", []):
                bbox = line.get("bbox") or (0, 0, 0, 0)
                text = "".join(
                    s.get("text", "") for s in line.get("spans", [])
                )
                if not text.strip():
                    continue
                if bbox[1] < header_band or bbox[1] > footer_band:
                    continue
                lines.append((bbox[0], bbox[1], bbox[2], bbox[3]))
            if not lines:
                continue
            # Cluster lines on the same baseline into one visual line.
            # Only x-contiguous fragments merge (per-character digit runs);
            # a large x gap on the same baseline is a column/cell signal
            # and must survive the clustering.
            clusters: list[tuple[float, float, float]] = []
            for x0, y0, x1, _ in sorted(lines, key=lambda item: (item[1], item[0])):
                if clusters and abs(y0 - clusters[-1][0]) <= merge_tolerance:
                    if x0 - clusters[-1][2] <= 40:
                        clusters[-1] = (
                            clusters[-1][0],
                            min(clusters[-1][1], x0),
                            max(clusters[-1][2], x1),
                        )
                        continue
                clusters.append((y0, x0, x1))
            for index in range(len(clusters)):
                for other in range(index + 1, len(clusters)):
                    if abs(clusters[index][0] - clusters[other][0]) > baseline_tolerance:
                        continue
                    left, right = sorted(
                        (clusters[index], clusters[other]), key=lambda c: c[1]
                    )
                    if right[1] - left[2] > gap_threshold:
                        trigger_ys.append(left[0])
        if not trigger_ys:
            return False
        # Tables trigger the same gap but stay in a small band; real
        # two-column text spans most of the page height.
        return max(trigger_ys) - min(trigger_ys) >= height * 0.4

    @staticmethod
    def _build_pages(
        blocks: list[ParseBlock], source_page_count: int | None = None
    ) -> list[dict[str, Any]]:
        pages: dict[int, dict[str, Any]] = {}
        page_count = max(source_page_count or 0, max((b.page_no for b in blocks), default=0))
        for page_no in range(1, page_count + 1):
            pages[page_no] = {"page_no": page_no, "text": "", "tables": []}
        for block in blocks:
            page = pages.setdefault(block.page_no, {"page_no": block.page_no, "text": "", "tables": []})
            if block.type in (BLOCK_TEXT, BLOCK_HEADING):
                page["text"] += ("" if not page["text"] else "\n") + block.text
            elif block.type == BLOCK_TABLE and block.table:
                page["tables"].append(block.table)
        return [pages[k] for k in sorted(pages)]

    @staticmethod
    def _blocks_to_text(blocks: list[ParseBlock]) -> str:
        parts: list[str] = []
        for block in blocks:
            if block.type == BLOCK_HEADING:
                parts.append(f"## {block.text}")
            elif block.type == BLOCK_TABLE and block.table:
                parts.append(table_block_to_text(block))
            elif block.text:
                parts.append(block.text)
        return "\n\n".join(p for p in parts if p)

    @staticmethod
    def _blocks_to_markdown(blocks: list[ParseBlock]) -> str:
        parts: list[str] = []
        for block in blocks:
            if block.type == BLOCK_HEADING:
                parts.append(f"{'#' * max(1, block.level)} {block.text}")
            elif block.type == BLOCK_TABLE and block.table:
                parts.append(table_block_to_markdown(block))
            elif block.text:
                parts.append(block.text)
        return "\n\n".join(p for p in parts if p)
