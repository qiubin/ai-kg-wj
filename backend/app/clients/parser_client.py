import asyncio
import json
import logging
import threading
import time
from pathlib import Path
from typing import Any

import httpx
from app.core.config import Settings
from app.parsing.base import ParseBlock
from app.parsing.diagnostics import annotate_parse_issues, attach_source_evidence
from app.parsing.quality import assess_quality, explain_low_quality
from app.parsing.router import ParseRouter
from app.parsing.worker import get_subprocess_parse_runner

logger = logging.getLogger("zoe-cdss")


def _bounded_gate(limit: int) -> threading.BoundedSemaphore:
    return threading.BoundedSemaphore(max(1, limit))


# 回归：闸门曾是实例属性，多实例（每个请求各建 ParserClient/DocumentService）
# 时信号量互不相通，解析并发限制失效。改为模块级单例：首次创建按 settings
# 初始化，进程内所有 ParserClient 共享同一对 heavy/light 信号量。
_GATE_SINGLETONS: dict[str, threading.BoundedSemaphore] = {}
_GATE_INIT_LOCK = threading.Lock()


def _shared_gate(name: str, limit: int) -> threading.BoundedSemaphore:
    with _GATE_INIT_LOCK:
        gate = _GATE_SINGLETONS.get(name)
        if gate is None:
            gate = _bounded_gate(limit)
            _GATE_SINGLETONS[name] = gate
        return gate


