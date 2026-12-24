import asyncio
import json
import logging
import threading
import time
import uuid
from pathlib import Path
from typing import Any

from app.clients.llm_client import LLMClient
from app.clients.parser_client import ParserClient, save_parsed_json
from app.core.config import Settings
from app.db.database import Database, utc_now
from app.services.chunk_service import CHUNKER_VERSION, ChunkService, ChunkDraft
from app.services.fts_search_service import FtsSearchService
from app.services.structure_service import StructureService
from app.services.table_recovery_service import TableRecoveryService
from app.services.sys_config_service import SysConfigService
from app.parsing.diagnostics import update_extraction_gate

logger = logging.getLogger("zoe-cdss")

# 回归：上传缺少扩展名白名单，任意文件（含无后缀 unknown）都会落盘并进入解析
# 管线。白名单大小写不敏感；名单之外（含空文件名/无后缀）在落盘前直接拒绝。
ALLOWED_UPLOAD_SUFFIXES = frozenset({".txt", ".md", ".csv", ".json", ".pdf", ".docx"})

# 回归救援只应在进程启动后执行一次；每个请求都会新建 DocumentService，
# 若每次都跑会把正在后台解析中的文档误标为 failed。
_RESCUE_LOCK = threading.Lock()
_RESCUE_DONE = False


