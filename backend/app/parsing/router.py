"""Engine router — deterministic routing, no fallbacks.

Each file type maps to exactly one engine; engines are picked for maximum
accuracy, not convenience:
- text/md -> TextEngine
- docx   -> DocxEngine (python-docx, style-aware headings + table matrices)
- pdf    -> DoclingEngine (layout + tables + reading order; OCR enabled for
            scanned pages, text-layer pages are extracted directly)

There is deliberately NO fallback chain: a failed or low-quality parse is a
hard failure with a readable reason (e.g. missing engine, scanned PDF without
OCR deps). Degraded output is worse than no output for CDSS knowledge
production. Parse artifacts are cached by file content hash so unchanged
files never re-parse.
"""

from __future__ import annotations

import logging
import tempfile
import threading
import time
from contextlib import contextmanager
from functools import lru_cache
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from typing import Any

from app.core.config import Settings
from app.parsing.base import BLOCK_TABLE, CONTRACT_VERSION, ParseBlock, ParseEngine, ParseResult
from app.parsing.cache import ParseCache
from app.parsing.docx_engine import DocxEngine
from app.parsing.docling_engine import DoclingEngine
from app.parsing.fitz_engine import FitzEngine, FitzUnsuitableError
from app.parsing.table_rec import (
    LinelessRecognizer,
    extract_lineless_tables,
    extract_ruled_tables,
    find_caption_regions,
    find_hline_regions,
)
from app.parsing.table_rec import TABLE_CAPTION_RE as TABLE_CAPTION_PROBE_RE
from app.parsing.text_engine import TextEngine
from app.parsing.quality import assess_quality, is_low_quality

logger = logging.getLogger("zoe-cdss")

_LINELESS_RECOGNIZER: LinelessRecognizer | None = None


def _lineless_recognizer() -> LinelessRecognizer | None:
    """Process-wide LORE recognizer; None when the ONNX stack is missing."""
    global _LINELESS_RECOGNIZER
    if _LINELESS_RECOGNIZER is None:
        candidate = LinelessRecognizer()
        if not candidate.available():
            return None
        _LINELESS_RECOGNIZER = candidate
    return _LINELESS_RECOGNIZER


def _table_caption_text(page: Any) -> str:
    """First leading 表N/Table N line on the page, kept as table context."""
    import re as _re

    try:
        from app.parsing.table_rec import TABLE_CAPTION_RE

        for block in page.get_text("dict").get("blocks", []):
            if block.get("type") != 0:
                continue
            for line in block.get("lines", []):
                text = "".join(
                    s.get("text", "") for s in line.get("spans", [])
                ).strip()
                if text and TABLE_CAPTION_RE.match(text.split("\n", 1)[0]):
                    return text
    except Exception:
        pass
    return ""


