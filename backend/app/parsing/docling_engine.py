"""PDF engine based on IBM Docling.

Converts PDF (text-based and scanned-with-OCR) into a structured document
tree: headings with levels, paragraphs, tables as cell matrices, list items
and page numbers — preserving reading order. Falls back clearly when Docling
is not installed (it is an optional heavy dependency).

Docling APIs vary across versions; all optional imports and attribute reads
are defensive so a version bump degrades to a readable error instead of a
crash.
"""

from __future__ import annotations

import logging
import os
import tempfile
import threading
import time
from functools import lru_cache
from pathlib import Path
from typing import Any

from app.core.config import get_settings

from app.parsing.base import (
    BLOCK_HEADING,
    BLOCK_LIST,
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

# docling 2.x runs torch layout/OCR models through torchdynamo; on Windows
# without a MSVC toolchain this fails with "InvalidCxxCompiler: cl is not
# found". Disabling dynamo compilation keeps CPU inference working.
os.environ.setdefault("TORCHDYNAMO_DISABLE", "1")

logger = logging.getLogger("zoe-cdss")

# ── shared converter pool (P4) ──────────────────────────────────────────────
# Building a DocumentConverter loads the layout model (and OCR models when
# enabled) — seconds to tens of seconds on CPU, once per parse under the old
# per-parse construction. One converter per (ocr, timeout) profile is kept for
# the process lifetime; a per-profile lock serialises conversions because the
# docling pipeline is not documented as thread-safe and the heavy gate keeps
# effective concurrency at 1 anyway.
_SHARED_CONVERTERS: dict[tuple[bool, bool, int], Any] = {}
_SHARED_CONVERTER_LOCKS: dict[tuple[bool, bool, int], threading.Lock] = {}
_CONVERTER_GUARD = threading.Lock()


def _converter_lock(key: tuple[bool, bool, int]) -> threading.Lock:
    with _CONVERTER_GUARD:
        return _SHARED_CONVERTER_LOCKS.setdefault(key, threading.Lock())


def _shared_converter(
    DocumentConverter: Any,
    ocr: bool,
    timeout_seconds: int,
    force_full_page_ocr: bool = False,
) -> Any:
    """Return the process-wide converter for this profile, building it once."""
    ocr_enabled = bool(ocr or force_full_page_ocr)
    full_page = bool(ocr_enabled and force_full_page_ocr)
    key = (ocr_enabled, full_page, int(timeout_seconds))
    with _converter_lock(key):
        if key not in _SHARED_CONVERTERS:
            logger.info(
                "docling converter init ocr=%s force_full_page_ocr=%s timeout=%ss",
                ocr_enabled, full_page, timeout_seconds,
            )
            _SHARED_CONVERTERS[key] = DoclingEngine._build_converter(
                DocumentConverter,
                ocr_enabled,
                timeout_seconds,
                force_full_page_ocr=full_page,
            )
        return _SHARED_CONVERTERS[key]


def warmup_converters(ocr: bool = False) -> bool:
    """Eagerly build the shared converter(s) so the first parse is fast.

    Called from app startup. Returns True when docling is installed and the
    converter was built; False when docling is missing (optional dependency).
    """
    try:
        from docling.document_converter import DocumentConverter
    except ImportError:
        return False
    # 回归：内层 document_timeout 钳制后（外层-30s），预热若仍用 300 构建
    # 会造出一个永远不会被路由命中的转换器（按 timeout 键缓存），首次
    # 解析重新付模型加载成本。预热用同一钳制值。
    _shared_converter(
        DocumentConverter, ocr=ocr,
        timeout_seconds=get_settings().parser_docling_document_timeout,
    )
    return True


class EmptyConversionError(RuntimeError):
    """Docling finished conversion but yielded no readable blocks."""


class DoclingEngine(ParseEngine):
    name = "docling"

    SUPPORTED_SUFFIXES = {".pdf", ".docx", ".doc", ".pptx", ".xlsx", ".html"}

    def __init__(
        self,
        file_path: Path,
        mime_type: str | None = None,
        ocr: bool = False,
        timeout_seconds: int = 300,
        batch_pages: int = 12,
        force_full_page_ocr: bool = False,
    ):
        super().__init__(file_path, mime_type)
        self.force_full_page_ocr = bool(force_full_page_ocr)
        self.ocr = bool(ocr or self.force_full_page_ocr)
        self.timeout_seconds = timeout_seconds
        self.batch_pages = max(1, batch_pages)
        self._doc: Any = None

    def parse(self) -> ParseResult:
        try:
            from docling.document_converter import DocumentConverter
        except ImportError as exc:
            raise self._fail(
                "docling is not installed. Run: pip install docling "
                "(scanned PDFs additionally need OCR deps: easyocr / rapidocr)"
            ) from exc

        source_page_count = self._source_page_count(self.file_path)
        empty_pages: list[int] = []
        lock_key = (self.ocr, self.force_full_page_ocr, self.timeout_seconds)
        try:
            converter = _shared_converter(
                DocumentConverter,
                self.ocr,
                self.timeout_seconds,
                force_full_page_ocr=self.force_full_page_ocr,
            )
            if source_page_count and source_page_count > self.batch_pages:
                blocks, processed_page_count, failed_pages, empty_pages = self._parse_batched(
                    converter, source_page_count
                )
            else:
                convert_started = time.perf_counter()
                # 回归：_converter_lock 原来只保护"构建"不保护"使用"，docling
                # 管线非线程安全，并发 convert 会互踩。convert 调用也须持锁串行。
                with _converter_lock(lock_key):
                    result = converter.convert(str(self.file_path))
                logger.info(
                    "docling convert file=%s pages=%s elapsed=%.1fs",
                    self.file_path.name, source_page_count,
                    time.perf_counter() - convert_started,
                )
                blocks, _ = self._blocks_from_document(result.document, 0, 0, "")
                document_pages = self._document_page_numbers(result.document, 0)
                block_pages = {b.page_no for b in blocks if b.page_no}
                if source_page_count:
                    expected_pages = set(range(1, source_page_count + 1))
                    covered_pages = (
                        expected_pages & document_pages
                        if document_pages is not None
                        else expected_pages & block_pages
                    )
                    processed_page_count = len(covered_pages)
                    failed_pages = sorted(expected_pages - covered_pages)
                    empty_pages = sorted(expected_pages - block_pages)
                else:
                    processed_page_count = (
                        len(document_pages)
                        if document_pages is not None
                        else max(block_pages, default=0)
                    )
                    failed_pages = []
                    empty_pages = []
        except Exception as exc:
            mode = " (OCR enabled)" if self.ocr else ""
            raise self._fail(f"docling conversion failed{mode}: {exc}") from exc

        if not blocks:
            raise EmptyConversionError(f"{self.name} parse failed: no extractable content found (empty document)")

        text = self._blocks_to_text(blocks)
        result = ParseResult(
            title=self.file_path.stem,
            blocks=blocks,
            file_name=self.file_path.name,
            parser_name=f"{self.name}-ocr" if self.ocr else self.name,
            markdown=self._blocks_to_markdown(blocks),
            text=text,
            pages=self._build_pages(blocks, source_page_count),
            metadata={
                "file_name": self.file_path.name,
                "parser": self.name,
                "ocr": self.ocr,
                **({"force_full_page_ocr": True} if self.force_full_page_ocr else {}),
                "source_page_count": source_page_count or processed_page_count,
                "processed_page_count": processed_page_count,
                "failed_pages": sorted(set(failed_pages)),
                **({"empty_pages": sorted(set(empty_pages))} if empty_pages else {}),
            },
        )
        return result

    @staticmethod
    def _source_page_count(file_path: Path) -> int | None:
        """Read the page count without loading layout/OCR models."""
        try:
            import fitz

            with fitz.open(str(file_path)) as document:
                return int(document.page_count)
        except Exception:
            return None

    def _parse_batched(
        self, converter: Any, source_page_count: int
    ) -> tuple[list[ParseBlock], int, list[int], list[int]]:
        """Convert large PDFs in bounded-memory batches and retain page failures."""
        try:
            import fitz
        except ImportError:
            # 无 PyMuPDF 时整档单次 convert，同样须持锁（见 parse 内注释）。
            with _converter_lock((self.ocr, self.force_full_page_ocr, self.timeout_seconds)):
                result = converter.convert(str(self.file_path))
            blocks, _ = self._blocks_from_document(result.document, 0, 0, "")
            expected_pages = set(range(1, source_page_count + 1))
            block_pages = {b.page_no for b in blocks if b.page_no}
            return blocks, source_page_count, [], sorted(expected_pages - block_pages)

        blocks: list[ParseBlock] = []
        failed_pages: list[int] = []
        empty_pages: list[int] = []
        processed_page_count = 0
        current_section = ""
        order = 0
        batch_total = (source_page_count + self.batch_pages - 1) // self.batch_pages
        with fitz.open(str(self.file_path)) as source:
            with tempfile.TemporaryDirectory(prefix="docling-batches-") as temp_dir:
                batch_no = 0
                for start in range(0, source_page_count, self.batch_pages):
                    end = min(start + self.batch_pages, source_page_count)
                    batch_no += 1
                    batch_path = Path(temp_dir) / f"batch-{start + 1}-{end}.pdf"
                    batch = fitz.open()
                    try:
                        batch.insert_pdf(source, from_page=start, to_page=end - 1)
                        batch.save(str(batch_path))
                    finally:
                        batch.close()
                    try:
                        convert_started = time.perf_counter()
                        with _converter_lock((self.ocr, self.force_full_page_ocr, self.timeout_seconds)):
                            result = converter.convert(str(batch_path))
                        logger.info(
                            "docling batch %d/%d pages=%d-%d elapsed=%.1fs",
                            batch_no, batch_total, start + 1, end,
                            time.perf_counter() - convert_started,
                        )
                        batch_blocks, current_section = self._blocks_from_document(
                            result.document, start, order, current_section
                        )
                        blocks.extend(batch_blocks)
                        order += len(batch_blocks)
                        expected_pages = set(range(start + 1, end + 1))
                        batch_block_pages = {block.page_no for block in batch_blocks if block.page_no}
                        document_pages = self._document_page_numbers(result.document, start)
                        if document_pages is None:
                            document_pages = batch_block_pages
                        processed_pages = expected_pages & document_pages
                        failed_pages.extend(expected_pages - processed_pages)
                        empty_pages.extend(expected_pages - batch_block_pages)
                        processed_page_count += len(processed_pages)
                    except Exception:
                        failed_pages.extend(range(start + 1, end + 1))
                        empty_pages.extend(range(start + 1, end + 1))
        return blocks, processed_page_count, failed_pages, empty_pages

    @staticmethod
    def _document_page_numbers(doc: Any, page_offset: int) -> set[int] | None:
        """Extract pages that Docling actually materialized for a conversion."""
        pages = getattr(doc, "pages", None)
        if pages is None:
            return None
        try:
            if hasattr(pages, "keys"):
                raw_pages = pages.keys()
                return {int(page) + page_offset for page in raw_pages}
            if isinstance(pages, (list, tuple)):
                return {index + 1 + page_offset for index in range(len(pages))}
        except (TypeError, ValueError):
            return None
        return None

    def _blocks_from_document(
        self,
        doc: Any,
        page_offset: int,
        order_start: int,
        current_section: str,
    ) -> tuple[list[ParseBlock], str]:
        self._doc = doc
        blocks: list[ParseBlock] = []
        order = order_start
        try:
            items = doc.iterate_items()
        except AttributeError:
            raise self._fail("unsupported docling document model (iterate_items missing)") from None
        # Docling's iterate_items() walks descendants of TableItem as separate
        # TextItems (level > table_level), emitting every cell a second time as
        # loose text blocks right after the TableItem. Skip cell descendants
        # ONLY when the TableItem actually produced a table block: an empty
        # TableItem (e.g. image-only table under ocr=False) must NOT suppress
        # its caption child and leave the whole page empty. Even when a table
        # block IS emitted, capture any child caption onto the table block so
        # the table title ("表3 ...") is preserved instead of dropped.
        _, _, TableItem, _ = self._doc_types()
        skip_under_level: int | None = None
        active_table_block: ParseBlock | None = None
        for item, level in items:
            item_level = int(level) if level is not None else 0
            if skip_under_level is not None:
                if item_level > skip_under_level:
                    label = str(getattr(item, "label", "") or "").lower()
                    if (
                        label.endswith("caption")
                        and active_table_block is not None
                        and not active_table_block.text
                    ):
                        cap_text = normalize_noise(getattr(item, "text", "") or "")
                        if cap_text:
                            active_table_block.text = cap_text
                            active_table_block.metadata["table_caption"] = cap_text
                    continue
                skip_under_level = None
                active_table_block = None
            block = self._item_block(item, item_level, current_section, order + 1, page_offset)
            if block is None:
                continue
            if isinstance(item, TableItem):
                skip_under_level = item_level
                active_table_block = block
            order += 1
            if block.type == BLOCK_HEADING and block.text:
                current_section = block.text
            blocks.append(block)
        return blocks, current_section

    # ── helpers ──

    @staticmethod
    def _build_converter(
        DocumentConverter: Any,
        ocr: bool,
        timeout_seconds: int,
        force_full_page_ocr: bool = False,
    ) -> Any:
        """Create a DocumentConverter tuned for speed on CPU.

        The stock pipeline enables the tableformer table-structure model and
        OCR by default — both are extremely slow on CPU and can stall a parse
        for minutes. We disable them unless explicitly requested and set a
        hard document timeout so a bad file fails instead of hanging.

        - do_table_structure=False: table cells are still extracted (heuristic
          layout); only the semantic table-structure analysis is skipped,
          which template extraction does not consume.
        - do_ocr=ocr: only scanned pages need OCR.
        - force_full_page_ocr=True: explicitly sets OcrMode.FULL_PAGE so
          Docling performs full-page OCR instead of trusting broken text layers
          or layout-only crops.
        - document_timeout: hard stop for corrupt/oversized files.
        - layout engine: ONNX Runtime when available (2-4x faster on CPU than
          the stock PyTorch engine), otherwise the PyTorch engine.
        """
        # docling 2.x wires pipeline options via format_options; the legacy
        # DocumentConverter(pipeline_options=...) signature is gone.
        from docling.datamodel.base_models import InputFormat
        from docling.datamodel.pipeline_options import (
            LayoutObjectDetectionOptions,
            PdfPipelineOptions,
        )
        from docling.document_converter import PdfFormatOption

        pipeline_options = PdfPipelineOptions()
        pipeline_options.do_ocr = bool(ocr or force_full_page_ocr)
        if pipeline_options.do_ocr and force_full_page_ocr:
            try:
                from docling.datamodel.pipeline_options import OcrMode

                pipeline_options.ocr_options.mode = OcrMode.FULL_PAGE
            except (ImportError, AttributeError):
                if hasattr(pipeline_options.ocr_options, "force_full_page_ocr"):
                    pipeline_options.ocr_options.force_full_page_ocr = True
        pipeline_options.do_table_structure = False
        pipeline_options.document_timeout = timeout_seconds
        try:
            # Verify the native dependency *here*: docling's onnxruntime engine
            # imports onnxruntime lazily at convert() time, so importing only
            # OnnxRuntimeObjectDetectionEngineOptions succeeds even when
            # onnxruntime is missing — the failure then surfaces mid-conversion
            # as "No module named 'onnxruntime'". Checking the dependency up
            # front makes the PyTorch fallback actually work.
            import onnxruntime  # noqa: F401

            from docling.models.inference_engines.object_detection.onnxruntime_engine import (  # noqa: E501
                OnnxRuntimeObjectDetectionEngineOptions,
            )

            pipeline_options.layout_options = LayoutObjectDetectionOptions(
                engine_options=OnnxRuntimeObjectDetectionEngineOptions(),
            )
        except ImportError:
            logger.warning(
                "onnxruntime not installed; docling falls back to the PyTorch layout engine"
            )
        return DocumentConverter(
            format_options={
                InputFormat.PDF: PdfFormatOption(pipeline_options=pipeline_options)
            }
        )

    @staticmethod
    @lru_cache(maxsize=1)
    def _doc_types() -> tuple:
        """Locate docling item types across supported import paths."""
        for module in ("docling.types.doc", "docling_core.types.doc"):
            try:
                from importlib import import_module

                m = import_module(module)
                return (
                    getattr(m, "ListItem"),
                    getattr(m, "SectionHeaderItem"),
                    getattr(m, "TableItem"),
                    getattr(m, "TextItem"),
                )
            except (ImportError, AttributeError):
                continue
        raise RuntimeError(
            "docling item types not found; check the installed docling version"
        )

    def _extract_bbox(self, prov: Any, raw_page_no: int) -> list[float] | None:
        """Convert a Docling prov bbox to top-left PDF coordinates (PyMuPDF space)."""
        bbox = getattr(prov, "bbox", None)
        if bbox is None:
            return None
        try:
            left = float(getattr(bbox, "l"))
            right = float(getattr(bbox, "r"))
            top = float(getattr(bbox, "t"))
            bottom = float(getattr(bbox, "b"))
        except (AttributeError, TypeError, ValueError):
            return None
        origin = str(getattr(bbox, "coord_origin", "") or "").upper()
        if "BOTTOMLEFT" in origin:
            page_h = None
            pages = getattr(self._doc, "pages", None)
            if pages is not None and hasattr(pages, "get"):
                page_obj = pages.get(raw_page_no)
                size = getattr(page_obj, "size", None)
                if size is not None:
                    page_h = getattr(size, "height", None)
            if page_h is not None:
                y0 = float(page_h) - max(top, bottom)
                y1 = float(page_h) - min(top, bottom)
            else:
                return None
        else:
            y0, y1 = min(top, bottom), max(top, bottom)
        x0, x1 = min(left, right), max(left, right)
        return [round(x0, 2), round(y0, 2), round(x1, 2), round(y1, 2)]

    def _item_block(
        self,
        item: Any,
        level: int,
        current_section: str,
        order: int,
        page_offset: int = 0,
    ) -> ParseBlock | None:
        from app.parsing.docling_engine import DoclingEngine as _E

        ListItem, SectionHeaderItem, TableItem, TextItem = _E._doc_types()

        raw_page_no = 1
        provs = getattr(item, "prov", None) or []
        bbox: list[float] | None = None
        if provs:
            raw_page_no = int(getattr(provs[0], "page_no", 1) or 1)
            bbox = self._extract_bbox(provs[0], raw_page_no)
        page_no = raw_page_no + page_offset

        block_type = BLOCK_TEXT
        text = ""
        table: list[list[str]] | None = None
        heading_level = 0

        if isinstance(item, SectionHeaderItem):
            block_type = BLOCK_HEADING
            text = normalize_noise(item.text)
            heading_level = infer_heading_level(text, default=int(level) if level else 1)
        elif isinstance(item, TableItem):
            block_type = BLOCK_TABLE
            table = self._table_to_matrix(item)
            if not table:
                return None
        elif isinstance(item, ListItem):
            block_type = BLOCK_LIST
            text = normalize_noise(item.text)
        elif isinstance(item, TextItem):
            text = normalize_noise(item.text)

        if block_type != BLOCK_TABLE and not text:
            return None

        meta: dict[str, Any] = {"block_id": f"block_{order}", "content_type": block_type}
        if bbox is not None:
            meta["bbox"] = bbox

        return ParseBlock(
            type=block_type,
            text=text,
            page_no=page_no,
            section_title=current_section,
            level=heading_level if block_type == BLOCK_HEADING else 0,
            order=order,
            table=table,
            metadata=meta,
        )

    def _table_to_matrix(self, item: Any) -> list[list[str]]:
        """Export a Docling TableItem to a list-of-lists matrix.

        docling >= 0.6 wants the document passed to avoid a deprecation
        warning; older versions accept no argument.
        """
        export = getattr(item, "export_to_dataframe", None)
        if export is None:
            return []
        try:
            if self._doc is not None:
                df = export(doc=self._doc)
            else:
                df = export()
            if df is None or not len(df.columns):
                return []
            import pandas as pd

            # Docling moves detected header rows into the column index.
            # Pandas assigns a RangeIndex to tables without headers.
            rows = []
            if not isinstance(df.columns, pd.RangeIndex):
                rows.append(["" if pd.isna(v) else str(v) for v in df.columns])
            rows.extend(["" if pd.isna(v) else str(v) for v in row]
                        for row in df.itertuples(index=False, name=None))
            return rows
        except Exception:
            logger.warning("Docling table export failed", exc_info=True)
            return []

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
            if block.type in (BLOCK_TEXT, BLOCK_HEADING, BLOCK_LIST):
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
