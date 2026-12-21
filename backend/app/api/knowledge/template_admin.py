"""模板与字典绑定管理：知识包分组 / 字典绑定 / 字典类别配置 / 模板 CRUD 与闭包预览。"""

from typing import Any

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
    enabled_rule_categories: list[str] = []
    categories: list[str] | None = None
    dict_sources: list[str] | None = None
    default_template_id: str | None = None
    description: str | None = None


class TemplateGroupUpdateRequest(BaseModel):
    """局部更新知识包：仅显式传入的字段会生效，未传字段保持原值。"""

    name: str | None = None
    enabled_rule_categories: list[str] | None = None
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
def update_template_group(
    group_id: str,
    payload: TemplateGroupUpdateRequest,
    service=Depends(get_template_group_service),
):
    try:
        provided = payload.model_fields_set
        name = payload.name if ('name' in provided and payload.name is not None and payload.name.strip()) else None
        config: dict[str, Any] | None = None
        config_keys = ('categories', 'dict_sources', 'default_template_id', 'description', 'enabled_rule_categories')
        if any(k in provided for k in config_keys):
            config = {}
            if 'enabled_rule_categories' in provided:
                config['enabled_rule_categories'] = payload.enabled_rule_categories
            if 'categories' in provided:
                config['categories'] = payload.categories or []
            if 'dict_sources' in provided:
                config['dict_sources'] = payload.dict_sources or []
            if 'default_template_id' in provided:
                config['default_template_id'] = payload.default_template_id or ''
            if 'description' in provided:
                config['description'] = payload.description or ''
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


# ── 字典绑定（class_code → 字典类别 → 字典源）───────────────────────────

class DictBindingRequest(BaseModel):
    category: str
    dict_code: str | None = None
    dict_table: str | None = None
    dict_name: str | None = None
    dict_seq: str | None = None
    enabled: bool = True
    propagate_category: bool | None = None


class DictCategoryUpdateRequest(BaseModel):
    """Layer A：显式修改某个字典类别对应的业务字典身份。"""

    dict_code: str = ''
    dict_table: str = ''
    dict_name: str = ''
    dict_seq: str = ''


def _collect_graph_classes(db: Any) -> dict[str, str]:
    """聚合图谱元模型类清单（knowledge_templates 与 kg_node_classes 取并集，主表优先）。"""
    import json as _json

    graph_classes: dict[str, str] = {}
    with db.connect() as conn:
        try:
            for row in conn.execute('SELECT class_code, class_name FROM kg_node_classes'):
                code = str(row['class_code'] or '').strip()
                if code:
                    graph_classes[code] = str(row['class_name'] or '')
        except Exception:
            pass
        try:
            for row in conn.execute(
                "SELECT payload_json FROM knowledge_templates WHERE template_type = 'graph'"
            ):
                payload = _json.loads(row['payload_json'] or '{}')
                if not isinstance(payload, dict):
                    continue
                for nc in payload.get('node_classes') or payload.get('nodeClasses') or []:
                    if not isinstance(nc, dict):
                        continue
                    code = str(nc.get('classCode') or nc.get('class_code') or nc.get('code') or '').strip()
                    name = str(nc.get('className') or nc.get('class_name') or nc.get('name') or '').strip()
                    if code:
                        graph_classes[code] = name or graph_classes.get(code, '')
        except Exception:
            pass
    return graph_classes


