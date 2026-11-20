from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel

from app.api.deps import (
    get_document_service,
    get_rule_generation_service,
    get_task_service,
)
from app.core.config import get_settings
from app.db.database import get_db
from app.schemas.knowledge import (
    AiReviewRequest,
    ExtractRequest,
    ExtractResponse,
    GeneratedDataResponse,
    GraphMergeRequest,
    GraphSyncRequest,
    GraphSyncResponse,
    KgReviewBatchRequest,
    KgNodeUpdate,
    KgRelationshipCreate,
    JobOut,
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
from app.services.ai_review_service import AiReviewService, NodeReviewChanged, NodeReviewReport, NodeReviewUnavailable
from app.services.graph_template_group_service import GraphTemplateGroupService
from app.services.sys_config_service import SysConfigService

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
    categories: list[str] | None = None
    dict_sources: list[str] | None = None
    default_template_id: str | None = None
    description: str | None = None


def get_template_group_service():
    return GraphTemplateGroupService(get_db())


_ai_review_instance: AiReviewService | None = None


def get_ai_review_service() -> AiReviewService:
    global _ai_review_instance
    if _ai_review_instance is None:
        from app.clients.llm_client import LLMClient

        _ai_review_instance = AiReviewService(
            get_db(), LLMClient(get_settings(), SysConfigService(get_db()))
        )
    return _ai_review_instance


@router.get('/template-groups')
def list_template_groups(service=Depends(get_template_group_service)):
    return service.list_groups()


@router.post('/template-groups')
def create_template_group(payload: TemplateGroupRequest, service=Depends(get_template_group_service)):
    try:
        return service.create_group(payload.name, config=payload.model_dump())
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.put('/template-groups/{group_id}')
def update_template_group(group_id: str, payload: TemplateGroupRequest, service=Depends(get_template_group_service)):
    try:
        name = payload.name if payload.name.strip() else None
        config = {
            'categories': payload.categories or [],
            'dict_sources': payload.dict_sources or [],
            'default_template_id': payload.default_template_id or '',
            'description': payload.description or '',
        }
        return service.update_group(group_id, name=name, config=config)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except KeyError as exc:
        raise HTTPException(status_code=404, detail='分类不存在') from exc


@router.get('/template-groups/{group_id}/readiness')
def template_group_readiness(group_id: str, service=Depends(get_template_group_service)):
    try:
        return service.pack_readiness(group_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail='分类不存在') from exc


@router.get('/template-groups/{group_id}/stats')
def template_group_stats(group_id: str, service=Depends(get_template_group_service)):
    """包资产统计：模板/active 节点/active 关系/字典词条（按类别归属）。"""
    try:
        return service.pack_stats(group_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail='分类不存在') from exc


@router.delete('/template-groups/{group_id}')
def delete_template_group(group_id: str, service=Depends(get_template_group_service)):
    """删除知识包：内置包拒删；非空包（仍有模板）拒删，先清空再删。"""
    try:
        return service.delete_group(group_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except KeyError as exc:
        raise HTTPException(status_code=404, detail='分类不存在') from exc


# ── 字典绑定（class_code → 字典）──────────────────────────────────────
# 表驱动：加一个类只加一行，不改代码。校验与语义见 app/services/dict_bindings。

class DictBindingRequest(BaseModel):
    category: str
    dict_code: str | None = None
    dict_table: str | None = None
    dict_name: str | None = None
    dict_seq: str | None = None
    enabled: bool = True


@router.get('/dict-bindings')
def list_dict_bindings(service: KnowledgeCenterService = Depends(get_knowledge_center_service)):
    """绑定总览：每行一个类 + 类别汇总 + 未绑定类 + 下拉选项。"""
    from app.services import dict_bindings

    db = service.db
    bindings = dict_bindings.load_bindings(db)
    with db.connect() as conn:
        try:
            term_counts = {
                str(row['category']): int(row['n'])
                for row in conn.execute(
                    'SELECT category, COUNT(*) AS n FROM nlp_lexicon_terms GROUP BY category'
                )
            }
        except Exception:  # 干净库还没导入字典
            term_counts = {}
        try:
            graph_classes = {
                str(row['class_code']): str(row['class_name'] or '')
                for row in conn.execute('SELECT class_code, class_name FROM kg_node_classes')
            }
        except Exception:
            graph_classes = {}

    rows = [
        {
            'class_code': binding.class_code,
            'class_name': graph_classes.get(binding.class_code, ''),
            'category': binding.category,
            'dict_code': binding.dict_code,
            'dict_table': binding.dict_table,
            'dict_name': binding.dict_name,
            'dict_seq': binding.dict_seq,
            'source': binding.source,
            'enabled': binding.enabled,
            'matchable': binding.matchable,
            'terms': term_counts.get(binding.category, 0),
            # 图谱元模型里有没有这个类；没有的是历史别名（迁移期留下的 label 映射）
            'in_graph': binding.class_code in graph_classes,
        }
        for binding in sorted(bindings.values(), key=lambda b: (b.category, b.class_code))
    ]

    categories: dict[str, dict] = {}
    for row in rows:
        entry = categories.setdefault(row['category'], {
            'category': row['category'],
            'dict_code': '',
            'dict_name': '',
            'dict_table': '',
            'dict_seq': '',
            'terms': row['terms'],
            'classes': [],
            'matchable': False,
        })
        entry['classes'].append(row['class_code'])
        if row['dict_code'] and not entry['dict_code']:
            entry.update({
                'dict_code': row['dict_code'],
                'dict_name': row['dict_name'],
                'dict_table': row['dict_table'],
                'dict_seq': row['dict_seq'],
            })
            entry['matchable'] = True

    bound_codes = set(bindings)
    unbound = [
        {'class_code': code, 'class_name': name}
        for code, name in sorted(graph_classes.items())
        if code not in bound_codes
    ]

    return {
        'bindings': rows,
        'categories': sorted(categories.values(), key=lambda c: c['category']),
        'unbound': unbound,
        'options': {
            'categories': dict_bindings.category_options(db),
            'identities': dict_bindings.identity_options(),
        },
        'stats': {
            'graph_classes': len(graph_classes),
            'bound_classes': len([r for r in rows if r['in_graph']]),
            'alias_rows': len([r for r in rows if not r['in_graph']]),
            'matchable_classes': len([r for r in rows if r['in_graph'] and r['matchable']]),
            'unbound_classes': len(unbound),
            'terms': sum(term_counts.get(c['category'], 0) for c in categories.values()),
        },
    }


@router.put('/dict-bindings/{class_code}')
def upsert_dict_binding(
    class_code: str,
    payload: DictBindingRequest,
    service: KnowledgeCenterService = Depends(get_knowledge_center_service),
):
    """新增/修改一个类的字典绑定；同 category 的字典身份会一起改（共用一本字典）。"""
    from app.services import dict_bindings

    try:
        binding, affected = dict_bindings.upsert_binding(
            service.db,
            class_code,
            category=payload.category,
            dict_code=payload.dict_code or '',
            dict_table=payload.dict_table or '',
            dict_name=payload.dict_name or '',
            dict_seq=payload.dict_seq or '',
            enabled=payload.enabled,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    result = {
        'class_code': binding.class_code,
        'category': binding.category,
        'dict_code': binding.dict_code,
        'dict_table': binding.dict_table,
        'dict_name': binding.dict_name,
        'dict_seq': binding.dict_seq,
        'source': binding.source,
        'enabled': binding.enabled,
        'matchable': binding.matchable,
        'affected_siblings': affected,
    }
    return result


@router.delete('/dict-bindings/{class_code}')
def delete_dict_binding(
    class_code: str,
    service: KnowledgeCenterService = Depends(get_knowledge_center_service),
):
    """删除绑定；内置种子行拒删（改为停用）。"""
    from app.services import dict_bindings

    try:
        dict_bindings.delete_binding(service.db, class_code)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return {'deleted': class_code}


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
            pack_id=payload.pack_id,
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
    page_size: int = Query(default=20, ge=1, le=100),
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


@router.get("/kg/nodes/{node_id}/disease-knowledge")
def get_disease_knowledge(
    node_id: str,
    service: KnowledgeCenterService = Depends(get_knowledge_center_service),
    rules=Depends(get_rule_generation_service),
    standards=Depends(get_basis_standard_service),
):
    try:
        graph = service.get_disease_graph(node_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="疾病节点不存在或尚未入图") from exc

    code = graph["disease_code"]
    if not code:
        return {**graph, "standards": [], "rules": []}

    def list_visible_items(list_page):
        items = []
        page = 1
        page_size = 100
        while True:
            result = list_page(disease_code=code, page=page, page_size=page_size)
            items.extend(result["items"])
            if not result["items"] or page * page_size >= result["total"]:
                return [item for item in items if item["status"] != "rejected"]
            page += 1

    return {
        **graph,
        "standards": list_visible_items(standards.list_standards),
        "rules": list_visible_items(rules.list_rules),
    }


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


@router.get("/kg/pending")
def list_kg_pending(
    doc_id: str | None = None,
    service: AiReviewService = Depends(get_ai_review_service),
):
    """待审核图谱条目（含 AI 建议列）。"""
    return service.list_pending(doc_id)
