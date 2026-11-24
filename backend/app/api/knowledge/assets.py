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
