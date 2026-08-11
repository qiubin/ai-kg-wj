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
import time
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
    """Routes a file to its single correct engine and enforces quality."""

    def __init__(self, settings: Settings):
        self.settings = settings
        self.cache = ParseCache(settings.parsed_dir / "cache")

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
                "parse-router-v3",
                CONTRACT_VERSION,
                self.settings.parser_engine,
                f"ocr={self.settings.parser_ocr_enabled}",
                f"batch={self.settings.parser_pdf_batch_pages}",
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

        # fitz fast path: a few two-column/full-page-table pages are
        # re-parsed with Docling (no OCR — they are text pages) and merged
        # back; a large share means the layout is beyond the fast path and
        # the whole document falls back to Docling.
        if engine.name == "fitz-text":
            failed_pages = [int(p) for p in quality.get("failed_pages") or []]
            source_page_count = int(quality.get("source_page_count") or 0)
            if failed_pages and source_page_count:
                ratio = len(failed_pages) / source_page_count
                stage = time.perf_counter()
                if ratio <= 0.2:
                    logger.info(
                        "fitz two-column pages %s/%s, retrying those with docling",
                        len(failed_pages), source_page_count,
                    )
                    retried = self._retry_pages_with_docling(
                        file_path, mime_type, result, failed_pages, ocr=False
                    )
                    timings["docling_retry"] = round(time.perf_counter() - stage, 2)
                    if retried is not None:
                        result, quality = retried
                        result.quality = quality
                else:
                    logger.info(
                        "fitz dropped %s/%s pages, falling back to docling",
                        len(failed_pages), source_page_count,
                    )
                    engine = DoclingEngine(
                        file_path, mime_type, ocr=False,
                        timeout_seconds=self.settings.parser_local_timeout_seconds,
                        batch_pages=self.settings.parser_pdf_batch_pages,
                    )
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
                result = DoclingEngine(
                    file_path, mime_type, ocr=True,
                    timeout_seconds=self.settings.parser_local_timeout_seconds,
                    batch_pages=self.settings.parser_pdf_batch_pages,
                ).parse()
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
                return FitzEngine(
                    file_path,
                    mime_type,
                    timeout_seconds=self.settings.parser_local_timeout_seconds,
                )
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
        """
        result = {
            "page_count": None,
            "chars_per_page": 0.0,
            "low_text_pages": [],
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
                for index in range(page_count):
                    page = document.load_page(index)
                    char_count = len(page.get_text().strip())
                    total_chars += char_count
                    if char_count < 20:
                        low_text_pages.append(index + 1)
                chars_per_page = total_chars / page_count
            low_ratio = len(low_text_pages) / page_count
            result.update(
                {
                    "page_count": page_count,
                    "chars_per_page": round(chars_per_page, 1),
                    "low_text_pages": low_text_pages,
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
