"""AI 预审服务契约：列迁移、批量范围语义、LLM 输出防幻觉校验。"""

import json
import tempfile
from pathlib import Path

import pytest

from app.clients.llm_client import LLMClient
from app.core.config import Settings
from app.db.database import Database, utc_now
from app.services.ai_review_service import AiReviewService
from app.services.knowledge_center_service import KnowledgeCenterService


@pytest.fixture
def env():
    with tempfile.TemporaryDirectory() as d:
        db = Database(Path(d) / 'ai.db')
        settings = Settings(_env_file=None, data_dir=Path(d), sqlite_path=db.path,
                            upload_dir=Path(d) / 'u', parsed_dir=Path(d) / 'p')
        kcs = KnowledgeCenterService(db, settings)
        kcs.ensure_tables()
        service = AiReviewService(db, LLMClient(settings, kcs.sys_config))
        now = utc_now()
        with db.connect() as conn:
            conn.execute(
                "INSERT INTO kg_nodes(id, doc_id, label, name, properties_json, status, created_at, updated_at) "
                "VALUES ('n1','d1','Disease','急性心肌梗死','{\"evidence_text\":\"...\"}','pending',?,?)", (now, now))
            conn.execute(
                "INSERT INTO kg_relationships(id, doc_id, start_node_id, start_node_name, end_node_id, end_node_name, "
                "relation_type, relation_name, properties_json, status, created_at, updated_at) "
                "VALUES ('r1','d1','n1','急性心肌梗死','n2','cTn','DISEASE_HAS_LAB_BASIS','依据','{}','pending',?,?)", (now, now))
        yield service, db


def test_ai_columns_migrated_and_pending_listed(env):
    service, db = env
    with db.connect() as conn:
        for table in ("kg_nodes", "kg_relationships"):
            cols = {r["name"] for r in conn.execute(f"PRAGMA table_info({table})")}
            assert {"ai_verdict", "ai_reason", "ai_confidence", "ai_reviewed_at", "reviewed_by"} <= cols


def test_pending_listed(env):
    service, _db = env
    pending = service.list_pending("d1")
    assert [n["id"] for n in pending["nodes"]] == ["n1"]
    assert [r["id"] for r in pending["relationships"]] == ["r1"]


def test_node_review_context_uses_saved_document_chunks_and_accepts_active_nodes(env):
    service, db = env
    with db.connect() as conn:
        conn.execute(
            "INSERT INTO documents(id, filename, title, status, file_path, created_at, updated_at) "
            "VALUES ('d1', 'source.pdf', 'Source', 'parsed', '', ?, ?)", (utc_now(), utc_now()),
        )
        conn.execute(
            "INSERT INTO chunks(id, doc_id, doc_title, content, page_no, section_title, chunk_index, metadata_json, created_at) "
            "VALUES ('c0', 'd1', 'Source', '正文保存了 节点的名称及上下文。', 3, '示例章节', 4, '{}', ?)", (utc_now(),),
        )
        conn.execute(
            "UPDATE kg_nodes SET status = 'active', evidence_json = ? WHERE id = 'n1'",
            (json.dumps({
                "mention": {"quote": "正文保存了节点的名称", "chunk_index": 99, "page_no": 42},
                "properties": {"unverified": {"quote": "原文里没有这句"}},
            }),),
        )
    sources = service._node_review_context("n1").sources
    assert [(source["chunk_index"], source["page_no"]) for source in sources] == [(4, 3)]
    assert sources[0]["field"] == "实体名称"
    with db.connect() as conn:
        conn.execute("UPDATE kg_nodes SET status = 'rejected' WHERE id = 'n1'")
    with pytest.raises(KeyError):
        service._node_review_context("n1")


def test_review_batch_single_side_ids_do_not_leak(env):
    """node_ids + doc_id 只动节点表：关系不得被 doc_id 裸命中。"""
    service, db = env
    result = service.review_batch("approve", doc_id="d1", node_ids=["n1"])
    assert result == {"nodes": 1, "relationships": 0}
    with db.connect() as conn:
        assert conn.execute("SELECT status FROM kg_nodes WHERE id='n1'").fetchone()["status"] == "active"
        assert conn.execute("SELECT status FROM kg_relationships WHERE id='r1'").fetchone()["status"] == "pending"
    # 重复执行不改写已定状态（幂等，active 不复计）。
    assert service.review_batch("approve", doc_id="d1", node_ids=["n1"]) == {"nodes": 0, "relationships": 0}


