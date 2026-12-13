"""知识资产库：图谱节点/关系/知识条目的查询、审核与人工增删改。"""

from fastapi import APIRouter, Depends, HTTPException

from app.api.deps import get_rule_generation_service
from app.api.knowledge.providers import (
    get_basis_standard_service,
    get_knowledge_center_service,
)
from app.schemas.knowledge import (
    GeneratedDataResponse,
    GraphMergeRequest,
    KgNodeUpdate,
    KgRelationshipCreate,
    KgRelationshipUpdate,
    KnowledgeItemUpdate,
    KnowledgeReviewRequest,
)
from app.services.knowledge_center.graph_queries import DEFAULT_GRAPH_PAGE_SIZE
from app.services.knowledge_center_service import KnowledgeCenterService

router = APIRouter()


@router.get("/generated", response_model=GeneratedDataResponse)
def generated(
    page: int = 1,
    page_size: int = 50,
    include_pending: bool = False,
    service: KnowledgeCenterService = Depends(get_knowledge_center_service),
):
    return service.list_generated(page=page, page_size=page_size, include_pending=include_pending)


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


@router.get("/kg/diseases")
def list_kg_diseases(
    keyword: str | None = None,
    doc_id: str | None = None,
    status: str = "all",
    service: KnowledgeCenterService = Depends(get_knowledge_center_service),
):
    """首屏病种全景总览列表：按病种汇总 1~4 跳节点/关系、标准/规则、汇总待审数与挂码率。"""
    return service.list_disease_overview(keyword=keyword, doc_id=doc_id, status=status)


@router.get("/kg/diseases/{node_id}/subgraph")
def get_kg_disease_subgraph(
    node_id: str,
    extra_disease_ids: str | None = None,
    max_depth: int = 4,
    service: KnowledgeCenterService = Depends(get_knowledge_center_service),
):
    """单病种（或联合多病种）的 1~4 跳完整全景子图 + 单项标准与组合规则。"""
    extras = [x.strip() for x in (extra_disease_ids or "").split(",") if x.strip()]
    try:
        return service.get_disease_subgraph(
            node_id,
            extra_disease_ids=extras or None,
            max_depth=max_depth,
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="病种节点不存在或已删除") from exc


@router.get("/kg/nodes/{node_id}/neighbors")
def get_kg_node_neighbors(
    node_id: str,
    exclude_ids: str | None = None,
    limit: int = 80,
    service: KnowledgeCenterService = Depends(get_knowledge_center_service),
):
    """按需展开任意节点的 1 跳邻居（供图谱画布跨病种/深层继续点击展开）。"""
    excludes = [x.strip() for x in (exclude_ids or "").split(",") if x.strip()]
    try:
        return service.get_node_neighbors_graph(
            node_id,
            exclude_ids=excludes or None,
            limit=limit,
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="节点不存在或已删除") from exc


@router.get("/kg/nodes")
def list_kg_nodes(
    page: int = 1,
    page_size: int = DEFAULT_GRAPH_PAGE_SIZE,
    status: str = "all",
    label: str | None = None,
    doc_id: str | None = None,
    keyword: str | None = None,
    exclude_id: str | None = None,
    include_summary: bool = True,
    ai_verdict: str | None = None,
    unattached_only: bool = False,
    service: KnowledgeCenterService = Depends(get_knowledge_center_service),
):
    """图谱节点实例分页列表（轻量查询，不含无关知识段落；兼作关系目标节点远程搜索）。"""
    return service.list_kg_nodes_page(
        page=page,
        page_size=page_size,
        status=status,
        label=label,
        doc_id=doc_id,
        keyword=keyword,
        exclude_id=exclude_id,
        include_summary=include_summary,
        ai_verdict=ai_verdict,
        unattached_only=unattached_only,
    )


@router.get("/kg/nodes/{node_id}")
def get_kg_node_detail(
    node_id: str,
    service: KnowledgeCenterService = Depends(get_knowledge_center_service),
):
    """单节点完整详情与 5 板块计数摘要（供审核工作台按需加载）。"""
    try:
        return service.get_kg_node_detail(node_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="节点不存在或已删除") from exc


@router.get("/kg/nodes/{node_id}/review-issues")
def list_kg_node_review_issues(
    node_id: str,
    page: int = 1,
    page_size: int = DEFAULT_GRAPH_PAGE_SIZE,
    kind: str | None = None,
    issue: str | None = None,
    keyword: str | None = None,
    service: KnowledgeCenterService = Depends(get_knowledge_center_service),
):
    try:
        return service.list_kg_node_review_issues(
            node_id, page=page, page_size=page_size, kind=kind, issue=issue, keyword=keyword
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="节点不存在或已删除") from exc


@router.get("/kg/nodes/{node_id}/related-nodes")
def list_kg_node_related_nodes(
    node_id: str,
    page: int = 1,
    page_size: int = DEFAULT_GRAPH_PAGE_SIZE,
    scope: str = "all",
    label: str | None = None,
    node_ids: str | None = None,
    keyword: str | None = None,
    service: KnowledgeCenterService = Depends(get_knowledge_center_service),
):
    """单节点的「关联节点」后端分页列表（含类别计数、中文关系名与实质问题分级）。"""
    try:
        return service.list_kg_node_related_nodes(
            node_id,
            page=page,
            page_size=page_size,
            scope=scope,
            label=label,
            node_ids=node_ids.split(",") if node_ids else None,
            keyword=keyword,
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="节点不存在或已删除") from exc


@router.get("/kg/nodes/{node_id}/relationships")
def list_kg_node_relationships(
    node_id: str,
    page: int = 1,
    page_size: int = DEFAULT_GRAPH_PAGE_SIZE,
    scope: str = "all",
    relation_type: str | None = None,
    direction: str | None = None,
    relation_id: str | None = None,
    status: str | None = None,
    keyword: str | None = None,
    service: KnowledgeCenterService = Depends(get_knowledge_center_service),
):
    """单节点的「关联关系」后端分页列表（含对端节点摘要、模板中文关系名与类型计数）。"""
    try:
        return service.list_kg_node_relationships(
            node_id,
            page=page,
            page_size=page_size,
            scope=scope,
            relation_type=relation_type,
            direction=direction,
            relation_id=relation_id,
            status=status,
            keyword=keyword,
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="节点不存在或已删除") from exc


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
            resolved_conflict_keys=payload.resolved_conflict_keys,
            adopted_property_sources=payload.adopted_property_sources,
            ai_adopted_fields=payload.ai_adopted_fields,
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        # 回归：非法 status 枚举必须以 400 暴露，不能 500。
        raise HTTPException(status_code=400, detail=str(exc)) from exc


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
            clear_review_flags=payload.clear_review_flags,
            confirm_claim=payload.confirm_claim,
            review_token=payload.review_token,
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
