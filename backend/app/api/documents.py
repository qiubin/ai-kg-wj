from fastapi import APIRouter, Depends, File, HTTPException, UploadFile

from app.api.deps import get_document_service
from app.api.knowledge import get_knowledge_center_service
from app.schemas.document import ChunkOut, DocumentOut, IndexResult, ParseResult, ChunkListOut
from app.services.document_service import DocumentService
from app.services.knowledge_center_service import KnowledgeCenterService

router = APIRouter(prefix="/documents", tags=["documents"])


@router.get("/chunks", response_model=ChunkListOut)
def get_all_chunks(page: int = 1, page_size: int = 20, keyword: str | None = None, service: DocumentService = Depends(get_document_service)):
    skip = (page - 1) * page_size
    chunks, total = service.list_all_chunks(skip=skip, limit=page_size, keyword=keyword)
    return {"total": total, "items": chunks}


@router.post("/upload", response_model=DocumentOut)
def upload_document(file: UploadFile = File(...), service: DocumentService = Depends(get_document_service)):
    try:
        return service.create_document(file.filename or "unknown", file.content_type, file.file)
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc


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


@router.post("/{doc_id}/parse", response_model=ParseResult)
async def parse_document(doc_id: str, service: DocumentService = Depends(get_document_service)):
    try:
        return await service.parse_document(doc_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc


@router.post("/{doc_id}/index", response_model=IndexResult)
async def index_document(doc_id: str, service: DocumentService = Depends(get_document_service)):
    try:
        return await service.index_document(doc_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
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