def test_review_batch_doc_without_ids_hits_both_tables(env):
    service, _db = env
    assert service.review_batch("reject", doc_id="d1") == {"nodes": 1, "relationships": 1}


def test_review_batch_ai_adoption_by_verdict(env):
    service, db = env
    with db.connect() as conn:
        conn.execute("UPDATE kg_relationships SET ai_verdict='approve' WHERE id='r1'")
    result = service.review_batch("approve", doc_id="d1", only_ai_verdict="approve", reviewed_by="ai")
    assert result == {"nodes": 0, "relationships": 1}
    with db.connect() as conn:
        row = conn.execute("SELECT status, reviewed_by FROM kg_relationships WHERE id='r1'").fetchone()
    assert row["status"] == "active" and row["reviewed_by"] == "ai"


def test_review_batch_rejects_invalid_input(env):
    service, _db = env
    with pytest.raises(ValueError, match="approve 或 reject"):
        service.review_batch("maybe")
    with pytest.raises(ValueError, match="only_ai_verdict"):
        service.review_batch("approve", only_ai_verdict="bogus")


class _FakeLLM:
    """LLM 输出混入幻觉 id / 非法 verdict：服务必须丢弃它们。"""

    def __init__(self, payload):
        self._payload = payload

    async def _chat(self, *args, **kwargs):
        return json.dumps(self._payload)

    @staticmethod
    def _extract_json(text):
        return text


def _complete_with_stub(coroutine):
    """The stub returns without I/O, so it can finish in one coroutine step."""
    try:
        with pytest.raises(StopIteration) as finished:
            coroutine.send(None)
    finally:
        coroutine.close()
    return finished.value.value


def _seed_parsed_chunks(db, rows):
    now = utc_now()
    with db.connect() as conn:
        conn.executemany(
            "INSERT INTO documents(id, filename, title, status, file_path, created_at, updated_at) "
            "VALUES (?, 'source.pdf', 'Guide', 'parsed', '', ?, ?)",
            [(doc_id, now, now) for doc_id in dict.fromkeys(row[0] for row in rows)],
        )
        conn.executemany(
            "INSERT INTO chunks(id, doc_id, doc_title, content, page_no, section_title, chunk_index, metadata_json, created_at) "
            "VALUES (?, ?, 'Guide', ?, ?, ?, ?, '{}', ?)",
            [(f"{doc_id}-{index}", doc_id, content, page, section, index, now)
             for doc_id, index, page, section, content in rows],
        )


