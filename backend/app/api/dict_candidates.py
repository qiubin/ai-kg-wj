"""Review and publish dictionary proposals from document extraction."""

from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from app.api.dict import import_from_oracle
from app.db.database import Database, get_db
from app.services import dict_candidate_publication, dict_candidates
from app.services.dict_matcher import _norm
from app.services.dict_sources import category_labels


router = APIRouter(prefix="/dict/candidates", tags=["dict"])


@router.get("")
def list_candidates(
    category: str = "", status: str = "pending", publish_status: str = "", state: str = "",
    doc_id: str = "", job_id: str = "", q: str = "",
    limit: int = Query(10, ge=1, le=100), offset: int = Query(0, ge=0), db: Database = Depends(get_db),
):
    clauses, args = [], []
    # 页面只用一个合并状态：待审核 / 待发布 / 已发布 / 转业务维护 / 已驳回。
    state_clause = {
        "pending": "c.review_status='pending' AND c.publish_status<>'maintenance'",
        "approved": "c.review_status='approved' AND c.publish_status IN ('none','queued','publishing','failed')",
        "published": "c.publish_status='published'",
        "maintenance": "c.publish_status='maintenance'",
        "rejected": "c.review_status='rejected'",
        "resolved": "c.review_status='resolved'",
    }.get(state)
    if state_clause:
        clauses.append(state_clause)
    for column, value in (("category", category), ("review_status", status), ("publish_status", publish_status)):
        if value:
            clauses.append(f"c.{column}=?")
            args.append(value)
    if q:
        clauses.append("c.raw LIKE ?")
        args.append(f"%{q}%")
    if doc_id or job_id:
        filters = ["s.candidate_id=c.id"]
        if doc_id:
            filters.append("s.doc_id=?")
            args.append(doc_id)
        if job_id:
            filters.append("EXISTS (SELECT 1 FROM json_each(s.job_ids_json) WHERE value=?)")
            args.append(job_id)
        clauses.append(f"EXISTS (SELECT 1 FROM dict_candidate_sources s WHERE {' AND '.join(filters)})")
    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    with db.connect() as conn:
        dict_candidates.ensure_tables(conn)
        total = conn.execute(f"SELECT COUNT(*) FROM dict_candidates c {where}", args).fetchone()[0]
        rows = conn.execute(
            f"SELECT c.*, (SELECT COUNT(*) FROM dict_candidate_sources s WHERE s.candidate_id=c.id) AS source_count "
            f"FROM dict_candidates c {where} ORDER BY c.updated_at DESC,c.id LIMIT ? OFFSET ?", (*args, limit, offset),
        ).fetchall()
    return {"total": total, "items": [dict_candidates.candidate_view(row) for row in rows]}


@router.post("/backfill")
def backfill_candidates(doc_id: str = "", after: str = "", db: Database = Depends(get_db)):
    with db.connect() as conn:
        if doc_id:
            docs = [row[0] for row in conn.execute("SELECT id FROM documents WHERE id=?", (doc_id,))]
        else:
            docs = [row[0] for row in conn.execute("SELECT id FROM documents WHERE id>? ORDER BY id LIMIT 26", (after,))]
    counts = [dict_candidates.collect_document(db, doc) for doc in docs[:25]]
    return {"documents": len(counts), "candidate_hits": sum(counts), "next": docs[24] if len(docs) > 25 else ""}


class ProposalIn(BaseModel):
    doc_id: str = Field(min_length=1, max_length=200)
    category: str = Field(min_length=1, max_length=100)
    raw: str = Field(min_length=2, max_length=160)
    quote: str = Field(min_length=2, max_length=1200)


@router.post("")
def propose_candidate(payload: ProposalIn, db: Database = Depends(get_db)):
    raw, quote = payload.raw.strip(), payload.quote.strip()
    if payload.category not in category_labels() or len(_norm(raw)) < 2 or _norm(raw) not in _norm(quote):
        raise HTTPException(422, "请选择字典，并引用包含原词的文档原文")
    with db.connect() as conn:
        dict_candidates.ensure_tables(conn)
        chunk = next((r for r in conn.execute("SELECT content,page_no,section_title FROM extraction_chunks WHERE doc_id=? "
                                             "ORDER BY chunk_index", (payload.doc_id,))
                      if _norm(quote) in _norm(r["content"])), None)
        if not chunk:
            raise HTTPException(422, "在所选文档里找不到这段原文")
        candidate_id = dict_candidates.add_candidate(conn, payload.category, "missing", raw, {
            "doc_id": payload.doc_id, "quote": quote, "page_no": chunk["page_no"], "section": chunk["section_title"],
        })
    return {"id": candidate_id}


@router.get("/business-classes")
def list_business_classes(category: str = Query(...), db: Database = Depends(get_db)):
    try:
        return {"items": dict_candidate_publication.business_classes(db, category)}
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    except Exception as exc:
        raise HTTPException(502, f"业务分类查询失败: {exc}") from exc


