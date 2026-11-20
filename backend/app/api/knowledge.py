from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from app.api.deps import (
    get_document_service,
    get_rule_generation_service,
    get_task_service,
)
from app.core.config import get_settings
from app.db.database import get_db
from app.schemas.knowledge import (
    ExtractRequest,
    ExtractResponse,
    GeneratedDataResponse,
    GraphMergeRequest,
    GraphSyncRequest,
    GraphSyncResponse,
    JobOut,
    KgNodeUpdate,
    KgRelationshipCreate,
    KgRelationshipUpdate,
    KnowledgeItemUpdate,
    KnowledgeReviewRequest,
    KnowledgeSyncRequest,
    KnowledgeSyncResponse,
    RuleSourceBackfillRequest,
    RuleSourceBackfillResponse,
    TemplateCreate,
    TemplateOut,
)
from app.services.basis_standard_service import BasisStandardService
from app.services.business_sync_service import BusinessSyncService
from app.services.document_service import DocumentService
from app.services.knowledge_center_service import KnowledgeCenterService
from app.services.rule_source_service import RuleSourceService
from app.services.task_service import TaskService
from app.services.graph_template_group_service import GraphTemplateGroupService

router = APIRouter(prefix="/knowledge", tags=["knowledge"])


def get_knowledge_center_service() -> KnowledgeCenterService:
    return KnowledgeCenterService(get_db(), get_settings())


def get_rule_source_service() -> RuleSourceService:
    return RuleSourceService(get_db(), get_settings(), DocumentService(get_db(), get_settings()))


def get_business_sync_service() -> BusinessSyncService:
    return BusinessSyncService(get_db(), get_settings())

_basis_standard_instance: BasisStandardService | None = None


def get_basis_standard_service() -> BasisStandardService:
    global _basis_standard_instance
    if _basis_standard_instance is None:
        _basis_standard_instance = BasisStandardService(get_db())
    return _basis_standard_instance


class TemplateGroupRequest(BaseModel):
    name: str


def get_template_group_service():
    return GraphTemplateGroupService(get_db())


@router.get('/template-groups')
def list_template_groups(service=Depends(get_template_group_service)):
    return service.list_groups()


@router.post('/template-groups')
def create_template_group(payload: TemplateGroupRequest, service=Depends(get_template_group_service)):
    try:
        return service.create_group(payload.name)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.put('/template-groups/{group_id}')
def rename_template_group(group_id: str, payload: TemplateGroupRequest, service=Depends(get_template_group_service)):
    try:
        return service.rename_group(group_id, payload.name)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except KeyError as exc:
        raise HTTPException(status_code=404, detail='分类不存在') from exc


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
    except ValueError as exc:
        # 闭包校验等业务错误 → 400，让页面拿到具体原因而不是 500
        raise HTTPException(status_code=400, detail=str(exc)) from exc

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


@router.post("/graph/merge")
def merge_graph_nodes(
    payload: GraphMergeRequest,
    service: KnowledgeCenterService = Depends(get_knowledge_center_service),
):
    """人工合并同类型图谱节点（source 并入 target），可选记入字典同义词。"""
    try:
        return {"success": True, **service.merge_graph_nodes(
            payload.source_id, payload.target_id, payload.also_dict_synonym,
        )}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

@router.post("/items/approve")
def approve_knowledge(payload: KnowledgeReviewRequest, service: KnowledgeCenterService = Depends(get_knowledge_center_service)):
    """Approve pending knowledge items (per doc, optionally per item ids)."""
    return service.approve_pending_knowledge(payload.doc_id, payload.item_ids)


