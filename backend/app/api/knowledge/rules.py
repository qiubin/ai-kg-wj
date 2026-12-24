"""规则中心：组合规则起草/审批 + 检验检查依据标准判定。"""

from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from app.api.deps import get_rule_generation_service
from app.api.knowledge.providers import (
    get_basis_standard_service,
    get_rule_category_config_service,
)

router = APIRouter()


# ── 规则分类证据来源配置（rule_category_configs）────────────────────
# 分类固定为内置的 suspected / differential；页面唯一可改的是「启用哪些证据来源」。

class RuleCategoryConfigUpdateRequest(BaseModel):
    enabled_item_kinds: list[str]


@router.get("/rule-category-configs")
def list_rule_category_configs(
    disease_code: str | None = None,
    service=Depends(get_rule_category_config_service),
    rule_service=Depends(get_rule_generation_service),
):
    """每个分类附各来源实时统计（可用数按内置入选规则现算）；传 disease_code 时仅统计该病种。"""
    return {"items": _with_stats(service, rule_service, service.list_configs(), disease_code=disease_code)}


@router.get("/rule-leaf-kinds")
def list_rule_leaf_kinds(
    disease_code: str | None = None,
    service=Depends(get_rule_category_config_service),
    rule_service=Depends(get_rule_generation_service),
):
    """全部候选证据来源（含未接入引擎的登记项），附各来源统计，供配置页渲染选项。"""
    stats = service.source_stats(rule_service.evidence_eligible_counts("suspected", disease_code=disease_code))
    return {"items": [{**src, "stats": stats.get(src["kind"], {})} for src in service.list_sources()]}


def _with_stats(
    service,
    rule_service,
    configs: list[dict[str, Any]],
    *,
    disease_code: str | None = None,
) -> list[dict[str, Any]]:
    out = []
    for cfg in configs:
        cat = str(cfg.get("category") or "suspected").lower()
        try:
            eligible = rule_service.evidence_eligible_counts(cat, disease_code=disease_code)
        except Exception:  # 统计失败不影响配置读取
            eligible = {}
        enriched = {**cfg, "stats": service.source_stats(eligible, rule_category=cat)}
        if cat == "differential":
            try:
                enriched["differential_stats"] = rule_service.differential_edge_stats(disease_code=disease_code)
            except Exception:
                enriched["differential_stats"] = {"edges_total": 0, "edges_active": 0, "eligible": 0, "rules_count": 0}
        out.append(enriched)
    return out


@router.put("/rule-category-configs/{category}")
def update_rule_category_config(
    category: str,
    payload: RuleCategoryConfigUpdateRequest,
    service=Depends(get_rule_category_config_service),
):
    try:
        return service.update_config(category, payload.model_dump())
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/rule-category-configs/{category}/reset")
def reset_rule_category_config(
    category: str,
    service=Depends(get_rule_category_config_service),
):
    try:
        return service.reset_config(category)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


# ── 组合规则（generated_rules）───────────────────────────────────


class RuleGenerateRequest(BaseModel):
    doc_id: str | None = None
    disease_code: str | None = None
    rule_category: str | None = None


class RuleLeafInput(BaseModel):
    edge_id: str | None = None
    group_no: int | None = None
    leaf_role: str | None = None
    item_kind: str | None = None
    item_code: str | None = None
    item_name: str | None = None
    standard_id: str | None = None
    judgment: dict[str, Any] | None = None
    evidence_text: str | None = None
    source_name: str | None = None
    source_phrase: str | None = None


class RuleSaveRequest(BaseModel):
    disease_code: str
    disease_name: str | None = None
    rule_category: str = "suspected"
    target_disease_code: str | None = None
    target_disease_name: str | None = None
    priority: str | None = None
    diff_summary: str | None = None
    leaves: list[RuleLeafInput]
    logic_mode: str = "k_of_n"
    min_hit: int | None = None
    tier: str = "confirm"
    boost_score: int | None = None
    llm_reason: str | None = None
    approve: bool = False


class RuleSimulateFinding(BaseModel):
    code: str
    name: str = ""
    leaf_index: int | None = None
    leaf_role: str = ""
    available: bool = True
    dir: str = ""                        # POS/NEG/HIGH/LOW（回报方向）
    value: float | None = None           # 定量实测值
    ref_upper: float | None = None       # 回报参考上限（缺失=待查，不默认）
    ref_lower: float | None = None
    unit: str = ""


class RuleSimulateRequest(BaseModel):
    population_scope: str = ""
    rule_id: str
    findings: list[RuleSimulateFinding]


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
            rule_stats = await service.generate_for_doc(
                payload.doc_id, rule_category=payload.rule_category
            )
        else:
            rule_stats = await service.generate_all(
                disease_code=payload.disease_code,
                rule_category=payload.rule_category,
            )
        return {**rule_stats, "standards_created": std_stats.get("created", 0), "standards_staled": std_stats.get("staled", 0)}
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"规则起草失败: {exc}") from exc


@router.get("/generated-rules/unused-evidence")
def list_unused_evidence(disease_code: str, rule_category: str, service=Depends(get_rule_generation_service)):
    from app.services.rule_coverage import unused_evidence
    if not disease_code.strip() or rule_category not in {"suspected", "differential"}:
        raise HTTPException(status_code=422, detail="请指定病种和规则分类")
    return {"items": unused_evidence(service, disease_code.strip(), rule_category)}


@router.get("/generated-rules/candidates")
def list_disease_rule_candidates(
    disease_code: str,
    rule_category: str = "suspected",
    service=Depends(get_rule_generation_service),
):
    return {"items": service.list_disease_candidates(disease_code, rule_category=rule_category)}


@router.get("/generated-rules")
def list_rule_drafts(
    doc_id: str | None = None,
    status: str | None = None,
    disease_code: str | None = None,
    rule_category: str | None = None,
    page: int = 1,
    exclude_rejected: bool = False,
    page_size: int = 20,
    service=Depends(get_rule_generation_service),
):
    return service.list_rules(
        doc_id=doc_id,
        status=status,
        disease_code=disease_code,
        rule_category=rule_category,
        page=page,
        page_size=page_size,
        exclude_rejected=exclude_rejected,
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


@router.post("/generated-rules/simulate")
def simulate_rule_draft(payload: RuleSimulateRequest, service=Depends(get_rule_generation_service)):
    """规则试算：逐叶 {matched,detail} + 汇总；求值全部走 judgment.evaluate_judgment。"""
    result = service.simulate_rule(
        payload.rule_id, [f.model_dump() for f in payload.findings], population_scope=payload.population_scope
    )
    if result is None:
        raise HTTPException(status_code=404, detail="规则不存在")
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
    exclude_rejected: bool = False,
    page_size: int = 200,
    service=Depends(get_basis_standard_service),
):
    return service.list_standards(status=status, disease_code=disease_code, page=page, page_size=page_size, exclude_rejected=exclude_rejected)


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
        raise HTTPException(status_code=400, detail=result.get("error") or "仅 pending/stale 状态可审批")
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
