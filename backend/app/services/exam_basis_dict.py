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
# 仅剥离末尾纯英文/数字缩写或全称括号（如"钆对比剂延迟强化（LGE）"），保留中文形态限定（如"ST段抬高(弓背向上)"）。
_TRAILING_ASCII_PAREN_RE = re.compile(r"[（(]\s*[A-Za-z0-9\s,\-_/·]{2,60}\s*[）)]$")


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
            default_role = str(raw.get("default_role") or "").strip().upper()
            specificity = str(raw.get("specificity") or "").strip().lower()
            concept_family = str(raw.get("concept_family") or "").strip().lower()
            rows.append({
                "code": code,
                "name": name,
                "aliases": aliases,
                "default_role": default_role if default_role in {"DIAGNOSTIC", "SUPPORT", "MONITOR"} else "",
                "specificity": specificity if specificity in {"high", "low"} else "",
                "concept_family": concept_family,
            })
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
            "extra_json TEXT NOT NULL DEFAULT '{}', "
            "created_at TEXT NOT NULL, updated_at TEXT NOT NULL)"
        )
        cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(nlp_lexicon_terms)").fetchall()}
        has_extra = "extra_json" in cols
        existing: dict[str, tuple[str, str]] = {
            str(r["term"]): (str(r["id"]), str(r["extra_json"] or "{}") if has_extra else "{}")
            for r in conn.execute(
                f"SELECT id, term{', extra_json' if has_extra else ''} FROM nlp_lexicon_terms WHERE category = ?",
                (CATEGORY,),
            ).fetchall()
        }
        import json as _json
        import time as _time

        stamp = _time.strftime("%Y%m%dT%H%M%SZ", _time.gmtime())
        for i, row in enumerate(rows):
            term = row["name"]
            synonyms = _json.dumps(row["aliases"], ensure_ascii=False)
            meta_patch = {
                k: row[k]
                for k in ("default_role", "specificity", "concept_family")
                if row.get(k)
            }
            if term in existing:
                row_id, prev_extra_raw = existing[term]
                if has_extra and meta_patch:
                    try:
                        prev_extra = _json.loads(prev_extra_raw or "{}")
                        if not isinstance(prev_extra, dict):
                            prev_extra = {}
                    except (TypeError, ValueError):
                        prev_extra = {}
                    merged_extra = _json.dumps({**prev_extra, **meta_patch}, ensure_ascii=False)
                    conn.execute(
                        "UPDATE nlp_lexicon_terms SET code = ?, synonyms_json = ?, extra_json = ?, updated_at = ? "
                        "WHERE id = ?",
                        (row["code"], synonyms, merged_extra, now, row_id),
                    )
                else:
                    conn.execute(
                        "UPDATE nlp_lexicon_terms SET code = ?, synonyms_json = ?, updated_at = ? "
                        "WHERE id = ?",
                        (row["code"], synonyms, now, row_id),
                    )
                updated += 1
            else:
                if has_extra:
                    conn.execute(
                        "INSERT INTO nlp_lexicon_terms"
                        "(id, code, term, synonyms_json, category, icd_category, is_core, extra_json, created_at, updated_at) "
                        "VALUES (?, ?, ?, ?, ?, '', 1, ?, ?, ?)",
                        (
                            f"exam_basis_{stamp}_{i}",
                            row["code"],
                            term,
                            synonyms,
                            CATEGORY,
                            _json.dumps(meta_patch, ensure_ascii=False),
                            now,
                            now,
                        ),
                    )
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
    _meta_cache: dict[str, dict[str, str]] = {}         # norm(code/name/alias) -> {default_role, specificity, concept_family}
    _cache_key: tuple[str, tuple[int, int, str, int]] | None = None

    @classmethod
    def invalidate(cls) -> None:
        cls._cache = None
        cls._meta_cache = {}
        cls._cache_key = None

    @classmethod
    def _ensure(cls, db: Any) -> dict[str, tuple[str, str]]:
        from app.services import dict_local_synonyms

        cache_key = (str(getattr(db, "path", "")), dict_local_synonyms.fingerprint(db))
        if cls._cache is not None and cls._cache_key == cache_key:
            return cls._cache
        mapping: dict[str, tuple[str, str]] = {}
        meta_map: dict[str, dict[str, str]] = {}
        code_to_canonical: dict[str, tuple[str, str]] = {}
        import json as _json

        try:
            with db.connect() as conn:
                cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(nlp_lexicon_terms)").fetchall()}
                extra_sel = ", extra_json" if "extra_json" in cols else ", '{}'"
                rows = conn.execute(
                    f"SELECT code, term, synonyms_json{extra_sel} FROM nlp_lexicon_terms "
                    "WHERE category = ? AND code != ''",
                    (CATEGORY,),
                ).fetchall()
        except Exception as exc:  # 表未建/库不可用：返回空表，闸门按"无字典"降级放行
            logger.warning("exam basis dict load failed (degraded): %s", exc)
            cls._cache = mapping
            cls._meta_cache = meta_map
            cls._cache_key = cache_key
            return mapping
        for code, term, synonyms_json, extra_raw in rows:
            code = str(code or "").strip()
            name = str(term or "").strip()
            if not code or not name:
                continue
            canonical = (code, name)
            code_to_canonical.setdefault(code, canonical)
            mapping.setdefault(_norm(name), canonical)
            try:
                extra_obj = _json.loads(extra_raw or "{}")
                if not isinstance(extra_obj, dict):
                    extra_obj = {}
            except (TypeError, ValueError):
                extra_obj = {}
            meta = {
                "default_role": str(extra_obj.get("default_role") or "").strip().upper(),
                "specificity": str(extra_obj.get("specificity") or "").strip().lower(),
                "concept_family": str(extra_obj.get("concept_family") or "").strip().lower(),
            }
            if any(meta.values()):
                meta_map.setdefault(_norm(code), meta)
                meta_map.setdefault(_norm(name), meta)
            try:
                aliases = _json.loads(synonyms_json or "[]")
            except (TypeError, ValueError):
                aliases = []
            for alias in aliases:
                alias = str(alias or "").strip()
                if alias:
                    mapping.setdefault(_norm(alias), canonical)
                    if any(meta.values()):
                        meta_map.setdefault(_norm(alias), meta)
        # 叠加独立本地同义词表 dict_synonyms（category='exam_basis'）
        for syn_row in dict_local_synonyms.load_enabled_rows(db, category=CATEGORY):
            tcode = syn_row["target_code"]
            tterm = syn_row["target_term"]
            syn = syn_row["synonym"]
            canonical = code_to_canonical.get(tcode) or (tcode, tterm or syn)
            if canonical[0] and syn:
                mapping[_norm(syn)] = canonical
                if _norm(tcode) in meta_map:
                    meta_map[_norm(syn)] = meta_map[_norm(tcode)]
        if not mapping:
            logger.warning("exam basis dict empty — EXAM basis gate will pass-through")
        cls._cache = mapping
        cls._meta_cache = meta_map
        cls._cache_key = cache_key
        return mapping

    @classmethod
    def lookup(cls, db: Any, name: str) -> tuple[str, str] | None:
        """写法（canonical 名或别名）→ (canonical_code, canonical_name)；未命中 None。"""
        table = cls._ensure(db)
        hit = table.get(_norm(name))
        if hit is not None:
            return hit
        stripped = _TRAILING_ASCII_PAREN_RE.sub("", str(name or "").strip()).strip()
        if stripped and stripped != str(name or "").strip():
            return table.get(_norm(stripped))
        return None

    @classmethod
    def metadata(cls, db: Any, name_or_code: str) -> dict[str, str]:
        """按标准码、标准名或别名查询所见元数据（default_role / specificity / concept_family）。"""
        cls._ensure(db)
        key = _norm(name_or_code)
        meta = cls._meta_cache.get(key)
        if meta is not None:
            return dict(meta)
        stripped = _TRAILING_ASCII_PAREN_RE.sub("", str(name_or_code or "").strip()).strip()
        if stripped and stripped != str(name_or_code or "").strip():
            meta = cls._meta_cache.get(_norm(stripped))
            if meta is not None:
                return dict(meta)
        return {"default_role": "", "specificity": "", "concept_family": ""}

    @classmethod
    def all_codes(cls, db: Any) -> set[str]:
        return {code for code, _name in cls._ensure(db).values()}


