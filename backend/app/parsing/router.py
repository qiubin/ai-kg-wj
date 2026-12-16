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

import hashlib
import logging
import re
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
from app.parsing.striped_tables import detect_striped_tables
from app.parsing.three_rule_tables import detect_parallel_tables
from app.parsing.table_rec import (
    LinelessRecognizer,
    bind_caption,
    caption_number,
    extract_lineless_tables,
    extract_ruled_tables,
    find_caption_lines,
    find_caption_regions,
    find_hline_regions,
    find_table_footnote,
)
from app.parsing.table_rec import TABLE_CAPTION_RE as TABLE_CAPTION_PROBE_RE
from app.parsing.text_engine import TextEngine
from app.parsing.postprocess import postprocess_parse_result
from app.parsing.diagnostics import annotate_parse_issues, attach_source_evidence
from app.parsing.quality import assess_quality, explain_low_quality, is_garbled, is_low_quality

logger = logging.getLogger("zoe-cdss")

_LINELESS_RECOGNIZER: LinelessRecognizer | None = None


@lru_cache(maxsize=1)
def pdf_code_version() -> str:
    """Invalidate PDF artifacts when the parser changes, including helper modules."""
    digest = hashlib.sha256()
    for path in sorted(Path(__file__).parent.glob("*.py")):
        digest.update(path.name.encode())
        digest.update(path.read_bytes())
    return digest.hexdigest()[:16]


def _lineless_recognizer() -> LinelessRecognizer | None:
    """Process-wide LORE recognizer; None when the ONNX stack is missing."""
    global _LINELESS_RECOGNIZER
    if _LINELESS_RECOGNIZER is None:
        candidate = LinelessRecognizer()
        if not candidate.available():
            return None
        _LINELESS_RECOGNIZER = candidate
    return _LINELESS_RECOGNIZER


def _rect_overlap(
    a: tuple[float, float, float, float], b: tuple[float, float, float, float]
) -> float:
    """Intersection area of two (x0,y0,x1,y1) rects; 0 when disjoint."""
    width = min(a[2], b[2]) - max(a[0], b[0])
    height = min(a[3], b[3]) - max(a[1], b[1])
    if width <= 0 or height <= 0:
        return 0.0
    return width * height