class DocumentService:
    def __init__(self, db: Database, settings: Settings):
        global _RESCUE_DONE
        self.db = db
        self.settings = settings
        # 回归：进程重启后 status='parsing' 的文档永久滞留（无人再写终态）。
        # 与 TaskService._rescue_stale_jobs 同模式：启动时一次性置为 failed。
        with _RESCUE_LOCK:
            if not _RESCUE_DONE:
                with db.connect() as conn:
                    conn.execute(
                        "UPDATE documents SET status = 'failed', error = ?, updated_at = ? WHERE status = 'parsing'",
                        ("服务重启，解析中断，请重试", utc_now()),
                    )
                _RESCUE_DONE = True
        self.parser = ParserClient(settings)
        self.chunker = ChunkService(settings)
        # Enhancement-only LLM usage (heading structure review); the
        # extraction main path stays on the primary model.
        llm = LLMClient(settings, SysConfigService(db))
        self.structure = StructureService(settings, llm)
        self.table_recovery = TableRecoveryService(settings, llm)

    def create_document(self, filename: str, mime_type: str | None, file_obj) -> dict[str, Any]:
        safe_name = Path(filename).name
        # 回归：扩展名白名单校验（大小写不敏感），拒绝在落盘前完成。
        if Path(safe_name).suffix.lower() not in ALLOWED_UPLOAD_SUFFIXES:
            raise ValueError(
                f"不支持的文件类型：仅允许 {'/'.join(sorted(ALLOWED_UPLOAD_SUFFIXES))}"
            )
        doc_id = f"doc_{uuid.uuid4().hex[:12]}"
        suffix = Path(safe_name).suffix
        stored_name = f"{doc_id}{suffix}"
        file_path = self.settings.upload_dir / stored_name
        try:
            self._copy_upload(file_obj, file_path)
            self._validate_pdf_page_limit(file_path)
        except Exception:
            file_path.unlink(missing_ok=True)
            raise
        now = utc_now()
        with self.db.connect() as conn:
            conn.execute(
                "INSERT INTO documents(id, filename, title, mime_type, status, file_path, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (doc_id, safe_name, Path(safe_name).stem, mime_type, "uploaded", str(file_path), now, now),
            )
        return self.get_document(doc_id)

    def _copy_upload(self, file_obj, file_path: Path) -> None:
        max_bytes = max(1, self.settings.parser_max_upload_bytes)
        total = 0
        with file_path.open("wb") as out:
            while True:
                chunk = file_obj.read(1 << 20)
                if not chunk:
                    break
                total += len(chunk)
                if total > max_bytes:
                    raise ValueError(
                        f"文件超过上传限制：{max_bytes // (1024 * 1024)} MB"
                    )
                out.write(chunk)

    def _validate_pdf_page_limit(self, file_path: Path) -> None:
        if file_path.suffix.lower() != ".pdf":
            return
        try:
            import fitz
        except ImportError:
            return
        try:
            with fitz.open(str(file_path)) as document:
                page_count = int(document.page_count)
        except Exception as exc:
            raise ValueError(f"无法读取 PDF 页数：{exc}") from exc
        if page_count > self.settings.parser_max_pdf_pages:
            raise ValueError(
                f"PDF 页数 {page_count} 超过限制 {self.settings.parser_max_pdf_pages}"
            )

    @staticmethod
    def _resolve_path(raw: str | None) -> Path:
        """Normalize a stored file path: backslashes (Windows legacy) + relative -> absolute."""
        if not raw:
            return Path("")
        path = Path(str(raw).replace("\\", "/"))
        if not path.is_absolute():
            path = Path(__file__).resolve().parent.parent.parent / path
        return path

    def _attach_quality_fields(self, doc: dict[str, Any], quality: dict[str, Any]) -> None:
        if not isinstance(quality, dict) or not quality:
            return
        update_extraction_gate(quality)
        dropped = quality.get("dropped_pages") or []
        if dropped:
            doc["dropped_pages"] = dropped
        page_count = quality.get("source_page_count") or quality.get("page_count")
        if page_count is not None:
            doc["source_page_count"] = page_count
        doc["parse_quality"] = quality

    def _attach_excluded_pages(self, docs):
        # Older snapshots marked partial extraction but only listed parser errors.
        # Compute affected pages in one indexed query, without re-parsing or editing the files.
        scopes = {}
        for doc in docs:
            quality = doc.get("parse_quality") or {}
            scope = quality.get("extraction_scope") or {}
            if scope.get("excluded_chunks"):
                quality["needs_review"] = True
                scopes[doc["id"]] = scope
        if not scopes:
            return
        pages = {doc: set(scope.get("affected_pages") or []) for doc, scope in scopes.items()}
        with self.db.connect() as conn:
            for doc, page in conn.execute(
                "SELECT DISTINCT doc_id,page_no FROM chunks WHERE doc_id IN (SELECT value FROM json_each(?)) "
                "AND page_no IS NOT NULL AND CASE WHEN json_valid(metadata_json) "
                "THEN json_extract(metadata_json,'$.extraction_eligible')=0 ELSE 0 END",
                (self.db.json_dumps(list(scopes)),),
            ):
                pages[doc].add(page)
        for doc, scope in scopes.items():
            scope["affected_pages"] = sorted(pages[doc])

    def list_documents(self) -> list[dict[str, Any]]:
        with self.db.connect() as conn:
            rows = conn.execute(
                """
                SELECT d.*, COUNT(c.id) AS chunk_count
                FROM documents d
                LEFT JOIN chunks c ON c.doc_id = d.id
                GROUP BY d.id
                ORDER BY d.created_at DESC
                """
            ).fetchall()
        docs = [dict(row) for row in rows]
        legacy_doc_ids: list[str] = []
        for d in docs:
            raw_q = d.pop("parse_quality_json", None)
            if raw_q:
                quality = self.db.json_loads(raw_q, {}) or {}
                self._attach_quality_fields(d, quality)
            else:
                legacy_doc_ids.append(d["id"])
        # 兼容升级前解析的历史文档（parse_quality 仅存于首个 chunk）。
        if legacy_doc_ids:
            try:
                placeholders = ",".join("?" * len(legacy_doc_ids))
                with self.db.connect() as conn2:
                    meta_rows = conn2.execute(
                        "SELECT doc_id, metadata_json FROM chunks c "
                        f"WHERE doc_id IN ({placeholders}) "
                        "AND chunk_index = (SELECT MIN(chunk_index) FROM chunks WHERE doc_id = c.doc_id)",
                        legacy_doc_ids,
                    ).fetchall()
                by_doc = {r["doc_id"]: r["metadata_json"] for r in meta_rows}
                for d in docs:
                    if d["id"] not in by_doc:
                        continue
                    quality = (self.db.json_loads(by_doc.get(d["id"]) or "{}", {}) or {}).get("parse_quality") or {}
                    self._attach_quality_fields(d, quality)
            except Exception:  # 元数据缺失不影响列表
                pass
        self._attach_excluded_pages(docs)
        return docs

    def get_document(self, doc_id: str) -> dict[str, Any]:
        with self.db.connect() as conn:
            row = conn.execute(
                """
                SELECT d.*, COUNT(c.id) AS chunk_count
                FROM documents d
                LEFT JOIN chunks c ON c.doc_id = d.id
                WHERE d.id = ?
                GROUP BY d.id
                """,
                (doc_id,),
            ).fetchone()
        if not row:
            raise KeyError(f"Document not found: {doc_id}")
        item = dict(row)
        raw_q = item.pop("parse_quality_json", None)
        if raw_q:
            quality = self.db.json_loads(raw_q, {}) or {}
            self._attach_quality_fields(item, quality)
        else:
            # 兼容升级前解析的历史文档。
            try:
                with self.db.connect() as conn:
                    meta_row = conn.execute(
                        "SELECT metadata_json FROM chunks WHERE doc_id = ? ORDER BY chunk_index LIMIT 1",
                        (doc_id,),
                    ).fetchone()
                if meta_row and meta_row["metadata_json"]:
                    quality = (self.db.json_loads(meta_row["metadata_json"], {}) or {}).get("parse_quality") or {}
                    self._attach_quality_fields(item, quality)
            except Exception:  # 元数据缺失不应影响文档读取
                pass
        self._attach_excluded_pages([item])
        return item

    def get_chunks(self, doc_id: str) -> list[dict[str, Any]]:
        with self.db.connect() as conn:
            rows = conn.execute("SELECT * FROM chunks WHERE doc_id = ? ORDER BY chunk_index", (doc_id,)).fetchall()
        chunks = []
        for row in rows:
            item = dict(row)
            item["metadata"] = self.db.json_loads(item.pop("metadata_json"), {})
            chunks.append(item)
        return chunks

    def list_all_chunks(self, skip: int = 0, limit: int = 50, keyword: str | None = None) -> tuple[list[dict[str, Any]], int]:
        with self.db.connect() as conn:
            if keyword:
                like_term = f"%{keyword}%"
                total = conn.execute("SELECT COUNT(*) FROM chunks WHERE content LIKE ?", (like_term,)).fetchone()[0]
                rows = conn.execute(
                    "SELECT * FROM chunks WHERE content LIKE ? ORDER BY created_at DESC LIMIT ? OFFSET ?",
                    (like_term, limit, skip)
                ).fetchall()
            else:
                total = conn.execute("SELECT COUNT(*) FROM chunks").fetchone()[0]
                rows = conn.execute(
                    "SELECT * FROM chunks ORDER BY created_at DESC LIMIT ? OFFSET ?",
                    (limit, skip)
                ).fetchall()
        chunks = []
        for row in rows:
            item = dict(row)
            item["metadata"] = self.db.json_loads(item.pop("metadata_json"), {})
            chunks.append(item)
        return chunks, total

    async def parse_document(
        self,
        doc_id: str,
        *,
        force_reparse: bool = False,
        parse_mode: str = "auto",
    ) -> dict[str, Any]:
        doc = self.get_document(doc_id)
        self._update_doc_status(doc_id, "parsing")
        started = time.perf_counter()
        try:
            file_path = self._resolve_path(doc["file_path"])
            # Outer timeout guard: a stuck engine must fail the task with a
            # readable error instead of hanging the job forever (docling has
            # its own document_timeout; this protects the whole chain).
            parse_started = time.perf_counter()
            parsed = await asyncio.wait_for(
                self.parser.parse(
                    file_path,
                    doc.get("mime_type"),
                    force_reparse=force_reparse,
                    parse_mode=parse_mode,
                ),
                timeout=self.settings.parser_local_timeout_seconds,
            )
            parse_elapsed = time.perf_counter() - parse_started
            await self.table_recovery.recover(parsed)
            quality = parsed.get("quality") or {}
            logger.info(
                "parse done doc=%s engine=%s elapsed=%.1fs quality=%s",
                doc_id, (parsed.get("metadata") or {}).get("parser"),
                parse_elapsed, quality,
            )
            parsed_path = self.settings.parsed_dir / f"{doc_id}.json"

            # Optional LLM heading review (light model). Failures keep the
            # deterministic chunking — an enhancement must never fail a parse.
            structure_started = time.perf_counter()
            confirmed_headings: dict[str, str] | None = None
            try:
                confirmed_headings = await self.structure.confirm_headings(parsed)
            except Exception as exc:
                logger.warning("structure review skipped doc=%s: %s", doc_id, exc)
            structure_elapsed = time.perf_counter() - structure_started

            # Chunking is CPU-bound and store_chunks does synchronous sqlite
            # writes (plus the FTS reindex) — both measured 0.8s/1.9s on a
            # 98-page doc. Running them on the event loop stalls every other
            # request for that long (observed API latencies spiking 5ms→1006ms
            # while extraction runs); to_thread keeps the parse wall time the
            # same but the loop responsive.
            chunk_started = time.perf_counter()
            drafts = await asyncio.to_thread(
                self.chunker.build_chunks,
                parsed, doc_title=doc["title"], confirmed_headings=confirmed_headings,
            )
            chunk_elapsed = time.perf_counter() - chunk_started
            if not drafts:
                raise ValueError("文档解析后没有可用切片，请检查正文是否为空或全部被识别为噪声")

            # Re-read quality after build_chunks (set_chunk_extraction_scope updates it).
            quality = parsed.get("quality") or {}
            await asyncio.to_thread(save_parsed_json, parsed_path, parsed)
            db_started = time.perf_counter()
            chunk_count = await asyncio.to_thread(
                self.store_chunks, doc_id, doc["title"], drafts, quality
            )
            db_elapsed = time.perf_counter() - db_started
            with self.db.connect() as conn:
                conn.execute(
                    "UPDATE documents SET status = ?, parsed_path = ?, parse_quality_json = ?, error = NULL, updated_at = ? WHERE id = ?",
                    ("parsed", str(parsed_path), self.db.json_dumps(quality) if quality else None, utc_now(), doc_id),
                )
            logger.info(
                "parse pipeline doc=%s total=%.1fs parse=%.1fs structure=%.1fs "
                "chunk=%.1fs db=%.1fs chunks=%d confirmed_headings=%s",
                doc_id, time.perf_counter() - started, parse_elapsed,
                structure_elapsed, chunk_elapsed, db_elapsed, chunk_count,
                len(confirmed_headings) if confirmed_headings else "off",
            )
            return {"doc_id": doc_id, "status": "parsed", "chunk_count": chunk_count}
        except asyncio.TimeoutError:
            msg = (
                f"文档解析超时（超过 {self.settings.parser_local_timeout_seconds} 秒），"
                "文件可能过大或损坏，请检查后重试"
            )
            self._update_doc_status(doc_id, "failed", msg)
            raise RuntimeError(msg) from None
        except Exception as exc:
            self._update_doc_status(doc_id, "failed", str(exc))
            raise

    def store_chunks(
        self,
        doc_id: str,
        doc_title: str,
        drafts: list[ChunkDraft],
        quality: dict[str, Any] | None = None,
    ) -> int:
        """Replace a document's chunks with `drafts` in one batched write."""
        now = utc_now()
        rows: list[tuple[Any, ...]] = []
        for index, draft in enumerate(drafts):
            chunk_id = f"chunk_{uuid.uuid4().hex[:16]}"
            metadata = {
                **draft.metadata,
                "doc_id": doc_id,
                "doc_title": doc_title,
                "chunk_id": chunk_id,
                "page_no": draft.page_no or 0,
                "section_title": draft.section_title or "",
            }
            if index == 0 and quality:
                # Attach parse quality once (first chunk) so consumers can
                # inspect how well the document was parsed.
                metadata["parse_quality"] = quality
            rows.append(
                (
                    chunk_id, doc_id, doc_title, draft.content,
                    draft.page_no, draft.section_title, index,
                    self.db.json_dumps(metadata), now,
                )
            )
        with self.db.connect() as conn:
            conn.execute("DELETE FROM chunks WHERE doc_id = ?", (doc_id,))
            conn.executemany(
                """
                INSERT INTO chunks(id, doc_id, doc_title, content, page_no, section_title, chunk_index, metadata_json, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                rows,
            )
        FtsSearchService(self.db).index_document(doc_id)
        return len(rows)

    def search_chunks(
        self,
        query: str,
        limit: int = 20,
        offset: int = 0,
        doc_id: str | None = None,
    ) -> tuple[list[dict[str, Any]], int]:
        """Cross-document FTS5 search over parsed chunks."""
        return FtsSearchService(self.db).search(
            query, limit=limit, offset=offset, doc_id=doc_id
        )

    def needs_parse(self, doc: dict[str, Any]) -> bool:
        """True when chunks are missing or were built by an older chunker."""
        if int(doc.get("chunk_count") or 0) == 0:
            return True
        with self.db.connect() as conn:
            row = conn.execute(
                "SELECT metadata_json FROM chunks WHERE doc_id = ? ORDER BY chunk_index LIMIT 1",
                (doc["id"],),
            ).fetchone()
        if not row:
            return True
        meta = self.db.json_loads(row["metadata_json"], {})
        try:
            return int(meta.get("chunker_version") or 1) < CHUNKER_VERSION
        except (TypeError, ValueError):
            return True

    def delete_document(self, doc_id: str) -> None:
        doc = self.get_document(doc_id)
        FtsSearchService(self.db).remove_document(doc_id)
        with self.db.connect() as conn:
            conn.execute("DELETE FROM chunks WHERE doc_id = ?", (doc_id,))
            conn.execute("DELETE FROM documents WHERE id = ?", (doc_id,))
        for path_key in ["file_path", "parsed_path"]:
            if doc.get(path_key):
                path = self._resolve_path(doc[path_key])
                if path.exists():
                    path.unlink()

    def _update_doc_status(self, doc_id: str, status: str, error: str | None = None) -> None:
        with self.db.connect() as conn:
            conn.execute("UPDATE documents SET status = ?, error = ?, updated_at = ? WHERE id = ?", (status, error, utc_now(), doc_id))
