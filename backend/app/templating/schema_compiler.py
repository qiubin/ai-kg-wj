"""Template -> JSON Schema compiler (Schema-First).

Compiles a knowledge template payload into a strict JSON Schema that is sent
to the LLM via `response_format: json_schema`, so the model is constrained at
decode time to the exact template structure.

Priority:
1. payload["schema"] — explicit schema authored by the user (JSON Schema subset)
2. payload["properties"] / payload["catalog"] — legacy form, auto-compiled
   (label -> title, description -> description, constraint -> maxLength /
   pattern, example_value -> examples, field_type -> type)
3. payload["document_fields"] — document-level metadata fields, compiled into
   a separate `document_meta` object (one LLM call for the whole document)
"""

from __future__ import annotations

import re
from typing import Any

from app.templating.graph_relation_properties import relation_property_schema

# Constraint keywords understood in the legacy `constraint` string.
_MAX_LENGTH_PATTERN = re.compile(r"(?:不超过|最多|≤|<=)\s*(\d+)\s*(?:字|个|字符)?")
_ENUM_PATTERN = re.compile(r"(?:取值为|只能是|enum|枚举)[：:]\s*(.+)")


def compile_knowledge_schema(
    payload: dict[str, Any],
    include_document_meta: bool = True,
) -> dict[str, Any] | None:
    """Compile a knowledge template payload into an OpenAI json_schema dict.

    `include_document_meta=False` produces the schema used for per-segment
    extraction calls (properties + content only); the document-level call
    uses the full schema so `document_meta` is extracted exactly once.

    Returns None when there is nothing to constrain (empty template) so the
    caller can fall back to plain json_mode.
    """
    explicit = payload.get("schema")
    if isinstance(explicit, dict) and explicit.get("properties"):
        return _wrap_schema("knowledge_extract", explicit)

    props, prop_required = _compile_properties(payload.get("properties") or [])
    sections, section_required = _compile_sections(payload.get("catalog") or [])
    doc_fields, doc_required = _compile_document_fields(payload.get("document_fields") or [])
    required_fields = set(payload.get("required_fields") or [])

    schema: dict[str, Any] = {
        "type": "object",
        "properties": {},
        "required": [],
        "additionalProperties": False,
    }

    if doc_fields and include_document_meta:
        schema["properties"]["document_meta"] = {
            "type": "object",
            "properties": doc_fields,
            "required": doc_required or list(doc_fields.keys()),
            "additionalProperties": False,
        }
        schema["required"].append("document_meta")

    if props:
        required_props = [pid for pid in prop_required if pid in props] or list(props.keys())
        schema["properties"]["properties"] = {
            "type": "object",
            "properties": props,
            "required": required_props,
            "additionalProperties": False,
        }
        schema["required"].append("properties")

    if sections:
        required_sections = [sid for sid in section_required if sid in sections] or list(sections.keys())
        schema["properties"]["content"] = {
            "type": "object",
            "properties": sections,
            "required": required_sections,
            "additionalProperties": False,
        }
        schema["required"].append("content")

    # Merge template-level required_fields into the relevant object.
    if required_fields:
        for key in ("properties", "content", "document_meta"):
            obj = schema["properties"].get(key)
            if obj is None:
                continue
            merged = list(dict.fromkeys([*obj.get("required", []), *[
                f for f in required_fields if f in (obj.get("properties") or {})
            ]]))
            obj["required"] = merged or list((obj.get("properties") or {}).keys())

    if not schema["properties"]:
        return None
    return _wrap_schema("knowledge_extract", schema)


