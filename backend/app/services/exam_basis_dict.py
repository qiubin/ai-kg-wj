# -*- coding: utf-8 -*-
"""ExamBasis 本地所见字典——检查依据的 canonical 码域。

背景（2026-11 图谱单源）：ExamBasis 无外部标准字典，code 此前是
"归一后的所见名"（去空白小写），由 LLM 抽取时的字面写法决定——
同一征象出现 N 种写法（ST段抬高 / ST段抬高在肢体导联≥0.1 mV /
全角Ｒ波振幅减低）就是 N 个不同 code、N 个图谱节点，NLP 词表跟着
分裂，患者检查报告永远写不出其中大部分写法 ⇒ 依据边全是死数据。

本模块把 docs/knowledge-production/exam-basis-normalization.csv
（人工确认的 canonical 名单：11 条 canonical / 27 个别名）落进本地
字典镜像 nlp_lexicon_terms(category='exam_basis')：

- canonical_code = K_DICT_MAPPING_WORDS(DICT_TYPE='EXAM_BASIS') 的
  WORD_KEY 域，也是 ExamBasis 节点的 code 与 CDSS recommendBasis 的
  b.code 匹配键；
- 别名进 synonyms_json，AC 自动机可命中（写法→canonical）；
- 同步侧把 aliases 回写业务库 K_DICT_MAPPING_WORDS，NLP 词表
  （TermCenterRuntimeService.loadFindingConcepts）即生效。

与 LabBasis(K_LAB_SUBITEM_DICT) 完全同构：锚得上码才是合法依据节点。
"""

from __future__ import annotations

import csv
import logging
import re
import unicodedata
from pathlib import Path
from typing import Any

logger = logging.getLogger("zoe-cdss")

_CSV_PATH = Path(__file__).resolve().parents[3] / "docs" / "knowledge-production" / "exam-basis-normalization.csv"

CATEGORY = "exam_basis"
DICT_TYPE = "EXAM_BASIS"          # K_DICT_MAPPING_WORDS.DICT_TYPE（与 CDSS 侧约定一致）
_ALIASES_SPLIT_RE = re.compile(r"[|,，;；]")


def _norm(surface: str) -> str:
    """与 dict_matcher._norm 同口径：NFKC + 去噪声 + 小写。"""
    s = unicodedata.normalize("NFKC", str(surface or ""))
    return re.sub(r"[\s\-_·'\"“”‘’]", "", s).lower()


def load_csv_rows(path: Path | None = None) -> list[dict[str, Any]]:
    """解析 canonical CSV（跳过注释/规则行），返回 [{code,name,aliases[]}].

    CSV 头: canonical_code,canonical_name,aliases,category,note
    尾部带「# 归属校验规则」伪行（category=RULE），直接过滤。
    """
    csv_path = path or _CSV_PATH
    if not csv_path.exists():
        logger.warning("exam basis normalization csv missing: %s", csv_path)
        return []
    rows: list[dict[str, Any]] = []
    with csv_path.open("r", encoding="utf-8-sig", newline="") as fh:
        for raw in csv.DictReader(fh):
            code = str(raw.get("canonical_code") or "").strip()
            name = str(raw.get("canonical_name") or "").strip()
            category = str(raw.get("category") or "").strip().upper()
            if not code or not name or category != "EXAM":
                continue
            aliases = [
                a.strip()
                for a in _ALIASES_SPLIT_RE.split(str(raw.get("aliases") or ""))
                if a.strip() and a.strip() not in (name, code)
            ]
            rows.append({"code": code, "name": name, "aliases": aliases})
    return rows


