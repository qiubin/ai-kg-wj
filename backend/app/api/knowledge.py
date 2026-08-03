import uuid

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from app.api.deps import get_document_service
from app.core.config import get_settings
from app.db.database import get_db
from app.schemas.knowledge import (
    ExtractRequest,
    ExtractResponse,
    GeneratedDataResponse,
    GraphReviewRequest,
    TemplateCreate,
    TemplateOut,
)
from app.services.document_service import DocumentService
from app.services.knowledge_center_service import KnowledgeCenterService

router = APIRouter(prefix="/knowledge", tags=["knowledge"])


def get_knowledge_center_service() -> KnowledgeCenterService:
    return KnowledgeCenterService(get_db(), get_settings())


@router.post("/templates", response_model=TemplateOut)
def save_template(payload: TemplateCreate, service: KnowledgeCenterService = Depends(get_knowledge_center_service)):
    try:
        return service.save_template(payload.name, payload.template_type, payload.payload)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.put("/templates/{template_id}", response_model=TemplateOut)
def update_template(template_id: str, payload: TemplateCreate, service: KnowledgeCenterService = Depends(get_knowledge_center_service)):
    try:
        return service.update_template(template_id, payload.name, payload.payload)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc

@router.delete("/templates/{template_id}")
def delete_template(template_id: str, service: KnowledgeCenterService = Depends(get_knowledge_center_service)):
    service.delete_template(template_id)
    return {"success": True}

@router.get("/templates", response_model=list[TemplateOut])
def list_templates(template_type: str | None = None, service: KnowledgeCenterService = Depends(get_knowledge_center_service)):
    return service.list_templates(template_type)

@router.post("/extract", response_model=ExtractResponse)
async def extract_document(
    payload: ExtractRequest,
    service: KnowledgeCenterService = Depends(get_knowledge_center_service),
    document_service: DocumentService = Depends(get_document_service),
):
    try:
        doc = document_service.get_document(payload.doc_id)
        if doc.get("chunk_count", 0) == 0:
            await document_service.parse_document(payload.doc_id)
        return await service.extract_document(
            doc_id=payload.doc_id,
            knowledge_template_id=payload.knowledge_template_id,
            graph_template_id=payload.graph_template_id,
            knowledge_type=payload.knowledge_type,
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc


@router.get("/generated", response_model=GeneratedDataResponse)
def generated(
    page: int = 1,
    page_size: int = 50,
    service: KnowledgeCenterService = Depends(get_knowledge_center_service),
):
    return service.list_generated(page=page, page_size=page_size)


@router.post("/graph/approve")
async def approve_graph(payload: GraphReviewRequest, service: KnowledgeCenterService = Depends(get_knowledge_center_service)):
    try:
        return await service.approve_pending_graph(payload.doc_id, payload.node_ids)
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc


@router.post("/graph/reject")
def reject_graph(payload: GraphReviewRequest, service: KnowledgeCenterService = Depends(get_knowledge_center_service)):
    return service.reject_pending_graph(payload.doc_id, payload.node_ids)


@router.delete("/items/{item_id}")
def delete_knowledge_item(item_id: str, service: KnowledgeCenterService = Depends(get_knowledge_center_service)):
    try:
        return service.delete_knowledge_item(item_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.delete("/kg/nodes/{node_id}")
def delete_kg_node(node_id: str, service: KnowledgeCenterService = Depends(get_knowledge_center_service)):
    try:
        return service.delete_kg_node(node_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.delete("/kg/relationships/{rel_id}")
def delete_kg_relationship(rel_id: str, service: KnowledgeCenterService = Depends(get_knowledge_center_service)):
    try:
        return service.delete_kg_relationship(rel_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


class SearchRequest(BaseModel):
    query: str
    top_k: int = 8
    source_type: str = ""


@router.post("/search")
async def search_knowledge(
    payload: SearchRequest,
):
    """Keyword search across stored knowledge and text chunks."""
    db = get_db()
    results = []
    like_term = f"%{payload.query}%"
    with db.connect() as conn:
        rows = conn.execute(
            "SELECT id, doc_title, content, page_no, section_title FROM chunks WHERE content LIKE ? LIMIT ?",
            (like_term, payload.top_k)
        ).fetchall()
        for row in rows:
            results.append({
                "id": row["id"],
                "content": row["content"],
                "score": 1.0,
                "metadata": {
                    "doc_title": row["doc_title"],
                    "page_no": row["page_no"],
                    "section_title": row["section_title"],
                }
            })
    return {
        "query": payload.query,
        "trace_id": uuid.uuid4().hex[:16],
        "results": results,
    }


