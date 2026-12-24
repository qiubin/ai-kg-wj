"""Dictionary mirror API — query, maintain, and import the dict mirror.

The mirror (nlp_lexicon_terms) feeds the AC dict matcher during extraction;
the authoritative source is the business Oracle (dictionaries and knowledge
tables, see app/services/dict_sources.py). Endpoints:

- GET  /dict/terms            list/filter (category, keyword, paging)
- POST /dict/terms            create (local categories only)
- PUT  /dict/terms/{id}       update (local categories only)
- DELETE /dict/terms/{id}     delete (local categories only)
- GET  /dict/status           mirror stats + matcher build state
- POST /dict/import-oracle    pull one business source into the mirror
"""

from __future__ import annotations

import json
import logging
import time
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from app.core.config import get_settings
from app.db.database import Database, get_db
from app.db.oracle import config_from_mapping, connect as oracle_connect
from app.services import dict_local_synonyms, dict_mirror, dict_sources
from app.services.dict_matcher import DictMatcher, get_dict_matcher
from app.services.dict_synonyms import plan_updates
from app.services.exam_basis_dict import CATEGORY as EXAM_BASIS_CATEGORY, ExamBasisDict
from app.services.sys_config_service import SysConfigService

logger = logging.getLogger("zoe-cdss")

router = APIRouter(prefix="/dict", tags=["dict"])

_matcher: DictMatcher | None = None

# 源注册单一权威：app/services/dict_sources.py（字典码表 + 知识表派生源）。
# 保留旧名兼容已有调用方（测试/脚本 import app.api.dict.ORACLE_DICT_SOURCES）。
ORACLE_DICT_SOURCES = dict_sources.DICT_TABLE_SOURCES

# 业务侧同义词表：标准词 ↔ 同义词/旧称/缩写。导入字典时顺带合并进本地
# synonyms_json，否则 AC 匹配只能用标准名一字不差地命中。
MAPPING_WORDS_TABLE = "zycdss.k_dict_mapping_words"

# 通用字典是跨类别的写法差异（阿司匹林↔阿斯匹林），每次导入都带进来，
# 按标准词名匹配到本类别词条上。
_COMMON_DICT_TYPE = "COMMON_DICT"


def _fetch_mapping_rows(cur: Any, dict_code: str) -> list[dict[str, Any]]:
    """拉取该字典类型 + 通用字典的同义词行（只读）。

    业务表可能不存在（旧环境）或缺列，调用方负责降级为空列表。
    """
    cur.execute(
        "SELECT WORD_KEY, WORD_VALUE, DICT_TYPE, DICT_CODE FROM "
        f"{MAPPING_WORDS_TABLE} WHERE TYPE = 'SYNONYM_WORDS' AND VALID_FLAG = 1 "
        "AND DICT_TYPE IN (:dict_code, :common)",
        {"dict_code": dict_code, "common": _COMMON_DICT_TYPE},
    )
    return [
        {
            "word_key": row[0],
            "word_value": row[1],
            "dict_type": row[2],
            "dict_code": row[3],
        }
        for row in cur.fetchall()
    ]


def _ensure_lexicon_table(conn: Any) -> None:
    dict_mirror.ensure_mirror(conn)


def _get_matcher(db: Database) -> DictMatcher:
    """Process-wide matcher shared with extraction so the automaton is built once."""
    return get_dict_matcher(db)


class TermIn(BaseModel):
    code: str = ""
    term: str
    synonyms: list[str] = Field(default_factory=list)
    category: str = "disease"
    icd_category: str = ""
    is_core: bool = False