def _block_covered(
    block: ParseBlock, rect: tuple[float, float, float, float]
) -> bool:
    """True when a text block sits inside a table region.

    Half the block's height must fall inside the band: a paragraph that
    merely touches the table (a caption carried in the same block) is kept,
    while the per-cell fragments the text layer emits are dropped.
    """
    bbox = (block.metadata or {}).get("bbox")
    if not bbox or len(bbox) < 4:
        return False
    bx0, by0, bx1, by1 = (float(v) for v in bbox[:4])
    if bx1 <= rect[0] or bx0 >= rect[2] or by1 <= rect[1] or by0 >= rect[3]:
        return False
    return (min(by1, rect[3]) - max(by0, rect[1])) >= max(1.0, (by1 - by0) * 0.5)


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
        self.cache = ParseCache(
            settings.parsed_dir / "cache",
            max_entries=settings.parser_cache_max_entries,
            max_bytes=settings.parser_cache_max_bytes,
        )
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

    @contextmanager
    def _heavy_gate_scope(self):
        # 回归：_recover_tables_locally（pdfplumber + ONNX + OCR）原在引擎闸外
        # 执行，绕过 heavy 并发限制；重负载步骤须并入 heavy 闸保护。
        if self.heavy_gate is None:
            yield
            return
        with self.heavy_gate:
            yield

    @staticmethod
    @lru_cache(maxsize=None)
    def _dependency_version(package: str) -> str:
        try:
            return version(package)
        except PackageNotFoundError:
            return "missing"

    def _cache_profile(self, file_path: Path | None = None, *, parse_mode: str = "auto") -> str:
        suffix = file_path.suffix.lower() if file_path else ""
        dependency = "python-docx"
        if suffix == ".pdf":
            dependency = "|".join(
                (
                    "docling=" + self._dependency_version("docling"),
                    "fitz=" + self._dependency_version("pymupdf"),
                    "pdf_code=" + pdf_code_version(),
                    f"text_first={self.settings.parser_pdf_text_first}",
                )
            )
        mode_part = (f"mode={parse_mode}",) if parse_mode and parse_mode != "auto" else ()
        return "|".join(
            (
                # v6: 表格页 Docling 替换不再丢块（v5 会把回补页整体删空）。
                # v7: 表格页探测增加 caption 命中，路由/质量口径变化。
                # v8: 本地表格恢复（真矩阵替换 1×1）+ 段落合并 + heading 层级，
                #     产物语义全变，旧缓存条目一律失效。
                # v9: 表格按区域（bbox）替换而非整页；caption/footnote 逐表绑定；
                #     规则区域支持栏宽表；markdown 里表格不再丢矩阵。
                # v10: 单元格罗马数字归一（I类 → Ⅰ类），与正文写法一致。
                # v11: 修复回补页 replace=False 整页重复、段落合并 bbox 回写与表区
                #      前移剔除、Docling 路径 1×1 表本地恢复、跳过 TableItem 子树重复块。
                # v12: 修复 Docling 空表误杀表题、replace=True 盲删 0 块页、fitz 路径
                #      按页 OCR 闭环（含 image_heavy_pages）、fitz 段落合并防倒粘页眉、
                #      窄边距表区裁剪、OCR 后残余少量纯图/空白页降级放行。
                # v13: 电子 PDF 无框表矢量文字落格（零 OCR 误差）、PDF 原生 TOC 提取与
                #      层级校准、跨页续表/跨页断句自动合并、同页回补块坐标排序修复。
                # v35: DOCX 内嵌图片/嵌套表诊断与空块清理、PUA 乱码与连续质量扣分、
                #      空白页 OCR 试探不误升 failed_pages。
                "parse-router-v35",
                CONTRACT_VERSION,
                self.settings.parser_engine,
                f"ocr={self.settings.parser_ocr_enabled}",
                f"batch={self.settings.parser_pdf_batch_pages}",
                f"vec_tbl={self.settings.parser_table_vector_text_enabled}",
                f"xpage={self.settings.parser_cross_page_merge_enabled}",
                f"table_first={self.settings.parser_table_page_detection}:"
                f"{self.settings.parser_table_page_min_drawings}:"
                f"{self.settings.parser_table_page_max_ratio}",
                f"{dependency}",
                *mode_part,
            )
        )

    def parse(
        self,
        file_path: Path,
        mime_type: str | None = None,
        *,
        force_reparse: bool = False,
        parse_mode: str = "auto",
    ) -> dict[str, Any]:
        """Parse a file into the normalized contract dict.

        Content-hash cached results are returned directly unless `force_reparse=True`;
        otherwise the routed engine runs and its output must pass the quality gate. For
        PDFs with a few failed pages, only those pages are re-parsed with
        OCR (the correct engine for scans); a globally low-quality result
        is re-parsed whole with OCR. OCR failure is a hard error — degraded
        output is never accepted.
        """
        if parse_mode not in {"auto", "docling", "force_ocr"}:
            raise ValueError(f"不支持的解析模式：{parse_mode}")
        timings: dict[str, float] = {}
        stage = time.perf_counter()
        file_hash = self.cache.cache_key(
            file_path, self._cache_profile(file_path, parse_mode=parse_mode)
        )
        cached = None if force_reparse else self.cache.get(file_hash)
        timings["cache_lookup"] = round(time.perf_counter() - stage, 3)
        if cached is not None:
            logger.info(
                "parse cache hit file=%s hash=%s lookup=%.3fs",
                file_path.name, file_hash, timings["cache_lookup"],
            )
            return cached

        engine = self._route(file_path, mime_type, parse_mode=parse_mode)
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
                timeout_seconds=self.settings.parser_docling_document_timeout,
                batch_pages=self.settings.parser_pdf_batch_pages,
            )
            with self._engine_gate(engine):
                result = engine.parse()
        timings["engine_parse"] = round(time.perf_counter() - stage, 2)

        probe_info: dict[str, Any] = getattr(engine, "probe_result", None) or {}
        image_heavy_pages = [int(p) for p in probe_info.get("image_heavy_pages") or []]
        if image_heavy_pages:
            result.metadata = dict(result.metadata or {})
            result.metadata["image_heavy_pages"] = image_heavy_pages

        stage = time.perf_counter()
        result_meta = result.metadata or {}
        quality = assess_quality(
            result.blocks,
            source_page_count=result_meta.get("source_page_count"),
            processed_page_count=result_meta.get("processed_page_count"),
            failed_pages=result_meta.get("failed_pages"),
            image_heavy_pages=image_heavy_pages,
            page_numbers_known=result_meta.get("page_numbers_known"),
            embedded_image_count=result_meta.get("embedded_image_count"),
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
            with self._heavy_gate_scope():
                table_pages = self._recover_tables_locally(file_path, result, table_pages)
            timings["table_rec"] = round(time.perf_counter() - stage, 2)
            quality = result.quality
            # Replace semantics: fitz output for recovery_pages is either missing
            # (dropped two-column pages) or garbled (table linearisation), so
            # Docling blocks MUST substitute them (replace=True). Pages where
            # local table recovery already produced gated matrices are exempted
            # individually via keep_pages, never by disabling replace globally.
            recovered_table_pages = set(result.metadata.get("table_rec_pages") or [])
            recovery_pages = sorted(set(failed_pages) | set(table_pages))
            if recovery_pages and source_page_count:
                # 回归：注释曾声称 fitz 双栏失败页 "dropped by design"，但
                # quality 的 coverage_ratio<0.98 一票否决使其整档硬失败，与
                # 注释意图矛盾。现口径：Docling 可用但重试后仍失败 → 硬失败
                # （质量闸兜底，不变）；Docling 不可用/未装（降级路径）→ 丢弃
                # 失败页并记录 metadata.dropped_pages + warning，不再整档硬
                # 失败，chunker 噪声过滤兜底。
                docling_ready = self._dependency_version("docling") != "missing"
                if not docling_ready:
                    if failed_pages:
                        logger.warning(
                            "docling unavailable; dropping fitz failed pages %s by design "
                            "(chunker noise filters cover them), file=%s",
                            failed_pages, file_path.name,
                        )
                        metadata = result.metadata or {}
                        dropped = sorted(
                            set(metadata.get("dropped_pages") or []) | set(failed_pages)
                        )
                        metadata["dropped_pages"] = dropped
                        result.metadata = metadata
                        quality = assess_quality(
                            result.blocks,
                            source_page_count=metadata.get("source_page_count"),
                            processed_page_count=metadata.get("processed_page_count"),
                            failed_pages=metadata.get("failed_pages"),
                            dropped_pages=dropped,
                            image_heavy_pages=image_heavy_pages,
                        )
                        result.quality = quality
                    else:
                        logger.warning(
                            "docling unavailable; table pages %s keep fitz output, file=%s",
                            sorted(table_pages), file_path.name,
                        )
                else:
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
                            replace=True,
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
                            timeout_seconds=self.settings.parser_docling_document_timeout,
                            batch_pages=self.settings.parser_pdf_batch_pages,
                        )
                        with self._engine_gate(engine):
                            result = engine.parse()
                        if image_heavy_pages:
                            result.metadata = dict(result.metadata or {})
                            result.metadata["image_heavy_pages"] = image_heavy_pages
                        quality = assess_quality(
                            result.blocks,
                            source_page_count=(result.metadata or {}).get("source_page_count"),
                            processed_page_count=(result.metadata or {}).get("processed_page_count"),
                            failed_pages=(result.metadata or {}).get("failed_pages"),
                            image_heavy_pages=image_heavy_pages,
                        )
                        result.quality = quality

        # Docling runs with do_table_structure=False on CPU, so its TableItems
        # arrive as 1x1 flattened cells (both on full-doc fallback and on
        # partial-page retries). Rebuild those pages locally via pdfplumber +
        # LORE using Docling's own TableItem bboxes as region hints.
        if file_path.suffix.lower() == ".pdf" and self.settings.parser_table_page_detection:
            flat_hints = self._flat_table_hints(result.blocks)
            if flat_hints:
                stage = time.perf_counter()
                with self._heavy_gate_scope():
                    self._recover_tables_locally(
                        file_path,
                        result,
                        sorted(flat_hints),
                        hint_regions_by_page=flat_hints,
                    )
                timings["docling_table_rec"] = round(time.perf_counter() - stage, 2)
                quality = result.quality

        # OCR retry applies to BOTH Docling and fitz-text PDFs: electronic
        # guidelines frequently embed full-page scanned tables/figures (detected
        # as image_heavy_pages or turning into failed_pages after no-OCR layout
        # retry). Run targeted per-page OCR first before considering a full pass.
        docling_ready_for_ocr = (
            file_path.suffix.lower() == ".pdf"
            and self._dependency_version("docling") != "missing"
        )
        if (
            docling_ready_for_ocr
            and not getattr(engine, "ocr", False)
            and self.settings.parser_ocr_enabled
        ):
            failed_pages = [int(p) for p in quality.get("failed_pages") or []]
            source_page_count = int(quality.get("source_page_count") or 0)
            recovered_table_pages = set((result.metadata or {}).get("table_rec_pages") or [])
            empty_doc_pages = [
                int(p)
                for p in (result.metadata or {}).get("empty_pages") or []
                if int(p) not in recovered_table_pages
                and self._page_extracted_chars(result.blocks, int(p)) < 20
            ]
            unrecovered_image_pages = [
                p
                for p in image_heavy_pages
                if p not in recovered_table_pages
                and self._page_extracted_chars(result.blocks, p) < 260
            ]
            ocr_target_pages = sorted(set(failed_pages) | set(unrecovered_image_pages) | set(empty_doc_pages))

            stage = time.perf_counter()
            # A handful of failed / image-heavy pages should not force a
            # full-document OCR pass (CPU OCR is much slower than text/layout
            # parsing): retry only those pages and safely replace/merge back.
            if (
                ocr_target_pages
                and source_page_count
                and len(ocr_target_pages) / source_page_count <= 0.25
            ):
                logger.info(
                    "pdf failed/image-heavy/empty pages %s/%s (failed=%s image_heavy=%s empty=%s), retrying only those with OCR",
                    ocr_target_pages, source_page_count, failed_pages, unrecovered_image_pages, empty_doc_pages,
                )
                retried = self._retry_pages_with_docling(
                    file_path,
                    mime_type,
                    result,
                    ocr_target_pages,
                    ocr=True,
                    replace=True,
                    keep_pages=recovered_table_pages or None,
                )
                timings["ocr_retry"] = round(time.perf_counter() - stage, 2)
                if retried is not None:
                    result, quality = retried
                    result.quality = quality

            # Scanned PDFs: the text-layer pass produces near-empty or garbled
            # output. Retry the whole document once with OCR when readability
            # score is still below threshold.
            failed_pages = [int(p) for p in quality.get("failed_pages") or []]
            score_low = float(quality.get("score") or 0) < self.settings.parser_quality_threshold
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
                    timeout_seconds=self.settings.parser_docling_document_timeout,
                    batch_pages=self.settings.parser_pdf_batch_pages,
                )
                with self._engine_gate(ocr_engine):
                    result = ocr_engine.parse()
                if image_heavy_pages:
                    result.metadata = dict(result.metadata or {})
                    result.metadata["image_heavy_pages"] = image_heavy_pages
                timings["ocr_full"] = round(time.perf_counter() - stage, 2)
                quality = assess_quality(
                    result.blocks,
                    source_page_count=(result.metadata or {}).get("source_page_count"),
                    processed_page_count=(result.metadata or {}).get("processed_page_count"),
                    failed_pages=(result.metadata or {}).get("failed_pages"),
                    image_heavy_pages=image_heavy_pages,
                )
                result.quality = quality

        # Graceful degradation for tiny unrecoverable residual pages (e.g. pure
        # ultrasound illustration / blank divider page where even OCR yields 0
        # text): if total missing pages <= 20% and overall readability/garbled
        # checks pass, record them in dropped_pages so the document succeeds
        # with an explicit yellow warning in the UI instead of hard-failing.
        if (
            file_path.suffix.lower() == ".pdf"
            and is_low_quality(quality, self.settings.parser_quality_threshold)
        ):
            residual_failed = [int(p) for p in quality.get("failed_pages") or []]
            source_page_count = int(quality.get("source_page_count") or 0)
            metadata = dict(result.metadata or {})
            all_dropped = sorted(set(metadata.get("dropped_pages") or []) | set(residual_failed))
            if (
                residual_failed
                and source_page_count
                and len(all_dropped) / source_page_count <= 0.2
                and float(quality.get("score") or 0) >= self.settings.parser_quality_threshold
                and not is_garbled(quality)
            ):
                logger.warning(
                    "unrecoverable empty/image pages %s/%s remain after retry; "
                    "marking as dropped_pages with warning, file=%s",
                    all_dropped, source_page_count, file_path.name,
                )
                metadata["dropped_pages"] = all_dropped
                result.metadata = metadata
                quality = assess_quality(
                    result.blocks,
                    source_page_count=metadata.get("source_page_count"),
                    processed_page_count=metadata.get("processed_page_count"),
                    failed_pages=metadata.get("failed_pages"),
                    dropped_pages=all_dropped,
                    image_heavy_pages=image_heavy_pages,
                )
                result.quality = quality

        # Document-level post-processing: native PDF TOC enrichment, cross-page
        # continuation table merging, and cross-page broken paragraph stitching.
        stage = time.perf_counter()
        pp_stats = postprocess_parse_result(
            result,
            file_path,
            merge_tables=self.settings.parser_cross_page_merge_enabled,
            merge_paragraphs=self.settings.parser_cross_page_merge_enabled,
        )
        if (
            pp_stats["merged_tables"]
            or pp_stats["stitched_paragraphs"]
            or pp_stats["toc_updated"]
        ):
            metadata = result.metadata or {}
            result.markdown = DoclingEngine._blocks_to_markdown(result.blocks)
            result.text = DoclingEngine._blocks_to_text(result.blocks)
            result.pages = DoclingEngine._build_pages(
                result.blocks, metadata.get("source_page_count")
            )
            quality = assess_quality(
                result.blocks,
                source_page_count=metadata.get("source_page_count"),
                processed_page_count=metadata.get("processed_page_count"),
                failed_pages=metadata.get("failed_pages"),
                dropped_pages=metadata.get("dropped_pages"),
                image_heavy_pages=metadata.get("image_heavy_pages"),
            )
            result.quality = quality
        timings["postprocess"] = round(time.perf_counter() - stage, 3)

        low_reasons = explain_low_quality(quality, self.settings.parser_quality_threshold)
        if low_reasons:
            reason_text = "；".join(low_reasons)
            raise RuntimeError(
                f"文档解析质量不达标：{reason_text}。"
                f"主引擎 {engine.name}，评分 {quality.get('score')}（阈值 "
                f"{self.settings.parser_quality_threshold}），乱码率 "
                f"{quality.get('garbled_ratio')}，有效字符 {quality.get('char_count')}，"
                f"页覆盖率 {quality.get('coverage_ratio')}，失败页 "
                f"{quality.get('failed_pages')}。"
                "请检查文件是否损坏；若为扫描件请确认已开启并安装 OCR 环境（docling OCR / rapidocr）。"
            )

        stage = time.perf_counter()
        data = result.to_dict()
        attach_source_evidence(data, file_path)
        repaired_blocks = [
            b for b in data.get("blocks") or []
            if any((b.get("metadata") or {}).get(key) for key in
                   ("cell_repairs", "native_matrix", "raster_matrix", "isolated_diagram"))
        ]
        if repaired_blocks:
            rebuilt_blocks = [
                ParseBlock(
                    type=str(b.get("type") or "text"),
                    text=str(b.get("text") or ""),
                    page_no=int(b.get("page_no") or 1),
                    section_title=str(b.get("section_title") or ""),
                    level=int(b.get("level") or 0),
                    order=int(b.get("order") or idx),
                    table=b.get("table"),
                    metadata=dict(b.get("metadata") or {}),
                )
                for idx, b in enumerate(data.get("blocks") or [], start=1)
            ]
            data["text"] = DoclingEngine._blocks_to_text(rebuilt_blocks)
            data["markdown"] = DoclingEngine._blocks_to_markdown(rebuilt_blocks)
            data["pages"] = DoclingEngine._build_pages(rebuilt_blocks, quality.get("source_page_count"))
            meta_for_q = data.get("metadata") or {}
            data["quality"] = assess_quality(
                rebuilt_blocks,
                source_page_count=meta_for_q.get("source_page_count"),
                processed_page_count=meta_for_q.get("processed_page_count"),
                failed_pages=meta_for_q.get("failed_pages"),
                dropped_pages=meta_for_q.get("dropped_pages"),
                image_heavy_pages=meta_for_q.get("image_heavy_pages"),
                page_numbers_known=meta_for_q.get("page_numbers_known"),
                embedded_image_count=meta_for_q.get("embedded_image_count"),
            )
        annotate_parse_issues(data)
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

    @staticmethod
    def _flat_table_hints(
        blocks: list[ParseBlock],
    ) -> dict[int, list[tuple[float, float, float, float]]]:
        """Pages containing Docling 1x1 flattened tables and their bboxes."""
        hints: dict[int, list[tuple[float, float, float, float]]] = {}
        for block in blocks:
            if (
                block.type == BLOCK_TABLE
                and block.table
                and len(block.table) == 1
                and len(block.table[0]) == 1
            ):
                bucket = hints.setdefault(block.page_no, [])
                bbox = (block.metadata or {}).get("bbox")
                if bbox and len(bbox) >= 4:
                    bucket.append(tuple(float(v) for v in bbox[:4]))
        return hints

    @staticmethod
    def _matrix_chars(matrix: list[list[str]]) -> int:
        return sum(len(str(c).strip()) for row in matrix for c in row)

    @classmethod
    def _page_extracted_chars(cls, blocks: list[ParseBlock], page_no: int) -> int:
        total = 0
        for block in blocks:
            if block.page_no != page_no:
                continue
            if block.type == BLOCK_TABLE and block.table:
                total += cls._matrix_chars(block.table)
            if block.text and block.text != "表格":
                total += len(block.text.strip())
        return total

    def _recover_tables_locally(
        self,
        file_path: Path,
        base: ParseResult,
        table_pages: list[int],
        hint_regions_by_page: dict[int, list[tuple[float, float, float, float]]] | None = None,
    ) -> list[int]:
        """Rebuild table blocks in-place; returns pages still needing Docling.

        MinerU-style block semantics: every table is one region (bbox) with
        its own caption and footnote, and only the text inside that region
        is replaced by the matrix. For native fitz-text pages, table regions
        are removed on pre-merge blocks so paragraph merging never glues
        table rows to surrounding prose or headings.
        """
        if not table_pages:
            return []
        try:
            import fitz
        except ImportError:
            return table_pages
        recognizer = _lineless_recognizer()
        # Even when the optional LORE ONNX recognizer is missing, pdfplumber
        # ruled-table recovery still works without it.

        remaining: list[int] = []
        recovered_pages: list[int] = []
        tables_by_page: dict[int, list[dict[str, Any]]] = {}
        rebuilt_fitz_pages: dict[int, list[ParseBlock]] = {}
        use_fitz_premerge = (
            base.parser_name == "fitz-text" and hint_regions_by_page is None
        )
        try:
            with fitz.open(str(file_path)) as doc:
                for page_no in table_pages:
                    if not 1 <= page_no <= doc.page_count:
                        continue
                    page = doc.load_page(page_no - 1)
                    hints = (hint_regions_by_page or {}).get(page_no) or None
                    tables = self._page_tables(
                        file_path, page_no, page, recognizer,
                        hint_regions=hints,
                    )
                    if not tables:
                        remaining.append(page_no)
                        continue
                    tables_by_page[page_no] = tables
                    recovered_pages.append(page_no)
                    if use_fitz_premerge:
                        rebuilt_fitz_pages[page_no] = FitzEngine.extract_page_blocks_with_tables(
                            page, page_no, tables, _block_covered
                        )
        except Exception as exc:
            logger.warning("local table recovery failed: %s", exc)
            return table_pages
        if not recovered_pages:
            return table_pages

        if rebuilt_fitz_pages:
            by_page: dict[int, list[ParseBlock]] = {}
            for blk in base.blocks:
                by_page.setdefault(blk.page_no, []).append(blk)
            for page_no, page_blocks in rebuilt_fitz_pages.items():
                by_page[page_no] = page_blocks
            new_blocks: list[ParseBlock] = []
            for page_no in sorted(by_page):
                new_blocks.extend(by_page[page_no])
            base.blocks = new_blocks
        else:
            base.blocks = self._splice_table_blocks(base.blocks, tables_by_page)

        # Refresh reading order and section_title propagation after splicing.
        current_section = ""
        for order, block in enumerate(base.blocks, start=1):
            block.order = order
            if block.type == "heading" and block.text:
                current_section = block.text
            else:
                block.section_title = current_section

        metadata = base.metadata or {}
        prev_rec = set(metadata.get("table_rec_pages") or [])
        metadata["table_rec_pages"] = sorted(prev_rec | set(recovered_pages))
        base.metadata = metadata
        base.markdown = FitzEngine._blocks_to_markdown(base.blocks)
        base.text = FitzEngine._blocks_to_text(base.blocks)
        base.pages = DoclingEngine._build_pages(
            base.blocks, metadata.get("source_page_count")
        )
        base.quality = assess_quality(
            base.blocks,
            source_page_count=metadata.get("source_page_count"),
            processed_page_count=metadata.get("processed_page_count"),
            failed_pages=metadata.get("failed_pages"),
            dropped_pages=metadata.get("dropped_pages"),
            image_heavy_pages=metadata.get("image_heavy_pages"),
        )
        logger.info(
            "local table recovery rebuilt %d table page(s): %s",
            len(recovered_pages), recovered_pages,
        )
        return remaining

    def _page_tables(
        self,
        file_path: Path,
        page_no: int,
        page: Any,
        recognizer: LinelessRecognizer | None,
        hint_regions: list[tuple[float, float, float, float]] | None = None,
    ) -> list[dict[str, Any]]:
        """Detect + recognise every table on one page (bbox, caption, matrix)."""
        captions = find_caption_lines(page)
        # Resolve complete page-local grids before partial line detections
        # can displace them. Disjoint tables still use the other engines.
        native = detect_striped_tables(page)
        native.extend(detect_parallel_tables(page, captions))
        found = list(native)
        ruled = extract_ruled_tables(file_path, page_no)
        for bbox, matrix in ruled:
            if not any(_rect_overlap(bbox, g["rect"]) for g in native):
                found.append({"rect": bbox, "matrix": matrix, "method": "ruled"})
        if recognizer is None:
            regions = []
        else:
            # 回归：同页框表+无框表并存时 `if not ruled` 短路，无框表永远漏
            # 恢复。改为：ruled 存在时仍探测无框表信号（hline 分带 + caption
            # 区域 + Docling 提供的 TableItem 框），增量补齐或修复残缺框表。
            regions = find_hline_regions(page, captions)
            for band in find_caption_regions(page):
                if not any(_rect_overlap(band, region) > 0 for region in regions):
                    regions.append(band)

        for clip in regions:
            if any(_rect_overlap(clip, g["rect"]) for g in native):
                continue
            overlapping = [
                entry for entry in found
                if entry["method"] == "ruled" and _rect_overlap(clip, entry["rect"]) > 0
            ]
            if not overlapping:
                lineless_out = (
                    extract_lineless_tables(file_path, page_no, recognizer, clip)
                    if self.settings.parser_table_vector_text_enabled
                    else extract_lineless_tables(
                        file_path, page_no, recognizer, clip, use_vector_text=False
                    )
                )
                for matrix in lineless_out:
                    found.append({"rect": clip, "matrix": matrix, "method": "local-model"})
                continue
            # 某些半框表（如部分行缺竖线）会被 pdfplumber 截断只剩 2 行；
            # 若已有 ruled 在该 clip 内字符覆盖率明显偏低，则用 LORE 补全。
            if not hasattr(page, "get_text"):
                continue
            try:
                import fitz as _fitz

                clip_rect = _fitz.Rect(*clip)
                clip_text = re.sub(r"\s+", "", page.get_text("text", clip=clip_rect) or "")
            except Exception:
                continue
            ruled_chars = sum(self._matrix_chars(e["matrix"]) for e in overlapping)
            ruled_rows = sum(len(e["matrix"]) for e in overlapping)
            if len(clip_text) < 80 or ruled_chars >= len(clip_text) * 0.55:
                continue
            tight_y0 = min(float(e["rect"][1]) for e in overlapping)
            lore_clip = (
                clip[0],
                max(clip[1], tight_y0 - 2.0),
                clip[2],
                clip[3],
            )
            candidates = (
                extract_lineless_tables(file_path, page_no, recognizer, lore_clip)
                if self.settings.parser_table_vector_text_enabled
                else extract_lineless_tables(
                    file_path, page_no, recognizer, lore_clip, use_vector_text=False
                )
            )
            if not candidates:
                continue
            best_matrix = max(candidates, key=self._matrix_chars)
            if (
                self._matrix_chars(best_matrix) > ruled_chars * 1.4
                and len(best_matrix) > ruled_rows
            ):
                for entry in overlapping:
                    found.remove(entry)
                found.append({"rect": lore_clip, "matrix": best_matrix, "method": "local-model"})

        # 若前面常规区域未能覆盖 Docling 检出的 TableItem 框（如 PPT 无框线表），
        # 直接拿精确的 TableItem bbox 作为裁剪区补跑一次 LORE。
        if recognizer is not None:
            for hint in hint_regions or []:
                if any(_rect_overlap(hint, entry["rect"]) > 0 for entry in found):
                    continue
                hint_out = (
                    extract_lineless_tables(file_path, page_no, recognizer, hint)
                    if self.settings.parser_table_vector_text_enabled
                    else extract_lineless_tables(
                        file_path, page_no, recognizer, hint, use_vector_text=False
                    )
                )
                for matrix in hint_out:
                    found.append({"rect": hint, "matrix": matrix, "method": "local-model"})

        if not found:
            return []

        for entry in found:
            rect = entry["rect"]
            # The native rectangle already includes its caption. Its bottom
            # padding is for glyph descent, not the start of a footnote.
            caption = None if "title" in entry else bind_caption(captions, rect)
            title = entry.get("title") or (caption[4] if caption else "")
            note_rect = entry.get("body_rect", rect)
            footnote = find_table_footnote(page, note_rect)
            entry["caption"] = caption
            entry["footnote"] = footnote
            drop = [rect]
            if caption:
                drop.append(caption[:4])
                # 同步清理紧贴表体上方的双语/网页重复同号表题（如 "表1 …" 重复两遍
                # 或 "表5 …" + "Table 5 …" 并存），避免表题以散块残留在正文里。
                cap_num = caption_number(caption[4])
                if cap_num:
                    for other in captions:
                        if other is caption:
                            continue
                        if caption_number(other[4]) != cap_num:
                            continue
                        gap = rect[1] - other[3]
                        if -15.0 <= gap <= 95.0 and _rect_overlap(
                            (other[0], rect[1], other[2], rect[3]), rect
                        ) > 0:
                            drop.append(other[:4])
            if footnote:
                drop.append(footnote[:4])
            entry["drop"] = drop
            entry["block"] = ParseBlock(
                type=BLOCK_TABLE,
                text=title or "表格",
                page_no=page_no,
                order=0,
                table=entry["matrix"],
                metadata={
                    "content_type": "table",
                    "table_method": entry["method"],
                    "bbox": list(rect) if "native_matrix" in entry else [round(float(v), 2) for v in rect],
                    "table_caption": title,
                    **({"native_matrix": entry["native_matrix"]} if "native_matrix" in entry else {}),
                    "table_footnote": footnote[4] if footnote else "",
                },
            )
        return found

    @staticmethod
    def _splice_table_blocks(
        blocks: list[ParseBlock],
        tables_by_page: dict[int, list[dict[str, Any]]],
    ) -> list[ParseBlock]:
        """Swap table-region text fragments for their matrix blocks in place.

        Reading order is preserved by construction: a table block takes the
        position of the first fragment inside its region; if no existing
        block overlapped (e.g. image-only table), it is inserted by y0
        coordinate instead of appended to the end of the page.
        """
        by_page: dict[int, list[ParseBlock]] = {}
        page_order: list[int] = []
        for block in blocks:
            if block.page_no not in by_page:
                page_order.append(block.page_no)
            by_page.setdefault(block.page_no, []).append(block)

        for page_no, tables in tables_by_page.items():
            page_blocks = by_page.setdefault(page_no, [])
            inserted = [False] * len(tables)
            kept: list[ParseBlock] = []
            for block in page_blocks:
                hit = None
                for index, entry in enumerate(tables):
                    if any(_block_covered(block, rect) for rect in entry["drop"]):
                        hit = index
                        break
                if hit is None:
                    kept.append(block)
                    continue
                if not inserted[hit]:
                    inserted[hit] = True
                    kept.append(tables[hit]["block"])
                # 其余碎片块（同表的后续文本行）直接丢弃。
            for index, entry in enumerate(tables):
                if not inserted[index]:
                    table_y0 = float(entry["rect"][1])
                    pos = len(kept)
                    for i, blk in enumerate(kept):
                        bb = (blk.metadata or {}).get("bbox")
                        if bb and len(bb) >= 4 and float(bb[1]) > table_y0:
                            pos = i
                            break
                    kept.insert(pos, entry["block"])
            by_page[page_no] = kept
            if page_no not in page_order:
                page_order.append(page_no)

        output: list[ParseBlock] = []
        for page_no in sorted(by_page):
            output.extend(by_page[page_no])
        return output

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
                        timeout_seconds=self.settings.parser_docling_document_timeout,
                        batch_pages=max(1, len(indices)),
                    )
                    with self._engine_gate(engine):
                        retry_result = engine.parse()
                finally:
                    temp_path.unlink(missing_ok=True)

            # Temp-PDF page numbers -> original page numbers.
            original_of = {position + 1: indices[position] + 1 for position in range(len(indices))}
            retry_blocks: list[ParseBlock] = []
            for block in retry_result.blocks:
                block.page_no = original_of.get(block.page_no, block.page_no)
                # Docling 的表格结构默认关闭，产出的 table 块是整表压平的
                # 1×1 单元格。本地恢复已出真矩阵的页上，这种块再混进来就是
                # 同一张表的第二份文本（实测 p22 文本量 2.5× 于原文），直接
                # 丢弃；真正带行列结构的 docling 表格仍然保留。
                if block.type == BLOCK_TABLE and block.table:
                    flat = len(block.table) == 1 and len(block.table[0]) == 1
                    if flat and keep_pages and block.page_no in keep_pages:
                        continue
                retry_blocks.append(block)

            # Only replace pages where the Docling retry actually produced
            # blocks: wiping a base page when Docling returned 0 blocks (e.g.
            # ocr=False on an image-only table page) turns a readable page into
            # a manufactured failed page.
            retry_pages_with_blocks = {b.page_no for b in retry_blocks}
            replaced = set(failed_pages) & retry_pages_with_blocks
            if keep_pages:
                replaced -= set(keep_pages)
            base_blocks = (
                [b for b in base.blocks if b.page_no not in replaced]
                if replace
                else base.blocks
            )
            # Preserve intra-page reading order even when base blocks and retry
            # blocks coexist on the same page (e.g. keep_pages / replace=False):
            # retry blocks have local order starting at 1 while base blocks carry
            # global doc order, so mixing them by raw order would invert the page.
            # When pages are disjoint, (page_no, source_rank, order) stays identical;
            # on shared pages, sort by bbox y0 when available.
            shared_pages = {b.page_no for b in base_blocks} & {b.page_no for b in retry_blocks}
            merged = [*base_blocks, *retry_blocks]

            def _merge_sort_key(block: ParseBlock) -> tuple[int, float, int]:
                if block.page_no in shared_pages:
                    bb = (block.metadata or {}).get("bbox")
                    if bb and len(bb) >= 4:
                        return (block.page_no, float(bb[1]), block.order)
                return (block.page_no, 0.0, block.order)

            merged.sort(key=_merge_sort_key)
            for order, block in enumerate(merged, start=1):
                block.order = order

            metadata = dict(base.metadata or {})
            recovered = sorted(p for p in failed_pages if p in retry_pages_with_blocks)
            source_page_count = int(metadata.get("source_page_count") or 0)
            covered = {b.page_no for b in merged}
            if source_page_count:
                # Page accounting from the blocks that actually survived:
                # accumulating len(recovered) on top of the base count double
                # counted pages and pushed coverage_ratio above 1.
                # Genuine blank/illustration pages (previously in `empty_pages`
                # but NOT in `failed_pages`) must NOT be promoted to `failed_pages`
                # when OCR also yields 0 blocks — unless the retry itself failed
                # to process them.
                prev_failed = {
                    int(p) for p in metadata.get("failed_pages") or []
                    if 1 <= int(p) <= source_page_count
                }
                prev_empty = {
                    int(p) for p in metadata.get("empty_pages") or []
                    if 1 <= int(p) <= source_page_count
                }
                retry_failed = {
                    original_of.get(int(p), int(p))
                    for p in (retry_result.metadata or {}).get("failed_pages") or []
                    if 1 <= original_of.get(int(p), int(p)) <= source_page_count
                }
                still_failed = (prev_failed - covered) | (retry_failed - covered)
                unaccounted_missing = {
                    p for p in range(1, source_page_count + 1)
                    if p not in covered and p not in prev_empty
                }
                final_failed = sorted(still_failed | unaccounted_missing)
                metadata["failed_pages"] = final_failed
                metadata["processed_page_count"] = source_page_count - len(final_failed)
                if prev_empty:
                    remaining_empty = sorted(p for p in prev_empty if p not in covered)
                    if remaining_empty:
                        metadata["empty_pages"] = remaining_empty
                    else:
                        metadata.pop("empty_pages", None)
            if ocr:
                prev_ocr = set(metadata.get("ocr_recovered_pages") or [])
                metadata["ocr_recovered_pages"] = sorted(prev_ocr | set(recovered))
            else:
                prev_docling = set(metadata.get("docling_recovered_pages") or [])
                metadata["docling_recovered_pages"] = sorted(prev_docling | set(recovered))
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
                dropped_pages=metadata.get("dropped_pages"),
                image_heavy_pages=metadata.get("image_heavy_pages"),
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

    def _route(
        self,
        file_path: Path,
        mime_type: str | None,
        *,
        parse_mode: str = "auto",
    ) -> ParseEngine:
        suffix = file_path.suffix.lower()
        if suffix in TextEngine.SUPPORTED_SUFFIXES:
            return TextEngine(file_path, mime_type)
        if suffix == ".docx":
            return DocxEngine(file_path, mime_type)
        if suffix == ".pdf":
            probe = self._probe_text_layer(file_path)
            if parse_mode == "force_ocr":
                logger.info("pdf parse_mode=force_ocr, starting directly with OCR")
                docling_ocr = DoclingEngine(
                    file_path,
                    mime_type,
                    ocr=True,
                    timeout_seconds=self.settings.parser_docling_document_timeout,
                    batch_pages=self.settings.parser_pdf_batch_pages,
                )
                docling_ocr.probe_result = probe
                return docling_ocr
            if parse_mode == "docling":
                logger.info("pdf parse_mode=docling, skipping fitz fast path")
                docling_eng = DoclingEngine(
                    file_path,
                    mime_type,
                    ocr=False,
                    timeout_seconds=self.settings.parser_docling_document_timeout,
                    batch_pages=self.settings.parser_pdf_batch_pages,
                )
                docling_eng.probe_result = probe
                return docling_eng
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
                docling_ocr = DoclingEngine(
                    file_path,
                    mime_type,
                    ocr=True,
                    timeout_seconds=self.settings.parser_docling_document_timeout,
                    batch_pages=self.settings.parser_pdf_batch_pages,
                )
                docling_ocr.probe_result = probe
                return docling_ocr
            docling_eng = DoclingEngine(
                file_path,
                mime_type,
                ocr=False,
                timeout_seconds=self.settings.parser_docling_document_timeout,
                batch_pages=self.settings.parser_pdf_batch_pages,
            )
            docling_eng.probe_result = probe
            return docling_eng
        raise RuntimeError(
            f"不支持的文件格式: {suffix or '(无扩展名)'}。支持 txt/md/csv/json/docx/pdf。"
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
            "image_heavy_pages": [],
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
                image_heavy_pages: list[int] = []
                detect_tables = self.settings.parser_table_page_detection
                min_drawings = self.settings.parser_table_page_min_drawings
                for index in range(page_count):
                    page = document.load_page(index)
                    char_count = len(page.get_text().strip())
                    total_chars += char_count
                    if char_count < 20:
                        low_text_pages.append(index + 1)
                    if char_count < 260:
                        page_area = max(1.0, float(page.rect.width * page.rect.height))
                        has_large_image = False
                        try:
                            for img_info in page.get_image_info(xrefs=False):
                                bbox = img_info.get("bbox")
                                if bbox and len(bbox) >= 4:
                                    area = max(0.0, float(bbox[2]) - float(bbox[0])) * max(
                                        0.0, float(bbox[3]) - float(bbox[1])
                                    )
                                    if area / page_area >= 0.30:
                                        has_large_image = True
                                        break
                        except Exception:
                            pass
                        if has_large_image or len(page.get_images(full=True)) >= 2:
                            image_heavy_pages.append(index + 1)
                    if detect_tables:
                        table_like = len(page.get_drawings()) >= min_drawings
                        if not table_like:
                            # Borderless tables have few drawings but carry a
                            # standalone 表N/Table N caption line. Prose that
                            # merely mentions "（表3)。" is not a table page,
                            # so the probe uses the caption detector rather
                            # than a bare regex hit.
                            try:
                                table_like = bool(find_caption_lines(page))
                            except Exception:
                                table_like = bool(TABLE_CAPTION_PROBE_RE.search(page.get_text()))
                        if table_like:
                            table_like_pages.append(index + 1)
                chars_per_page = total_chars / page_count
            low_ratio = len(low_text_pages) / page_count
            result.update(
                {
                    "page_count": page_count,
                    "chars_per_page": round(chars_per_page, 1),
                    "low_text_pages": low_text_pages,
                    "table_like_pages": table_like_pages,
                    "image_heavy_pages": image_heavy_pages,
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
