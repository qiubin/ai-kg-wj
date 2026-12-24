"""Dictionary source & identity registry — the single authority for imports,
AC matching options, UI metadata, and business-DB DICT_ID sync.

三种字典来源统一在此登记，前后端均由此派生，不再多处硬编码：

- 字典码表源（``oracle_dict``，``K_*_DICT``）：标准码表，code/name 两列，``VALID_FLAG = '1'``；
- 知识表派生源（``oracle_knowledge``，如中医 ``K_KNOWLEDGE TYPE=24``）：
  code = 业务库 ``ID``，别名从 ``CONTENT`` JSON 的「别名」属性 + 名称剥《出处》派生；
- 本地词典源（``local_dict``，如 ``exam_basis``）：无业务库物理表，词条维护在本地镜像表，
  同步时将别名回写 ``K_DICT_MAPPING_WORDS``。
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class DictTableSource:
    """标准字典码表源（Oracle K_*_DICT）。"""

    table: str
    code_col: str
    name_col: str
    category: str
    label: str
    dict_seq: str = ""
    dict_name: str = ""


@dataclass(frozen=True)
class KnowledgeTableSource:
    """知识条目表派生源（Oracle K_KNOWLEDGE 按 TYPE 过滤）。"""

    table: str
    type_filter: str
    category: str
    label: str
    name_field: str = "NAME"
    content_field: str = "CONTENT"
    dict_seq: str = ""
    dict_name: str = ""


@dataclass(frozen=True)
class LocalDictSource:
    """本地权威词典（业务库无对应字典表，本地可增删改）。"""

    category: str
    label: str
    description: str = ""


@dataclass(frozen=True)
class SyncDictTarget:
    """同步回业务库写 neo4j_node.DICT_ID / DICT_NAME 的查表目标。"""

    table: str
    code_col: str
    type_filter: str | None = None
    source_kind: str = "oracle_dict"
    name_col: str = "NAME"


DICT_TABLE_SOURCES: dict[str, DictTableSource] = {
    "ICD10_DICT": DictTableSource(
        "K_ICD10_DICT", "CODE", "NAME", "disease", "ICD10 疾病",
        dict_seq="7", dict_name="ICD-10疾病标准字典",
    ),
    "KNOWLEDGE_DRUG": DictTableSource(
        "K_DRUG_DICT", "CODE", "NAME", "drug", "药品",
        dict_seq="3", dict_name="药品通用字典",
    ),
    "KNOWLEDGE_SYMPTOM": DictTableSource(
        "K_SYMPTOM_DICT", "CODE", "NAME", "symptom", "症状",
        dict_seq="6", dict_name="症状字典",
    ),
    "KNOWLEDGE_LAB_ITEM": DictTableSource(
        "K_LAB_ITEM_DICT", "CODE", "NAME", "lab", "检验项目",
        dict_seq="4", dict_name="检验字典",
    ),
    "KNOWLEDGE_LAB_SUBITEM": DictTableSource(
        "K_LAB_SUBITEM_DICT", "CODE", "NAME", "lab_subitem", "检验项目指标",
        dict_seq="14", dict_name="检验项目指标",
    ),
    "KNOWLEDGE_EXAM": DictTableSource(
        "K_EXAM_ITEM_DICT", "CODE", "NAME", "exam", "检查项目",
        dict_seq="5", dict_name="检查字典",
    ),
    "KNOWLEDGE_TREATMENT": DictTableSource(
        "K_TREATMENT_DICT", "CODE", "NAME", "treatment", "治疗",
        dict_seq="12", dict_name="治疗字典",
    ),
    "KNOWLEDGE_OPERATION": DictTableSource(
        "K_OPERATION_HANDLE_DICT", "CODE", "NAME", "procedure", "手术/操作",
        dict_seq="11", dict_name="ICD-9手术标准字典",
    ),
    "KNOWLEDGE_LAB_SAMPLE": DictTableSource(
        "K_LAB_SAMPLE_DICT", "CODE", "NAME", "lab_sample", "检验标本",
    ),
    "CLINICAL_TERM": DictTableSource(
        "K_TERM", "TERM_CODE", "TERM_NAME", "clinical_term", "诊疗术语",
    ),
    "CLINICAL_TERM_CLASS": DictTableSource(
        "K_TERM_CLASS", "CLASS_CODE", "CLASS_NAME", "term_class", "诊疗术语分类",
    ),
}

# 中医知识（业务库 K_KNOWLEDGE TYPE=24，方剂/中成药；code=业务库 ID）。
# 暂时使用该知识表作为中医字典源并参与 AC 挂码与同步 DICT_ID 查表；
# 将来 CDSS 建独立中医码表时迁入 DICT_TABLE_SOURCES 即可。
KNOWLEDGE_TABLE_SOURCES: dict[str, KnowledgeTableSource] = {
    "TCM_KNOWLEDGE": KnowledgeTableSource(
        "K_KNOWLEDGE", "24", "tcm", "中医方剂/中成药",
        dict_seq="", dict_name="中医方剂/中成药（K_KNOWLEDGE TYPE=24）",
    ),
}

LOCAL_DICT_SOURCES: dict[str, LocalDictSource] = {
    "exam_basis": LocalDictSource(
        category="exam_basis",
        label="检查所见（本地词典）",
        description="ExamBasis 本地所见标准词典，抽取走 ExamBasisDict 精确归一，同步时回写 K_DICT_MAPPING_WORDS",
    ),
}

# 额外可选的业务字典身份（非标准导入源，供页面/兼容选择）
EXTRA_DICT_IDENTITIES: tuple[dict[str, str], ...] = (
    {
        "dict_code": "KNOWLEDGE_DISEASE",
        "dict_table": "K_DISEASE_DICT",
        "dict_name": "疾病分类字典",
        "dict_seq": "2",
        "category": "disease",
        "source_kind": "oracle_dict",
    },
)

# 本地权威 category：业务库无对应表，词条维护在知识侧（可编辑）。
# 其余 category 全部来自 Oracle 导入，本地只读（改了会被下次导入覆盖/清理）。
LOCAL_EDITABLE_CATEGORIES: set[str] = set(LOCAL_DICT_SOURCES.keys())

# CDSS 业务字典新增接口：category → (dict_code, 保存路径)。
# 新增标准词条时 code 留空，由业务字典服务按 P_SEQUENCE_DICT 生成；
# 只有 lab_sample / term_class 等没有序列规则的字典才需要审核人填编码。
BUSINESS_CREATE_TARGETS: dict[str, tuple[str, str]] = {
    "clinical_term": ("CLINICAL_TERM", "/term/save-term"),
    "term_class": ("CLINICAL_TERM_CLASS", "/term/save-term-class"),
    "lab_sample": ("KNOWLEDGE_LAB_SAMPLE", "/knowledge-dict/lab-sample/save"),
    "exam": ("KNOWLEDGE_EXAM", "/knowledge-dict/exam/save"),
    "lab": ("KNOWLEDGE_LAB_ITEM", "/knowledge-dict/lab/save-labItem"),
    "lab_subitem": ("KNOWLEDGE_LAB_SUBITEM", "/knowledge-dict/lab/save-labISubitem"),
    "drug": ("KNOWLEDGE_DRUG", "/knowledge-dict/drug/save"),
    "symptom": ("KNOWLEDGE_SYMPTOM", "/knowledge-dict/symptom/save"),
    "treatment": ("KNOWLEDGE_TREATMENT", "/knowledge-dict/treatment/save"),
    "disease": ("ICD10_DICT", "/knowledge-dict/icd10/save-icd10"),
    "procedure": ("KNOWLEDGE_OPERATION", "/knowledge-dict/operation/save"),
}

# 这些字典新增时必须选业务分类，否则业务字段为空、后续对照/同步挂不上。
BUSINESS_CLASS_REQUIRED: set[str] = {"exam", "lab", "lab_subitem", "drug", "clinical_term", "disease", "procedure"}


# 业务字典自身的分类字段（与业务表列名一致）：category → (列名, 中文名)。
# 这些分类不是知识侧的 category；新增业务词条时若有值，必须由审核人显式选择。
BUSINESS_CLASS_FIELDS: dict[str, tuple[str, str]] = {
    "disease": ("CLASS_CODE", "ICD-10 类别"),
    "drug": ("CLASS_CODE", "药品类别"),
    "lab": ("CLASS_CODE", "检验类别"),
    "lab_subitem": ("CLASS_CODE", "检验类别"),
    "exam": ("EXAM_CLASS", "检查类别"),
    "procedure": ("CLASS_CODE", "操作类别"),
    "lab_sample": ("CLASS_CODE", "标本类别"),
    "clinical_term": ("CLASS_ID", "术语分类"),
    "term_class": ("PID", "上级分类"),
}


def business_meta(category: str) -> dict[str, Any]:
    """候选审核页需要的业务新增能力与分类字段说明。"""
    class_field, class_label = BUSINESS_CLASS_FIELDS.get(category, ("", ""))
    return {
        "can_create_business": category in BUSINESS_CREATE_TARGETS,
        "can_create_local": category in LOCAL_DICT_SOURCES,
        "business_class_field": class_field,
        "business_class_label": class_label,
        "business_class_required": category in BUSINESS_CLASS_REQUIRED,
    }


_SPLIT_RE = re.compile(r"[,，;；、|\s]+")
_BRACKET_RE = re.compile(r"《[^》]*》")
_SQL_IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,63}$")


def get_source(code: str) -> DictTableSource | KnowledgeTableSource | None:
    return DICT_TABLE_SOURCES.get(code) or KNOWLEDGE_TABLE_SOURCES.get(code)


def all_source_codes() -> list[str]:
    return [*DICT_TABLE_SOURCES, *KNOWLEDGE_TABLE_SOURCES]


def source_category(code: str) -> str | None:
    source = get_source(code)
    return source.category if source else None


def source_categories(codes: list[str] | tuple[str, ...]) -> set[str]:
    """源枚举名列表 → category 集合（未知源忽略）。"""
    return {c for c in (source_category(code) for code in codes) if c}


def category_labels() -> dict[str, str]:
    """category → 中文展示名（前后端唯一权威）。"""
    labels: dict[str, str] = {}
    for source in DICT_TABLE_SOURCES.values():
        labels.setdefault(source.category, source.label)
    for source in KNOWLEDGE_TABLE_SOURCES.values():
        labels.setdefault(source.category, source.label)
    for cat, local in LOCAL_DICT_SOURCES.items():
        labels.setdefault(cat, local.label)
    return labels


def default_identity_for_category(category: str) -> dict[str, str] | None:
    """按 category 查默认业务字典身份四元组（本地词典返回 None）。"""
    for code, source in DICT_TABLE_SOURCES.items():
        if source.category == category:
            return {
                "dict_code": code,
                "dict_table": source.table,
                "dict_name": source.dict_name or source.label,
                "dict_seq": source.dict_seq,
                "source_kind": "oracle_dict",
            }
    for code, source in KNOWLEDGE_TABLE_SOURCES.items():
        if source.category == category:
            return {
                "dict_code": code,
                "dict_table": source.table,
                "dict_name": source.dict_name or source.label,
                "dict_seq": source.dict_seq,
                "source_kind": "oracle_knowledge",
            }
    return None


def identity_catalog() -> list[dict[str, str]]:
    """全部可选字典身份（标准字典源 + 知识表派生源 + 扩展身份），供页面下拉与补全。"""
    items: list[dict[str, str]] = []
    seen: set[str] = set()
    for code, source in DICT_TABLE_SOURCES.items():
        seen.add(code)
        items.append({
            "dict_code": code,
            "dict_table": source.table,
            "dict_name": source.dict_name or source.label,
            "dict_seq": source.dict_seq,
            "category": source.category,
            "source_kind": "oracle_dict",
        })
    for code, source in KNOWLEDGE_TABLE_SOURCES.items():
        seen.add(code)
        items.append({
            "dict_code": code,
            "dict_table": source.table,
            "dict_name": source.dict_name or source.label,
            "dict_seq": source.dict_seq,
            "category": source.category,
            "source_kind": "oracle_knowledge",
            "type_filter": source.type_filter,
        })
    for extra in EXTRA_DICT_IDENTITIES:
        if extra["dict_code"] not in seen:
            seen.add(extra["dict_code"])
            items.append(dict(extra))
    return items


def identity_by_code(dict_code: str) -> dict[str, str] | None:
    code = str(dict_code or "").strip()
    if not code:
        return None
    for item in identity_catalog():
        if item["dict_code"] == code:
            return item
    return None


def source_kind_for(category: str, dict_code: str = "") -> str:
    """判断字典类别/身份的来源类型：oracle_dict / oracle_knowledge / local_dict / unconfigured。"""
    code = str(dict_code or "").strip()
    if code in DICT_TABLE_SOURCES:
        return "oracle_dict"
    if code in KNOWLEDGE_TABLE_SOURCES:
        return "oracle_knowledge"
    if any(e["dict_code"] == code for e in EXTRA_DICT_IDENTITIES):
        return "oracle_dict"
    if category in LOCAL_DICT_SOURCES:
        return "local_dict"
    if code:
        return "oracle_dict"
    return "unconfigured"


def source_list() -> list[dict[str, Any]]:
    """全部可导入业务源清单（供 /api/dict/status 与前端 DictManager/GroupModal 动态渲染）。"""
    items: list[dict[str, Any]] = []
    for code, src in DICT_TABLE_SOURCES.items():
        items.append({
            "code": code,
            "table": src.table,
            "display_table": src.table,
            "category": src.category,
            "label": src.label,
            "dict_name": src.dict_name or src.label,
            "dict_seq": src.dict_seq,
            "source_kind": "oracle_dict",
            "editable": False,
        })
    for code, src in KNOWLEDGE_TABLE_SOURCES.items():
        items.append({
            "code": code,
            "table": src.table,
            "display_table": f"{src.table} (TYPE={src.type_filter})",
            "category": src.category,
            "label": src.label,
            "dict_name": src.dict_name or src.label,
            "dict_seq": src.dict_seq,
            "type_filter": src.type_filter,
            "source_kind": "oracle_knowledge",
            "editable": False,
        })
    return items


def resolve_sync_table(dict_code: str, dict_table: str = "") -> SyncDictTarget | None:
    """将绑定记录解析为同步业务库查 DICT_ID 的目标表与主键/编码列。"""
    code = str(dict_code or "").strip()
    if code in DICT_TABLE_SOURCES:
        src = DICT_TABLE_SOURCES[code]
        return SyncDictTarget(src.table, src.code_col, None, "oracle_dict", src.name_col)
    if code in KNOWLEDGE_TABLE_SOURCES:
        src = KNOWLEDGE_TABLE_SOURCES[code]
        return SyncDictTarget(src.table, "ID", src.type_filter, "oracle_knowledge")
    for extra in EXTRA_DICT_IDENTITIES:
        if extra["dict_code"] == code and _SQL_IDENT_RE.fullmatch(extra["dict_table"]):
            return SyncDictTarget(extra["dict_table"], "CODE", None, "oracle_dict")
    table = str(dict_table or "").strip()
    if table and _SQL_IDENT_RE.fullmatch(table):
        return SyncDictTarget(table, "CODE", None, "oracle_dict")
    return None


def parse_knowledge_aliases(content_raw: Any) -> list[str]:
    """K_KNOWLEDGE.CONTENT → 别名列表。

    properties 里 label 含「别名」的属性，其 content 值按中英文标点拆分。
    CONTENT 是 CLOB：oracledb 返回 LOB 对象时先 read()。
    """
    if content_raw is None:
        return []
    text = content_raw.read() if hasattr(content_raw, "read") else str(content_raw)
    if not text:
        return []
    try:
        data = json.loads(text)
    except (ValueError, TypeError):
        return []
    properties = data.get("properties") or []
    values = data.get("content") or {}
    aliases: list[str] = []
    for prop in properties:
        label = str(prop.get("label") or "")
        if "别名" not in label:
            continue
        raw_value = values.get(prop.get("id"))
        if not raw_value:
            continue
        aliases.extend(part for part in _SPLIT_RE.split(str(raw_value)) if part.strip())
    return aliases


def derive_stripped_aliases(name: str) -> list[str]:
    """名称剥《出处》后缀派生别名（"荷叶散《太平圣惠方》" → "荷叶散"）。"""
    stripped = _BRACKET_RE.sub("", name).strip()
    return [stripped] if stripped and stripped != name.strip() else []
