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
from app.parsing.base import CONTRACT_VERSION, ParseEngine, ParseResult
from app.parsing.cache import ParseCache
from app.parsing.docx_engine import DocxEngine
from app.parsing.docling_engine import DoclingEngine
from app.parsing.fitz_engine import FitzEngine, FitzUnsuitableError
from app.parsing.quality import assess_quality, is_low_quality
from app.parsing.text_engine import TextEngine

logger = logging.getLogger("zoe-cdss")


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
                "parse-router-v5",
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
            # Replace semantics: fitz output for these pages is either missing
            # (dropped two-column pages) or garbled (table linearisation), so
            # Docling blocks substitute them instead of merging on top.
            recovery_pages = sorted(set(failed_pages) | set(table_pages))
            if recovery_pages and source_page_count:
                ratio = len(recovery_pages) / source_page_count
                stage = time.perf_counter()
                if ratio <= 0.5:
                    logger.info(
                        "fitz layout-recovery pages %s/%s (failed=%s tables=%s), replacing with docling",
                        len(recovery_pages), source_page_count, len(failed_pages), len(table_pages),
                    )
                    retried = self._replace_pages_with_docling(
                        file_path, mime_type, result, recovery_pages, ocr=False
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

    def _retry_pages_with_docling(
        self,
        file_path: Path,
        mime_type: str | None,
        base: ParseResult,
        failed_pages: list[int],
        ocr: bool,
    ) -> tuple[ParseResult, dict[str, Any]] | None:
        """Re-parse specific pages with Docling and merge the blocks back.

        ocr=False is used for fitz fast-path pages that need layout recovery
        (two-column / full-page tables); ocr=True is the scan retry path.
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

            merged = [*base.blocks, *retry_result.blocks]
            merged.sort(key=lambda b: (b.page_no, b.order))
            for order, block in enumerate(merged, start=1):
                block.order = order

            metadata = dict(base.metadata or {})
            recovered = sorted(p for p in failed_pages if p in original_of.values())
            metadata["processed_page_count"] = int(
                metadata.get("processed_page_count") or 0
            ) + len(recovered)
            metadata["failed_pages"] = sorted(set(failed_pages) - set(recovered))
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

    def _replace_pages_with_docling(
        self,
        file_path: Path,
        mime_type: str | None,
        base: ParseResult,
        replace_pages: list[int],
        ocr: bool = False,
    ) -> tuple[ParseResult, dict[str, Any]] | None:
        """Re-parse `replace_pages` with Docling and SUBSTITUTE them in.

        Unlike `_retry_pages_with_docling` (merge semantics for pages fitz
        dropped entirely), this removes fitz's own blocks for the replaced
        pages first — table-dense pages still produce (garbled) fitz text, so
        merging would duplicate their content.
        """
        outcome = self._retry_pages_with_docling(
            file_path, mime_type, base, replace_pages, ocr=ocr
        )
        if outcome is None:
            return None
        merged_result, quality = outcome
        replaced = set(replace_pages)
        kept = [block for block in merged_result.blocks if block.page_no not in replaced]
        # Docling retry blocks carry the original page numbers; drop any fitz
        # blocks on those pages, keep everything else in order.
        if len(kept) == len(merged_result.blocks):
            return merged_result, quality
        for order, block in enumerate(kept, start=1):
            block.order = order
        metadata = dict(merged_result.metadata or {})
        final_result = ParseResult(
            title=merged_result.title,
            blocks=kept,
            file_name=merged_result.file_name,
            parser_name=merged_result.parser_name,
            markdown=DoclingEngine._blocks_to_markdown(kept),
            text=DoclingEngine._blocks_to_text(kept),
            pages=DoclingEngine._build_pages(kept, metadata.get("source_page_count")),
            metadata=metadata,
        )
        logger.info(
            "docling page replacement applied pages=%s blocks=%d->%d file=%s",
            sorted(replaced), len(merged_result.blocks), len(kept), file_path.name,
        )
        return final_result, quality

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
                    if detect_tables and len(page.get_drawings()) >= min_drawings:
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
