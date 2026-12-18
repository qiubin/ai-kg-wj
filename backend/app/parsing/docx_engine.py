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


def _visible_word_content(root: Any) -> None:
    """Materialize the accepted revision view in the in-memory XML only."""
    from docx.oxml.ns import qn

    # A deleted row is marked by a property rather than a wrapper.
    for node in list(root.iter(qn("w:tr"))):
        if node.find(f'{qn("w:trPr")}/{qn("w:del")}') is not None:
            node.getparent().remove(node)
    for node in list(root.iter(qn("w:del"), qn("w:moveFrom"))):
        node.getparent().remove(node)

    # Expose blocks inside controls and runs inside links to python-docx.
    # Process inside-out so nested wrappers preserve their document order.
    wrappers = ("sdt", "ins", "moveTo", "hyperlink", "smartTag", "customXml")
    for node in reversed(list(root.iter(*(qn("w:" + name) for name in wrappers)))):
        content = node.find(qn("w:sdtContent")) if node.tag == qn("w:sdt") else node
        if content is not None:
            for child in list(content):
                node.addprevious(child)
        node.getparent().remove(node)


def _inline_notes(document: Any) -> None:
    """Attach referenced notes at their anchors, excluding separator and unused notes."""
    from docx.opc.constants import RELATIONSHIP_TYPE as RT
    from docx.oxml import OxmlElement, parse_xml
    from docx.oxml.ns import qn

    for kind, rel_type, label in (("footnote", RT.FOOTNOTES, "脚注"), ("endnote", RT.ENDNOTES, "尾注")):
        references = list(document.element.body.iter(qn(f"w:{kind}Reference")))
        if not references:
            continue
        notes = {}
        for rel in document.part.rels.values():
            if rel.reltype != rel_type or rel.is_external:
                continue
            root = parse_xml(rel.target_part.blob)
            _visible_word_content(root)
            for note in root.iter(qn(f"w:{kind}")):
                if note.get(qn("w:type"), "normal") != "normal":
                    continue
                lines = ["".join(t.text or "" for t in p.iter(qn("w:t"))).strip()
                         for p in note.iter(qn("w:p"))]
                notes[note.get(qn("w:id"))] = " ".join(filter(None, lines))
        for ref in references:
            note_id = ref.get(qn("w:id"))
            text = notes.get(note_id)
            if not text:
                raise ValueError(f"Word {label} {note_id} 缺少可读取的正文")
            inline = OxmlElement("w:t")
            inline.text = f"〔{label}{note_id}：{text}〕"
            ref.getparent().replace(ref, inline)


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
        _visible_word_content(body)
        _inline_notes(document)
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
                matrix, nested_entries, unrecovered_nested = self._table_matrix_with_nested(table)
                if not matrix:
                    continue
                order += 1
                tbl_meta: dict[str, Any] = {"block_id": f"block_{order}", "content_type": "table"}
                if nested_nodes or nested_entries:
                    tbl_meta["has_nested_tables"] = True
                    tbl_meta["nested_table_count"] = len(nested_nodes)
                    if nested_entries:
                        tbl_meta["nested_tables"] = nested_entries
                    if unrecovered_nested or (len(nested_nodes) > len(nested_entries)):
                        tbl_meta["nested_table_unrecovered"] = True
                blocks.append(
                    ParseBlock(
                        type=BLOCK_TABLE,
                        text="",
                        page_no=1,
                        section_title=current_section,
                        level=0,
                        order=order,
                        table=matrix,
                        metadata=tbl_meta,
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
    def _extract_paragraph_xml_text(p_el: Any) -> str:
        return "".join(
            (node.text or "") if node.tag.endswith("}t")
            else "\t" if node.tag.endswith("}tab") else "\n"
            for node in p_el.xpath(".//w:t | .//w:tab | .//w:br")
        ).strip()

    @classmethod
    def _format_nested_matrix(cls, rows: list[list[str]]) -> str:
        rendered_rows = [
            " | ".join(cell for cell in row if cell)
            for row in rows
        ]
        body = " ; ".join(r for r in rendered_rows if r)
        return f"[嵌套表] {body}" if body else ""

    @classmethod
    def _extract_tc_content(
        cls,
        tc_el: Any,
        row_idx: int,
        col_idx: int,
        depth: int = 0,
    ) -> tuple[str, list[dict[str, Any]], bool]:
        """Recursively extract paragraph and nested table text directly from a w:tc XML node."""
        parts: list[str] = []
        nested_entries: list[dict[str, Any]] = []
        unrecovered = False
        for child in tc_el.iterchildren():
            tag = child.tag.split("}")[-1]
            if tag == "p":
                p_text = cls._extract_paragraph_xml_text(child)
                if p_text:
                    parts.append(p_text.replace("\n", " "))
            elif tag == "tbl":
                inner_matrix, sub_nested, sub_unrecovered = cls._tbl_xml_matrix_with_nested(
                    child, depth=depth + 1
                )
                if not inner_matrix:
                    unrecovered = True
                    continue
                inner_widths = {len(r) for r in inner_matrix}
                if depth + 1 >= 2 or len(inner_widths) > 1 or sub_unrecovered:
                    unrecovered = True
                raw_text = cls._format_nested_matrix(inner_matrix)
                if raw_text:
                    parts.append(raw_text)
                nested_entries.append({
                    "row": row_idx,
                    "col": col_idx,
                    "depth": depth + 1,
                    "rows": inner_matrix,
                    "raw_text": raw_text,
                })
                if sub_nested:
                    nested_entries.extend(sub_nested)
        return " ".join(p for p in parts if p).strip(), nested_entries, unrecovered

    @classmethod
    def _tbl_xml_matrix_with_nested(
        cls, tbl_el: Any, depth: int = 1
    ) -> tuple[list[list[str]], list[dict[str, Any]], bool]:
        """Extract matrix directly from w:tbl XML (works even without w:tblGrid)."""
        matrix: list[list[str]] = []
        all_nested: list[dict[str, Any]] = []
        unrecovered = False
        tr_nodes = [c for c in tbl_el.iterchildren() if c.tag.split("}")[-1] == "tr"]
        for row_idx, tr in enumerate(tr_nodes):
            tc_nodes = [c for c in tr.iterchildren() if c.tag.split("}")[-1] == "tc"]
            cells: list[str] = []
            for col_idx, tc in enumerate(tc_nodes):
                cell_text, cell_nested, cell_unrec = cls._extract_tc_content(
                    tc, row_idx, col_idx, depth=depth
                )
                cells.append(cell_text)
                if cell_nested:
                    all_nested.extend(cell_nested)
                if cell_unrec:
                    unrecovered = True
            if any(cells):
                matrix.append(cells)
        return matrix, all_nested, unrecovered

    @classmethod
    def _table_matrix_with_nested(
        cls, table: Any, depth: int = 0
    ) -> tuple[list[list[str]], list[dict[str, Any]], bool]:
        matrix: list[list[str]] = []
        all_nested: list[dict[str, Any]] = []
        unrecovered = False
        seen_tcs: set[int] = set()
        for row_idx, row in enumerate(table.rows):
            cells: list[str] = []
            row_cells = list(row.cells)
            if row_cells:
                tc_iter = [(col_idx, cell._tc, cell) for col_idx, cell in enumerate(row_cells)]
            else:
                tc_nodes = [c for c in row._tr.iterchildren() if c.tag.split("}")[-1] == "tc"]
                tc_iter = [(col_idx, tc, None) for col_idx, tc in enumerate(tc_nodes)]
            for col_idx, tc, cell in tc_iter:
                tc_id = id(tc)
                cell_text, cell_nested, cell_unrec = cls._extract_tc_content(
                    tc, row_idx, col_idx, depth=depth
                )
                if not cell_text and cell is not None:
                    cell_text = cell.text.strip().replace("\n", " ")
                cells.append(cell_text)
                if tc_id not in seen_tcs:
                    seen_tcs.add(tc_id)
                    if cell_nested:
                        all_nested.extend(cell_nested)
                    if cell_unrec:
                        unrecovered = True
            if any(cells):
                matrix.append(cells)
        return matrix, all_nested, unrecovered

    @classmethod
    def _table_matrix(cls, table: Any) -> list[list[str]]:
        matrix, _, _ = cls._table_matrix_with_nested(table)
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
