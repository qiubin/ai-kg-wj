"""Dictionary source registry — the single authority for mirror imports.

两种源（category 决定 AC 匹配挂哪个字典身份，见 app.services.dict_bindings
的 dict_bindings 表）：

- 字典表源（K_*_DICT）：标准码表，code/name 两列，VALID_FLAG = '1'。
- 知识表源（K_KNOWLEDGE 派生，如中医 TYPE=24）：无标准码列，
  code = 业务库 ID（自洽：同步回业务库时 dictTermCode 同源），
  别名从 CONTENT JSON 的「别名」属性解析 + 名称剥《出处》后缀派生。

graph_template_group_service（知识整包）与 app/api/dict.py（导入）都从这里
取源清单，避免两处硬编码漂移。
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class DictTableSource:
    """标准字典码表源。"""

    table: str
    code_col: str
    name_col: str
    category: str
    label: str


@dataclass(frozen=True)
class KnowledgeTableSource:
    """知识条目表派生源（K_KNOWLEDGE 按 TYPE 过滤）。"""

    table: str
    type_filter: str
    category: str
    label: str
    name_field: str = "NAME"
    content_field: str = "CONTENT"


DICT_TABLE_SOURCES: dict[str, DictTableSource] = {
    "ICD10_DICT": DictTableSource("K_ICD10_DICT", "CODE", "NAME", "disease", "ICD10 疾病"),
    "KNOWLEDGE_DRUG": DictTableSource("K_DRUG_DICT", "CODE", "NAME", "drug", "药品"),
    "KNOWLEDGE_SYMPTOM": DictTableSource("K_SYMPTOM_DICT", "CODE", "NAME", "symptom", "症状"),
    # 检验字典（LabCheck 的码域）——曾漏配导致页面点「检验」返回 400。
    "KNOWLEDGE_LAB_ITEM": DictTableSource("K_LAB_ITEM_DICT", "CODE", "NAME", "lab", "检验"),
    # 2026-11 图谱单源：检验子项字典——LabBasis 节点的码域
    # （LabBasis.code = K_LAB_SUBITEM_DICT.CODE，患者 LIS 归一同域）。
    "KNOWLEDGE_LAB_SUBITEM": DictTableSource("K_LAB_SUBITEM_DICT", "CODE", "NAME", "lab_subitem", "检验项目指标"),
    "KNOWLEDGE_EXAM": DictTableSource("K_EXAM_ITEM_DICT", "CODE", "NAME", "exam", "检查"),
    "KNOWLEDGE_TREATMENT": DictTableSource("K_TREATMENT_DICT", "CODE", "NAME", "treatment", "治疗"),
    "KNOWLEDGE_OPERATION": DictTableSource("K_OPERATION_HANDLE_DICT", "CODE", "NAME", "procedure", "手术/操作"),
}

# 中医知识（业务库维护，2026-11 实测 28,820 条方剂/中成药；CONTENT 的
# properties 含 名称/别名/出处/主治）。将来 CDSS 建标准中医字典表时，
# 在 DICT_TABLE_SOURCES 加一行并从这里移除即可，导入逻辑无需改。
KNOWLEDGE_TABLE_SOURCES: dict[str, KnowledgeTableSource] = {
    "TCM_KNOWLEDGE": KnowledgeTableSource("K_KNOWLEDGE", "24", "tcm", "中医方剂/中成药"),
}

# 本地权威 category：业务库无对应表，词条维护在知识侧（可编辑）。
# 其余 category 全部来自 Oracle 导入，本地只读（改了会被下次导入覆盖/清理）。
LOCAL_EDITABLE_CATEGORIES: set[str] = {"exam_basis"}

_SPLIT_RE = re.compile(r"[,，;；、|\s]+")
_BRACKET_RE = re.compile(r"《[^》]*》")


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
