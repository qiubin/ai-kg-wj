"""Word (.docx) engine: precise structural parsing with python-docx.

Preserves heading hierarchy (from paragraph styles), table cell matrices,
list paragraphs and reading order. Output is a ParseResult whose blocks match
the normalized contract, so chunk_service and extraction see the document
tree instead of a flat text blob.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from app.parsing.base import (
    BLOCK_HEADING,
    BLOCK_LIST,
    BLOCK_TABLE,
    BLOCK_TEXT,
    ParseBlock,
    ParseEngine,
    ParseResult,
    infer_heading_level,
    table_block_to_markdown,
    table_block_to_text,
)

# Heading style names, both English ("Heading 1") and Chinese ("标题 1").
_HEADING_PATTERN = re.compile(r"^(?:Heading|标题|heading|Title)\s*(\d+)?$", re.IGNORECASE)
_LIST_PATTERN = re.compile(r"^(?:List|列表|bullet|number|编号)", re.IGNORECASE)

# Paragraph-numbered items that behave like headings in medical docs.
_CN_HEADING_PATTERN = re.compile(r"^(?:第[一二三四五六七八九十百\d]+[章节条部]|[一二三四五六七八九十]+[、．.]|[0-9]+[.、])\s*\S+")


class DocxEngine(ParseEngine):
    name = "docx"

    SUPPORTED_SUFFIXES = {".docx"}

    def parse(self) -> ParseResult:
        try:
            import docx  # python-docx
        except ImportError as exc:
            raise self._fail("python-docx is not installed. Run: pip install python-docx") from exc

        if self.file_path.suffix.lower() != ".docx":
            raise self._fail(
                "only .docx (OOXML) is supported; legacy .doc must be converted first"
            )

        try:
            document = docx.Document(str(self.file_path))
        except Exception as exc:
            raise self._fail(f"python-docx could not open file: {exc}") from exc

        blocks: list[ParseBlock] = []
        current_section = ""
        order = 0
        embedded_image_count = 0
        nested_table_count = 0

        # Iterate body children in reading order (paragraphs and tables
        # interleaved exactly as authored).
        from docx.table import Table
        from docx.text.paragraph import Paragraph

        body = document.element.body
        for child in body.iterchildren():
            tag = child.tag.split("}")[-1]
            if tag == "p":
                paragraph = Paragraph(child, document)
                img_nodes = paragraph._element.xpath(".//w:drawing | .//w:pict")
                if img_nodes:
                    embedded_image_count += len(img_nodes)
                block = self._paragraph_block(paragraph, current_section, order + 1)
                if block is None:
                    continue
                order += 1
                if block.type == BLOCK_HEADING and block.text:
                    current_section = block.text
                blocks.append(block)
            elif tag == "tbl":
                table = Table(child, document)
                img_nodes = child.xpath(".//w:drawing | .//w:pict")
                if img_nodes:
                    embedded_image_count += len(img_nodes)
                nested_nodes = child.xpath(".//w:tc//w:tbl")
                if nested_nodes:
                    nested_table_count += len(nested_nodes)
                matrix = self._table_matrix(table)
                if not matrix:
                    continue
                order += 1
                blocks.append(
                    ParseBlock(
                        type=BLOCK_TABLE,
                        text="",
                        page_no=1,
                        section_title=current_section,
                        level=0,
                        order=order,
                        table=matrix,
                        metadata={"block_id": f"block_{order}", "content_type": "table"},
                    )
                )

        if not blocks:
            raise self._fail("no extractable content found (empty or image-only document)")

        text = self._blocks_to_text(blocks)
        result = ParseResult(
            title=document.core_properties.title or self.file_path.stem,
            blocks=blocks,
            file_name=self.file_path.name,
            parser_name=self.name,
            markdown=self._blocks_to_markdown(blocks),
            text=text,
            pages=[{"page_no": 1, "text": text, "tables": self._collect_tables(blocks)}],
            metadata={
                "file_name": self.file_path.name,
                "parser": self.name,
                "page_numbers_known": False,
                **({"embedded_image_count": embedded_image_count} if embedded_image_count else {}),
                **({"nested_table_count": nested_table_count} if nested_table_count else {}),
            },
        )
        return result

    # ── helpers ──

    def _paragraph_block(
        self, paragraph: Any, current_section: str, order: int
    ) -> ParseBlock | None:
        text = "".join(run.text for run in paragraph.runs).strip()
        style_name = (paragraph.style.name if paragraph.style is not None else "") or ""
        # Also recover text inside Word text boxes (w:txbxContent), commonly
        # used for clinical guideline recommendation callout boxes.
        txbx_texts = [
            "".join(
                (node.text or "") if node.tag.endswith("}t")
                else "\t" if node.tag.endswith("}tab") else "\n"
                for node in p_el.xpath(".//w:t | .//w:tab | .//w:br")
            ).strip()
            for p_el in paragraph._element.xpath(".//w:txbxContent//w:p")
        ]
        txbx_joined = "\n".join(t for t in txbx_texts if t).strip()
        if txbx_joined and txbx_joined not in text:
            text = f"{text}\n{txbx_joined}".strip() if text else txbx_joined
        if not text:
            return None

        # Heading by style (Heading 1 / 标题 1 ...).
        m = _HEADING_PATTERN.match(style_name)
        if m:
            level = int(m.group(1)) if m.group(1) else 1
            return ParseBlock(
                type=BLOCK_HEADING,
                text=text,
                page_no=1,
                section_title=current_section,
                level=level,
                order=order,
                metadata={"block_id": f"block_{order}", "content_type": "heading"},
            )

        # Heading by numbering pattern ("1. xxx", "第一章 xxx", "1、xxx").
        if text and len(text) <= 60 and _CN_HEADING_PATTERN.match(text):
            return ParseBlock(
                type=BLOCK_HEADING,
                text=text,
                page_no=1,
                section_title=current_section,
                level=infer_heading_level(text, default=1),
                order=order,
                metadata={"block_id": f"block_{order}", "content_type": "heading"},
            )

        block_type = BLOCK_LIST if _LIST_PATTERN.match(style_name) else BLOCK_TEXT
        return ParseBlock(
            type=block_type,
            text=text,
            page_no=1,
            section_title=current_section,
            level=0,
            order=order,
            metadata={"block_id": f"block_{order}", "content_type": block_type},
        )

    @staticmethod
    def _table_matrix(table: Any) -> list[list[str]]:
        matrix: list[list[str]] = []
        for row in table.rows:
            cells = [cell.text.strip().replace("\n", " ") for cell in row.cells]
            if any(cells):
                matrix.append(cells)
        return matrix

    @staticmethod
    def _collect_tables(blocks: list[ParseBlock]) -> list[list[list[str]]]:
        return [b.table for b in blocks if b.type == BLOCK_TABLE and b.table]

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
        return "\n\n".join(parts)
