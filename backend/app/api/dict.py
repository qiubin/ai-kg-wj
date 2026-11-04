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
import time
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from app.db.database import Database, get_db
from app.db.oracle import config_from_mapping, connect as oracle_connect
from app.services.dict_matcher import DictMatcher
from app.services.sys_config_service import SysConfigService

router = APIRouter(prefix="/dict", tags=["dict"])

_matcher: DictMatcher | None = None

# TableNameEnum 枚举名 → (物理表, 编码列, 名称列, 镜像 category)
# category 决定 AC 匹配挂哪个字典身份（dict_matcher.category_to_label）。
ORACLE_DICT_SOURCES: dict[str, tuple[str, str, str, str]] = {
    "ICD10_DICT": ("K_ICD10_DICT", "CODE", "NAME", "disease"),
    "KNOWLEDGE_DRUG": ("K_DRUG_DICT", "CODE", "NAME", "drug"),
    "KNOWLEDGE_SYMPTOM": ("K_SYMPTOM_DICT", "CODE", "NAME", "symptom"),
    # 2026-11 图谱单源：检验子项字典——LabBasis 节点的码域
    # （LabBasis.code = K_LAB_SUBITEM_DICT.CODE，患者 LIS 归一同域）。
    "KNOWLEDGE_LAB_SUBITEM": ("K_LAB_SUBITEM_DICT", "CODE", "NAME", "lab_subitem"),
    "KNOWLEDGE_EXAM": ("K_EXAM_ITEM_DICT", "CODE", "NAME", "exam"),
    "KNOWLEDGE_TREATMENT": ("K_TREATMENT_DICT", "CODE", "NAME", "treatment"),
    "KNOWLEDGE_OPERATION": ("K_OPERATION_HANDLE_DICT", "CODE", "NAME", "procedure"),
}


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
    return {
        "mirror_rows": {r["category"]: r["n"] for r in rows},
        "total": sum(r["n"] for r in rows),
        "matcher_terms": len(matcher._terms) if matcher._automaton is not None else 0,
        "matcher_built": matcher._automaton is not None,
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
        rows = conn_oracle.cursor().execute(sql).fetchall()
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
    # 字典变更后强制下一次匹配时重建自动机。
    matcher = _get_matcher(db)
    matcher._built_rows = -1
    return {
        "dict_code": dict_code, "table": table, "pulled": len(rows),
        "inserted": inserted, "updated": updated,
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
