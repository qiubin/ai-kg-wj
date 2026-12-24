"""Field definitions shared by graph prompts, validation and template import."""

import math
import re
from typing import Any

from jsonschema import Draft202012Validator


FIELD_TYPES = {
    "string": "string", "textarea": "string", "select": "string",
    "number": "number", "integer": "integer", "boolean": "boolean",
}
RESERVED_CODES = {"source", "evidence", "__proto__", "constructor", "prototype"}


def relation_template_key(relation: dict[str, Any]) -> tuple[str, str, str]:
    return (
        str(relation.get("relationCode") or relation.get("relation_code") or relation.get("code") or "").strip(),
        str(relation.get("sourceClassCode") or relation.get("source_class_code") or "").strip(),
        str(relation.get("targetClassCode") or relation.get("target_class_code") or "").strip(),
    )


def add_default_relation_properties(relation: dict[str, Any]) -> bool:
    key = relation_template_key(relation)
    if "rel_properties" not in relation and key == (
        "TREATMENT_PALN_HAS_DRUG", "TREATMENT_PALN", "Drug"
    ):
        relation["rel_properties"] = [
            {"code": "usage_note", "name": "用药说明", "type": "textarea", "order": 1},
        ]
        return True
    if "rel_properties" not in relation and key == (
        "DISEASE_HAS_DIFFERENTIAL", "Disease", "Disease"
    ):
        from app.templating.v3_graph_schema import get_differential_rel_properties

        relation["rel_properties"] = get_differential_rel_properties()
        return True
    return False


def relation_property_schema(relation: dict[str, Any]) -> dict[str, Any]:
    definitions = relation.get("rel_properties", [])
    relation_code = relation_template_key(relation)[0]
    if not isinstance(definitions, list):
        raise ValueError(f"关系 {relation_code} 的属性定义必须为列表")
    fields: dict[str, Any] = {}
    for definition in definitions:
        if not isinstance(definition, dict):
            raise ValueError(f"关系 {relation_code} 的属性定义必须为对象")
        code = str(definition.get("code") or definition.get("id") or "").strip()
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", code) or code in RESERVED_CODES:
            raise ValueError(f"关系 {relation_code} 的属性编码无效或为系统保留字段：{code}")
        if code in fields:
            raise ValueError(f"关系 {relation_code} 的属性编码重复：{code}")
        field_type = str(definition.get("type") or definition.get("field_type") or "string")
        if field_type not in FIELD_TYPES:
            raise ValueError(f"关系属性 {code} 的类型不受支持：{field_type}")
        name = str(definition.get("name") or definition.get("label") or code).strip()
        field = {"type": FIELD_TYPES[field_type], "description": name or code}
        if field_type == "select" and "options" in definition:
            options = definition["options"]
            if not isinstance(options, list) or not options or not all(
                isinstance(option, str) and option.strip() for option in options
            ) or len(set(options)) != len(options):
                raise ValueError(f"关系属性 {code} 的选项必须为非空且不重复的文本")
            field["enum"] = options
        fields[code] = field
    return fields


def relation_fields_for_edge(schemas: dict, code: str, source: str, target: str) -> dict[str, Any] | None:
    for key in ((code, source, target), (code, source, ""), (code, "", target), (code, "", "")):
        if key in schemas:
            return schemas[key]
    return None


def valid_relation_property(value: Any, schema: dict[str, Any]) -> bool:
    if isinstance(value, str) and not value.strip():
        return False
    if isinstance(value, float) and not math.isfinite(value):
        return False
    return Draft202012Validator(schema).is_valid(value)
