"""Dictionary mirror API — query, maintain, and import the dict mirror.

The mirror (nlp_lexicon_terms) feeds the AC dict matcher during extraction;
the authoritative source is the business Oracle dictionaries (K_ICD10_DICT
etc., TableNameEnum). Endpoints:

- GET  /dict/terms            list/filter (category, keyword, paging)
- GET  /dict/terms/{id}       single term with synonyms
- POST /dict/terms            create
- PUT  /dict/terms/{id}       update
- DELETE /dict/terms/{id}     delete
- GET  /dict/status           mirror stats + matcher build state
- POST /dict/import-oracle    pull one business dictionary into the mirror
"""

from __future__ import annotations

import json
import logging
import time
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from app.db.database import Database, get_db
from app.db.oracle import config_from_mapping, connect as oracle_connect
from app.services.dict_matcher import DictMatcher
from app.services.dict_synonyms import plan_updates
from app.services.sys_config_service import SysConfigService

logger = logging.getLogger("zoe-cdss")

router = APIRouter(prefix="/dict", tags=["dict"])

_matcher: DictMatcher | None = None

# TableNameEnum 枚举名 → (物理表, 编码列, 名称列, 镜像 category)
# category 决定 AC 匹配挂哪个字典身份（dict_matcher.category_to_label）。
ORACLE_DICT_SOURCES: dict[str, tuple[str, str, str, str]] = {
    "ICD10_DICT": ("K_ICD10_DICT", "CODE", "NAME", "disease"),
    "KNOWLEDGE_DRUG": ("K_DRUG_DICT", "CODE", "NAME", "drug"),
    "KNOWLEDGE_SYMPTOM": ("K_SYMPTOM_DICT", "CODE", "NAME", "symptom"),
    # 检验字典（LabCheck 的码域）——前端「字典镜像管理」一直列着它，
    # 但这里曾漏配，导致页面点「检验」返回 400、检验类同义词也同步不进来。
    "KNOWLEDGE_LAB_ITEM": ("K_LAB_ITEM_DICT", "CODE", "NAME", "lab"),
    # 2026-11 图谱单源：检验子项字典——LabBasis 节点的码域
    # （LabBasis.code = K_LAB_SUBITEM_DICT.CODE，患者 LIS 归一同域）。
    "KNOWLEDGE_LAB_SUBITEM": ("K_LAB_SUBITEM_DICT", "CODE", "NAME", "lab_subitem"),
    "KNOWLEDGE_EXAM": ("K_EXAM_ITEM_DICT", "CODE", "NAME", "exam"),
    "KNOWLEDGE_TREATMENT": ("K_TREATMENT_DICT", "CODE", "NAME", "treatment"),
    "KNOWLEDGE_OPERATION": ("K_OPERATION_HANDLE_DICT", "CODE", "NAME", "procedure"),
}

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


def _get_matcher(db: Database) -> DictMatcher:
    """Process-wide matcher so the automaton is built once, not per request."""
    global _matcher
    if _matcher is None or _matcher._db is not db:
        _matcher = DictMatcher(db)
    return _matcher


class TermIn(BaseModel):
    code: str = ""
    term: str
    synonyms: list[str] = Field(default_factory=list)
    category: str = "disease"
    icd_category: str = ""
    is_core: bool = False


