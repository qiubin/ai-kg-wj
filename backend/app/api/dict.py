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
from app.services import dict_local_synonyms, dict_sources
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


def _apply_mapping_synonyms(
    db: Database, category: str, mapping_rows: list[dict[str, Any]], now: str
) -> dict[str, int]:
    """把业务同义词合并进本地镜像的 synonyms_json（只 UPDATE 别名有变化的行）。"""
    if not mapping_rows:
        return {"mapping_rows": 0, "updated": 0, "unmatched": 0, "synonyms_added": 0}
    with db.connect() as conn:
        local_rows = [
            {
                "id": row["id"],
                "code": row["code"],
                "term": row["term"],
                "synonyms": json.loads(row["synonyms_json"] or "[]"),
            }
            for row in conn.execute(
                "SELECT id, code, term, synonyms_json FROM nlp_lexicon_terms WHERE category = ?",
                (category,),
            ).fetchall()
        ]
        updates, stats = plan_updates(local_rows, mapping_rows)
        if updates:
            conn.executemany(
                "UPDATE nlp_lexicon_terms SET synonyms_json = ?, updated_at = ? WHERE id = ?",
                [
                    (json.dumps(item["synonyms"], ensure_ascii=False), now, item["id"])
                    for item in updates
                ],
            )
    logger.info(
        "dict synonyms merged category=%s rows=%d matched=%d added=%d updated=%d unmatched=%d",
        category, stats["mapping_rows"], stats["matched"], stats["synonyms_added"],
        stats["updated"], stats["unmatched"],
    )
    return stats


