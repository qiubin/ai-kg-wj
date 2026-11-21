"""模板与字典绑定管理：知识包分组 / 字典绑定 / 模板 CRUD。"""

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from app.api.knowledge.providers import (
    get_knowledge_center_service,
    get_template_group_service,
)
from app.schemas.knowledge import TemplateCreate, TemplateOut
from app.services.knowledge_center_service import KnowledgeCenterService

router = APIRouter()


class TemplateGroupRequest(BaseModel):
    name: str
    categories: list[str] | None = None
    dict_sources: list[str] | None = None
    default_template_id: str | None = None
    description: str | None = None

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
