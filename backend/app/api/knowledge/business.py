"""业务库同步：知识/规则/依据标准/图谱推送 + 规则溯源回填。"""

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from app.api.deps import get_document_service
from app.api.knowledge.providers import (
    get_business_sync_service,
    get_rule_source_service,
)
from app.schemas.knowledge import (
    GraphSyncRequest,
    GraphSyncResponse,
    KnowledgeSyncRequest,
    KnowledgeSyncResponse,
    RuleSourceBackfillRequest,
    RuleSourceBackfillResponse,
)
from app.services.business_sync_service import BusinessSyncService
from app.services.document_service import DocumentService
from app.services.rule_source_service import RuleSourceService

router = APIRouter()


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
            overwrite=payload.overwrite,
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc


@router.post("/sync-business/knowledge", response_model=KnowledgeSyncResponse)
def sync_knowledge_to_business(
    payload: KnowledgeSyncRequest,
    service: BusinessSyncService = Depends(get_business_sync_service),
):
    """需求2：知识数据同步 —— 结构化知识条目 -> zycdss.k_knowledge。"""
    try:
        return service.sync_knowledge(
            item_ids=payload.item_ids,
            doc_id=payload.doc_id,
            dry_run=payload.dry_run,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc


class RuleSyncRequest(BaseModel):
    rule_ids: list[str] | None = None
    doc_id: str | None = None
    disease_code: str | None = None
    rule_category: str | None = None
    dry_run: bool = False


class StandardSyncRequest(BaseModel):
    standard_ids: list[str] | None = None
    disease_code: str | None = None
    dry_run: bool = False


@router.post("/sync-business/rules")
def sync_rules_to_business(
    payload: RuleSyncRequest,
    service: BusinessSyncService = Depends(get_business_sync_service),
):
    """组合规则 → zycdss.kg_rules / kg_rule_leaves（叶子已展开判定参数）。"""
    try:
        return service.sync_rules(
            rule_ids=payload.rule_ids,
            doc_id=payload.doc_id,
            disease_code=payload.disease_code,
            rule_category=payload.rule_category,
            dry_run=payload.dry_run,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc


@router.post("/sync-business/standards")
def sync_standards_to_business(
    payload: StandardSyncRequest,
    service: BusinessSyncService = Depends(get_business_sync_service),
):
    """依据标准 → zycdss.kg_standards（权威判定口径 + 指南引句）。"""
    try:
        return service.sync_standards(
            standard_ids=payload.standard_ids,
            disease_code=payload.disease_code,
            dry_run=payload.dry_run,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc


@router.post("/sync-business/graph", response_model=GraphSyncResponse)
def sync_graph_to_business(
    payload: GraphSyncRequest,
    service: BusinessSyncService = Depends(get_business_sync_service),
):
    """需求3：图谱数据同步 —— 节点/关系 → neo4j_*，可选自动确认待核对项并一并同步依据标准与组合规则。"""
    try:
        return service.sync_graph(
            node_ids=payload.node_ids,
            doc_id=payload.doc_id,
            dry_run=payload.dry_run,
            include_pending=payload.include_pending,
            include_rules=payload.include_rules,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc


@router.get("/sync-business/reconcile-summary")
def sync_reconcile_summary(
    doc_id: str | None = None,
    service: BusinessSyncService = Depends(get_business_sync_service),
):
    """图谱同步对账摘要：待同步、变更待重推、孤立映射与 active 节点字典挂码率。"""
    return service.reconcile_summary(doc_id=doc_id)