@router.get('/dict-bindings')
def list_dict_bindings(service: KnowledgeCenterService = Depends(get_knowledge_center_service)):
    """绑定总览：类绑定行 + 按类别汇总（含来源/同步策略/词条数）+ 未绑定类 + 动态选项。"""
    from app.services import dict_bindings, dict_sources

    db = service.db
    bindings = dict_bindings.load_bindings(db)
    term_counts: dict[str, int] = {}
    last_imports: dict[str, str] = {}
    with db.connect() as conn:
        try:
            for row in conn.execute(
                'SELECT category, COUNT(*) AS n, MAX(updated_at) AS last_at '
                'FROM nlp_lexicon_terms GROUP BY category'
            ):
                cat = str(row['category'])
                term_counts[cat] = int(row['n'])
                last_imports[cat] = str(row['last_at'] or '')
        except Exception:
            pass
    graph_classes = _collect_graph_classes(db)
    cat_labels = dict_sources.category_labels()
    source_by_cat = {src['category']: src for src in dict_sources.source_list()}

    rows = [
        {
            'class_code': binding.class_code,
            'class_name': graph_classes.get(binding.class_code, ''),
            'category': binding.category,
            'category_label': cat_labels.get(binding.category, binding.category),
            'dict_code': binding.dict_code,
            'dict_table': binding.dict_table,
            'dict_name': binding.dict_name,
            'dict_seq': binding.dict_seq,
            'source': binding.source,
            'source_kind': binding.source_kind,
            'sync_mode': binding.sync_mode,
            'enabled': binding.enabled,
            'matchable': binding.matchable,
            'terms': term_counts.get(binding.category, 0),
            # 图谱元模型里有没有这个类；没有的是历史别名（迁移期留下的 label 映射）
            'in_graph': binding.class_code in graph_classes,
        }
        for binding in sorted(bindings.values(), key=lambda b: (b.category, b.class_code))
    ]

    categories: dict[str, dict[str, Any]] = {}
    for row in rows:
        cat = row['category']
        src_meta = source_by_cat.get(cat)
        entry = categories.setdefault(cat, {
            'category': cat,
            'label': cat_labels.get(cat, cat),
            'dict_code': '',
            'dict_name': '',
            'dict_table': '',
            'dict_seq': '',
            'source_kind': dict_sources.source_kind_for(cat, row['dict_code']),
            'oracle_source_code': src_meta['code'] if src_meta else '',
            'display_table': src_meta['display_table'] if src_meta else (row['dict_table'] or ''),
            'editable': cat in dict_sources.LOCAL_EDITABLE_CATEGORIES,
            'terms': term_counts.get(cat, 0),
            'last_import': last_imports.get(cat, ''),
            'classes': [],
            'enabled_classes': [],
            'disabled_classes': [],
            'matchable': False,
            'local_matchable': False,
            'sync_modes': [],
        })
        entry['classes'].append(row['class_code'])
        if row['enabled']:
            entry['enabled_classes'].append(row['class_code'])
            if row['dict_code']:
                entry['matchable'] = True
            elif row['source_kind'] == 'local_dict':
                entry['local_matchable'] = True
            if row['sync_mode'] != 'none' and row['sync_mode'] not in entry['sync_modes']:
                entry['sync_modes'].append(row['sync_mode'])
        else:
            entry['disabled_classes'].append(row['class_code'])
        if row['dict_code'] and not entry['dict_code']:
            entry.update({
                'dict_code': row['dict_code'],
                'dict_name': row['dict_name'],
                'dict_table': row['dict_table'],
                'dict_seq': row['dict_seq'],
                'source_kind': dict_sources.source_kind_for(cat, row['dict_code']),
            })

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
            'category_labels': cat_labels,
            'identities': dict_bindings.identity_options(),
            'sources': dict_sources.source_list(),
        },
        'stats': {
            'graph_classes': len(graph_classes),
            'bound_classes': len([r for r in rows if r['in_graph']]),
            'enabled_bound_classes': len([r for r in rows if r['in_graph'] and r['enabled']]),
            'alias_rows': len([r for r in rows if not r['in_graph']]),
            'matchable_classes': len([r for r in rows if r['in_graph'] and r['matchable']]),
            'local_dict_classes': len([r for r in rows if r['in_graph'] and r['enabled'] and r['source_kind'] == 'local_dict']),
            'unbound_classes': len(unbound),
            'terms': sum(term_counts.get(c['category'], 0) for c in categories.values()),
        },
    }


