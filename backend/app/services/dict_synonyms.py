# -*- coding: utf-8 -*-
"""业务库同义词表 → 本地字典镜像的合并逻辑（纯函数，无 IO）。

背景：业务侧把「标准词 ↔ 同义词」维护在 ``ZYCDSS.K_DICT_MAPPING_WORDS``
（``WORD_KEY`` 标准词、``WORD_VALUE`` 逗号分隔同义词、``TYPE='SYNONYM_WORDS'``、
``DICT_TYPE`` 字典类型、``DICT_CODE`` 标准码）；而本地镜像
``nlp_lexicon_terms`` 的 ``synonyms_json`` 一直是空的——导入只写了 code/term，
导致指南里的缩写和旧称（AMI、速尿、冠脉造影…）一条都匹配不到。

这里只负责"把同义词并进本地词条"，不碰业务库、不碰数据库连接：
- 先按标准码匹配（最可靠，跨写法也不怕）；
- 再按标准词名匹配（兼容业务侧没填 DICT_CODE 的历史行）；
- 只增不减：已有别名保留，新别名去重后追加。
"""

from __future__ import annotations

import re
import unicodedata
from collections import defaultdict
from typing import Any, Iterable

# 业务 DICT_TYPE → 本地镜像 category（与 app/api/dict.py 的 ORACLE_DICT_SOURCES 一致）
DICT_TYPE_TO_CATEGORY: dict[str, str] = {
    "ICD10_DICT": "disease",
    "KNOWLEDGE_SYMPTOM": "symptom",
    "KNOWLEDGE_DRUG": "drug",
    "KNOWLEDGE_EXAM": "exam",
    "KNOWLEDGE_LAB_ITEM": "lab",
    "KNOWLEDGE_LAB_SUBITEM": "lab_subitem",
    "KNOWLEDGE_OPERATION": "procedure",
    "KNOWLEDGE_TREATMENT": "treatment",
}

# 同义词分隔：业务侧中英文逗号、顿号、分号、竖线、换行都在用。
_SPLIT_RE = re.compile(r"[,，;；、|\n\r]+")
# 匹配时忽略的噪声：空白、连字符、间隔号、引号（"CK-MB" 与 "CK MB" 视为同一写法）
_NOISE_RE = re.compile(r"[\s\-_·'\"“”‘’]")


def normalize(text: Any) -> str:
    """归一：全半角折叠 + 去噪声 + 小写，用于别名去重和词名匹配。"""
    s = unicodedata.normalize("NFKC", str(text or ""))
    return _NOISE_RE.sub("", s).lower()


def split_synonyms(raw: Any) -> list[str]:
    """把 WORD_VALUE 拆成别名列表（保持原写法，去掉空项）。"""
    if raw is None:
        return []
    return [part.strip() for part in _SPLIT_RE.split(str(raw)) if part.strip()]


def merge_synonyms(
    existing: Iterable[str], incoming: Iterable[str], term: str = ""
) -> tuple[list[str], int]:
    """合并别名：保留已有顺序，追加去重后的新别名，剔除与标准词同形的项。

    返回 (合并后的别名列表, 新增条数)。
    """
    term_key = normalize(term)
    seen: set[str] = set()
    before: set[str] = set()
    merged: list[str] = []

    for item in existing:
        text = str(item or "").strip()
        if not text:
            continue
        key = normalize(text)
        if not key or key == term_key or key in seen:
            continue
        seen.add(key)
        before.add(key)
        merged.append(text)

    for item in incoming:
        text = str(item or "").strip()
        if not text:
            continue
        key = normalize(text)
        if not key or key == term_key or key in seen:
            continue
        seen.add(key)
        merged.append(text)

    added = sum(1 for key in seen if key not in before)
    return merged, added


def plan_updates(
    local_rows: Iterable[dict[str, Any]],
    mapping_rows: Iterable[dict[str, Any]],
) -> tuple[list[dict[str, Any]], dict[str, int]]:
    """计算哪些本地词条需要更新。

    ``local_rows``: ``{"id", "code", "term", "synonyms": list[str]}``
    ``mapping_rows``: ``{"word_key", "word_value", "dict_type", "dict_code"}``

    返回 (更新计划, 统计)。更新计划只含别名真正变化的词条。
    """
    by_code: dict[str, list[dict[str, Any]]] = defaultdict(list)
    by_term: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in local_rows:
        code = str(row.get("code") or "").strip()
        if code:
            by_code[code].append(row)
        term_key = normalize(row.get("term"))
        if term_key:
            by_term[term_key].append(row)

    merged: dict[str, dict[str, Any]] = {}
    stats = {"mapping_rows": 0, "matched": 0, "unmatched": 0, "synonyms_added": 0, "updated": 0}

    for mapping in mapping_rows:
        aliases = split_synonyms(mapping.get("word_value"))
        if not aliases:
            continue
        stats["mapping_rows"] += 1
        key = str(mapping.get("word_key") or "").strip()
        code = str(mapping.get("dict_code") or "").strip()

        targets = by_code.get(code, []) if code else []
        if not targets and key:
            targets = by_term.get(normalize(key), [])
        if not targets:
            stats["unmatched"] += 1
            continue

        stats["matched"] += 1
        for row in targets:
            entry = merged.setdefault(
                row["id"],
                {
                    "id": row["id"],
                    "term": row.get("term", ""),
                    "synonyms": list(row.get("synonyms") or []),
                },
            )
            entry["synonyms"], added = merge_synonyms(
                entry["synonyms"], aliases, term=str(row.get("term") or "")
            )
            stats["synonyms_added"] += added

    updates = list(merged.values())
    stats["updated"] = len(updates)
    return updates, stats
