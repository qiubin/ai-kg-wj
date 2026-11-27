# -*- coding: utf-8 -*-
"""同义词页 AI 新词候选与删文档清理的回归：无出处的 AI 新词候选不随文档删除，有出处的照常清理。"""

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.dict import router as dictionary_router
from app.api.dict_candidates import router as candidate_router
from app.core.config import Settings
from app.db.database import Database, get_db, utc_now
from app.services import dict_candidates
from app.services.exam_basis_dict import ExamBasisDict
from app.services.knowledge_center_service import KnowledgeCenterService


def _seed_document(db, doc_id):
    now = utc_now()
    with db.connect() as conn:
        conn.execute("INSERT INTO documents(id,filename,title,status,file_path,created_at,updated_at) "
                     "VALUES (?,?,?,'parsed','',?,?)", (doc_id, f"{doc_id}.pdf", f"指南 {doc_id}", now, now))


def _adopt_new_term(client, term="冠状动脉狭窄", synonym="冠脉狭窄"):
    """同义词页采纳 AI 建议的新词时发出的批量请求。"""
    return client.post("/dict/synonyms/batch", json={"items": [
        {"category": "exam_basis", "target_code": term, "target_term": term, "synonym": synonym,
         "source": "ai", "is_new_term": True},
    ]})


def _candidate_rows(db):
    with db.connect() as conn:
        return {row[0] for row in conn.execute("SELECT raw FROM dict_candidates")}


@pytest.fixture
def env(tmp_path):
    db = Database(tmp_path / "test.db")
    _seed_document(db, "doc")
    _seed_document(db, "doc2")
    with db.connect() as conn:
        dict_candidates.ensure_tables(conn)
    app = FastAPI()
    app.include_router(dictionary_router)
    app.include_router(candidate_router)
    app.dependency_overrides[get_db] = lambda: db
    service = KnowledgeCenterService(
        db, Settings(sqlite_path=db.path, data_dir=tmp_path, upload_dir=tmp_path / "uploads", parsed_dir=tmp_path / "parsed")
    )
    yield db, TestClient(app), service
    ExamBasisDict.invalidate()


def test_document_delete_keeps_ai_new_term_candidates_and_clears_doc_backed_ones(env):
    """删文档只清掉出处全没了的待审候选；AI 新词候选没有出处，删任何文档都不动。"""
    db, client, service = env
    assert _adopt_new_term(client).json()["deferred_synonyms"] == [{"term": "冠状动脉狭窄", "synonyms": ["冠脉狭窄"]}]
    assert _adopt_new_term(client, "心肌灌注缺损", "灌注缺损").status_code == 200
    with db.connect() as conn:
        doc_only = dict_candidates.add_candidate(
            conn, "exam_basis", "missing", "出处只在本文档", dict(doc_id="doc", quote="出处只在本文档"))
        dict_candidates.add_candidate(
            conn, "exam_basis", "missing", "别的文档的所见", dict(doc_id="doc2", quote="别的文档的所见"))
        shared = dict_candidates.add_candidate(
            conn, "exam_basis", "missing", "两篇文档都有", dict(doc_id="doc", quote="两篇文档都有"))
        dict_candidates.add_candidate(
            conn, "exam_basis", "missing", "两篇文档都有", dict(doc_id="doc2", quote="两篇文档都有"))
        # AI 新词后来又在某篇文档里被抽取到：候选多了一条文档出处，来源标记不变
        assert dict_candidates.add_candidate(
            conn, "exam_basis", "missing", "心肌灌注缺损", dict(doc_id="doc", quote="心肌灌注缺损")) in {
                row[0] for row in conn.execute("SELECT id FROM dict_candidates WHERE raw='心肌灌注缺损'")}

    stats = service.delete_document_cascade("doc")

    assert stats["deleted_dict_candidates"] == 1
    assert _candidate_rows(db) == {"冠状动脉狭窄", "心肌灌注缺损", "别的文档的所见", "两篇文档都有"}
    with db.connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM dict_candidates WHERE id=?", (shared,)).fetchone()[0] == 1

    # 另一篇文档也删掉后，出处全没了的普通候选才被清；AI 新词候选依旧保留
    assert service.delete_document_cascade("doc2")["deleted_dict_candidates"] == 2
    assert _candidate_rows(db) == {"冠状动脉狭窄", "心肌灌注缺损"}


def test_new_term_enters_mirror_only_after_review_and_publish(env):
    """采纳的新词先在字典补充审核里排队，审核通过并发布后才进镜像，之后同义词才写得进去。"""
    db, client, _ = env
    _adopt_new_term(client)

    queued = client.get("/dict/candidates", params={"category": "exam_basis"}).json()["items"]
    assert [(item["raw"], item["kind"], item["review_status"], item["publish_status"], item["options"],
             item["source_count"]) for item in queued] == [("冠状动脉狭窄", "missing", "pending", "none", [], 0)]
    assert ExamBasisDict.lookup(db, "冠脉狭窄") is None
    # 候选还没发布：同义词不写，也不让任何写法命中
    assert _adopt_new_term(client).json()["added"] == 0

    target = f"/dict/candidates/{queued[0]['id']}"
    review = client.post(f"{target}/review", json={"action": "create_local", "reviewer": "reviewer",
                                                   "new_code": "EXAM9001", "name": "冠状动脉狭窄"})
    assert review.status_code == 200, review.text
    assert client.post(f"{target}/publish").json()["publish_status"] == "published"
    with db.connect() as conn:
        published = conn.execute(
            "SELECT code, term FROM nlp_lexicon_terms WHERE category='exam_basis'").fetchall()
    assert [tuple(row) for row in published] == [("EXAM9001", "冠状动脉狭窄")]

    # 发布后镜像里有了真实编码：再采纳，同义词挂到真实编码上
    adopted = _adopt_new_term(client).json()
    assert (adopted["added"], adopted["deferred_synonyms"]) == (1, [])
    assert client.get("/dict/synonyms", params={"category": "exam_basis"}).json()["items"][0]["target_code"] == "EXAM9001"
