"""图谱模板内置定义（2026-11 精简版）。

历史：这里曾有 46 个 V3.0 标准模板（专科/疾病大类/基因/器械…），2026-10-09
业务库模板（tpl_biz_*）接入后整族弃用，2026-11-04 清理删除——运行库
knowledge_templates 只保留 biz 14 个 + 检验/检查依据两个，页面与抽取均以
库为准，代码不再携带死模板。

现仅定义检验/检查依据模型（2026-11 图谱单源改造，合并式）：
- 依据节点是纯概念（code/name），全图共享一份；
- 方向/极性、指南引句、出处、角色、强度在 DISEASE_HAS_*_BASIS 边属性上
  （消费方：CDSS recommendBasis Cypher 按 r.direction/r.evidence_text/... 读）；
- LabBasis.code = K_LAB_SUBITEM_DICT.CODE；ExamBasis.code = 归一所见名；
  红线：不引入 K_EXAM_OBSERVATION_DICT。

注意：依据模板的节点属性允许在模板管理页人工调整，页面保存直接写
knowledge_templates 表——表里的版本优先于本文件。
"""

from typing import Any


def make_prop(
    code: str,
    name: str,
    order: int,
    field_type: str = "string",
    display: str = "展示",
    options: list[str] | None = None,
) -> dict[str, Any]:
    prop: dict[str, Any] = {
        "id": code,
        "code": code,
        "label": name,
        "name": name,
        "order": order,
        "field_type": field_type,
        "type": field_type,
        "display": display,
    }
    if options is not None:
        prop["options"] = list(options)
    return prop


def make_rel(code: str, name: str, source: str, target: str, order: int) -> dict[str, Any]:
    return {
        "relationCode": code,
        "relation_code": code,
        "relationName": name,
        "relation_name": name,
        "sourceClassCode": source,
        "source_class_code": source,
        "targetClassCode": target,
        "target_class_code": target,
        "order": order,
    }


def get_lab_basis_rel_properties(start_order: int = 1) -> list[dict[str, Any]]:
    """检验依据边属性（属性在边不在节点）。"""
    return [
        make_prop("direction", "方向", start_order + 0, "select", "展示"),
        make_prop("evidence_text", "指南引句", start_order + 1, "textarea", "展示"),
        make_prop("source_name", "出处", start_order + 2, "string", "展示"),
        make_prop("role", "角色", start_order + 3, "select", "展示"),
        make_prop("strength", "强度", start_order + 4, "number", "展示"),
    ]


def get_exam_basis_rel_properties(start_order: int = 1) -> list[dict[str, Any]]:
    """检查依据边属性：polarity 替代 direction，其余同检验。"""
    return [
        make_prop("polarity", "极性", start_order + 0, "select", "展示"),
        make_prop("evidence_text", "指南引句", start_order + 1, "textarea", "展示"),
        make_prop("source_name", "出处", start_order + 2, "string", "展示"),
        make_prop("role", "角色", start_order + 3, "select", "展示"),
        make_prop("strength", "强度", start_order + 4, "number", "展示"),
    ]


def make_basis_rel(
    code: str, name: str, source: str, target: str, order: int,
    rel_properties: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """依据关系：make_rel + 边属性定义（rel_properties 供抽取提示词/审核展示）。"""
    rel = make_rel(code, name, source, target, order)
    rel["rel_properties"] = rel_properties or []
    return rel


def _lab_basis_rel() -> dict[str, Any]:
    return make_basis_rel(
        "DISEASE_HAS_LAB_BASIS", "疾病有检验依据", "Disease", "LabBasis", 13,
        get_lab_basis_rel_properties(),
    )


def _exam_basis_rel() -> dict[str, Any]:
    return make_basis_rel(
        "DISEASE_HAS_EXAM_BASIS", "疾病有检查依据", "Disease", "ExamBasis", 12,
        get_exam_basis_rel_properties(),
    )


def _lab_basis_template() -> dict[str, Any]:
    return {
        "id": "tpl_v3_lab_basis",
        "name": "检验依据",
        "node_classes": [{
            # 节点只有 code/name：code=K_LAB_SUBITEM_DICT.CODE（如 3193），
            # 字典锚定挂标准码；方向/引句/出处/权重在依据边属性上。
            "classCode": "LabBasis",
            "className": "检验依据",
            "properties": [
                make_prop("code", "代码", 1, "string", "展示"),
                make_prop("name", "名称", 2, "string", "展示"),
            ],
        }],
        "relation_templates": [
            _lab_basis_rel(),
            make_rel("supported_by_evidence", "知识有证据支撑", "LabBasis", "Evidence", 3),
        ],
    }


def _exam_basis_template() -> dict[str, Any]:
    return {
        "id": "tpl_v3_exam_basis",
        "name": "检查依据",
        "node_classes": [{
            # 节点只有 code/name：code=归一所见名（如 st段抬高），全图共享一份；
            # 极性/引句/出处/权重在依据边属性上。
            # 红线：不引入 K_EXAM_OBSERVATION_DICT，词表即节点自身 code/name。
            "classCode": "ExamBasis",
            "className": "检查依据",
            "properties": [
                make_prop("code", "代码", 1, "string", "展示"),
                make_prop("name", "名称", 2, "string", "展示"),
            ],
        }],
        "relation_templates": [
            _exam_basis_rel(),
            make_rel("supported_by_evidence", "知识有证据支撑", "ExamBasis", "Evidence", 2),
        ],
    }


def build_v3_graph_templates() -> list[dict[str, Any]]:
    """内置图谱模板集：仅检验/检查依据两个（其余模板以库为准）。"""
    return [_exam_basis_template(), _lab_basis_template()]


def basis_relation_codes() -> set[str]:
    """依据关系码集合（同步侧断言/归一层校验用）。"""
    return {"DISEASE_HAS_LAB_BASIS", "DISEASE_HAS_EXAM_BASIS"}


DIFFERENTIAL_RELATION_CODE = "DISEASE_HAS_DIFFERENTIAL"


def get_differential_rel_properties(start_order: int = 1) -> list[dict[str, Any]]:
    """鉴别诊断边属性（Disease -> Disease 指向待鉴别病，要点与依据落在边上）。"""
    return [
        make_prop("priority", "鉴别优先级", start_order + 0, "select", "展示", options=["MUST_RULE_OUT", "COMMON"]),
        make_prop("overlap_points", "共同表现", start_order + 1, "string", "展示"),
        make_prop("diff_points", "核心鉴别要点", start_order + 2, "textarea", "展示"),
        make_prop("key_tests", "关键区分检查/检验", start_order + 3, "string", "展示"),
        make_prop("evidence_text", "指南引句", start_order + 4, "textarea", "展示"),
        make_prop("source_name", "出处", start_order + 5, "string", "展示"),
    ]


def make_differential_rel(order: int = 29) -> dict[str, Any]:
    """构建 Disease -> Disease 鉴别诊断关系模板定义。"""
    return make_basis_rel(
        DIFFERENTIAL_RELATION_CODE,
        "鉴别诊断",
        "Disease",
        "Disease",
        order,
        get_differential_rel_properties(),
    )


def differential_relation_codes() -> set[str]:
    """鉴别诊断关系码集合。"""
    return {DIFFERENTIAL_RELATION_CODE}