def compile_graph_schema(
    node_classes: list[dict[str, Any]],
    relation_templates: list[dict[str, Any]],
) -> dict[str, Any]:
    """Compile graph template node/relation definitions into a strict schema."""
    node_props: dict[str, Any] = {
        "label": {"type": "string", "description": "实体类型，必须是给定类型之一"},
        "name": {"type": "string", "description": "实体名称，与原文一致"},
    }
    rel_props: dict[str, Any] = {
        "start": {"type": "string"},
        "type": {"type": "string", "description": "关系类型，必须是给定类型之一"},
        "end": {"type": "string"},
        "evidence": {"type": "string", "description": "支持该关系的原文原句"},
    }
    labels = [str(nc.get("classCode") or nc.get("code") or nc.get("label") or "") for nc in node_classes]
    labels = [l for l in labels if l]
    rels = [str(rt.get("relationCode") or rt.get("code") or rt.get("type") or "") for rt in relation_templates]
    rels = [r for r in rels if r]
    if labels:
        node_props["label"]["enum"] = labels
    if rels:
        rel_props["type"]["enum"] = rels

    edge_fields: dict[str, list[dict[str, Any]]] = {}
    for relation in relation_templates:
        for code, schema in relation_property_schema(relation).items():
            variants = edge_fields.setdefault(code, [])
            if schema not in variants:
                variants.append(schema)
    if edge_fields:
        rel_props["properties"] = {
            "type": "object",
            "properties": {
                code: variants[0] if len(variants) == 1 else {"anyOf": variants}
                for code, variants in edge_fields.items()
            },
            # 回归背景：OpenAI strict 模式要求每个对象都枚举 required
            # （含全部属性键），嵌套对象缺 required 会被 400 拒绝。
            "required": list(edge_fields.keys()),
            "additionalProperties": False,
        }

    # Node attributes: union of extractable property codes declared by every
    # node class (platform-managed identity/lifecycle fields are excluded).
    # Optional per node — the model fills only what the source text supports.
    system_props = {
        "id", "code", "name", "entityType", "status", "schema_version",
        "source", "valid_from", "valid_to", "display_name",
    }
    prop_union: dict[str, Any] = {}
    for nc in node_classes:
        for p in nc.get("properties") or []:
            prop_code = str(p.get("code") or p.get("id") or "")
            if not prop_code or prop_code in system_props:
                continue
            prop_union.setdefault(prop_code, {
                "type": "string",
                "description": str(p.get("label") or p.get("name") or prop_code) + "，原文没有则留空",
            })
    if prop_union:
        node_props["properties"] = {
            "type": "object",
            "properties": prop_union,
            "additionalProperties": False,
            # 回归背景：同上，strict 模式嵌套对象需枚举全部属性键为 required。
            "required": list(prop_union.keys()),
            "description": "实体属性，只填原文中明确出现的信息，找不到留空字符串",
        }

    schema = {
        "type": "object",
        "properties": {
            "nodes": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": node_props,
                    "required": ["label", "name"],
                    "additionalProperties": False,
                },
            },
            "relationships": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": rel_props,
                    "required": ["start", "type", "end", "properties"] if edge_fields else ["start", "type", "end"],
                    "additionalProperties": False,
                },
            },
        },
        "required": ["nodes", "relationships"],
        "additionalProperties": False,
    }
    return _wrap_schema("graph_extract", schema)


def compile_document_meta_schema(payload: dict[str, Any]) -> dict[str, Any] | None:
    """Schema for the standalone document-level metadata call (one per doc)."""
    doc_fields, doc_required = _compile_document_fields(payload.get("document_fields") or [])
    if not doc_fields:
        return None
    schema = {
        "type": "object",
        "properties": {
            "document_meta": {
                "type": "object",
                "properties": doc_fields,
                "required": doc_required or list(doc_fields.keys()),
                "additionalProperties": False,
            }
        },
        "required": ["document_meta"],
        "additionalProperties": False,
    }
    return _wrap_schema("document_meta", schema)


def _wrap_schema(name: str, schema: dict[str, Any]) -> dict[str, Any]:
    return {"name": name, "strict": True, "schema": schema}


# ── compilers for legacy template fields ──

def _compile_properties(properties: list[dict[str, Any]]) -> tuple[dict[str, Any], list[str]]:
    compiled: dict[str, Any] = {}
    required: list[str] = []
    for prop in properties:
        pid = str(prop.get("id") or "").strip()
        if not pid:
            continue
        field: dict[str, Any] = {}
        field["type"] = _field_type(prop.get("field_type"))
        label = str(prop.get("label") or pid)
        desc = str(prop.get("description") or "")
        field["title"] = label
        if desc:
            field["description"] = f"{label}：{desc}"
        else:
            field["description"] = label
        _apply_constraint(field, str(prop.get("constraint") or ""))
        example = str(prop.get("example_value") or "")
        if example:
            field["examples"] = [example]
        if prop.get("required"):
            required.append(pid)
        compiled[pid] = field
    return compiled, required


def _compile_sections(catalog: list[dict[str, Any]]) -> tuple[dict[str, Any], list[str]]:
    compiled: dict[str, Any] = {}
    required: list[str] = []
    for item in catalog:
        sid = str(item.get("id") or "").strip()
        if not sid:
            continue
        label = str(item.get("label") or sid)
        field: dict[str, Any] = {
            "type": "string",
            "title": label,
            "description": f"{label}：完整段落或长文本，来源于原文",
        }
        max_len = item.get("max_length")
        if max_len:
            field["maxLength"] = int(max_len)
        if item.get("required"):
            required.append(sid)
        compiled[sid] = field
    return compiled, required


def _compile_document_fields(document_fields: list[dict[str, Any]]) -> tuple[dict[str, Any], list[str]]:
    return _compile_properties(document_fields)


def _field_type(raw: Any) -> str:
    value = str(raw or "string").strip().lower()
    mapping = {
        "str": "string", "string": "string", "文本": "string",
        "int": "integer", "integer": "integer", "整数": "integer",
        "number": "number", "float": "number", "小数": "number",
        "bool": "boolean", "boolean": "boolean", "布尔": "boolean",
    }
    return mapping.get(value, "string")


def _apply_constraint(field: dict[str, Any], constraint: str) -> None:
    if not constraint:
        return
    m = _MAX_LENGTH_PATTERN.search(constraint)
    if m and field.get("type") == "string":
        field["maxLength"] = int(m.group(1))
    m = _ENUM_PATTERN.search(constraint)
    if m:
        parts = [p.strip() for p in re.split(r"[、,，/]", m.group(1)) if p.strip()]
        if parts:
            field["enum"] = parts