def _ensure_lexicon_table(conn: Any) -> None:
    conn.execute(
        "CREATE TABLE IF NOT EXISTS nlp_lexicon_terms ("
        "id TEXT PRIMARY KEY, code TEXT NOT NULL DEFAULT '', "
        "term TEXT NOT NULL, synonyms_json TEXT NOT NULL DEFAULT '[]', "
        "category TEXT NOT NULL, icd_category TEXT NOT NULL DEFAULT '', "
        "is_core INTEGER NOT NULL DEFAULT 0, "
        "created_at TEXT NOT NULL, updated_at TEXT NOT NULL)"
    )


def list_exam_basis_terms(db: Any) -> list[dict[str, Any]]:
    """列出本地 ExamBasis 所见字典的全部标准词条（供审核页补词/挂别名选择）。"""
    import json as _json

    with db.connect() as conn:
        _ensure_lexicon_table(conn)
        rows = conn.execute(
            "SELECT id, code, term, synonyms_json, updated_at FROM nlp_lexicon_terms "
            "WHERE category = ? ORDER BY term ASC",
            (CATEGORY,),
        ).fetchall()
    items: list[dict[str, Any]] = []
    for row in rows:
        try:
            aliases = _json.loads(row["synonyms_json"] or "[]")
            if not isinstance(aliases, list):
                aliases = []
        except (TypeError, ValueError):
            aliases = []
        items.append({
            "id": str(row["id"]),
            "code": str(row["code"] or ""),
            "name": str(row["term"] or ""),
            "aliases": [str(a) for a in aliases if str(a).strip()],
            "updated_at": str(row["updated_at"] or ""),
        })
    return items


