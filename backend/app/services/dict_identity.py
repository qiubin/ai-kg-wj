"""Dictionary identity mapping — local label → business TableNameEnum.

.. deprecated:: 2026-11-20
   **生产路径已不再引用本模块。** 类 → 字典的绑定统一在
   :mod:`app.services.dict_bindings`（``dict_bindings`` 表）：抽取期码域和
   ``kg_nodes.dict_code`` 戳记都从表里取，加类只加一行数据。
   本模块的 ``DICT_IDENTITIES`` 与表内取值对 ``Disease`` 不一致
   （这里登记 ``K_DISEASE_DICT``，实际生效的是 ``K_ICD10_DICT``），
   保留仅为兼容测试与历史引用；同步侧 ``DICT_ID`` 查表仍由
   ``business_sync_service._DICT_ID_TABLES`` 决定。合并清理时一并处理。

Mirrors com.zoe.cdss.dict.enums.TableNameEnum (zoe-cdss-dict): every graph
node class maps to the business dictionary that owns it, so synced nodes
carry dictCode/dictName/dictNo in neo4j_node.PROPERTIES and downstream
systems can query by dictionary identity.

The enum packs (code, table, displayName, seq) per entry; only the four
fields used for sync are kept here.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class DictIdentity:
    dict_code: str   # TableNameEnum 枚举名，如 KNOWLEDGE_DRUG
    table: str       # 物理表，如 K_DRUG_DICT
    name: str        # 中文名，如 药品通用字典
    seq: str         # 枚举编号（业务侧分类号），如 "3"


# label（kg_nodes.label / knowledge_center 的归一 label）→ 字典身份。
# 疾病双字典说明：StandardDiagnosis/诊断ICD-10 → ICD10_DICT(7)；
# Disease/疾病 → K_DISEASE_DICT(2)，与 knowledge_center_service 的
# ICD10→StandardDiagnosis 归一口径一致。
DICT_IDENTITIES: dict[str, DictIdentity] = {
    "StandardDiagnosis": DictIdentity("ICD10_DICT", "K_ICD10_DICT", "ICD-10疾病标准字典", "7"),
    "Disease": DictIdentity("KNOWLEDGE_DISEASE", "K_DISEASE_DICT", "疾病分类", "2"),
    "Drug": DictIdentity("KNOWLEDGE_DRUG", "K_DRUG_DICT", "药品通用字典", "3"),
    # 2026-11 图谱单源：检验依据节点锚定 K_LAB_SUBITEM_DICT
    # （TableNameEnum.KNOWLEDGE_LAB_SUBITEM，业务侧 seq=14）。
    # ExamBasis 用本地所见字典（nlp_lexicon_terms category=exam_basis，
    # 见 app/services/exam_basis_dict.py）：无业务库物理表，同步时
    # DICT_ID 列不写（code 即 canonical 名，见 _DICT_ID_TABLES 注释）。
    "LabBasis": DictIdentity("KNOWLEDGE_LAB_SUBITEM", "K_LAB_SUBITEM_DICT", "检验项目指标", "14"),
    "LabCheck": DictIdentity("KNOWLEDGE_LAB_ITEM", "K_LAB_ITEM_DICT", "检验字典", "4"),
    "Check": DictIdentity("KNOWLEDGE_EXAM", "K_EXAM_ITEM_DICT", "检查字典", "5"),
    "Symptom": DictIdentity("KNOWLEDGE_SYMPTOM", "K_SYMPTOM_DICT", "症状字典", "6"),
    "Operation": DictIdentity("KNOWLEDGE_OPERATION", "K_OPERATION_HANDLE_DICT", "ICD-9手术标准字典", "11"),
    "Treatment": DictIdentity("KNOWLEDGE_TREATMENT", "K_TREATMENT_DICT", "治疗字典", "12"),
}

# 中文 label → 归一 label（复用 knowledge_center_service 的归一口径的子集）。
_LABEL_ALIASES = {
    "疾病": "Disease",
    "标准诊断": "StandardDiagnosis",
    "诊断ICD-10": "StandardDiagnosis",
    "ICD10": "StandardDiagnosis",
    "ICD10诊断项": "StandardDiagnosis",
    "药品": "Drug",
    "药品项目": "Drug",
    "检验项目": "LabCheck",
    "检验依据": "LabBasis",
    "检验细项": "LabBasis",
    "LabSubitem": "LabBasis",
    "检查项目": "Check",
    "检查依据": "ExamBasis",
    "检查发现": "ExamBasis",
    "ExamObservation": "ExamBasis",
    "症状": "Symptom",
    "手术项目": "Operation",
    "治疗项目": "Treatment",
}


def dict_identity_for(label: str) -> DictIdentity | None:
    """Resolve a node label to its owning dictionary, None when unmapped."""
    if not label:
        return None
    normalized = _LABEL_ALIASES.get(label.strip(), label.strip())
    return DICT_IDENTITIES.get(normalized)


def dict_properties(label: str) -> dict[str, str]:
    """Dictionary-identity properties for neo4j_node.PROPERTIES (may be empty)."""
    identity = dict_identity_for(label)
    if identity is None:
        return {}
    return {
        "dictCode": identity.dict_code,
        "dictTable": identity.table,
        "dictName": identity.name,
        "dictNo": identity.seq,
    }

# 枚举名 → DictIdentity 反查（同步期 AC 匹配结果优先于 label 推断时用）。
DICT_IDENTITIES_BY_CODE: dict[str, DictIdentity] = {
    identity.dict_code: identity for identity in DICT_IDENTITIES.values()
}
