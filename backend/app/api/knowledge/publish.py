"""专病发布批次路由：发布预检 → Oracle 批次写入 → 失败项重试 → CDSS 消费验证 → 安全撤回。"""

from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from app.api.knowledge.providers import get_publish_service
from app.services.publish_service import PublishService

router = APIRouter()


class PublishPrecheckRequest(BaseModel):
    disease_codes: list[str] = Field(default_factory=list)
    doc_id: str | None = None
    include_dry_run: bool = True


class PublishBatchCreateRequest(BaseModel):
    disease_codes: list[str] = Field(default_factory=list)
    name: str | None = None
    doc_id: str | None = None
    pack_id: str | None = None
    operator: str = "CDSS_KNOWLEDGE"
    dry_run: bool = False


class PublishVerifyRequest(BaseModel):
    sample_patient: dict[str, Any] | None = None
    verify_url: str | None = None


class PublishRollbackRequest(BaseModel):
    force: bool = False


@router.post("/publish/precheck")
def publish_precheck(
    payload: PublishPrecheckRequest,
    service: PublishService = Depends(get_publish_service),
):
    """专病发布预检：引用链完整性 + 必匹配类真实挂码率与载荷一致 + 同步 dry-run。"""
    try:
        return service.precheck(
            payload.disease_codes,
            doc_id=payload.doc_id,
            include_dry_run=payload.include_dry_run,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/publish/batches")
def create_publish_batch(
    payload: PublishBatchCreateRequest,
    service: PublishService = Depends(get_publish_service),
):
    """创建并执行专病发布批次（预检不过直接 400 拦截，绝不带病发布）。"""
    try:
        return service.publish(
            payload.disease_codes,
            name=payload.name,
            doc_id=payload.doc_id,
            pack_id=payload.pack_id,
            operator=payload.operator,
            dry_run=payload.dry_run,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc


@router.get("/publish/batches")
def list_publish_batches(
    limit: int = 30,
    service: PublishService = Depends(get_publish_service),
):
    """查询专病发布批次列表。"""
    return {"items": service.list_batches(limit=limit)}


@router.get("/publish/batches/{batch_id}")
def get_publish_batch(
    batch_id: str,
    service: PublishService = Depends(get_publish_service),
):
    """查询单个发布批次的完整详情（含四阶段状态与逐条 item）。"""
    batch = service.get_batch(batch_id)
    if not batch:
        raise HTTPException(status_code=404, detail="发布批次不存在")
    return batch


@router.post("/publish/batches/{batch_id}/retry")
def retry_publish_batch(
    batch_id: str,
    service: PublishService = Depends(get_publish_service),
):
    """仅重试本批次中失败的条目。"""
    try:
        return service.retry_failed(batch_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="发布批次不存在") from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/publish/batches/{batch_id}/verify")
def verify_publish_batch(
    batch_id: str,
    payload: PublishVerifyRequest,
    service: PublishService = Depends(get_publish_service),
):
    """调用业务 CDSS 验证本批次已被正确消费，通过则推进至 verified。"""
    try:
        return service.verify_cdss(
            batch_id,
            sample_patient=payload.sample_patient,
            verify_url=payload.verify_url,
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="发布批次不存在") from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/publish/batches/{batch_id}/rollback")
def rollback_publish_batch(
    batch_id: str,
    payload: PublishRollbackRequest,
    service: PublishService = Depends(get_publish_service),
):
    """安全撤回本批业务库影响（保护被其他未撤回批次/活跃边共享的概念节点）。"""
    try:
        return service.rollback_batch(batch_id, force=payload.force)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="发布批次不存在") from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
