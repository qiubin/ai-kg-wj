from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from app.api.deps import get_document_service, get_task_service
from app.core.config import get_settings
from app.db.database import get_db
from app.schemas.knowledge import (
    ExtractRequest,
    ExtractResponse,
    GeneratedDataResponse,
    GraphReviewRequest,
    JobOut,
    RuleSourceBackfillRequest,
    RuleSourceBackfillResponse,
    TemplateCreate,
    TemplateOut,
)
from app.services.document_service import DocumentService
from app.services.knowledge_center_service import KnowledgeCenterService
from app.services.rule_source_service import RuleSourceService
from app.services.task_service import TaskService

router = APIRouter(prefix="/knowledge", tags=["knowledge"])


def get_knowledge_center_service() -> KnowledgeCenterService:
    return KnowledgeCenterService(get_db(), get_settings())


def get_rule_source_service() -> RuleSourceService:
    return RuleSourceService(get_db(), get_settings(), DocumentService(get_db(), get_settings()))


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
    task_service: TaskService = Depends(get_task_service),
):
    """Submit an extraction job; parse + LLM extraction run in the background.

    The response carries the job_id; poll GET /extract/jobs/{job_id} for the
    outcome instead of blocking the request.
    """
    try:
        return await task_service.submit_extraction(
            doc_id=payload.doc_id,
            doc_ids=payload.doc_ids or ([payload.doc_id] if payload.doc_id else []),
            knowledge_template_id=payload.knowledge_template_id,
            graph_template_id=payload.graph_template_id,
            knowledge_type=payload.knowledge_type,
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/extract/jobs", response_model=list[JobOut])
def list_jobs(limit: int = 50, task_service: TaskService = Depends(get_task_service)):
    return task_service.list_jobs(limit=limit)


@router.get("/extract/jobs/{job_id}", response_model=JobOut)
def get_job(job_id: str, task_service: TaskService = Depends(get_task_service)):
    job = task_service.get_job(job_id)
    if not job:
        raise HTTPException(status_code=404, detail=f"Job not found: {job_id}")
    return job


@router.post("/extract/jobs/{job_id}/retry", response_model=ExtractResponse)
def retry_job(job_id: str, task_service: TaskService = Depends(get_task_service)):
    """Re-run a failed extraction job (parse is content-hash cached)."""
    try:
        return task_service.retry_job(job_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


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


@router.post("/rules/source-backfill", response_model=RuleSourceBackfillResponse)
async def rule_source_backfill(
    payload: RuleSourceBackfillRequest,
    service: RuleSourceService = Depends(get_rule_source_service),
    document_service: DocumentService = Depends(get_document_service),
):
    try:
        return await service.backfill(
            doc_id=payload.doc_id,
            rule_ids=payload.rule_ids,
            class_id=payload.class_id,
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc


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