def _ensure_lexicon_table(conn: Any) -> None:
    conn.execute(
        "CREATE TABLE IF NOT EXISTS nlp_lexicon_terms ("
        "id TEXT PRIMARY KEY, code TEXT NOT NULL DEFAULT '', "
        "term TEXT NOT NULL, synonyms_json TEXT NOT NULL DEFAULT '[]', "
        "category TEXT NOT NULL, icd_category TEXT NOT NULL DEFAULT '', "
        "is_core INTEGER NOT NULL DEFAULT 0, "
        "created_at TEXT NOT NULL, updated_at TEXT NOT NULL)"
    )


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
    return {
        "total": total,
        "items": [
            {
                "id": r["id"],
                "code": r["code"],
                "term": r["term"],
                "synonyms": json.loads(r["synonyms_json"] or "[]"),
                "category": r["category"],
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
    is_knowledge = isinstance(source, dict_sources.KnowledgeTableSource)

    sys_config = SysConfigService(db)
    mapping = sys_config.get_all_configs()
    try:
        conn_oracle = oracle_connect(config_from_mapping(mapping))
    except Exception as exc:
        raise HTTPException(502, f"业务库连接失败: {exc}") from exc

    # 只拉在用词条（VALID_FLAG 在用）。知识表源按 TYPE 过滤，别名从
    # CONTENT 解析（「别名」属性）+ 名称剥《出处》派生；字典码表源无别名。
    try:
        cur = conn_oracle.cursor()
        if is_knowledge:
            sql = (
                f"SELECT ID, {source.name_field}, {source.content_field} FROM {source.table} "
                f"WHERE TYPE = :t AND VALID_FLAG = 1"
            )
            if limit:
                sql = f"SELECT * FROM ({sql}) WHERE ROWNUM <= {int(limit)}"
            cur.execute(sql, t=source.type_filter)
            rows: list[tuple[str, str, list[str]]] = []
            for raw_id, raw_name, raw_content in cur.fetchall():
                name = str(raw_name or "").strip()
                if not name:
                    continue
                aliases = dict_sources.parse_knowledge_aliases(raw_content)
                aliases.extend(a for a in dict_sources.derive_stripped_aliases(name) if a not in aliases)
                rows.append((str(raw_id or "").strip(), name, aliases))
        else:
            sql = f"SELECT {source.code_col}, {source.name_col} FROM {source.table} WHERE VALID_FLAG = '1'"
            if limit:
                sql = f"SELECT * FROM ({sql}) WHERE ROWNUM <= {int(limit)}"
            rows = [
                (str(code or "").strip(), str(name or "").strip(), [])
                for code, name in cur.execute(sql).fetchall()
                if str(name or "").strip()
            ]
        try:
            mapping_rows = _fetch_mapping_rows(cur, dict_code)
        except Exception as exc:  # 旧环境没有同义词表/列：字典导入照常
            logger.warning("dict mapping words unavailable (%s): %s", dict_code, str(exc)[:160])
            mapping_rows = []
    except Exception as exc:
        raise HTTPException(502, f"字典查询失败: {exc}") from exc
    finally:
        conn_oracle.close()

    now = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    inserted = updated = synonyms_merged = 0
    # 全量镜像按 (term, category) 幂等：批量建内存索引替代逐行 SELECT，
    # 4 万行 ICD10 从 ~130s 降到秒级，且分批 commit 避免长事务锁库。
    # 同名知识条目（不同出处）会撞 (term, category) 幂等键：名称是 AC
    # 匹配的键，同名的两条本来就分不开，后到的 code 覆盖前一条。
    with db.connect() as conn:
        _ensure_lexicon_table(conn)
        existing_ids: dict[tuple[str, str], str] = {
            (r["term"], r["category"]): r["id"]
            for r in conn.execute(
                "SELECT id, term, category FROM nlp_lexicon_terms WHERE category = ?", (category,)
            )
        }
        existing_synonyms: dict[str, list[str]] = {}
        if is_knowledge and existing_ids:
            existing_synonyms = {
                r["id"]: json.loads(r["synonyms_json"] or "[]")
                for r in conn.execute(
                    "SELECT id, synonyms_json FROM nlp_lexicon_terms WHERE category = ?", (category,)
                )
            }
        batch: list[tuple[str, str, str, str]] = []
        stamp = now.replace(":", "").replace("-", "")
        for code, name, aliases in rows:
            key = (name, category)
            if key in existing_ids:
                row_id = existing_ids[key]
                if aliases:
                    # 知识源重导：派生别名合并进已有同义词（只增不减，
                    # 人工维护的别名不会被导入冲掉）。
                    merged = list(dict.fromkeys([*existing_synonyms.get(row_id, []), *aliases]))
                    if len(merged) != len(existing_synonyms.get(row_id, [])):
                        conn.execute(
                            "UPDATE nlp_lexicon_terms SET code = ?, synonyms_json = ?, updated_at = ? WHERE id = ?",
                            (code, json.dumps(merged, ensure_ascii=False), now, row_id),
                        )
                        synonyms_merged += 1
                    else:
                        conn.execute(
                            "UPDATE nlp_lexicon_terms SET code = ?, updated_at = ? WHERE id = ?",
                            (code, now, row_id),
                        )
                else:
                    conn.execute(
                        "UPDATE nlp_lexicon_terms SET code = ?, updated_at = ? WHERE id = ?",
                        (code, now, row_id),
                    )
                updated += 1
                continue
            if aliases:
                # 带派生别名的新行单独插（synonyms_json 非空），不进批量通道。
                conn.execute(
                    "INSERT INTO nlp_lexicon_terms(id, code, term, synonyms_json, category, "
                    "icd_category, is_core, created_at, updated_at) VALUES (?, ?, ?, ?, ?, '', 0, ?, ?)",
                    (f"term_{stamp}_{inserted}", code, name,
                     json.dumps(aliases, ensure_ascii=False), category, now, now),
                )
                inserted += 1
                continue
            batch.append((f"term_{stamp}_{inserted + len(batch)}", code, name, category))
            if len(batch) >= 5000:
                conn.executemany(
                    "INSERT INTO nlp_lexicon_terms(id, code, term, synonyms_json, category, "
                    "icd_category, is_core, created_at, updated_at) VALUES (?, ?, ?, '[]', ?, '', 0, ?, ?)",
                    [(i, c, t, category, now, now) for i, c, t, category in batch],
                )
                inserted += len(batch)
                batch.clear()
        if batch:
            conn.executemany(
                "INSERT INTO nlp_lexicon_terms(id, code, term, synonyms_json, category, "
                "icd_category, is_core, created_at, updated_at) VALUES (?, ?, ?, '[]', ?, '', 0, ?, ?)",
                [(i, c, t, category, now, now) for i, c, t, category in batch],
            )
            # 最后一批不足 5000 时也要计入新增数（此前只统计满批，页面少报）。
            inserted += len(batch)
        # 差集清理：Oracle 侧已停用（VALID_FLAG!=1）或删除的词条从镜像
        # 移除——只删本类别的、且本次拉到了全量数据（limit=0）才清理，
        # 试跑模式（limit>0）删了会把没拉到的词误伤。
        if not limit:
            incoming_names = {name for _code, name, _aliases in rows}
            stale_ids = [
                existing_ids[(name, cat)]
                for (name, cat) in existing_ids
                if cat == category and name not in incoming_names
            ]
            for i in range(0, len(stale_ids), 5000):
                chunk = stale_ids[i : i + 5000]
                conn.executemany(
                    "DELETE FROM nlp_lexicon_terms WHERE id = ?",
                    [(sid,) for sid in chunk],
                )
    # 同义词合并：业务侧 K_DICT_MAPPING_WORDS → 本地 synonyms_json。
    # 必须在 matcher._built_rows = -1 之前执行：别名变化不改变行数，
    # 只按行数判断是否重建的自动机不会自己发现镜像变了。
    mapping_stats = _apply_mapping_synonyms(db, category, mapping_rows, now)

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
    new_terms_created = 0
    all_skipped: list[str] = []
    all_conflicts: list[dict[str, str]] = []
    for item in payload.items:
        created_term = False
        if item.is_new_term and item.category == EXAM_BASIS_CATEGORY:
            created_term = dict_local_synonyms.ensure_local_exam_basis_term(
                db, item.target_code, item.target_term
            )
            if created_term:
                new_terms_created += 1
            if dict_local_synonyms.normalize_synonym(item.synonym) == dict_local_synonyms.normalize_synonym(
                item.target_term
            ):
                continue
        try:
            res = dict_local_synonyms.add_synonyms(
                db,
                category=item.category,
                target_code=item.target_code,
                target_term=item.target_term,
                synonyms=[item.synonym],
                source=item.source,
                enabled=True,
            )
            total_added += res["added"]
            all_skipped.extend(res["skipped"])
            all_conflicts.extend(res["conflicts"])
        except ValueError:
            if not created_term:
                all_skipped.append(item.synonym)
    if total_added > 0 or new_terms_created > 0:
        _invalidate_all_matchers(db)
    return {
        "added": total_added,
        "new_terms": new_terms_created,
        "skipped": all_skipped,
        "conflicts": all_conflicts,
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
