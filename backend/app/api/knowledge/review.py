"""AI 预审与人机协同批量审核。"""

from fastapi import APIRouter, Depends, HTTPException

from app.api.knowledge.providers import get_ai_review_service, get_knowledge_center_service
from app.schemas.knowledge import (
    AiReviewRequest,
    AiRelationApplyRequest,
    KgAiAdoptRollbackRequest,
    KgReviewBatchRequest,
    KgReviewRestoreRequest,
    NodeRelationsAiReviewRequest,
    ResolveConflictsRequest,
    ResolveExamBasisRequest,
    StandardizeNodesRequest,
)
from app.services.ai_review_service import (
    AiReviewService,
    NodeRelationsReviewReport,
    NodeReviewChanged,
    NodeReviewReport,
    NodeReviewUnavailable,
)
from app.services.exam_basis_dict import list_exam_basis_terms
from app.services.knowledge_center_service import KnowledgeCenterService

router = APIRouter()


@router.post("/ai-review")
async def ai_review_pending(
    payload: AiReviewRequest,
    service: AiReviewService = Depends(get_ai_review_service),
):
    """AI 预审 pending 图谱条目：结果落 ai_* 列，不改 status。"""
    try:
        return await service.review_pending(
            payload.doc_id,
            node_limit=payload.node_limit,
            rel_limit=payload.rel_limit,
            review_all=payload.review_all,
            only_unreviewed=payload.only_unreviewed,
            max_rounds=payload.max_rounds,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/ai-review/stats")
def ai_review_stats(
    doc_id: str | None = None,
    service: AiReviewService = Depends(get_ai_review_service),
):
    """AI 预审覆盖度 + 人机一致率统计。"""
    return service.review_stats(doc_id)


@router.get("/exam-basis/terms")
def get_exam_basis_terms(
    service: AiReviewService = Depends(get_ai_review_service),
):
    """列出本地 ExamBasis 所见字典全部标准词条（审核页挂别名/查重用）。"""
    return {"items": list_exam_basis_terms(service.db)}


@router.post("/kg/nodes/{node_id}/resolve-exam-basis")
def resolve_exam_basis_node(
    node_id: str,
    payload: ResolveExamBasisRequest,
    service: AiReviewService = Depends(get_ai_review_service),
):
    """审核页一键补 ExamBasis 本地字典，立即重挂码并激活关联依据边与节点。"""
    try:
        return service.resolve_exam_basis_node(
            node_id,
            mode=payload.mode,
            canonical_name=payload.canonical_name,
            canonical_code=payload.canonical_code,
            aliases=payload.aliases,
            target_term_id=payload.target_term_id,
            activate=payload.activate,
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="节点或目标字典词条不存在") from exc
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


@router.post("/kg/nodes/{node_id}/ai-review-relations", response_model=NodeRelationsReviewReport)
async def ai_review_node_relations(
    node_id: str,
    payload: NodeRelationsAiReviewRequest,
    service: AiReviewService = Depends(get_ai_review_service),
):
    try:
        return await service.review_node_relations(
            node_id,
            rel_ids=payload.rel_ids,
            scope=payload.scope,
            relation_type=payload.relation_type,
            offset=payload.offset,
            limit=payload.limit,
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="节点不存在或当前状态不支持关系 AI 审核") from exc
    except NodeReviewUnavailable as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@router.post("/kg/nodes/{node_id}/ai-review-apply-relations")
def ai_review_apply_relations(
    node_id: str,
    payload: AiRelationApplyRequest,
    service: AiReviewService = Depends(get_ai_review_service),
):
    """采纳单节点关系 AI 审核的建议：记 AI 血缘；建议删除的改为驳回，可撤销。"""
    if not payload.items:
        raise HTTPException(status_code=422, detail="items 不能为空")
    return service.apply_relation_review(node_id, [item.model_dump() for item in payload.items])


@router.post("/kg/standardize-nodes")
def standardize_kg_nodes(
    payload: StandardizeNodesRequest,
    service: KnowledgeCenterService = Depends(get_knowledge_center_service),
):
    """AI 审核中一键按最新词典与同义词表归并标准词名、补码并合并同码重复节点。"""
    return service.standardize_nodes_by_dict(node_ids=payload.node_ids)


@router.post("/kg/resolve-conflicts")
async def resolve_kg_conflicts(
    payload: ResolveConflictsRequest,
    service: KnowledgeCenterService = Depends(get_knowledge_center_service),
):
    """AI 按内容合理性、完整性与指南时效性仲裁并自动确认多文档属性差异。"""
    return await service.resolve_graph_conflicts(
        node_ids=payload.node_ids,
        force=payload.force,
        allow_locked=True,
    )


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


@router.post("/kg/review-restore")
def kg_review_restore(
    payload: KgReviewRestoreRequest,
    service: AiReviewService = Depends(get_ai_review_service),
):
    """撤销驳回：被驳回的节点 / 关系退回待审，节点按挂靠规则重算。"""
    if not payload.node_ids and not payload.rel_ids:
        raise HTTPException(status_code=400, detail="node_ids / rel_ids 至少给一个")
    return service.restore_reviewed(node_ids=payload.node_ids, rel_ids=payload.rel_ids)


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
