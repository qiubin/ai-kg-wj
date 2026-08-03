import json
from pathlib import Path
from typing import Any

import httpx
from app.core.config import Settings


class ParserClient:
    """Document parser adapter with a normalized parse artifact contract."""

    CONTRACT_VERSION = "zoe-cdss-knowledge-v1"

    def __init__(self, settings: Settings):
        self.settings = settings
        self._markitdown = None

    async def parse(self, file_path: Path, mime_type: str | None = None) -> dict[str, Any]:
        if self.settings.parser_api_url:
            return await self._parse_with_cloud(file_path, mime_type)
        return await self._parse_local(file_path)

    async def _parse_with_cloud(self, file_path: Path, mime_type: str | None) -> dict[str, Any]:
        headers = {}
        if self.settings.parser_api_key:
            headers["Authorization"] = f"Bearer {self.settings.parser_api_key}"

        with file_path.open("rb") as f:
            files = {"file": (file_path.name, f, mime_type or "application/octet-stream")}
            async with httpx.AsyncClient(timeout=self.settings.parser_timeout_seconds) as client:
                response = await client.post(self.settings.parser_api_url, headers=headers, files=files)
                response.raise_for_status()
                data = response.json()

        return self._normalize_response(data, file_path)

    async def _parse_local(self, file_path: Path) -> dict[str, Any]:
        suffix = file_path.suffix.lower()
        if suffix in {".txt", ".md", ".markdown"}:
            text = file_path.read_text(encoding="utf-8", errors="ignore")
            return self._normalize_response(
                {
                    "title": file_path.stem,
                    "markdown": text,
                    "text": text,
                    "pages": [{"page_no": 1, "text": text, "tables": []}],
                    "metadata": {"file_name": file_path.name, "parser": "raw-text"},
                },
                file_path,
            )

        md = self._get_markitdown()
        if md is None:
            raise ImportError("markitdown is not installed. Run: pip install markitdown[all]")

        try:
            result = md.convert(str(file_path))
            text = result.text_content
            return self._normalize_response(
                {
                    "title": file_path.stem,
                    "markdown": text,
                    "text": text,
                    "pages": [{"page_no": 1, "text": text, "tables": []}],
                    "metadata": {"file_name": file_path.name, "parser": "markitdown"},
                },
                file_path,
            )
        except Exception as exc:
            raise RuntimeError(
                f"MarkItDown parse failed: {exc}. Configure a cloud parser for stronger PDF/Word parsing."
            ) from exc

    def _get_markitdown(self):
        if self._markitdown is not None:
            return self._markitdown
        try:
            from markitdown import MarkItDown

            self._markitdown = MarkItDown()
            return self._markitdown
        except ImportError:
            return None

    def _normalize_response(self, data: dict[str, Any], file_path: Path) -> dict[str, Any]:
        markdown = data.get("markdown")
        text = data.get("text")
        pages = self._normalize_pages(data.get("pages"), text or markdown or "")

        if pages and not text and not markdown:
            text = "\n\n".join(str(page.get("text") or "") for page in pages)

        metadata = dict(data.get("metadata") or {})
        metadata.setdefault("file_name", file_path.name)
        metadata["parser_contract_version"] = self.CONTRACT_VERSION

        blocks = data.get("blocks") or self._build_blocks(pages)
        blocks = self._normalize_blocks(blocks)
        plain_text = text or markdown or ""
        table_count = sum(1 for block in blocks if block.get("type") == "table")
        text_block_count = sum(1 for block in blocks if block.get("type") == "text")

        return {
            "title": data.get("title") or file_path.stem,
            "markdown": markdown or plain_text,
            "text": text or markdown or "",
            "pages": pages,
            "blocks": blocks,
            "quality": {
                "page_count": len(pages),
                "block_count": len(blocks),
                "text_block_count": text_block_count,
                "table_count": table_count,
                "char_count": len(plain_text),
                "has_text": bool(plain_text.strip()),
                "has_tables": table_count > 0,
            },
            "metadata": metadata,
        }

    @staticmethod
    def _normalize_pages(pages: Any, fallback_text: str) -> list[dict[str, Any]]:
        if not isinstance(pages, list) or not pages:
            return [{"page_no": 1, "text": fallback_text, "tables": []}]
        normalized = []
        for index, page in enumerate(pages, start=1):
            if not isinstance(page, dict):
                normalized.append({"page_no": index, "text": str(page), "tables": []})
                continue
            normalized.append(
                {
                    "page_no": page.get("page_no") or page.get("page") or index,
                    "text": page.get("text") or "",
                    "tables": page.get("tables") or [],
                    "section_title": page.get("section_title") or "",
                }
            )
        return normalized

    @staticmethod
    def _build_blocks(pages: list[dict[str, Any]]) -> list[dict[str, Any]]:
        blocks: list[dict[str, Any]] = []
        for page in pages:
            page_no = page.get("page_no") or 1
            section_title = page.get("section_title") or ""
            text = str(page.get("text") or "").strip()
            if text:
                blocks.append(
                    {
                        "type": "text",
                        "page_no": page_no,
                        "section_title": section_title,
                        "text": text,
                    }
                )
            for index, table in enumerate(page.get("tables") or [], start=1):
                blocks.append(
                    {
                        "type": "table",
                        "page_no": page_no,
                        "section_title": section_title or f"table_{index}",
                        "table": table,
                    }
                )
        return blocks

    @staticmethod
    def _normalize_blocks(blocks: Any) -> list[dict[str, Any]]:
        if not isinstance(blocks, list):
            return []
        normalized = []
        for index, block in enumerate(blocks, start=1):
            if not isinstance(block, dict):
                continue
            block_type = str(block.get("type") or "text").lower()
            normalized.append(
                {
                    "id": block.get("id") or f"block_{index}",
                    "type": block_type,
                    "page_no": block.get("page_no") or block.get("page") or 1,
                    "section_title": block.get("section_title") or "",
                    "text": block.get("text") or "",
                    "table": block.get("table") if block_type == "table" else None,
                    "metadata": block.get("metadata") or {},
                }
            )
        return normalized


def save_parsed_json(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