def seed_into_mirror(db: Any, path: Path | None = None) -> dict[str, int]:
    """把 canonical CSV 幂等写进 nlp_lexicon_terms(category='exam_basis')。

    幂等键 (term, category)；已存在则刷新 code 与 synonyms（CSV 是
    人工确认后的权威名单，覆盖本地草稿别名是预期行为）。
    不会删除 CSV 里没有的本地行——运行期人工新增的 canonical 需保留
    （CSV 只是种子，不是全集）。
    """
    from app.db.database import utc_now

    rows = load_csv_rows(path)
    if not rows:
        return {"seeded": 0, "updated": 0}
    now = utc_now()
    seeded = updated = 0
    with db.connect() as conn:
        conn.execute(
            "CREATE TABLE IF NOT EXISTS nlp_lexicon_terms ("
            "id TEXT PRIMARY KEY, code TEXT NOT NULL DEFAULT '', "
            "term TEXT NOT NULL, synonyms_json TEXT NOT NULL DEFAULT '[]', "
            "category TEXT NOT NULL, icd_category TEXT NOT NULL DEFAULT '', "
            "is_core INTEGER NOT NULL DEFAULT 0, "
            "created_at TEXT NOT NULL, updated_at TEXT NOT NULL)"
        )
        existing: dict[str, str] = {
            str(r["term"]): str(r["id"])
            for r in conn.execute(
                "SELECT id, term FROM nlp_lexicon_terms WHERE category = ?", (CATEGORY,)
            ).fetchall()
        }
        import json as _json
        import time as _time

        stamp = _time.strftime("%Y%m%dT%H%M%SZ", _time.gmtime())
        for i, row in enumerate(rows):
            term = row["name"]
            synonyms = _json.dumps(row["aliases"], ensure_ascii=False)
            if term in existing:
                conn.execute(
                    "UPDATE nlp_lexicon_terms SET code = ?, synonyms_json = ?, updated_at = ? "
                    "WHERE id = ?",
                    (row["code"], synonyms, now, existing[term]),
                )
                updated += 1
            else:
                conn.execute(
                    "INSERT INTO nlp_lexicon_terms"
                    "(id, code, term, synonyms_json, category, icd_category, is_core, created_at, updated_at) "
                    "VALUES (?, ?, ?, ?, ?, '', 1, ?, ?)",
                    (f"exam_basis_{stamp}_{i}", row["code"], term, synonyms, CATEGORY, now, now),
                )
                seeded += 1
    logger.info("exam basis dict seeded: %d new, %d refreshed (from %s)", seeded, updated, path or _CSV_PATH)
    return {"seeded": seeded, "updated": updated}


class ExamBasisDict:
    """进程内缓存的名→canonical 查询（识别归一/闸门判定用）。

    数据源 = nlp_lexicon_terms(category='exam_basis')，即 CSV 种子 +
    运行期人工新增，与 AC 自动机同库。构建一次、按需失效（mirror 变更
    后调 invalidate()；DictMatcher 重建时机已有统一入口，这里保持独立
    简单——本类调用方都是单次抽取周期内的热路径）。
    """

    _cache: dict[str, tuple[str, str]] | None = None   # norm(name/alias) -> (code, canonical_name)

    @classmethod
    def invalidate(cls) -> None:
        cls._cache = None

    @classmethod
    def _ensure(cls, db: Any) -> dict[str, tuple[str, str]]:
        if cls._cache is not None:
            return cls._cache
        mapping: dict[str, tuple[str, str]] = {}
        import json as _json

        try:
            with db.connect() as conn:
                rows = conn.execute(
                    "SELECT code, term, synonyms_json FROM nlp_lexicon_terms "
                    "WHERE category = ? AND code != ''",
                    (CATEGORY,),
                ).fetchall()
        except Exception as exc:  # 表未建/库不可用：返回空表，闸门按"无字典"降级放行
            logger.warning("exam basis dict load failed (degraded): %s", exc)
            cls._cache = mapping
            return mapping
        for code, term, synonyms_json in rows:
            code = str(code or "").strip()
            name = str(term or "").strip()
            if not code or not name:
                continue
            canonical = (code, name)
            mapping.setdefault(_norm(name), canonical)
            try:
                aliases = _json.loads(synonyms_json or "[]")
            except (TypeError, ValueError):
                aliases = []
            for alias in aliases:
                alias = str(alias or "").strip()
                if alias:
                    mapping.setdefault(_norm(alias), canonical)
        if not mapping:
            logger.warning("exam basis dict empty — EXAM basis gate will pass-through")
        cls._cache = mapping
        return mapping

    @classmethod
    def lookup(cls, db: Any, name: str) -> tuple[str, str] | None:
        """写法（canonical 名或别名）→ (canonical_code, canonical_name)；未命中 None。"""
        table = cls._ensure(db)
        return table.get(_norm(name))

    @classmethod
    def all_codes(cls, db: Any) -> set[str]:
        return {code for code, _name in cls._ensure(db).values()}
