"""AI 预审与人机协同批量审核。"""

from fastapi import APIRouter, Depends, HTTPException

from app.api.knowledge.providers import get_ai_review_service
from app.schemas.knowledge import (
    AiReviewRequest,
    KgAiAdoptRollbackRequest,
    KgReviewBatchRequest,
)
from app.services.ai_review_service import (
    AiReviewService,
    NodeReviewChanged,
    NodeReviewReport,
    NodeReviewUnavailable,
)

router = APIRouter()


@router.post("/ai-review")
async def ai_review_pending(
    payload: AiReviewRequest,
    service: AiReviewService = Depends(get_ai_review_service),
):
    """AI 预审 pending 图谱条目：结果落 ai_* 列，不改 status。"""
    try:
        return await service.review_pending(
            payload.doc_id, node_limit=payload.node_limit, rel_limit=payload.rel_limit
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/kg/nodes/{node_id}/ai-review", response_model=NodeReviewReport)
async def ai_review_node(node_id: str, service: AiReviewService = Depends(get_ai_review_service)):
    try:
        return await service.review_node(node_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="节点不存在或当前状态不支持 AI 审核") from exc
    except NodeReviewChanged as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except NodeReviewUnavailable as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@router.post("/kg/review-batch")
def kg_review_batch(
    payload: KgReviewBatchRequest,
    service: AiReviewService = Depends(get_ai_review_service),
):
    """批量审核：人审传 ids/doc_id；采纳 AI 建议传 only_ai_verdict。

    reviewed_by 记录血缘（human / ai），同步后出问题可按血缘回滚。
    """
    try:
        reviewed_by = "ai" if payload.only_ai_verdict else "human"
        return service.review_batch(
            payload.action,
            doc_id=payload.doc_id,
            node_ids=payload.node_ids,
            rel_ids=payload.rel_ids,
            only_ai_verdict=payload.only_ai_verdict,
            reviewed_by=reviewed_by,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/kg/ai-adopt-rollback")
def kg_ai_adopt_rollback(
    payload: KgAiAdoptRollbackRequest,
    service: AiReviewService = Depends(get_ai_review_service),
):
    """回滚 AI 采纳：reviewed_by='ai' 且 active 的行退回 pending 并清血缘。

    回归背景：一键采纳 AI 建议后发现问题没有撤销手段，本端点只回退
    AI 血缘的行，人审结果不受影响，并同步失效业务库已同步实体。
    """
    return service.rollback_ai_adopted(
        doc_id=payload.doc_id, node_ids=payload.node_ids, rel_ids=payload.rel_ids,
        force=payload.force,
    )


@router.get("/kg/pending")
def list_kg_pending(
    doc_id: str | None = None,
    service: AiReviewService = Depends(get_ai_review_service),
):
    """待审核图谱条目（含 AI 建议列）。"""
    return service.list_pending(doc_id)