@router.get("/terms")
def list_terms(
    category: str = Query("", description="按类别过滤；空=全部"),
    q: str = Query("", description="词条/编码/别名模糊搜索"),
    limit: int = Query(50, ge=1, le=500),
    offset: int = Query(0, ge=0),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    where: list[str] = []
    params: list[Any] = []
    if category:
        where.append("category = ?")
        params.append(category)
    if q:
        where.append("(term LIKE ? OR code LIKE ? OR synonyms_json LIKE ?)")
        params.extend([f"%{q}%"] * 3)
    clause = f"WHERE {' AND '.join(where)}" if where else ""
    with db.connect() as conn:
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
        rows = conn.execute(
            "SELECT category, COUNT(*) AS n FROM nlp_lexicon_terms GROUP BY category"
        ).fetchall()
        synonym_rows = conn.execute(
            "SELECT COUNT(*) FROM nlp_lexicon_terms WHERE synonyms_json NOT IN ('', '[]')"
        ).fetchone()[0]
    return {
        "mirror_rows": {r["category"]: r["n"] for r in rows},
        "total": sum(r["n"] for r in rows),
        "matcher_terms": len(matcher._terms) if matcher._automaton is not None else 0,
        "matcher_built": matcher._automaton is not None,
        "synonym_terms": synonym_rows,
        "oracle_sources": {code: table for code, (table, *_rest) in ORACLE_DICT_SOURCES.items()},
    }


@router.post("/import-oracle")
def import_from_oracle(
    dict_code: str = Query(..., description=f"TableNameEnum 枚举名之一: {list(ORACLE_DICT_SOURCES)}"),
    limit: int = Query(0, ge=0, description=">0 时只拉前 N 条（试跑）"),
    db: Database = Depends(get_db),
) -> dict[str, Any]:
    source = ORACLE_DICT_SOURCES.get(dict_code)
    if source is None:
        raise HTTPException(400, f"未知字典: {dict_code}；可选: {list(ORACLE_DICT_SOURCES)}")
    table, code_col, name_col, category = source

    sys_config = SysConfigService(db)
    mapping = sys_config.get_all_configs()
    try:
        conn_oracle = oracle_connect(config_from_mapping(mapping))
    except Exception as exc:
        raise HTTPException(502, f"业务库连接失败: {exc}") from exc

    # 只拉在用词条：业务字典表带 VALID_FLAG（'1' 在用）。停用词条混进镜像会
    # 让 AC 匹配挂上已作废编码；列不存在时（旧库结构）退回全量。
    sql = f"SELECT {code_col}, {name_col} FROM {table} WHERE VALID_FLAG = '1'"
    if limit:
        sql = f"SELECT * FROM ({sql}) WHERE ROWNUM <= {int(limit)}"
    try:
        cur = conn_oracle.cursor()
        rows = cur.execute(sql).fetchall()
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
    inserted = updated = 0
    # 全量镜像按 (term, category) 幂等：批量建内存索引替代逐行 SELECT，
    # 4 万行 ICD10 从 ~130s 降到秒级，且分批 commit 避免长事务锁库。
    with db.connect() as conn:
        existing_ids: dict[tuple[str, str], str] = {
            (r["term"], r["category"]): r["id"]
            for r in conn.execute(
                "SELECT id, term, category FROM nlp_lexicon_terms WHERE category = ?", (category,)
            )
        }
        batch: list[tuple[str, str, str, str]] = []
        stamp = now.replace(":", "").replace("-", "")
        for code, name in rows:
            name = str(name or "").strip()
            if not name:
                continue
            code = str(code or "").strip()
            key = (name, category)
            if key in existing_ids:
                conn.execute(
                    "UPDATE nlp_lexicon_terms SET code = ?, updated_at = ? WHERE id = ?",
                    (code, now, existing_ids[key]),
                )
                updated += 1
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
            incoming_names = {str(name or "").strip() for _code, name in rows}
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
    matcher = _get_matcher(db)
    matcher._built_rows = -1
    return {
        "dict_code": dict_code, "table": table, "pulled": len(rows),
        "inserted": inserted, "updated": updated,
        "mapping_synonyms": mapping_stats,
        "note": "自动机将在下次匹配时自动重建",
    }


@router.post("/terms")
def create_term(payload: TermIn, db: Database = Depends(get_db)) -> dict[str, Any]:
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
    _get_matcher(db)._built_rows = -1
    return {"id": tid}


@router.put("/terms/{term_id}")
def update_term(term_id: str, payload: TermIn, db: Database = Depends(get_db)) -> dict[str, Any]:
    now = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    with db.connect() as conn:
        cur = conn.execute(
            "UPDATE nlp_lexicon_terms SET code = ?, term = ?, synonyms_json = ?, category = ?, "
            "icd_category = ?, is_core = ?, updated_at = ? WHERE id = ?",
            (payload.code, payload.term, json.dumps(payload.synonyms, ensure_ascii=False),
             payload.category, payload.icd_category, int(payload.is_core), now, term_id),
        )
        if cur.rowcount == 0:
            raise HTTPException(404, "词条不存在")
    _get_matcher(db)._built_rows = -1
    return {"id": term_id}


@router.delete("/terms/{term_id}")
def delete_term(term_id: str, db: Database = Depends(get_db)) -> dict[str, Any]:
    with db.connect() as conn:
        cur = conn.execute("DELETE FROM nlp_lexicon_terms WHERE id = ?", (term_id,))
        if cur.rowcount == 0:
            raise HTTPException(404, "词条不存在")
    _get_matcher(db)._built_rows = -1
    return {"deleted": term_id}