class ParserClient:
    """Document parser adapter with a normalized parse artifact contract.

    Local parsing goes through the structural engine router (fitz fast path /
    docling / python-docx / text with quality gates and content-hash cache);
    a configured cloud parser stays available as an explicit alternative.

    Concurrency is tiered: light engines (PyMuPDF text layer, python-docx,
    plain text) share one high-limit gate so cheap parses never queue behind
    a running Docling conversion; Docling keeps its own strict gate because
    its layout/OCR models dominate RAM.
    """

    CONTRACT_VERSION = "zoe-cdss-knowledge-v1"

    def __init__(self, settings: Settings):
        self.settings = settings
        self.light_gate = _shared_gate("light", settings.parser_light_max_concurrency)
        self.heavy_gate = _shared_gate("heavy", settings.parser_max_concurrency)
        self.router = ParseRouter(
            settings, light_gate=self.light_gate, heavy_gate=self.heavy_gate
        )

    async def parse(
        self,
        file_path: Path,
        mime_type: str | None = None,
        *,
        force_reparse: bool = False,
        parse_mode: str = "auto",
    ) -> dict[str, Any]:
        if self.settings.parser_api_url:
            if parse_mode in {"docling", "force_ocr"}:
                logger.info(
                    "explicit local parse_mode=%s overrides cloud parser for file=%s",
                    parse_mode, file_path.name,
                )
                return await self._parse_local(
                    file_path, mime_type, force_reparse=force_reparse, parse_mode=parse_mode
                )
            return await self._parse_with_cloud(
                file_path, mime_type, force_reparse=force_reparse, parse_mode=parse_mode
            )
        return await self._parse_local(
            file_path, mime_type, force_reparse=force_reparse, parse_mode=parse_mode
        )

    async def _parse_with_cloud(
        self,
        file_path: Path,
        mime_type: str | None,
        *,
        force_reparse: bool = False,
        parse_mode: str = "auto",
    ) -> dict[str, Any]:
        if parse_mode and parse_mode != "auto":
            logger.warning(
                "cloud parser received non-auto parse_mode=%s for file=%s",
                parse_mode, file_path.name,
            )
        # 云端解析同样走内容哈希缓存与质量门禁，避免重复付费或接收乱码/空结果。
        cloud_profile = f"cloud|{self.CONTRACT_VERSION}|{self.settings.parser_api_url}"
        if parse_mode and parse_mode != "auto":
            cloud_profile += f"|mode={parse_mode}"
        if file_path.suffix.lower() == ".pdf":
            from app.parsing.router import pdf_code_version
            cloud_profile += f"|pdf_code={pdf_code_version()}|ocr={self.settings.parser_ocr_enabled}"
        elif file_path.suffix.lower() == ".docx":
            from app.parsing.router import docx_code_version
            cloud_profile += f"|docx_code={docx_code_version()}"
        cache_key = self.router.cache.cache_key(file_path, cloud_profile)
        if not force_reparse:
            cached = self.router.cache.get(cache_key)
            if cached is not None:
                return cached

        headers = {}
        if self.settings.parser_api_key:
            headers["Authorization"] = f"Bearer {self.settings.parser_api_key}"

        with file_path.open("rb") as f:
            files = {"file": (file_path.name, f, mime_type or "application/octet-stream")}
            form_data = {"parse_mode": parse_mode} if parse_mode and parse_mode != "auto" else None
            async with httpx.AsyncClient(timeout=self.settings.parser_timeout_seconds) as client:
                post_kwargs: dict[str, Any] = {"headers": headers, "files": files}
                if form_data:
                    post_kwargs["data"] = form_data
                response = await client.post(self.settings.parser_api_url, **post_kwargs)
                response.raise_for_status()
                data = response.json()

        normalized = self._normalize_response(data, file_path)
        blocks = [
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
            for idx, b in enumerate(normalized.get("blocks") or [], start=1)
        ]
        quality = assess_quality(
            blocks,
            source_page_count=len(normalized.get("pages") or []) or None,
        )
        normalized["quality"] = quality
        low_reasons = explain_low_quality(quality, self.settings.parser_quality_threshold)
        if low_reasons:
            raise RuntimeError(f"云端文档解析质量不达标：{'；'.join(low_reasons)}")

        def attach_evidence() -> None:
            with self.heavy_gate:
                attach_source_evidence(normalized, file_path, image_ocr=self.settings.parser_ocr_enabled)

        await asyncio.to_thread(attach_evidence)
        annotate_parse_issues(normalized)
        self.router.cache.put(cache_key, normalized)
        return normalized

    async def _parse_local(
        self,
        file_path: Path,
        mime_type: str | None,
        *,
        force_reparse: bool = False,
        parse_mode: str = "auto",
    ) -> dict[str, Any]:
        """Run the structural engine router (subprocess-isolated for PDFs).

        When `parser_subprocess_enabled` is True, PDF files run inside a
        persistent recyclable worker subprocess so timeouts hard-kill hung
        native threads (MuPDF/ONNX/Docling) and reclaim RAM. Cache hits are
        served directly in-process without IPC overhead.
        """

        outer = float(self.settings.parser_local_timeout_seconds)
        deadline = time.monotonic() + max(0.05, outer - min(2.0, outer * 0.2))
        cancelled = threading.Event()

        def run() -> dict[str, Any]:
            if (
                self.settings.parser_subprocess_enabled
                and file_path.suffix.lower() == ".pdf"
            ):
                # Fast in-process cache hit avoids any IPC overhead (skipped on force_reparse).
                if not force_reparse:
                    cache_key = self.router.cache.cache_key(
                        file_path, self.router._cache_profile(file_path, parse_mode=parse_mode)
                    )
                    cached = self.router.cache.get(cache_key)
                    if cached is not None:
                        return cached
                runner = get_subprocess_parse_runner(
                    max_tasks=self.settings.parser_worker_max_tasks,
                    concurrency=self.settings.parser_max_concurrency,
                )
                acquired = False
                try:
                    while not cancelled.is_set() and time.monotonic() < deadline:
                        acquired = self.heavy_gate.acquire(timeout=min(0.1, max(0.0, deadline - time.monotonic())))
                        if acquired:
                            break
                    if not acquired or cancelled.is_set() or time.monotonic() >= deadline:
                        raise TimeoutError("解析排队超时，任务未提交到子进程")
                    return runner.parse(
                        self.settings,
                        file_path,
                        mime_type=mime_type,
                        timeout_seconds=max(0.001, deadline - time.monotonic()),
                        deadline=deadline,
                        cancelled=cancelled,
                        force_reparse=force_reparse,
                        parse_mode=parse_mode,
                    )
                finally:
                    if acquired:
                        self.heavy_gate.release()
            return self.router.parse(
                file_path,
                mime_type,
                force_reparse=force_reparse,
                parse_mode=parse_mode,
            )

        try:
            return await asyncio.to_thread(run)
        finally:
            cancelled.set()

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