@router.post("/items/reject")
def reject_knowledge(payload: KnowledgeReviewRequest, service: KnowledgeCenterService = Depends(get_knowledge_center_service)):
    """Discard pending knowledge items (per doc, optionally per item ids)."""
    return service.reject_pending_knowledge(payload.doc_id, payload.item_ids)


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
    """需求3：图谱数据同步 —— 图谱节点实例 -> zycdss.neo4j_node / neo4j_relationship。"""
    try:
        return service.sync_graph(
            node_ids=payload.node_ids,
            doc_id=payload.doc_id,
            dry_run=payload.dry_run,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc


@router.put("/items/{item_id}")
@router.post("/items/{item_id}")
def update_knowledge_item(
    item_id: str,
    payload: KnowledgeItemUpdate,
    service: KnowledgeCenterService = Depends(get_knowledge_center_service),
):
    try:
        return service.update_knowledge_item(item_id, title=payload.title, content=payload.content)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.delete("/items/{item_id}")
def delete_knowledge_item(item_id: str, service: KnowledgeCenterService = Depends(get_knowledge_center_service)):
    try:
        return service.delete_knowledge_item(item_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.put("/kg/nodes/{node_id}")
@router.post("/kg/nodes/{node_id}")
def update_kg_node(
    node_id: str,
    payload: KgNodeUpdate,
    service: KnowledgeCenterService = Depends(get_knowledge_center_service),
):
    try:
        return service.update_kg_node(
            node_id=node_id,
            name=payload.name,
            label=payload.label,
            code=payload.code,
            properties=payload.properties,
            status=payload.status,
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.delete("/kg/nodes/{node_id}")
def delete_kg_node(node_id: str, service: KnowledgeCenterService = Depends(get_knowledge_center_service)):
    try:
        return service.delete_kg_node(node_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.post("/kg/relationships")
def create_kg_relationship(
    payload: KgRelationshipCreate,
    service: KnowledgeCenterService = Depends(get_knowledge_center_service),
):
    try:
        return service.create_kg_relationship(payload.model_dump())
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.put("/kg/relationships/{rel_id}")
@router.post("/kg/relationships/{rel_id}")
def update_kg_relationship(
    rel_id: str,
    payload: KgRelationshipUpdate,
    service: KnowledgeCenterService = Depends(get_knowledge_center_service),
):
    try:
        return service.update_kg_relationship(
            rel_id=rel_id,
            relation_name=payload.relation_name,
            relation_type=payload.relation_type,
            properties=payload.properties,
            status=payload.status,
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.delete("/kg/relationships/{rel_id}")
def delete_kg_relationship(rel_id: str, service: KnowledgeCenterService = Depends(get_knowledge_center_service)):
    try:
        return service.delete_kg_relationship(rel_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


# ── 组合规则（generated_rules）───────────────────────────────────

class RuleGenerateRequest(BaseModel):
    doc_id: str | None = None
    disease_code: str | None = None


class RuleLeafInput(BaseModel):
    edge_id: str
    group_no: int | None = None


class RuleSaveRequest(BaseModel):
    disease_code: str
    disease_name: str | None = None
    leaves: list[RuleLeafInput]
    logic_mode: str = "k_of_n"
    min_hit: int | None = None
    tier: str = "confirm"
    boost_score: int | None = None
    llm_reason: str | None = None
    approve: bool = False


class RuleApproveRequest(BaseModel):
    min_hit: int | None = None          # 可选：调整门槛
    drop_leaf_index: int | None = None  # 可选：删减第 i 个叶子（0 起）


class RuleRejectRequest(BaseModel):
    reason: str = ""


@router.post("/generated-rules/generate")
async def generate_rule_drafts(
    payload: RuleGenerateRequest,
    service=Depends(get_rule_generation_service),
    std_service=Depends(get_basis_standard_service),
):
    """一步串联起草依据标准与组合规则（幂等；保留人工已锁定修改）。"""
    try:
        std_stats = std_service.generate_from_edges(payload.doc_id)
        if payload.doc_id:
            rule_stats = await service.generate_for_doc(payload.doc_id)
        else:
            rule_stats = await service.generate_all(disease_code=payload.disease_code)
        return {**rule_stats, "standards_created": std_stats.get("created", 0), "standards_staled": std_stats.get("staled", 0)}
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"规则起草失败: {exc}") from exc


@router.get("/generated-rules/candidates")
def list_disease_rule_candidates(
    disease_code: str,
    service=Depends(get_rule_generation_service),
):
    return {"items": service.list_disease_candidates(disease_code)}


@router.get("/generated-rules")
def list_rule_drafts(
    doc_id: str | None = None,
    status: str | None = None,
    disease_code: str | None = None,
    page: int = 1,
    page_size: int = 20,
    service=Depends(get_rule_generation_service),
):
    return service.list_rules(
        doc_id=doc_id, status=status, disease_code=disease_code, page=page, page_size=page_size
    )


@router.post("/generated-rules")
def create_generated_rule(
    payload: RuleSaveRequest,
    service=Depends(get_rule_generation_service),
):
    result = service.save_rule(payload.model_dump())
    if not result.get("ok"):
        raise HTTPException(status_code=400, detail=result.get("error") or "新建规则失败")
    return result


@router.put("/generated-rules/{rule_id}")
def update_generated_rule(
    rule_id: str,
    payload: RuleSaveRequest,
    service=Depends(get_rule_generation_service),
):
    result = service.save_rule(payload.model_dump(), rule_id=rule_id)
    if not result.get("ok"):
        raise HTTPException(status_code=400, detail=result.get("error") or "保存规则失败")
    return result


@router.post("/generated-rules/{rule_id}/approve")
def approve_rule_draft(
    rule_id: str,
    payload: RuleApproveRequest | None = None,
    service=Depends(get_rule_generation_service),
):
    body = payload or RuleApproveRequest()
    result = service.approve_rule(
        rule_id, min_hit=body.min_hit, drop_leaf_index=body.drop_leaf_index
    )
    if not result.get("ok"):
        raise HTTPException(status_code=400, detail=result.get("error") or "审批失败")
    return result


@router.post("/generated-rules/{rule_id}/reject")
def reject_rule_draft(
    rule_id: str,
    payload: RuleRejectRequest | None = None,
    service=Depends(get_rule_generation_service),
):
    body = payload or RuleRejectRequest()
    result = service.reject_rule(rule_id, reason=body.reason)
    if not result.get("ok"):
        raise HTTPException(status_code=400, detail="拒绝失败")
    return result


# ── 检验检查依据标准（basis_standards）───────────────────────────────

class JudgmentModel(BaseModel):
    kind: str                                   # direction | percentile | uln_multiplier | absolute
    direction: str | None = None
    percentile: int | None = None
    multiplier: int | None = None
    operator: str | None = None
    value: float | None = None
    unit: str | None = None
    reference_range: str | None = None
    approve_immediately: bool = False


class BatchApproveStandardsRequest(BaseModel):
    standard_ids: list[str] | None = None
    disease_code: str | None = None


@router.post("/basis-standards/generate")
def generate_basis_standards(
    payload: RuleGenerateRequest | None = None,
    service=Depends(get_basis_standard_service),
):
    """为已审依据边起草/刷新判定标准（幂等；引句口径识别 + 人审）。"""
    doc_id = payload.doc_id if payload else None
    return service.generate_from_edges(doc_id)


@router.get("/basis-standards")
def list_basis_standards(
    status: str | None = None,
    disease_code: str | None = None,
    page: int = 1,
    page_size: int = 200,
    service=Depends(get_basis_standard_service),
):
    return service.list_standards(status=status, disease_code=disease_code, page=page, page_size=page_size)


@router.put("/basis-standards/{standard_id}/judgment")
def update_basis_standard_judgment(
    standard_id: str,
    payload: JudgmentModel,
    service=Depends(get_basis_standard_service),
):
    data = payload.model_dump(exclude_none=True)
    approve_now = bool(data.pop("approve_immediately", False))
    ref_range = data.pop("reference_range", None)
    result = service.update_judgment(
        standard_id, data, approve_immediately=approve_now, reference_range=ref_range
    )
    if not result.get("ok"):
        raise HTTPException(status_code=400, detail=result.get("error") or "更新失败")
    return result


@router.post("/basis-standards/batch-approve")
def batch_approve_basis_standards(
    payload: BatchApproveStandardsRequest,
    service=Depends(get_basis_standard_service),
):
    result = service.batch_approve(standard_ids=payload.standard_ids, disease_code=payload.disease_code)
    if not result.get("ok"):
        raise HTTPException(status_code=400, detail=result.get("error") or "批量审批失败")
    return result


@router.post("/basis-standards/{standard_id}/approve")
def approve_basis_standard(standard_id: str, service=Depends(get_basis_standard_service)):
    result = service.approve(standard_id)
    if not result.get("ok"):
        raise HTTPException(status_code=400, detail="仅 pending/stale 状态可审批")
    return result


@router.post("/basis-standards/{standard_id}/reject")
def reject_basis_standard(
    standard_id: str,
    payload: RuleRejectRequest | None = None,
    service=Depends(get_basis_standard_service),
):
    body = payload or RuleRejectRequest()
    result = service.reject(standard_id, reason=body.reason)
    if not result.get("ok"):
        raise HTTPException(status_code=400, detail="拒绝失败")
    return result