@router.put('/dict-bindings/categories/{category}')
def update_dict_category(
    category: str,
    payload: DictCategoryUpdateRequest,
    service: KnowledgeCenterService = Depends(get_knowledge_center_service),
):
    """Layer A：显式修改某个字典类别的业务字典身份，同步生效至该类别下全部绑定类。"""
    from app.services import dict_bindings

    try:
        return dict_bindings.update_category_identity(
            service.db,
            category,
            dict_code=payload.dict_code,
            dict_table=payload.dict_table,
            dict_name=payload.dict_name,
            dict_seq=payload.dict_seq,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.put('/dict-bindings/{class_code}')
def upsert_dict_binding(
    class_code: str,
    payload: DictBindingRequest,
    service: KnowledgeCenterService = Depends(get_knowledge_center_service),
):
    """Layer B：新增/修改一个类的字典绑定；未传 dict_code 时自动继承该 category 的字典身份。"""
    from app.services import dict_bindings

    provided = payload.model_fields_set
    dict_code_arg = payload.dict_code if 'dict_code' in provided else None
    try:
        binding, affected = dict_bindings.upsert_binding(
            service.db,
            class_code,
            category=payload.category,
            dict_code=dict_code_arg,
            dict_table=payload.dict_table if 'dict_table' in provided else None,
            dict_name=payload.dict_name if 'dict_name' in provided else None,
            dict_seq=payload.dict_seq if 'dict_seq' in provided else None,
            enabled=payload.enabled,
            propagate_category=payload.propagate_category,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {
        'class_code': binding.class_code,
        'category': binding.category,
        'dict_code': binding.dict_code,
        'dict_table': binding.dict_table,
        'dict_name': binding.dict_name,
        'dict_seq': binding.dict_seq,
        'source': binding.source,
        'source_kind': binding.source_kind,
        'sync_mode': binding.sync_mode,
        'enabled': binding.enabled,
        'matchable': binding.matchable,
        'affected_siblings': affected,
    }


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


# ── 图谱模板 CRUD 与闭包预览 ──────────────────────────────────────────────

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
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.delete("/templates/{template_id}")
def delete_template(template_id: str, service: KnowledgeCenterService = Depends(get_knowledge_center_service)):
    service.delete_template(template_id)
    return {"success": True}


@router.get("/templates", response_model=list[TemplateOut])
def list_templates(template_type: str | None = None, service: KnowledgeCenterService = Depends(get_knowledge_center_service)):
    return service.list_templates(template_type)


@router.get("/templates/{template_id}/closure")
def preview_template_closure(
    template_id: str,
    service: KnowledgeCenterService = Depends(get_knowledge_center_service),
):
    """预览以此图谱模板为抽取入口时，按关系自动闭包展开的完整类/关系及字典绑定覆盖情况。"""
    from app.services import dict_bindings

    try:
        tpl = service.get_template(template_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    if tpl.get("template_type") != "graph":
        raise HTTPException(status_code=400, detail="仅图谱模板支持闭包预览")

    payload = tpl.get("payload") or {}
    expanded = service._expand_graph_template_closure(payload)
    node_classes = expanded.get("node_classes") or []
    relations = expanded.get("relation_templates") or []

    bindings = dict_bindings.load_bindings(service.db)
    term_counts: dict[str, int] = {}
    with service.db.connect() as conn:
        try:
            for row in conn.execute("SELECT category, COUNT(*) AS n FROM nlp_lexicon_terms GROUP BY category"):
                term_counts[str(row["category"])] = int(row["n"])
        except Exception:
            pass

    root_codes = {
        str(nc.get("classCode") or nc.get("class_code") or nc.get("code") or "").strip()
        for nc in (payload.get("node_classes") or payload.get("nodeClasses") or [])
    }

    classes_out = []
    for nc in node_classes:
        code = str(nc.get("classCode") or nc.get("class_code") or nc.get("code") or "").strip()
        name = str(nc.get("className") or nc.get("class_name") or nc.get("name") or code).strip()
        b = bindings.get(code)
        active_b = b if (b is not None and b.enabled) else None
        classes_out.append({
            "class_code": code,
            "class_name": name,
            "is_root": code in root_codes,
            "property_count": len(nc.get("properties") or []),
            "category": active_b.category if active_b else "",
            "dict_code": active_b.dict_code if active_b else "",
            "dict_name": active_b.dict_name if active_b else "",
            "source_kind": active_b.source_kind if active_b else "unconfigured",
            "sync_mode": active_b.sync_mode if active_b else "none",
            "terms": term_counts.get(active_b.category, 0) if active_b else 0,
        })

    relations_out = [
        {
            "relation_code": str(rt.get("relationCode") or rt.get("relation_code") or rt.get("code") or "").strip(),
            "relation_name": str(rt.get("relationName") or rt.get("relation_name") or rt.get("name") or "").strip(),
            "source_class_code": str(rt.get("sourceClassCode") or rt.get("source_class_code") or "").strip(),
            "target_class_code": str(rt.get("targetClassCode") or rt.get("target_class_code") or "").strip(),
        }
        for rt in relations
    ]

    return {
        "template_id": template_id,
        "template_name": tpl.get("name") or "",
        "class_count": len(classes_out),
        "relation_count": len(relations_out),
        "classes": classes_out,
        "relations": relations_out,
    }