@router.get("/business-grades")
def list_business_grades(category: str = Query(...), db: Database = Depends(get_db)):
    try:
        return {"items": dict_candidate_publication.business_grades(db, category)}
    except Exception as exc:
        raise HTTPException(502, f"手术等级查询失败: {exc}") from exc


@router.get("/{candidate_id}/sources")
def list_sources(candidate_id: str, db: Database = Depends(get_db)):
    with db.connect() as conn:
        dict_candidates.ensure_tables(conn)
        return {"items": [dict(row) for row in conn.execute(
            "SELECT s.doc_id,s.quote,s.page_no,s.section,s.node_id,d.title FROM dict_candidate_sources s "
            "JOIN documents d ON d.id=s.doc_id WHERE s.candidate_id=? ORDER BY d.title,s.page_no LIMIT 200", (candidate_id,),
        )]}


ReviewAction = Literal[
    "bind", "alias_local", "alias_business", "create_local", "create_business", "maintenance", "resolve_business", "reject",
]


class ReviewIn(BaseModel):
    action: ReviewAction
    reviewer: str = Field(min_length=1, max_length=80, pattern=r"\S")
    target_id: str = Field(default="", max_length=200)
    target_code: str = Field(default="", max_length=200)
    name: str = Field(default="", max_length=200)
    new_code: str = Field(default="", max_length=200)
    class_id: str = Field(default="", max_length=200)
    operation_grade: str = Field(default="", max_length=20)
    term_code_rule: str = Field(default="", max_length=100)
    note: str = Field(default="", max_length=500)


class ReviewBatchIn(BaseModel):
    ids: list[str]
    action: ReviewAction
    reviewer: str = Field(min_length=1, max_length=80, pattern=r"\S")
    target_id: str = Field(default="", max_length=200)
    target_code: str = Field(default="", max_length=200)
    note: str = Field(default="", max_length=500)
    # create_local 专用：逐条正式编码 {候选 id: 编码}；检查所见的编码是人工给的 canonical 码
    codes: dict[str, str] = Field(default_factory=dict)


class PublishBatchIn(BaseModel):
    ids: list[str]


REVIEW_BATCH_LIMIT = 200
PUBLISH_BATCH_LIMIT = 50


def _import_source(db: Database):
    """单条、批量发布共用：按业务字典码刷新本地镜像。"""
    return lambda code: import_from_oracle(dict_code=code, limit=0, db=db)


@router.post("/{candidate_id}/review")
def review_candidate(candidate_id: str, payload: ReviewIn, db: Database = Depends(get_db)):
    decision = {key: value.strip() for key, value in payload.model_dump(exclude={"reviewer"}).items()}
    try:
        return dict_candidate_publication.review(db, candidate_id, decision, payload.reviewer.strip())
    except KeyError as exc:
        raise HTTPException(404, "找不到候选") from exc
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc


@router.post("/{candidate_id}/publish")
def publish_candidate(candidate_id: str, db: Database = Depends(get_db)):
    try:
        return dict_candidate_publication.publish(db, candidate_id, import_source=_import_source(db))
    except KeyError as exc:
        raise HTTPException(404, "找不到候选") from exc
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc


@router.delete("/{candidate_id}")
def delete_candidate(candidate_id: str, db: Database = Depends(get_db)):
    try:
        return dict_candidates.delete_candidate(db, candidate_id)
    except KeyError as exc:
        raise HTTPException(404, "找不到候选") from exc
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc


@router.post("/review-batch")
def review_batch(payload: ReviewBatchIn, db: Database = Depends(get_db)):
    """批量审核：选中的候选用同一个审核结论，逐条沿用单条审核的校验，单条失败不影响其它条。"""
    if not payload.ids:
        raise HTTPException(422, "请先选择要审核的候选")
    if len(payload.ids) > REVIEW_BATCH_LIMIT:
        raise HTTPException(422, f"一次最多审核 {REVIEW_BATCH_LIMIT} 条候选，请减少选择")
    decision = {key: value.strip() for key, value in payload.model_dump(
        exclude={"ids", "reviewer", "codes"}).items()}
    codes = {key: value.strip() for key, value in payload.codes.items()}
    return dict_candidate_publication.review_batch(db, payload.ids, decision, payload.reviewer.strip(), codes)


@router.post("/publish-batch")
def publish_batch(payload: PublishBatchIn, db: Database = Depends(get_db)):
    """批量发布：只发布已审核通过且尚未发布的候选，其余逐条标失败并写明原因。"""
    if not payload.ids:
        raise HTTPException(422, "请先选择要发布的候选")
    if len(payload.ids) > PUBLISH_BATCH_LIMIT:
        raise HTTPException(422, f"一次最多发布 {PUBLISH_BATCH_LIMIT} 条候选，请减少选择")
    return dict_candidate_publication.publish_batch(db, ids=payload.ids, import_source=_import_source(db))
