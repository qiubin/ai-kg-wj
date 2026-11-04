"""Unified parse contract shared by all engines.

A ParseResult is a dict with the same shape as the legacy parser contract
(`zoe-cdss-knowledge-v1`) so existing consumers (chunk_service, document
storage) keep working unchanged. On top of the legacy fields, blocks carry
`level` (heading depth) and `order` (reading order) so the template layer can
cut chapters by heading instead of arbitrary character windows.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

CONTRACT_VERSION = "zoe-cdss-knowledge-v1"

# Block types understood by chunk_service / extraction.
BLOCK_TEXT = "text"
BLOCK_HEADING = "heading"
BLOCK_TABLE = "table"
BLOCK_LIST = "list"

# PDF text layers kern digits apart ("2 0 2 4", "1 . 2 4") and pad CJK runs
# with spaces ("《 中国 … 》"); both wreck lexical retrieval downstream.
_DIGIT_SPACE_RE = re.compile(r"(?<=[\d.]) (?=[\d.])")
# PDF text layers also wrap numbers across line breaks ("8\n0", "2\n0\n3\n0")
# when a digit lands at the end of a line; these survive the space-only
# merge above and later become mid-number cut points.
_DIGIT_NEWLINE_RE = re.compile(r"(?<=\d)\n(?=\d)")
_CJK_CLASS = "\u4e00-\u9fff\u3040-\u30ff\uac00-\ud7af"
_CJK_PUNCT = "\u3000-\u303f\uff00-\uffef《》「」『』〈〉（）〔〕"
_CJK_SPACE_RE = re.compile(
    rf"(?<=[{_CJK_CLASS}{_CJK_PUNCT}]) (?=[{_CJK_CLASS}{_CJK_PUNCT}])"
)


def normalize_noise(text: str) -> str:
    """Undo PDF text-layer spacing artifacts without touching real content."""
    text = str(text).replace("\r\n", "\n").replace("\r", "\n")
    # Merge spaced digits/decimals until stable: "2 0 2 4" -> "2024",
    # "1 . 2 4" -> "1.24", "8\n0" -> "80". Long runs collapse one break per
    # pass; paragraph breaks ("\n\n") are never digit-adjacent so they stay.
    previous = None
    while previous != text:
        previous = text
        text = _DIGIT_SPACE_RE.sub("", text)
        text = _DIGIT_NEWLINE_RE.sub("", text)
    text = _CJK_SPACE_RE.sub("", text)
    text = re.sub(r"[ \t]{2,}", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


@dataclass
class ParseBlock:
    """A single block of the document tree in reading order."""

    type: str
    text: str = ""
    page_no: int = 1
    section_title: str = ""
    level: int = 0
    order: int = 0
    table: list[list[str]] | None = None
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {
            "id": self.metadata.get("block_id") or f"block_{self.order}",
            "type": self.type,
            "page_no": self.page_no,
            "section_title": self.section_title,
            "level": self.level,
            "order": self.order,
            "text": self.text,
            "table": self.table if self.type == BLOCK_TABLE else None,
            "metadata": self.metadata,
        }
        return data


@dataclass
class ParseResult:
    """Normalized document tree; to_dict() matches the legacy contract."""

    title: str
    blocks: list[ParseBlock]
    file_name: str
    parser_name: str
    markdown: str = ""
    text: str = ""
    pages: list[dict[str, Any]] = field(default_factory=list)
    quality: dict[str, Any] = field(default_factory=dict)
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        meta = dict(self.metadata)
        meta.setdefault("file_name", self.file_name)
        meta["parser"] = self.parser_name
        meta["parser_contract_version"] = CONTRACT_VERSION
        return {
            "title": self.title,
            "markdown": self.markdown or self.text,
            "text": self.text,
            "pages": self.pages,
            "blocks": [b.to_dict() for b in self.blocks],
            "quality": self.quality,
            "metadata": meta,
        }


def matrix_to_markdown(rows: list[list[str]]) -> str:
    """Cell matrix -> GitHub-flavoured markdown table (ragged rows padded)."""
    if not rows:
        return ""
    width = max(len(row) for row in rows)

    def line(cells: list[str]) -> str:
        padded = [str(c) for c in cells] + [""] * (width - len(cells))
        return "| " + " | ".join(c.replace("|", "\\|").replace("\n", " ").strip() for c in padded) + " |"

    header = line(rows[0])
    separator = "| " + " | ".join("---" for _ in range(width)) + " |"
    body = [line(row) for row in rows[1:]]
    return "\n".join([header, separator, *body])


def matrix_to_text(rows: list[list[str]]) -> str:
    """Cell matrix -> lossless text form used by the `text` field."""
    return "[TABLE]\n" + "\n".join(", ".join(str(c) for c in row) for row in rows)


def table_block_to_markdown(block: ParseBlock) -> str:
    """Caption line + markdown table + footnote, as one markdown unit."""
    parts: list[str] = []
    caption = (block.text or "").strip()
    if caption and caption != "表格":
        parts.append(caption)
    if block.table:
        parts.append(matrix_to_markdown(block.table))
    footnote = (block.metadata or {}).get("table_footnote")
    if footnote:
        parts.append(str(footnote))
    return "\n\n".join(parts)


def table_block_to_text(block: ParseBlock) -> str:
    """Caption line + `[TABLE]` matrix + footnote, as one text unit."""
    parts: list[str] = []
    caption = (block.text or "").strip()
    if caption and caption != "表格":
        parts.append(caption)
    if block.table:
        parts.append(matrix_to_text(block.table))
    footnote = (block.metadata or {}).get("table_footnote")
    if footnote:
        parts.append(str(footnote))
    return "\n\n".join(parts)


class ParseEngine:
    """Base class for document engines. Implementations are synchronous CPU
    work; callers should wrap them with `asyncio.to_thread` when running
    inside an async server."""

    name = "base"

    def __init__(self, file_path: Path, mime_type: str | None = None):
        self.file_path = file_path
        self.mime_type = mime_type

    def parse(self) -> ParseResult:
        raise NotImplementedError

    def _fail(self, message: str) -> RuntimeError:
        return RuntimeError(f"{self.name} parse failed: {message}")
