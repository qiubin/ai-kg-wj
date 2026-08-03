import re
from dataclasses import dataclass
from typing import Any

from app.core.config import Settings


@dataclass
class ChunkDraft:
    content: str
    page_no: int | None
    section_title: str | None
    content_type: str = "text"
    metadata: dict[str, Any] = None

    def __post_init__(self):
        if self.metadata is None:
            self.metadata = {}


class ChunkService:
    def __init__(self, settings: Settings):
        self.settings = settings

    def build_chunks(self, parsed: dict[str, Any], doc_title: str) -> list[ChunkDraft]:
        blocks = parsed.get("blocks") or []
        if blocks:
            chunks = self._chunks_from_blocks(blocks, doc_title, parsed.get("metadata") or {})
            if chunks:
                return chunks

        text = parsed.get("markdown") or parsed.get("text") or ""
        pages = parsed.get("pages") or []
        if pages and len(pages) > 1:
            return self._chunks_from_pages(pages, doc_title)
        return self._chunks_from_text(text, doc_title, page_no=1, section_title=None, extra_metadata={})

    def _chunks_from_blocks(
        self,
        blocks: list[dict[str, Any]],
        doc_title: str,
        parse_metadata: dict[str, Any],
    ) -> list[ChunkDraft]:
        chunks: list[ChunkDraft] = []
        for block in blocks:
            block_type = str(block.get("type") or "text").lower()
            page_no = block.get("page_no") or block.get("page")
            section_title = block.get("section_title") or None
            base_metadata = {
                "doc_title": doc_title,
                "block_id": block.get("id") or "",
                "section_title": section_title or "",
                "page_no": page_no or 0,
                "content_type": block_type,
                "parser_contract_version": parse_metadata.get("parser_contract_version", ""),
            }
            base_metadata.update(block.get("metadata") or {})

            if block_type == "table":
                rendered = self._render_table(block.get("table"))
                if len(rendered.strip()) < 10:
                    continue
                chunks.append(
                    ChunkDraft(
                        content=f"[TABLE]\n{rendered}",
                        page_no=page_no,
                        section_title=section_title or "table",
                        content_type="table",
                        metadata=base_metadata,
                    )
                )
                continue

            text = str(block.get("text") or "")
            chunks.extend(
                self._chunks_from_text(
                    text,
                    doc_title,
                    page_no=page_no,
                    section_title=section_title,
                    extra_metadata=base_metadata,
                )
            )
        return chunks

    def _chunks_from_pages(self, pages: list[dict[str, Any]], doc_title: str) -> list[ChunkDraft]:
        chunks: list[ChunkDraft] = []
        for page in pages:
            page_no = page.get("page_no")
            section_title = page.get("section_title") or None
            chunks.extend(
                self._chunks_from_text(
                    page.get("text") or "",
                    doc_title,
                    page_no=page_no,
                    section_title=section_title,
                    extra_metadata={},
                )
            )
            chunks.extend(self._chunks_from_tables(page.get("tables") or [], doc_title, page_no=page_no))
        return chunks

    def _chunks_from_text(
        self,
        text: str,
        doc_title: str,
        page_no: int | None,
        section_title: str | None,
        extra_metadata: dict[str, Any],
    ) -> list[ChunkDraft]:
        normalized = self._normalize_text(text)
        sections = [(section_title, normalized)] if section_title else self._split_sections(normalized)
        chunks: list[ChunkDraft] = []
        for current_title, section_text in sections:
            for piece in self._sliding_window(section_text, self.settings.chunk_size, self.settings.chunk_overlap):
                if len(piece.strip()) < 20:
                    continue
                metadata = {
                    "doc_title": doc_title,
                    "section_title": current_title or "",
                    "page_no": page_no or 0,
                    "content_type": "text",
                }
                metadata.update(extra_metadata)
                metadata["section_title"] = current_title or metadata.get("section_title", "")
                chunks.append(
                    ChunkDraft(
                        content=piece.strip(),
                        page_no=page_no,
                        section_title=current_title,
                        content_type="text",
                        metadata=metadata,
                    )
                )
        return chunks

    def _chunks_from_tables(self, tables: list[Any], doc_title: str, page_no: int | None) -> list[ChunkDraft]:
        chunks: list[ChunkDraft] = []
        for index, table in enumerate(tables):
            rendered = self._render_table(table)
            if len(rendered.strip()) < 10:
                continue
            section_title = f"table_{index + 1}"
            chunks.append(
                ChunkDraft(
                    content=f"[TABLE]\n{rendered}",
                    page_no=page_no,
                    section_title=section_title,
                    content_type="table",
                    metadata={
                        "doc_title": doc_title,
                        "section_title": section_title,
                        "page_no": page_no or 0,
                        "content_type": "table",
                    },
                )
            )
        return chunks

    @staticmethod
    def _render_table(table: Any) -> str:
        if isinstance(table, list) and table and isinstance(table[0], list):
            return "\n".join(", ".join(str(cell) for cell in row) for row in table)
        if isinstance(table, list) and table and isinstance(table[0], dict):
            keys = list(table[0].keys())
            lines = [", ".join(keys)]
            lines.extend(", ".join(str(row.get(k, "")) for k in keys) for row in table)
            return "\n".join(lines)
        return str(table) if table else ""

    @staticmethod
    def _normalize_text(text: str) -> str:
        text = text.replace("\r\n", "\n").replace("\r", "\n")
        text = re.sub(r"\n{3,}", "\n\n", text)
        return text.strip()

    @staticmethod
    def _split_sections(text: str) -> list[tuple[str | None, str]]:
        if not text:
            return []
        lines = text.splitlines()
        sections: list[tuple[str | None, list[str]]] = []
        current_title: str | None = None
        current_lines: list[str] = []

        heading_pattern = re.compile(r"^(#{1,6}\s+.+|第[一二三四五六七八九十0-9]+[章节条].+|[0-9]+[.、]\s*.+)$")
        for line in lines:
            stripped = line.strip()
            is_heading = bool(stripped and len(stripped) <= 80 and heading_pattern.match(stripped))
            if is_heading:
                if current_lines:
                    sections.append((current_title, current_lines))
                current_title = stripped.lstrip("#").strip()
                current_lines = [stripped]
            else:
                current_lines.append(line)
        if current_lines:
            sections.append((current_title, current_lines))

        return [(title, "\n".join(content).strip()) for title, content in sections if "\n".join(content).strip()]

    @staticmethod
    def _sliding_window(text: str, size: int, overlap: int) -> list[str]:
        if len(text) <= size:
            return [text]
        chunks = []
        start = 0
        while start < len(text):
            end = min(start + size, len(text))
            chunk = text[start:end]
            boundary = max(chunk.rfind("。"), chunk.rfind("\n"), chunk.rfind("."))
            if boundary > size * 0.6 and end < len(text):
                end = start + boundary + 1
                chunk = text[start:end]
            chunks.append(chunk)
            if end >= len(text):
                break
            start = max(end - overlap, start + 1)
        return chunks