def test_disease_lookup_recovers_source_without_existing_quote_and_validates_ai_suggestions(env):
    service, db = env
    _seed_parsed_chunks(db, [
        ("d1", 0, 1, "总论", "COPD 章节讨论一般情况。"),
        ("d1", 1, 3, "示例章节", "AECOPD 是该节讨论的实体名称。"),
        ("d1", 2, 4, "示例章节", "慢性阻塞性肺疾病\n急性加重是该段落讨论的实体。"),
        ("d1", 3, 5, "其他", "XAECOPDX 是另外一个词。"),
        ("d2", 1, 30, "其他指南", "AECOPD 不在被审核节点的来源文档里。"),
    ])
    with db.connect() as conn:
        conn.execute(
            "CREATE TABLE nlp_lexicon_terms (id TEXT PRIMARY KEY, code TEXT, term TEXT, "
            "synonyms_json TEXT, category TEXT, created_at TEXT, updated_at TEXT)"
        )
        conn.execute(
            "UPDATE kg_nodes SET name = '慢性阻塞性肺疾病急性加重', dict_term_code = 'J44', "
            "evidence_json = ? WHERE id = 'n1'",
            (json.dumps({"aliases": ["AECOPD"], "mention": {"quote": "旧引句未找到"}}),),
        )
        conn.execute(
            "INSERT INTO nlp_lexicon_terms(id, code, term, synonyms_json, category, created_at, updated_at) "
            "VALUES ('parent-code', 'J44', '慢性阻塞性肺疾病', '[\"COPD\"]', 'disease', ?, ?)",
            (utc_now(), utc_now()),
        )
    service.llm = _FakeLLM({
        "assessment": "no_obvious_issue",
        "summary": "回查原文可以核对名称。",
        "findings": [{"area": "名称", "problem": "核对阶段", "evidence": "编造的引句"}],
        "source_assessments": [
            {"source_id": "chunk-1", "quote": "AECOPD 是该节讨论的实体名称", "supported_fields": ["实体名称", "编造字段"]},
            {"source_id": "chunk-2", "quote": "编造的引句", "supported_fields": ["实体名称"]},
            {"source_id": "chunk-99", "quote": "AECOPD", "supported_fields": ["实体名称"]},
        ],
    })
    report = _complete_with_stub(service.review_node("n1"))
    assert report.sources == []
    assert report.lookup.scope == "disease"
    assert report.lookup.terms == ["慢性阻塞性肺疾病急性加重", "AECOPD"]
    assert [source.page_no for source in report.lookup.candidates] == [4, 3]
    assert [source.status for source in report.lookup.candidates] == ["unassessed", "supported"]
    assert report.lookup.candidates[1].supported_fields == ["实体名称"]
    assert not report.findings[0].evidence
    with db.connect() as conn:
        row = conn.execute("SELECT status, evidence_json FROM kg_nodes WHERE id = 'n1'").fetchone()
        assert row["status"] == "pending"
        assert json.loads(row["evidence_json"])["mention"]["quote"] == "旧引句未找到"


def test_lookup_for_linked_node_keeps_disease_context(env):
    service, db = env
    _seed_parsed_chunks(db, [
        ("d1", 0, 2, "其他病种", "该段提到检查示例。"),
        ("d1", 1, 4, "急性心肌梗死", "该段也提到检查示例。"),
        ("d1", 2, 5, "临床表现", "急性心肌梗死在这里与检查示例一同出现。"),
    ])
    with db.connect() as conn:
        conn.execute(
            "INSERT INTO kg_nodes(id, doc_id, label, name, properties_json, status, created_at, updated_at) "
            "VALUES ('n2','d1','ExamBasis','检查示例','{}','pending',?,?)", (utc_now(), utc_now()),
        )
    review = service._node_review_context("n2")
    assert review.terms == ["急性心肌梗死", "检查示例"]
    assert [source["page_no"] for source in review.candidates] == [5, 4]


def test_lookup_without_any_matching_source_skips_model(env):
    service, db = env
    _seed_parsed_chunks(db, [("d1", 0, 7, "示例", "这部分没有要核对的节点名称。")])
    service.llm = None
    report = _complete_with_stub(service.review_node("n1"))
    assert report.assessment == "insufficient_evidence"
    assert report.lookup.terms == ["急性心肌梗死"]
    assert report.sources == report.lookup.candidates == []


@pytest.mark.asyncio
async def test_review_items_drops_hallucinated_rows(env):
    service, db = env
    service.llm = _FakeLLM({"reviews": [
        {"id": "n1", "verdict": "approve", "reason": "引句支持", "confidence": 0.9},
        {"id": "ghost", "verdict": "approve", "reason": "幻觉", "confidence": 1.0},   # 不在本批
        {"id": "r1", "verdict": "maybe", "reason": "非法枚举", "confidence": 0.5},    # 枚举外
        {"id": "r1", "verdict": "reject", "reason": "方向错误", "confidence": "x"},   # confidence 容错
    ]})
    nodes, rels = service._load_pending("d1", 10, 10)
    node_reviews = await service._review_items("node", nodes)
    rel_reviews = await service._review_items("rel", rels)
    assert [r["id"] for r in node_reviews] == ["n1"]
    assert [r["id"] for r in rel_reviews] == ["r1"]
    assert rel_reviews[0]["confidence"] == 0.5  # 坏 confidence 回退默认
    assert service._write_reviews("kg_nodes", node_reviews) == 1
    with db.connect() as conn:
        row = conn.execute("SELECT ai_verdict, ai_reason FROM kg_nodes WHERE id='n1'").fetchone()
    assert row["ai_verdict"] == "approve" and "引句" in row["ai_reason"]