class ParseRouter:
    """Routes a file to its single correct engine and enforces quality.

    Engine execution is bounded by two concurrency gates: light engines
    (PyMuPDF fast path / python-docx / plain text) share one semaphore so they
    never queue behind a running Docling conversion, while Docling (layout +
    OCR models, RAM heavy) has its own stricter gate.
    """

    def __init__(
        self,
        settings: Settings,
        light_gate: threading.BoundedSemaphore | None = None,
        heavy_gate: threading.BoundedSemaphore | None = None,
    ):
        self.settings = settings
        self.cache = ParseCache(settings.parsed_dir / "cache")
        self.light_gate = light_gate
        self.heavy_gate = heavy_gate

    @contextmanager
    def _engine_gate(self, engine: ParseEngine):
        """Hold the gate matching this engine's cost class during parse()."""
        gate = self.heavy_gate if isinstance(engine, DoclingEngine) else self.light_gate
        if gate is None:
            yield
            return
        with gate:
            yield

    @staticmethod
    @lru_cache(maxsize=None)
    def _dependency_version(package: str) -> str:
        try:
            return version(package)
        except PackageNotFoundError:
            return "missing"

    def _cache_profile(self, file_path: Path | None = None) -> str:
        suffix = file_path.suffix.lower() if file_path else ""
        dependency = "python-docx"
        if suffix == ".pdf":
            dependency = "|".join(
                (
                    "docling=" + self._dependency_version("docling"),
                    "fitz=" + self._dependency_version("pymupdf"),
                    f"text_first={self.settings.parser_pdf_text_first}",
                )
            )
        return "|".join(
            (
                # v6: 表格页 Docling 替换不再丢块（v5 会把回补页整体删空）。
                # v7: 表格页探测增加 caption 命中，路由/质量口径变化。
                # v8: 本地表格恢复（真矩阵替换 1×1）+ 段落合并 + heading 层级，
                #     产物语义全变，旧缓存条目一律失效。
                "parse-router-v8",
                CONTRACT_VERSION,
                self.settings.parser_engine,
                f"ocr={self.settings.parser_ocr_enabled}",
                f"batch={self.settings.parser_pdf_batch_pages}",
                f"table_first={self.settings.parser_table_page_detection}:"
                f"{self.settings.parser_table_page_min_drawings}:"
                f"{self.settings.parser_table_page_max_ratio}",
                f"{dependency}",
            )
        )

    def parse(self, file_path: Path, mime_type: str | None = None) -> dict[str, Any]:
        """Parse a file into the normalized contract dict.

        Content-hash cached results are returned directly; otherwise the
        routed engine runs and its output must pass the quality gate. For
        PDFs with a few failed pages, only those pages are re-parsed with
        OCR (the correct engine for scans); a globally low-quality result
        is re-parsed whole with OCR. OCR failure is a hard error — degraded
        output is never accepted.
        """
        timings: dict[str, float] = {}
        stage = time.perf_counter()
        file_hash = self.cache.cache_key(file_path, self._cache_profile(file_path))
        cached = self.cache.get(file_hash)
        timings["cache_lookup"] = round(time.perf_counter() - stage, 3)
        if cached is not None:
            logger.info(
                "parse cache hit file=%s hash=%s lookup=%.3fs",
                file_path.name, file_hash, timings["cache_lookup"],
            )
            return cached

        engine = self._route(file_path, mime_type)
        logger.info("parse start file=%s engine=%s", file_path.name, engine.name)
        stage = time.perf_counter()
        try:
            with self._engine_gate(engine):
                result: ParseResult = engine.parse()
        except FitzUnsuitableError as exc:
            # Text layer cannot reconstruct the layout (e.g. two-column):
            # fall back to the layout engine instead of degrading output.
            logger.info("fitz unsuitable (%s), falling back to docling", exc)
            engine = DoclingEngine(
                file_path, mime_type, ocr=False,
                timeout_seconds=self.settings.parser_local_timeout_seconds,
                batch_pages=self.settings.parser_pdf_batch_pages,
            )
            with self._engine_gate(engine):
                result = engine.parse()
        timings["engine_parse"] = round(time.perf_counter() - stage, 2)

        stage = time.perf_counter()
        quality = assess_quality(
            result.blocks,
            source_page_count=(result.metadata or {}).get("source_page_count"),
            processed_page_count=(result.metadata or {}).get("processed_page_count"),
            failed_pages=(result.metadata or {}).get("failed_pages"),
        )
        result.quality = quality
        timings["quality"] = round(time.perf_counter() - stage, 3)

        # fitz fast path: pages the text layer cannot reconstruct (two-column
        # layouts, dropped pages) plus table-dense pages (linearised into
        # garbled rows) are re-parsed with Docling (no OCR — they are text
        # pages) and REPLACED in the result; a large share means the layout is
        # beyond the fast path and the whole document falls back to Docling.
        if engine.name == "fitz-text":
            failed_pages = [int(p) for p in quality.get("failed_pages") or []]
            source_page_count = int(quality.get("source_page_count") or 0)
            probe = getattr(engine, "probe_result", None) or {}
            table_pages = (
                [int(p) for p in probe.get("table_like_pages") or []]
                if self.settings.parser_table_page_detection
                else []
            )
            # Local table recovery first: ruled (pdfplumber) and borderless
            # (LORE) extractors rebuild real cell matrices for table pages
            # at a fraction of the Docling retry cost. Pages they resolve
            # leave the recovery set; the rest still go to Docling.
            stage = time.perf_counter()
            table_pages = self._recover_tables_locally(file_path, result, table_pages)
            timings["table_rec"] = round(time.perf_counter() - stage, 2)
            # Replace semantics: fitz output for these pages is either missing
            # (dropped two-column pages) or garbled (table linearisation), so
            # Docling blocks substitute them instead of merging on top.
            # Pages where local table recovery already produced gated matrices
            # keep those matrices: the retry uses replace=False so recovered
            # table blocks survive alongside the re-parsed text blocks.
            recovered_table_pages = set(result.metadata.get("table_rec_pages") or [])
            recovery_pages = sorted(set(failed_pages) | set(table_pages))
            if recovery_pages and source_page_count:
                ratio = len(recovery_pages) / source_page_count
                stage = time.perf_counter()
                if ratio <= 0.5:
                    logger.info(
                        "fitz layout-recovery pages %s/%s (failed=%s tables=%s), docling retry",
                        len(recovery_pages), source_page_count, len(failed_pages), len(table_pages),
                    )
                    retried = self._retry_pages_with_docling(
                        file_path, mime_type, result, recovery_pages,
                        ocr=False,
                        replace=not recovered_table_pages,
                        keep_pages=recovered_table_pages or None,
                    )
                    timings["docling_retry"] = round(time.perf_counter() - stage, 2)
                    if retried is not None:
                        result, quality = retried
                        result.quality = quality
                else:
                    logger.info(
                        "fitz recovery set %s/%s too large, falling back to docling",
                        len(recovery_pages), source_page_count,
                    )
                    engine = DoclingEngine(
                        file_path, mime_type, ocr=False,
                        timeout_seconds=self.settings.parser_local_timeout_seconds,
                        batch_pages=self.settings.parser_pdf_batch_pages,
                    )
                    with self._engine_gate(engine):
                        result = engine.parse()
                    quality = assess_quality(
                        result.blocks,
                        source_page_count=(result.metadata or {}).get("source_page_count"),
                        processed_page_count=(result.metadata or {}).get("processed_page_count"),
                        failed_pages=(result.metadata or {}).get("failed_pages"),
                    )
                    result.quality = quality

        # OCR retry only applies to docling output: fitz failed pages are
        # two-column layout pages (not scans) and are dropped by design —
        # the chunker's noise filters (references/committees) cover them.
        if (
            isinstance(engine, DoclingEngine)
            and not engine.ocr
            and self.settings.parser_ocr_enabled
        ):
            failed_pages = [int(p) for p in quality.get("failed_pages") or []]
            source_page_count = int(quality.get("source_page_count") or 0)
            score_low = float(quality.get("score") or 0) < self.settings.parser_quality_threshold

            stage = time.perf_counter()
            # A handful of failed pages should not force a full-document OCR
            # pass (CPU OCR is an order of magnitude slower than layout
            # parsing): retry only those pages and merge the blocks back.
            if failed_pages and source_page_count and len(failed_pages) / source_page_count < 0.2:
                logger.info(
                    "pdf failed pages %s/%s, retrying only those with OCR",
                    failed_pages, source_page_count,
                )
                retried = self._ocr_failed_pages(file_path, mime_type, result, failed_pages)
                timings["ocr_retry"] = round(time.perf_counter() - stage, 2)
                if retried is not None:
                    result, quality = retried
                    result.quality = quality
            # Scanned PDFs: the text-layer pass produces near-empty output.
            # Retry the whole document once with OCR (the correct engine for
            # scans) when the readability score is low.
            if is_low_quality(quality, self.settings.parser_quality_threshold) and (
                score_low or not failed_pages
            ):
                logger.info(
                    "pdf looks scanned (score=%s), retrying with OCR",
                    quality.get("score"),
                )
                stage = time.perf_counter()
                ocr_engine = DoclingEngine(
                    file_path, mime_type, ocr=True,
                    timeout_seconds=self.settings.parser_local_timeout_seconds,
                    batch_pages=self.settings.parser_pdf_batch_pages,
                )
                with self._engine_gate(ocr_engine):
                    result = ocr_engine.parse()
                timings["ocr_full"] = round(time.perf_counter() - stage, 2)
                quality = assess_quality(
                    result.blocks,
                    source_page_count=(result.metadata or {}).get("source_page_count"),
                    processed_page_count=(result.metadata or {}).get("processed_page_count"),
                    failed_pages=(result.metadata or {}).get("failed_pages"),
                )
                result.quality = quality

        if is_low_quality(quality, self.settings.parser_quality_threshold):
            raise RuntimeError(
                f"文档解析质量不达标（score={quality.get('score')}，阈值="
                f"{self.settings.parser_quality_threshold}）。"
                f"引擎 {engine.name} 输出异常：乱码率 {quality.get('garbled_ratio')}，"
                f"有效字符 {quality.get('char_count')}，页覆盖率 "
                f"{quality.get('coverage_ratio')}，失败页 {quality.get('failed_pages')}。"
                "请检查文件是否损坏；"
                f"若为扫描件请确认已安装 OCR 环境（docling OCR / torch）。"
            )

        stage = time.perf_counter()
        data = result.to_dict()
        self.cache.put(file_hash, data)
        timings["cache_put"] = round(time.perf_counter() - stage, 3)
        logger.info(
            "parse timings file=%s engine=%s total=%.1fs stages=%s",
            file_path.name, engine.name, sum(timings.values()), timings,
        )
        return data

    def _ocr_failed_pages(
        self,
        file_path: Path,
        mime_type: str | None,
        base: ParseResult,
        failed_pages: list[int],
    ) -> tuple[ParseResult, dict[str, Any]] | None:
        """Re-parse only `failed_pages` with OCR and merge them back.

        Returns None when PyMuPDF/OCR is unavailable or the retry itself
        fails; the caller then falls through to the whole-document OCR path
        (which applies when the quality gate is still missed).
        """
        return self._retry_pages_with_docling(
            file_path, mime_type, base, failed_pages, ocr=True
        )

    def _recover_tables_locally(
        self, file_path: Path, base: ParseResult, table_pages: list[int]
    ) -> list[int]:
        """Rebuild table blocks in-place; returns pages still needing Docling.

        For each probe-flagged table page the local extractors (pdfplumber
        for ruled tables, LORE+OCR for borderless/three-line ones) produce
        gated cell matrices. A page resolves when it yields at least one
        matrix: its fitz text blocks are dropped and replaced by table
        blocks (the fast path linearises tables into garbled prose, so
        replacement is the correct semantics) plus the caption line kept
        for retrieval. Unresolved pages stay in the return list for the
        Docling retry.
        """
        if not table_pages:
            return []
        try:
            import fitz
        except ImportError:
            return table_pages
        recognizer = _lineless_recognizer()
        if recognizer is None:
            return table_pages
        remaining: list[int] = []
        recovered_pages: list[int] = []
        new_blocks: list[ParseBlock] = []
        try:
            with fitz.open(str(file_path)) as doc:
                for page_no in table_pages:
                    if not 1 <= page_no <= doc.page_count:
                        continue
                    page = doc.load_page(page_no - 1)
                    matrices = extract_ruled_tables(file_path, page_no)
                    method = "ruled"
                    if not matrices:
                        regions = find_hline_regions(page) or find_caption_regions(page)
                        matrices = [
                            m
                            for clip in regions
                            for m in extract_lineless_tables(
                                file_path, page_no, recognizer, clip
                            )
                        ]
                        method = "local-model"
                    if not matrices:
                        remaining.append(page_no)
                        continue
                    # Keep the caption line (if any) for retrieval context.
                    caption = _table_caption_text(page)
                    recovered_pages.append(page_no)
                    for matrix in matrices:
                        new_blocks.append(
                            ParseBlock(
                                type=BLOCK_TABLE,
                                text=caption or "表格",
                                page_no=page_no,
                                order=0,
                                table=matrix,
                                metadata={
                                    "content_type": "table",
                                    "table_method": method,
                                },
                            )
                        )
        except Exception as exc:
            logger.warning("local table recovery failed: %s", exc)
            return table_pages
        if not recovered_pages:
            return table_pages
        resolved = set(recovered_pages)
        base.blocks = [b for b in base.blocks if b.page_no not in resolved]
        base.blocks.extend(new_blocks)
        base.blocks.sort(key=lambda b: (b.page_no, b.order))
        for order, block in enumerate(base.blocks, start=1):
            block.order = order
        metadata = base.metadata or {}
        metadata["table_rec_pages"] = recovered_pages
        base.markdown = FitzEngine._blocks_to_markdown(base.blocks)
        base.text = FitzEngine._blocks_to_text(base.blocks)
        logger.info(
            "local table recovery rebuilt %d table page(s): %s",
            len(recovered_pages), recovered_pages,
        )
        return remaining

    def _retry_pages_with_docling(
        self,
        file_path: Path,
        mime_type: str | None,
        base: ParseResult,
        failed_pages: list[int],
        ocr: bool,
        replace: bool = False,
        keep_pages: set[int] | None = None,
    ) -> tuple[ParseResult, dict[str, Any]] | None:
        """Re-parse specific pages with Docling and merge the blocks back.

        ocr=False is used for fitz fast-path pages that need layout recovery
        (two-column / full-page tables); ocr=True is the scan retry path.

        replace=True drops the base engine's blocks for those pages before
        merging (they are garbled/missing there). The filter MUST run on
        `base.blocks`, never on the merged list: retry blocks carry the
        remapped ORIGINAL page numbers, so filtering after the merge deleted
        the replacements together with the originals and left those pages
        empty. keep_pages exempts pages from the replace filter (their base
        blocks — e.g. locally recovered table matrices — survive the merge).

        Returns None when the retry itself fails.
        """
        try:
            import fitz
        except ImportError:
            return None
        try:
            with fitz.open(str(file_path)) as source:
                page_count = int(source.page_count)
                indices = sorted({p - 1 for p in failed_pages if 1 <= p <= page_count})
                if not indices:
                    return None
                subset = fitz.open()
                try:
                    for index in indices:
                        subset.insert_pdf(source, from_page=index, to_page=index)
                    with tempfile.NamedTemporaryFile(
                        prefix="docling-retry-", suffix=".pdf", delete=False
                    ) as temp:
                        temp_path = Path(temp.name)
                    try:
                        subset.save(str(temp_path))
                    finally:
                        subset.close()
                    engine = DoclingEngine(
                        temp_path, mime_type, ocr=ocr,
                        timeout_seconds=self.settings.parser_local_timeout_seconds,
                        batch_pages=max(1, len(indices)),
                    )
                    with self._engine_gate(engine):
                        retry_result = engine.parse()
                finally:
                    temp_path.unlink(missing_ok=True)

            # Temp-PDF page numbers -> original page numbers.
            original_of = {position + 1: indices[position] + 1 for position in range(len(indices))}
            for block in retry_result.blocks:
                block.page_no = original_of.get(block.page_no, block.page_no)
                # Docling 的表格结构默认关闭，产出的 table 块是整表压平的
                # 1×1 单元格 —— 本地恢复已出真矩阵的页不允许这种垃圾混入，
                # 其余页的 1×1 也无行列语义，降级为普通文本块。
                if block.type == BLOCK_TABLE and block.table:
                    flat = len(block.table) == 1 and len(block.table[0]) == 1
                    if flat and keep_pages and block.page_no in keep_pages:
                        block.type = "text"
                        block.text = (block.table[0][0] or "")[:2000] or block.text
                        block.table = None
                        block.metadata = {**(block.metadata or {}), "content_type": "text"}

            replaced = set(failed_pages)
            if keep_pages:
                replaced -= set(keep_pages)
            base_blocks = (
                [b for b in base.blocks if b.page_no not in replaced]
                if replace
                else base.blocks
            )
            merged = [*base_blocks, *retry_result.blocks]
            merged.sort(key=lambda b: (b.page_no, b.order))
            for order, block in enumerate(merged, start=1):
                block.order = order

            metadata = dict(base.metadata or {})
            recovered = sorted(p for p in failed_pages if p in original_of.values())
            source_page_count = int(metadata.get("source_page_count") or 0)
            covered = {b.page_no for b in merged}
            if source_page_count:
                # Page accounting from the blocks that actually survived:
                # accumulating len(recovered) on top of the base count double
                # counted pages and pushed coverage_ratio above 1.
                metadata["failed_pages"] = [
                    p for p in range(1, source_page_count + 1) if p not in covered
                ]
                metadata["processed_page_count"] = len(covered)
            metadata["docling_recovered_pages"] = recovered
            merged_result = ParseResult(
                title=base.title,
                blocks=merged,
                file_name=base.file_name,
                parser_name=base.parser_name,
                markdown=DoclingEngine._blocks_to_markdown(merged),
                text=DoclingEngine._blocks_to_text(merged),
                pages=DoclingEngine._build_pages(merged, metadata.get("source_page_count")),
                metadata=metadata,
            )
            quality = assess_quality(
                merged,
                source_page_count=metadata.get("source_page_count"),
                processed_page_count=metadata.get("processed_page_count"),
                failed_pages=metadata.get("failed_pages"),
            )
            logger.info(
                "docling retry pages=%s recovered=%s ocr=%s file=%s",
                failed_pages, recovered, ocr, file_path.name,
            )
            return merged_result, quality
        except Exception as exc:
            logger.warning(
                "docling retry of pages %s failed (%s); keeping base result",
                failed_pages, exc,
            )
            return None

    def _route(self, file_path: Path, mime_type: str | None) -> ParseEngine:
        suffix = file_path.suffix.lower()
        if suffix in TextEngine.SUPPORTED_SUFFIXES:
            return TextEngine(file_path, mime_type)
        if suffix == ".docx":
            return DocxEngine(file_path, mime_type)
        if suffix == ".pdf":
            probe = self._probe_text_layer(file_path)
            # Text-layer PDFs take the PyMuPDF fast path (seconds, no layout
            # model); the quality gate still guards its output.
            if probe["is_text_layer"] and self.settings.parser_pdf_text_first:
                table_pages = probe.get("table_like_pages") or []
                table_ratio = (
                    len(table_pages) / max(1, probe["page_count"] or 1)
                    if self.settings.parser_table_page_detection
                    else 0.0
                )
                if table_ratio > self.settings.parser_table_page_max_ratio:
                    # Table-dense document: the text fast path would linearise
                    # most pages into garbled rows — go straight to Docling.
                    logger.info(
                        "pdf table-dense (%d/%d pages), skipping fitz fast path",
                        len(table_pages), probe["page_count"] or 0,
                    )
                else:
                    fast = FitzEngine(
                        file_path,
                        mime_type,
                        timeout_seconds=self.settings.parser_local_timeout_seconds,
                    )
                    fast.probe_result = probe
                    return fast
            # Scanned PDFs go straight to OCR — the no-OCR pass would fail the
            # quality gate anyway, so skipping it halves OCR latency.
            if probe["is_scanned"]:
                logger.info(
                    "pdf looks scanned (chars/page=%.0f), starting with OCR",
                    probe["chars_per_page"],
                )
                return DoclingEngine(
                    file_path,
                    mime_type,
                    ocr=True,
                    timeout_seconds=self.settings.parser_local_timeout_seconds,
                    batch_pages=self.settings.parser_pdf_batch_pages,
                )
            return DoclingEngine(
                file_path,
                mime_type,
                ocr=False,
                timeout_seconds=self.settings.parser_local_timeout_seconds,
                batch_pages=self.settings.parser_pdf_batch_pages,
            )
        raise RuntimeError(
            f"不支持的文件格式: {suffix or '(无扩展名)'}。支持 txt/md/docx/pdf。"
        )

    def _probe_text_layer(self, file_path: Path) -> dict[str, Any]:
        """Read the PDF text layer with PyMuPDF without loading layout models.

        Returns char statistics plus two flags:
        - is_text_layer: average chars/page >= threshold and few near-empty
          pages -> safe for the FitzEngine fast path.
        - is_scanned: average chars/page very low -> OCR from the start.
        - table_like_pages: pages whose vector-drawing density indicates a
          table layout; the fitz text path linearises those into garbled rows,
          so the router replaces them with Docling output.
        """
        result = {
            "page_count": None,
            "chars_per_page": 0.0,
            "low_text_pages": [],
            "table_like_pages": [],
            "is_text_layer": False,
            "is_scanned": False,
        }
        try:
            import fitz
        except ImportError:
            return result
        try:
            with fitz.open(str(file_path)) as document:
                page_count = max(1, int(document.page_count))
                total_chars = 0
                low_text_pages: list[int] = []
                table_like_pages: list[int] = []
                detect_tables = self.settings.parser_table_page_detection
                min_drawings = self.settings.parser_table_page_min_drawings
                for index in range(page_count):
                    page = document.load_page(index)
                    char_count = len(page.get_text().strip())
                    total_chars += char_count
                    if char_count < 20:
                        low_text_pages.append(index + 1)
                    if detect_tables and (
                        len(page.get_drawings()) >= min_drawings
                        # Borderless tables have few drawings but almost
                        # always carry a leading 表N/Table N caption.
                        or TABLE_CAPTION_PROBE_RE.search(page.get_text())
                    ):
                        table_like_pages.append(index + 1)
                chars_per_page = total_chars / page_count
            low_ratio = len(low_text_pages) / page_count
            result.update(
                {
                    "page_count": page_count,
                    "chars_per_page": round(chars_per_page, 1),
                    "low_text_pages": low_text_pages,
                    "table_like_pages": table_like_pages,
                    "is_text_layer": (
                        chars_per_page >= self.settings.parser_text_layer_min_chars_per_page
                        and low_ratio <= self.settings.parser_text_layer_max_low_pages_ratio
                    ),
                    "is_scanned": (
                        chars_per_page < self.settings.parser_text_layer_min_chars_per_page
                    ),
                }
            )
        except Exception as exc:
            logger.warning("pdf text-layer probe failed (%s); using docling", exc)
        return result