@router.get("/terms")
def list_terms(
    category: str = Query("", description="按类别过滤，多个用逗号分隔；空=全部"),
    q: str = Query("", description="词条/编码/别名模糊搜索"),
    class_id: str = Query("", description="按术语分类及下级分类过滤"),
    limit: int = Query(50, ge=1, le=500),
    offset: int = Query(0, ge=0),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    where: list[str] = []
    params: list[Any] = []
    if category:
        cats = [c.strip() for c in category.split(",") if c.strip()]
        if cats:
            where.append(f"category IN ({','.join('?' * len(cats))})")
            params.extend(cats)
    if q:
        where.append("(term LIKE ? OR code LIKE ? OR synonyms_json LIKE ?)")
        params.extend([f"%{q}%"] * 3)
    if class_id:
        where.append("category='clinical_term' AND json_extract(metadata_json,'$.class_id') IN ("
                     "WITH RECURSIVE classes(id) AS (SELECT ? UNION SELECT t.business_id "
                     "FROM nlp_lexicon_terms t JOIN classes c ON json_extract(t.metadata_json,'$.parent_id')=c.id "
                     "WHERE t.category='term_class' AND t.business_id<>'') SELECT id FROM classes)")
        params.append(class_id)
    clause = f"WHERE {' AND '.join(where)}" if where else ""
    with db.connect() as conn:
        _ensure_lexicon_table(conn)
        total = conn.execute(
            f"SELECT COUNT(*) FROM nlp_lexicon_terms {clause}", params
        ).fetchone()[0]
        rows = conn.execute(
            f"SELECT * FROM nlp_lexicon_terms {clause} ORDER BY category, term LIMIT ? OFFSET ?",
            [*params, limit, offset],
        ).fetchall()
        class_names = {
            r["business_id"]: r["term"] for r in conn.execute(
                "SELECT business_id,term FROM nlp_lexicon_terms WHERE category='term_class'"
            )
        }

    def metadata(row):
        data = json.loads(row["metadata_json"] or "{}")
        for id_key, label_key in (("class_id", "class_name"), ("parent_id", "parent_name")):
            if data.get(id_key):
                data[label_key] = class_names.get(data[id_key], data[id_key])
        return data

    return {
        "total": total,
        "items": [
            {
                "id": r["id"],
                "code": r["code"],
                "term": r["term"],
                "synonyms": json.loads(r["synonyms_json"] or "[]"),
                "category": r["category"],
                "business_id": r["business_id"],
                "metadata": metadata(r),
                "icd_category": r["icd_category"],
                "is_core": bool(r["is_core"]),
                "updated_at": r["updated_at"],
            }
            for r in rows
        ],
    }


@router.get("/status")
def dict_status(db: Database = Depends(get_db)) -> dict[str, Any]:
    matcher = _get_matcher(db)
    with db.connect() as conn:
        _ensure_lexicon_table(conn)
        rows = conn.execute(
            "SELECT category, COUNT(*) AS n FROM nlp_lexicon_terms GROUP BY category"
        ).fetchall()
        synonym_rows = conn.execute(
            "SELECT COUNT(*) FROM nlp_lexicon_terms WHERE synonyms_json NOT IN ('', '[]')"
        ).fetchone()[0]
        last_rows = conn.execute(
            "SELECT category, MAX(updated_at) AS last_at FROM nlp_lexicon_terms GROUP BY category"
        ).fetchall()
    return {
        "mirror_rows": {r["category"]: r["n"] for r in rows},
        "last_import": {r["category"]: r["last_at"] for r in last_rows},
        "total": sum(r["n"] for r in rows),
        "matcher_terms": len(matcher._terms) if matcher._automaton is not None else 0,
        "matcher_built": matcher._automaton is not None,
        "synonym_terms": synonym_rows,
        "oracle_sources": {
            code: source.table
            for code, source in {**dict_sources.DICT_TABLE_SOURCES, **dict_sources.KNOWLEDGE_TABLE_SOURCES}.items()
        },
        "sources": dict_sources.source_list(),
        "category_labels": dict_sources.category_labels(),
    }


@router.post("/import-oracle")
def import_from_oracle(
    dict_code: str = Query(..., description=f"字典/知识源枚举名之一: {dict_sources.all_source_codes()}"),
    limit: int = Query(0, ge=0, description=">0 时只拉前 N 条（试跑）"),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    source = dict_sources.get_source(dict_code)
    if source is None:
        raise HTTPException(400, f"未知字典源: {dict_code}；可选: {dict_sources.all_source_codes()}")
    category = source.category
    try:
        conn_oracle = oracle_connect(config_from_mapping(SysConfigService(db).get_all_configs()))
    except Exception as exc:
        raise HTTPException(502, f"业务库连接失败: {exc}") from exc

    try:
        cur = conn_oracle.cursor()
        rows = dict_mirror.read_source(cur, source, limit)
        mapping_available = True
        try:
            mapping_rows = _fetch_mapping_rows(cur, dict_code)
        except Exception as exc:
            logger.warning("dict mapping words unavailable (%s): %s", dict_code, str(exc)[:160])
            mapping_rows = []
            mapping_available = False
    except Exception as exc:
        raise HTTPException(502, f"字典查询失败: {exc}") from exc
    finally:
        conn_oracle.close()

    mapping_items = [
        {"id": row["business_id"], "code": row["code"], "term": row["term"], "synonyms": row["aliases"]}
        for row in rows
    ]
    mapping_updates, mapping_stats = plan_updates(mapping_items, mapping_rows)
    aliases_by_id = {item["id"]: item["synonyms"] for item in mapping_updates}
    for row in rows:
        row["aliases"] = aliases_by_id.get(row["business_id"], row["aliases"])
    with db.connect() as conn:
        inserted, updated, synonyms_merged = dict_mirror.update_mirror(
            conn, category, rows, partial=bool(limit), keep_existing_aliases=not mapping_available,
        )

    # 字典变更后强制下一次匹配时重建自动机。
    _get_matcher(db).invalidate()
    return {
        "dict_code": dict_code, "table": source.table, "pulled": len(rows),
        "inserted": inserted, "updated": updated, "synonyms_merged": synonyms_merged,
        "mapping_synonyms": mapping_stats,
        "note": "自动机将在下次匹配时自动重建",
    }


def _require_local_category(category: str) -> None:
    """词条写入只放行本地权威 category。

    业务库源（Oracle 字典/中医知识）的权威在 CDSS：本地改了会被下次导入
    覆盖（幂等 UPDATE）或清理（差集删除），本地可编辑只会制造两源分歧。
    """
    if category not in dict_sources.LOCAL_EDITABLE_CATEGORIES:
        raise HTTPException(403, f"「{category}」来自业务库字典，只读；请在 CDSS 系统维护后重新导入")


@router.post("/terms")
def create_term(payload: TermIn, db: Database = Depends(get_db)) -> dict[str, Any]:
    _require_local_category(payload.category)
    now = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    with db.connect() as conn:
        dup = conn.execute(
            "SELECT id FROM nlp_lexicon_terms WHERE term = ? AND category = ?",
            (payload.term, payload.category),
        ).fetchone()
        if dup:
            raise HTTPException(409, "同类别下词条已存在")
        tid = f"term_{int(time.time()*1000)}"
        conn.execute(
            "INSERT INTO nlp_lexicon_terms(id, code, term, synonyms_json, category, icd_category, is_core, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (tid, payload.code, payload.term, json.dumps(payload.synonyms, ensure_ascii=False),
             payload.category, payload.icd_category, int(payload.is_core), now, now),
        )
    # 回归 2026-11：ExamBasisDict 是类级缓存且无失效钩子，人工补 canonical
    # 后闸门/归名要等进程重启才生效。terms 写路径在此显式失效，立即生效。
    if payload.category == EXAM_BASIS_CATEGORY:
        ExamBasisDict.invalidate()
    _get_matcher(db).invalidate()
    return {"id": tid}


@router.put("/terms/{term_id}")
def update_term(term_id: str, payload: TermIn, db: Database = Depends(get_db)) -> dict[str, Any]:
    _require_local_category(payload.category)
    now = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    with db.connect() as conn:
        row = conn.execute(
            "SELECT category FROM nlp_lexicon_terms WHERE id = ?", (term_id,)
        ).fetchone()
        if not row:
            raise HTTPException(404, "词条不存在")
        _require_local_category(row["category"])
        conn.execute(
            "UPDATE nlp_lexicon_terms SET code = ?, term = ?, synonyms_json = ?, category = ?, "
            "icd_category = ?, is_core = ?, updated_at = ? WHERE id = ?",
            (payload.code, payload.term, json.dumps(payload.synonyms, ensure_ascii=False),
             payload.category, payload.icd_category, int(payload.is_core), now, term_id),
        )
    # 回归 2026-11：同 create_term——exam_basis 类别变更后失效类级缓存。
    if payload.category == EXAM_BASIS_CATEGORY or row["category"] == EXAM_BASIS_CATEGORY:
        ExamBasisDict.invalidate()
    _get_matcher(db).invalidate()
    return {"id": term_id}


@router.delete("/terms/{term_id}")
def delete_term(term_id: str, db: Database = Depends(get_db)) -> dict[str, Any]:
    with db.connect() as conn:
        row = conn.execute(
            "SELECT category FROM nlp_lexicon_terms WHERE id = ?", (term_id,)
        ).fetchone()
        if not row:
            raise HTTPException(404, "词条不存在")
        _require_local_category(row["category"])
        conn.execute("DELETE FROM nlp_lexicon_terms WHERE id = ?", (term_id,))
    # 回归 2026-11：同 create_term——exam_basis 类别删除后失效类级缓存。
    if row["category"] == EXAM_BASIS_CATEGORY:
        ExamBasisDict.invalidate()
    _get_matcher(db).invalidate()
    return {"deleted": term_id}


# ── Knowledge 本地同义词管理（独立表 dict_synonyms，与字典镜像表解耦）──


class LocalSynonymCreate(BaseModel):
    category: str = Field(..., min_length=1)
    target_code: str = Field(..., min_length=1)
    target_term: str = Field(..., min_length=1)
    synonyms: list[str] | str
    source: str = "manual"
    enabled: bool = True


class LocalSynonymBatchItem(BaseModel):
    category: str = Field(..., min_length=1)
    target_code: str = Field(..., min_length=1)
    target_term: str = Field(..., min_length=1)
    synonym: str = Field(..., min_length=1)
    source: str = "ai"
    is_new_term: bool = False


class LocalSynonymBatchCreate(BaseModel):
    items: list[LocalSynonymBatchItem] = Field(default_factory=list)


class LocalSynonymUpdate(BaseModel):
    synonym: str | None = None
    enabled: bool | None = None


class LocalSynonymAiSuggestRequest(BaseModel):
    mode: Literal["disease", "pending", "category"] | None = None
    disease_name: str | None = None
    include_lab: bool = True
    include_exam: bool = True
    category: str | None = None
    query: str | None = None
    term_codes: list[str] | None = None
    limit: int = Field(20, ge=1, le=40)


def _invalidate_all_matchers(db: Database) -> None:
    ExamBasisDict.invalidate()
    _get_matcher(db).invalidate()


@router.get("/synonyms")
def list_local_synonyms(
    category: str | None = Query(None),
    source: str | None = Query(None),
    enabled: bool | None = Query(None),
    q: str | None = Query(None),
    limit: int = Query(50, ge=1, le=500),
    offset: int = Query(0, ge=0),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    return dict_local_synonyms.list_synonyms(
        db,
        category=category,
        source=source,
        enabled=enabled,
        q=q,
        limit=limit,
        offset=offset,
    )


@router.post("/synonyms")
def create_local_synonyms(
    payload: LocalSynonymCreate,
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    try:
        res = dict_local_synonyms.add_synonyms(
            db,
            category=payload.category,
            target_code=payload.target_code,
            target_term=payload.target_term,
            synonyms=payload.synonyms,
            source=payload.source,
            enabled=payload.enabled,
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    if res["added"] > 0:
        _invalidate_all_matchers(db)
    return res


@router.post("/synonyms/batch")
def batch_create_local_synonyms(
    payload: LocalSynonymBatchCreate,
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    total_added = 0
    all_skipped: list[str] = []
    all_conflicts: list[dict[str, str]] = []
    # AI 建议的新词 → 本次没加的同义词（没带同义词的新词也给一个空位，页面才知道它转成了候选）。
    # 新词不直接进镜像，先在字典补充审核里生成候选，人审核通过并发布后再来补同义词
    deferred: dict[str, list[str]] = {}
    errors: list[dict[str, str]] = []
    for item in payload.items:
        target_code, target_term = item.target_code, item.target_term
        if item.is_new_term and item.category == EXAM_BASIS_CATEGORY:
            try:
                new_term = dict_local_synonyms.defer_new_term_candidate(db, term=item.target_term)
            except ValueError as exc:
                errors.append({"synonym": item.synonym, "reason": str(exc)})
                continue
            if new_term["deferred"]:
                skipped_synonyms = deferred.setdefault(item.target_term, [])
                if dict_local_synonyms.normalize_synonym(item.synonym) != dict_local_synonyms.normalize_synonym(
                    item.target_term
                ):
                    skipped_synonyms.append(item.synonym)
                continue
            # 这个词已经审核发布进了镜像：同义词挂到镜像里的真实编码上
            target_code, target_term = new_term["target_code"], new_term["target_term"]
        try:
            res = dict_local_synonyms.add_synonyms(
                db,
                category=item.category,
                target_code=target_code,
                target_term=target_term,
                synonyms=[item.synonym],
                source=item.source,
                enabled=True,
            )
            total_added += res["added"]
            all_skipped.extend(res["skipped"])
            all_conflicts.extend(res["conflicts"])
        except ValueError as exc:
            errors.append({"synonym": item.synonym, "reason": str(exc)})
    if total_added > 0:
        _invalidate_all_matchers(db)
    return {
        "added": total_added,
        "skipped": all_skipped,
        "conflicts": all_conflicts,
        "deferred_synonyms": [{"term": term, "synonyms": syns} for term, syns in deferred.items()],
        "errors": errors,
    }


@router.post("/synonyms/ai-suggest")
async def ai_suggest_local_synonyms(
    payload: LocalSynonymAiSuggestRequest,
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    from app.clients.llm_client import LLMClient

    llm = LLMClient(get_settings(), SysConfigService(db))
    mode = payload.mode
    if mode is None:
        if payload.disease_name:
            mode = "disease"
        elif payload.category:
            mode = "category"
        else:
            mode = "disease"

    try:
        if mode == "disease":
            return await dict_local_synonyms.ai_suggest_by_disease(
                db,
                llm,
                disease_name=payload.disease_name or "",
                include_lab=payload.include_lab,
                include_exam=payload.include_exam,
            )
        if mode == "pending":
            return await dict_local_synonyms.ai_suggest_from_pending(
                db,
                llm,
                category=payload.category,
                limit=payload.limit,
            )
        return await dict_local_synonyms.ai_suggest_synonyms(
            db,
            llm,
            category=payload.category or "",
            query=payload.query,
            term_codes=payload.term_codes,
            limit=payload.limit,
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    except Exception as exc:
        logger.warning("ai suggest synonyms failed: %s", exc)
        raise HTTPException(502, f"AI 生成同义词失败：{exc}") from exc


@router.put("/synonyms/{syn_id}")
def update_local_synonym(
    syn_id: str,
    payload: LocalSynonymUpdate,
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    try:
        updated = dict_local_synonyms.update_synonym(
            db, syn_id, synonym=payload.synonym, enabled=payload.enabled
        )
    except KeyError as exc:
        raise HTTPException(404, "同义词不存在") from exc
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    _invalidate_all_matchers(db)
    return updated


@router.delete("/synonyms/{syn_id}")
def delete_local_synonym(
    syn_id: str,
    db: Database = Depends(get_db),
) -> dict[str, str]:
    try:
        res = dict_local_synonyms.delete_synonym(db, syn_id)
    except KeyError as exc:
        raise HTTPException(404, "同义词不存在") from exc
    _invalidate_all_matchers(db)
    return res
