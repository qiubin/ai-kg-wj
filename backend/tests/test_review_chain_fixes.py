"""审核链评审缺陷回归：陈旧建议、回滚、status 枚举、confidence=0、空 ids。"""

import tempfile
from pathlib import Path

import pytest

from app.core.config import Settings
from app.db.database import Database, utc_now
from app.clients.llm_client import LLMClient
from app.services.ai_review_service import AiReviewService
from app.services.knowledge_center_service import KnowledgeCenterService


@pytest.fixture
def env():
    with tempfile.TemporaryDirectory() as d:
        db = Database(Path(d) / 'rc.db')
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
        yield service, kcs, db


def _ai_reviewed(db, table, row_id, verdict="approve", reviewed_at=None, updated_at=None):
    with db.connect() as conn:
        conn.execute(
            f"UPDATE {table} SET ai_verdict=?, ai_confidence=0.9, "
            "ai_reviewed_at=COALESCE(?, ai_reviewed_at), updated_at=COALESCE(?, updated_at) WHERE id=?",
            (verdict, reviewed_at, updated_at, row_id),
        )


def test_stale_ai_suggestion_not_adopted(env):
    """回归：建议生成后行又被编辑（ai_reviewed_at < updated_at）不得采纳。"""
    service, _kcs, db = env
    old, new = "2026-01-01T00:00:00Z", "2026-02-02T00:00:00Z"
    _ai_reviewed(db, "kg_nodes", "n1", reviewed_at=old, updated_at=new)
    _ai_reviewed(db, "kg_relationships", "r1", reviewed_at=old, updated_at=new)
    result = service.review_batch("approve", doc_id="d1", only_ai_verdict="approve", reviewed_by="ai")
    assert result == {"nodes": 0, "relationships": 0}
    # 新建议（时间戳不早于行更新时间）可正常采纳。
    _ai_reviewed(db, "kg_nodes", "n1", reviewed_at=new, updated_at=old)
    assert service.review_batch("approve", doc_id="d1", only_ai_verdict="approve", reviewed_by="ai")["nodes"] == 1


def test_rollback_ai_adopted_returns_pending_and_clears_lineage(env):
    """回归：AI 采纳整批回滚——退 pending、清 reviewed_by，人审行不动。"""
    service, _kcs, db = env
    with db.connect() as conn:
        conn.execute("UPDATE kg_nodes SET ai_verdict='approve', ai_reviewed_at=? WHERE id='n1'", (utc_now(),))
        conn.execute("UPDATE kg_relationships SET ai_verdict='approve', ai_reviewed_at=? WHERE id='r1'", (utc_now(),))
    service.review_batch("approve", doc_id="d1", only_ai_verdict="approve", reviewed_by="ai")
    # 人工通过的行（reviewed_by='human'）不受回滚影响。
    with db.connect() as conn:
        conn.execute(
            "INSERT INTO kg_nodes(id, doc_id, label, name, properties_json, status, reviewed_by, created_at, updated_at) "
            "VALUES ('n2','d1','Drug','阿司匹林','{}','active','human',?,?)", (utc_now(), utc_now()))
    result = service.rollback_ai_adopted(doc_id="d1")
    assert result["nodes"] == 1 and result["relationships"] == 1
    with db.connect() as conn:
        rows = {r["id"]: (r["status"], r["reviewed_by"]) for r in conn.execute(
            "SELECT id, status, reviewed_by FROM kg_nodes")}
    assert rows["n1"] == ("pending", None)
    assert rows["n2"] == ("active", "human")
    with db.connect() as conn:
        rel = conn.execute("SELECT status, reviewed_by FROM kg_relationships WHERE id='r1'").fetchone()
    assert rel["status"] == "pending" and rel["reviewed_by"] is None


def test_invalid_status_rejected(env):
    """回归：update_kg_node/update_kg_relationship 的 status 必须是合法枚举。"""
    _service, kcs, _db = env
    with pytest.raises(ValueError):
        kcs.update_kg_node("n1", status="bogus")
    with pytest.raises(ValueError):
        kcs.update_kg_relationship("r1", status="bypass")