def _collect_alias_owners(conn: Any) -> dict[str, tuple[str, str, str]]:
    """收集 exam_basis 全部词条的归一名/别名归属：norm -> (id, code, term)。"""
    import json as _json

    owners: dict[str, tuple[str, str, str]] = {}
    rows = conn.execute(
        "SELECT id, code, term, synonyms_json FROM nlp_lexicon_terms WHERE category = ?",
        (CATEGORY,),
    ).fetchall()
    for r in rows:
        info = (str(r["id"]), str(r["code"] or ""), str(r["term"] or ""))
        tn = _norm(info[2])
        if tn:
            owners.setdefault(tn, info)
        try:
            syns = _json.loads(r["synonyms_json"] or "[]")
            if not isinstance(syns, list):
                syns = []
        except (TypeError, ValueError):
            syns = []
        for s in syns:
            sn = _norm(str(s or ""))
            if sn:
                owners.setdefault(sn, info)
    return owners


def upsert_exam_basis_term(
    db: Any,
    *,
    mode: str,
    canonical_name: str | None = None,
    canonical_code: str | None = None,
    aliases: list[str] | None = None,
    target_term_id: str | None = None,
    alias_to_add: str | None = None,
    conn: Any | None = None,
) -> dict[str, Any]:
    """写入本地 ExamBasis 所见字典并校验归一化别名唯一归属。

    - mode='new'：新增（或按同名/同码幂等合并）一条 canonical 词条；
    - mode='alias'：把 alias_to_add 追加进指定 target_term_id 的 synonyms_json；
    - 同一归一化名/别名禁止同时归属两个不同标准词（冲突直接抛 ValueError）；
    - 若外层传入 conn，则复用外层事务并由外层在 commit 后调用 ExamBasisDict.invalidate()。
    """
    import json as _json
    import uuid as _uuid

    from app.db.database import utc_now

    if mode not in ("new", "alias"):
        raise ValueError("mode 必须是 new 或 alias")
    now = utc_now()

    def _run(active_conn: Any) -> dict[str, Any]:
        _ensure_lexicon_table(active_conn)
        owners = _collect_alias_owners(active_conn)

        def _assert_no_conflict(surfaces: list[str], self_id: str | None) -> None:
            for surface in surfaces:
                text = str(surface or "").strip()
                normed = _norm(text)
                if not normed:
                    continue
                owner = owners.get(normed)
                if owner is not None and owner[0] != self_id:
                    raise ValueError(
                        f"术语或别名「{text}」已归属于标准词「{owner[2]} ({owner[1]})」，不能重复归属"
                    )

        if mode == "alias":
            if not target_term_id:
                raise ValueError("归入已有词条时必须提供 target_term_id")
            row = active_conn.execute(
                "SELECT id, code, term, synonyms_json FROM nlp_lexicon_terms "
                "WHERE id = ? AND category = ?",
                (target_term_id, CATEGORY),
            ).fetchone()
            if row is None:
                raise KeyError(target_term_id)
            row_id = str(row["id"])
            canonical_term = str(row["term"])
            extras = [str(c).strip() for c in [*(aliases or []), *([alias_to_add] if alias_to_add else [])] if str(c or "").strip()]
            _assert_no_conflict(extras, row_id)
            try:
                existing_aliases = _json.loads(row["synonyms_json"] or "[]")
                if not isinstance(existing_aliases, list):
                    existing_aliases = []
            except (TypeError, ValueError):
                existing_aliases = []
            merged = list(existing_aliases)
            merged_norms = {_norm(canonical_term), *(_norm(a) for a in merged)}
            for text in extras:
                normed = _norm(text)
                if normed and normed not in merged_norms:
                    merged.append(text)
                    merged_norms.add(normed)
            active_conn.execute(
                "UPDATE nlp_lexicon_terms SET synonyms_json = ?, updated_at = ? WHERE id = ?",
                (_json.dumps(merged, ensure_ascii=False), now, row_id),
            )
            return {
                "id": row_id,
                "code": str(row["code"]),
                "name": canonical_term,
                "aliases": merged,
                "created": False,
            }

        name = str(canonical_name or "").strip()
        if not name:
            raise ValueError("新增标准词时 canonical_name 不能为空")
        code = str(canonical_code or "").strip() or _norm(name)
        if not code:
            raise ValueError("canonical_code 不能为空")
        cleaned_aliases: list[str] = []
        seen_norms = {_norm(name)}
        for candidate in [*(aliases or []), *([alias_to_add] if alias_to_add else [])]:
            text = str(candidate or "").strip()
            normed = _norm(text)
            if text and normed and normed not in seen_norms:
                cleaned_aliases.append(text)
                seen_norms.add(normed)
        existing = active_conn.execute(
            "SELECT id, code, term, synonyms_json FROM nlp_lexicon_terms "
            "WHERE category = ? AND (term = ? OR code = ?) LIMIT 1",
            (CATEGORY, name, code),
        ).fetchone()
        self_id = str(existing["id"]) if existing is not None else None
        _assert_no_conflict([name, *cleaned_aliases], self_id)
        if existing is not None:
            try:
                prev_aliases = _json.loads(existing["synonyms_json"] or "[]")
                if not isinstance(prev_aliases, list):
                    prev_aliases = []
            except (TypeError, ValueError):
                prev_aliases = []
            merged = list(prev_aliases)
            merged_norms = {_norm(str(existing["term"])), *(_norm(a) for a in merged)}
            for a in cleaned_aliases:
                normed = _norm(a)
                if normed and normed not in merged_norms:
                    merged.append(a)
                    merged_norms.add(normed)
            active_conn.execute(
                "UPDATE nlp_lexicon_terms SET synonyms_json = ?, updated_at = ? WHERE id = ?",
                (_json.dumps(merged, ensure_ascii=False), now, existing["id"]),
            )
            return {
                "id": str(existing["id"]),
                "code": str(existing["code"]),
                "name": str(existing["term"]),
                "aliases": merged,
                "created": False,
            }
        new_id = f"exam_basis_{_uuid.uuid4().hex[:12]}"
        active_conn.execute(
            "INSERT INTO nlp_lexicon_terms"
            "(id, code, term, synonyms_json, category, icd_category, is_core, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, '', 1, ?, ?)",
            (new_id, code, name, _json.dumps(cleaned_aliases, ensure_ascii=False), CATEGORY, now, now),
        )
        return {
            "id": new_id,
            "code": code,
            "name": name,
            "aliases": cleaned_aliases,
            "created": True,
        }

    if conn is not None:
        return _run(conn)
    with db.connect() as local_conn:
        result = _run(local_conn)
    ExamBasisDict.invalidate()
    return result
