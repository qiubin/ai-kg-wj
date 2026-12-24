"""抽取任务：提交 / 查询 / 历史 / 结果 / 重试。"""

from fastapi import APIRouter, Depends, HTTPException, Query

from app.api.deps import get_task_service
from app.schemas.knowledge import ExtractRequest, ExtractResponse, JobOut
from app.services.task_service import TaskService

router = APIRouter()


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
            pack_id=payload.pack_id,
            focus_diseases=payload.focus_diseases,
            # 服务层签名必填；旧调用方不传时按通用知识处理。
            knowledge_type=payload.knowledge_type or "9999",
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


@router.get("/extract/history")
def list_extraction_history(
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=10, ge=1, le=100),
    doc_id: str | None = None,
    status: str | None = None,
    task_service: TaskService = Depends(get_task_service),
):
    result = task_service.list_history(page, page_size, doc_id, status)
    return {"items": [JobOut.model_validate(job) for job in result["items"]], "total": result["total"]}


@router.get("/extract/jobs/{job_id}/results")
def get_extraction_result(job_id: str, doc_id: str, task_service: TaskService = Depends(get_task_service)):
    try:
        return task_service.get_document_result(job_id, doc_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=exc.args[0]) from exc
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.post("/extract/jobs/{job_id}/retry", response_model=ExtractResponse)
async def retry_job(job_id: str, task_service: TaskService = Depends(get_task_service)):
    """Re-run a failed extraction job (parse is content-hash cached)."""
    try:
        return await task_service.retry_job(job_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