def test_pending_to_active_records_human_lineage(env):
    """回归：pending→active 人工放行补记 reviewed_by='human'（不覆盖已有血缘）。"""
    _service, kcs, _db = env
    with _db.connect() as conn:
        conn.execute(
            "INSERT INTO kg_nodes(id, doc_id, label, name, properties_json, status, created_at, updated_at) "
            "VALUES ('n2','d1','Lab','cTn','{}','active',?,?)", (utc_now(), utc_now()))
    updated = kcs.update_kg_node("n1", status="active")
    assert updated["status"] == "active" and updated["reviewed_by"] == "human"
    rel = kcs.update_kg_relationship("r1", status="active")
    assert rel["status"] == "active" and rel["reviewed_by"] == "human"


@pytest.mark.asyncio
async def test_review_items_keeps_zero_confidence(env):
    """回归：confidence=0 是有效值，不能被 or 兜底吞成 0.5。"""
    service, _kcs, db = env

    class _FakeLLM:
        async def _chat(self, *a, **k):
            return ("{\"reviews\":[{\"id\":\"n1\",\"verdict\":\"approve\","
                    "\"reason\":\"引句支持\",\"confidence\":0}]}")

        def _extract_json(self, text):
            return text

    service.llm = _FakeLLM()
    nodes, _rels = service._load_pending("d1", 10, 10)
    reviews = await service._review_items("node", nodes)
    assert reviews and reviews[0]["confidence"] == 0.0


def test_review_batch_empty_ids_is_noop(env):
    """回归：显式空列表不退化为 doc 全量。"""
    service, _kcs, _db = env
    assert service.review_batch("approve", doc_id="d1", node_ids=[]) == {"nodes": 0, "relationships": 0}
    assert service.review_batch("reject", doc_id="d1", rel_ids=[]) == {"nodes": 0, "relationships": 0}
    assert service.review_batch("approve", node_ids=[], only_ai_verdict="approve") == {
        "nodes": 0, "relationships": 0,
    }


def test_rejected_node_is_listed_in_its_own_view_and_can_be_restored(env):
    """批量驳回后条目从实例列表消失、在「已驳回」里可见；撤销驳回后挂得上的直接恢复已入图。"""
    service, kcs, db = env
    now = utc_now()
    # n1 是疾病节点，r1 是它到 n2 的依据边：补上 n2 并让 r1 生效，n1 才有 active 出边
    with db.connect() as conn:
        conn.execute(
            "INSERT INTO kg_nodes(id, doc_id, label, name, properties_json, status, created_at, updated_at) "
            "VALUES ('n2','d1','LabBasis','cTn','{}','active',?,?)", (now, now),
        )
        conn.execute("UPDATE kg_relationships SET status='active' WHERE id='r1'")

    assert service.review_batch("reject", node_ids=["n1"]) == {"nodes": 1, "relationships": 0}
    page = kcs.list_kg_nodes_page(doc_id="d1")
    assert [n["id"] for n in page["items"]] == ["n2"]
    assert page["counts"]["rejected"] == 1
    rejected = kcs.list_kg_nodes_page(doc_id="d1", status="rejected")
    assert [n["id"] for n in rejected["items"]] == ["n1"]
    # 「已驳回」视图下，顶部统计仍按在库的 active / pending 算
    assert (rejected["counts"]["all"], rejected["counts"]["rejected"]) == (1, 1)

    result = service.restore_reviewed(node_ids=["n1"])
    assert (result["nodes"], result["activated_nodes"], result["unattached"]) == (1, 1, [])
    with db.connect() as conn:
        row = conn.execute("SELECT status, reviewed_by FROM kg_nodes WHERE id='n1'").fetchone()
    assert (row["status"], row["reviewed_by"]) == ("active", "human")
    assert [n["id"] for n in kcs.list_kg_nodes_page(doc_id="d1")["items"]] == ["n1", "n2"]


def test_restored_node_without_attachment_stays_pending(env):
    """没有关系可挂的节点撤销驳回后留在待审，不会假装已入图。"""
    service, _kcs, db = env
    with db.connect() as conn:
        conn.execute(
            "INSERT INTO kg_nodes(id, doc_id, label, name, properties_json, status, created_at, updated_at) "
            "VALUES ('n9','d1','Symptom','胸痛','{}','rejected',?,?)", (utc_now(), utc_now()),
        )
    result = service.restore_reviewed(node_ids=["n9", "missing"])
    assert (result["nodes"], result["activated_nodes"], result["unattached"]) == (1, 0, ["n9"])
    with db.connect() as conn:
        status = conn.execute("SELECT status FROM kg_nodes WHERE id='n9'").fetchone()[0]
    assert status == "pending"
