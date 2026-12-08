"""Plain text / markdown engine: read the file directly, one block per page."""

from __future__ import annotations

from pathlib import Path

from app.parsing.base import BLOCK_TEXT, ParseBlock, ParseEngine, ParseResult


class TextEngine(ParseEngine):
    name = "raw-text"

    SUPPORTED_SUFFIXES = {".txt", ".md", ".markdown", ".log", ".csv", ".json"}

    def parse(self) -> ParseResult:
        # 回归：原实现 errors='replace' 使 GBK 回退分支成为死代码（utf-8 永不抛
        # UnicodeDecodeError，乱码被静默替换）。改为 strict 解码链：utf-8 → gbk
        # → 最终 replace 兜底，保证换错编码时能真正走 GBK 路径。
        try:
            text = self.file_path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            try:
                text = self.file_path.read_text(encoding="gbk")
            except UnicodeDecodeError:
                text = self.file_path.read_text(encoding="utf-8", errors="replace")
        text = text.strip()
        if not text:
            raise self._fail("empty text content")

        block = ParseBlock(
            type=BLOCK_TEXT,
            text=text,
            page_no=1,
            section_title="",
            level=0,
            order=1,
        )
        title = self.file_path.stem
        return ParseResult(
            title=title,
            blocks=[block],
            file_name=self.file_path.name,
            parser_name=self.name,
            markdown=text,
            text=text,
            pages=[{"page_no": 1, "text": text, "tables": []}],
            metadata={"file_name": self.file_path.name, "parser": self.name},
        )
