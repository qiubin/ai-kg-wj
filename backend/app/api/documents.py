import asyncio
import logging

from fastapi import APIRouter, Depends, File, HTTPException, UploadFile
from fastapi.responses import FileResponse
from starlette.concurrency import run_in_threadpool
from app.api.deps import get_document_service
from app.api.knowledge import get_knowledge_center_service
from app.core.config import get_settings
from app.db.database import get_db
from app.schemas.document import ChunkOut, DocumentOut, ParseResult, ChunkListOut, ChunkSearchOut
from app.services.document_service import DocumentService
from app.services.knowledge_center_service import KnowledgeCenterService

logger = logging.getLogger("zoe-cdss")

router = APIRouter(prefix="/documents", tags=["documents"])

# In-flight parse tasks keyed by doc_id (upload triggers parse+chunk in the
# background; extraction stays a separate, user-triggered step).
_parse_tasks: dict[str, asyncio.Task] = {}


ALLOWED_PARSE_MODES = frozenset({"auto", "docling", "force_ocr"})


def _start_background_parse(
    doc_id: str,
    *,
    force_reparse: bool = False,
    parse_mode: str = "auto",
) -> None:
    """Parse + chunk a freshly uploaded document in the background."""
    if doc_id in _parse_tasks and not _parse_tasks[doc_id].done():
        return

    async def run() -> None:
        service = DocumentService(get_db(), get_settings())
        status, message = "parsed", ""
        try:
            result = await service.parse_document(
                doc_id, force_reparse=force_reparse, parse_mode=parse_mode
            )
            message = f"解析完成，共 {result.get('chunk_count', 0)} 个切片"
        except Exception as exc:
            logger.warning("background parse failed doc=%s: %s", doc_id, exc)
            status, message = "failed", str(exc)
        finally:
            _parse_tasks.pop(doc_id, None)
        # 解析状态变化通过 WebSocket 广播，前端监听后自动刷新列表状态
        from app.core.notifier import notifier
        await notifier.broadcast({
            "type": "doc_status",
            "doc_id": doc_id,
            "status": status,
            "message": message,
        })

    _parse_tasks[doc_id] = asyncio.create_task(run())


@router.get("/chunks", response_model=ChunkListOut)
def get_all_chunks(page: int = 1, page_size: int = 20, keyword: str | None = None, service: DocumentService = Depends(get_document_service)):
    skip = (page - 1) * page_size
    chunks, total = service.list_all_chunks(skip=skip, limit=page_size, keyword=keyword)
    return {"total": total, "items": chunks}


@router.get("/search", response_model=ChunkSearchOut)
def search_chunks(
    q: str,
    page: int = 1,
    page_size: int = 20,
    doc_id: str | None = None,
    service: DocumentService = Depends(get_document_service),
):
    """Cross-document keyword search backed by the persistent FTS5 index."""
    if not q.strip():
        raise HTTPException(status_code=400, detail="q is required")
    offset = (max(1, page) - 1) * page_size
    items, total = service.search_chunks(
        q, limit=page_size, offset=offset, doc_id=doc_id
    )
    return {"total": total, "items": items}


@router.post("/upload", response_model=DocumentOut)
async def upload_document(file: UploadFile = File(...), service: DocumentService = Depends(get_document_service)):
    """Save the file, then parse + chunk it in the background.

    The upload returns immediately with status=parsing; the document list
    polls until it becomes parsed. Chunking lives in the upload pipeline,
    so extraction (a separate user action) never waits for parsing.
    """
    try:
        # 回归：create_document 内含同步磁盘复制 + fitz 页数探测，直接在 async
        # 端点里跑会阻塞事件循环；重活丢进线程池执行。
        doc = await run_in_threadpool(
            service.create_document,
            file.filename or "unknown",
            file.content_type,
            file.file,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc
    _start_background_parse(doc["id"])
    return doc


@router.get("", response_model=list[DocumentOut])
def list_documents(service: DocumentService = Depends(get_document_service)):
    return service.list_documents()


@router.get("/{doc_id}", response_model=DocumentOut)
def get_document(doc_id: str, service: DocumentService = Depends(get_document_service)):
    try:
        return service.get_document(doc_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.get("/{doc_id}/chunks", response_model=list[ChunkOut])
def get_document_chunks(doc_id: str, service: DocumentService = Depends(get_document_service)):
    try:
        return service.get_chunks(doc_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.get("/{doc_id}/source")
def get_document_source(doc_id: str, service: DocumentService = Depends(get_document_service)):
    try:
        doc = service.get_document(doc_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    path = service._resolve_path(doc["file_path"]).resolve()
    upload_dir = service.settings.upload_dir.resolve()
    if not path.is_relative_to(upload_dir) or not path.is_file():
        raise HTTPException(status_code=404, detail="原文文件不存在")
    is_pdf = path.suffix.lower() == ".pdf"
    return FileResponse(
        path, filename=doc["filename"],
        media_type="application/pdf" if is_pdf else "application/octet-stream",
        content_disposition_type="inline" if is_pdf else "attachment",
    )


@router.post("/{doc_id}/parse", response_model=ParseResult)
async def parse_document(
    doc_id: str,
    sync: bool = False,
    force: bool = False,
    mode: str = "auto",
    service: DocumentService = Depends(get_document_service),
):
    if mode not in ALLOWED_PARSE_MODES:
        raise HTTPException(
            status_code=400,
            detail=f"不支持的解析模式：{mode}（可选：auto / docling / force_ocr）",
        )
    # 回归：入口未查状态，POST /parse 可与在跑解析并发，状态互踩。
    try:
        doc = service.get_document(doc_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    in_flight = doc_id in _parse_tasks and not _parse_tasks[doc_id].done()
    if doc.get("status") == "parsing" or in_flight:
        raise HTTPException(status_code=409, detail="该文档正在解析中，请勿重复触发")
    if not sync:
        # 统一走后台异步解析 + WebSocket 推送，避免大文件解析阻塞 HTTP 请求超时。
        service._update_doc_status(doc_id, "parsing", None)
        _start_background_parse(doc_id, force_reparse=force, parse_mode=mode)
        return {
            "doc_id": doc_id,
            "status": "parsing",
            "chunk_count": int(doc.get("chunk_count") or 0),
        }
    try:
        return await service.parse_document(doc_id, force_reparse=force, parse_mode=mode)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc


@router.delete("/{doc_id}")
def delete_document(
    doc_id: str,
    service: DocumentService = Depends(get_document_service),
    knowledge: KnowledgeCenterService = Depends(get_knowledge_center_service),
):
    try:
        cascade_stats = knowledge.delete_document_cascade(doc_id)
        service.delete_document(doc_id)
        return {"ok": True, "cascade": cascade_stats}
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
