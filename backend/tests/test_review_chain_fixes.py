"""审核链评审缺陷回归：陈旧建议、回滚、status 枚举、confidence=0、空 ids。"""

import asyncio
import json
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


def _seed_pair(env, *, active=False):
    """n1（疾病）--r1--> n2（检验依据）；r1 原先带一条采纳后会清掉的告警。"""
    _service, _kcs, db = env
    now = utc_now()
    status = "active" if active else "pending"
    with db.connect() as conn:
        conn.execute(
            "INSERT INTO kg_nodes(id, doc_id, label, name, code, properties_json, status, quality_flags, "
            "created_at, updated_at) VALUES ('n2','d1','LabBasis','肌钙蛋白','S100423','{}',?, '[]', ?, ?)",
            (status, now, now),
        )
        conn.execute("UPDATE kg_nodes SET status='active' WHERE id='n1'")
        conn.execute(
            "UPDATE kg_relationships SET end_node_name='肌钙蛋白', status=?, properties_json=?, quality_flags=? "
            "WHERE id='r1'",
            (status, json.dumps({"evidence_text": "肌钙蛋白升高提示心肌损伤", "role": "DIAGNOSTIC",
                                 "direction": "HIGH"}), json.dumps(["basis_evidence_mismatch"])),
        )


def _row(db, table, row_id):
    with db.connect() as conn:
        return dict(conn.execute(f"SELECT * FROM {table} WHERE id = ?", (row_id,)).fetchone())


def test_adopting_relation_review_records_ai_lineage_and_rolls_back(env):
    """采纳关系 AI 审核：关系生效、告警清掉、血缘记 ai，可用「回滚 AI 批量采纳」撤回。"""
    service, _kcs, db = env
    _seed_pair(env)
    result = service.apply_relation_review("n1", [{"rel_id": "r1", "action": "keep", "reason": "原文支持"}])
    assert (result["confirmed"], result["rejected"], result["failed"]) == (1, 0, [])
    rel = _row(db, "kg_relationships", "r1")
    assert (rel["status"], rel["reviewed_by"], rel["ai_verdict"]) == ("active", "ai", "approve")
    assert rel["quality_flags"] == "[]"
    # 依据边生效后，端点节点挂得上主病种，随之入图
    assert _row(db, "kg_nodes", "n2")["status"] == "active"

    assert service.rollback_ai_adopted(rel_ids=["r1"])["relationships"] == 1
    rel = _row(db, "kg_relationships", "r1")
    assert (rel["status"], rel["reviewed_by"]) == ("pending", None)


def test_relation_review_delete_is_soft_and_keeps_endpoint(env):
    """AI 建议删除的关系改为驳回而不是物理删除；失去挂靠的端点退回待审，不连带删除。"""
    service, _kcs, db = env
    _seed_pair(env, active=True)
    result = service.apply_relation_review(
        "n1", [{"rel_id": "r1", "action": "delete", "reason": "原文是鉴别诊断", "end_node_name": "肌钙蛋白"}],
    )
    assert result["rejected"] == 1
    assert result["detached_nodes"] == ["n2"]
    rel = _row(db, "kg_relationships", "r1")
    assert (rel["status"], rel["reviewed_by"], rel["ai_verdict"]) == ("rejected", "ai", "reject")
    node = _row(db, "kg_nodes", "n2")
    assert node["status"] == "pending"
    assert "unattached" in node["quality_flags"]

    # 在「已驳回」里撤销：关系回到待审
    assert service.restore_reviewed(rel_ids=["r1"])["relationships"] == 1
    assert _row(db, "kg_relationships", "r1")["status"] == "pending"


def test_relation_review_apply_reports_failures_without_touching_others(env):
    service, _kcs, db = env
    _seed_pair(env)
    now = utc_now()
    with db.connect() as conn:
        # 一条不属于该节点、一条动作为空
        conn.execute(
            "INSERT INTO kg_relationships(id, doc_id, start_node_id, start_node_name, end_node_id, end_node_name, "
            "relation_type, relation_name, properties_json, status, created_at, updated_at) "
            "VALUES ('r9','d1','n2','肌钙蛋白','n1','急性心肌梗死','DISEASE_HAS_LAB_BASIS','依据','{}','pending',?,?)",
            (now, now),
        )
    result = service.apply_relation_review(
        "n1", [{"rel_id": "r9", "action": "keep"}, {"rel_id": "missing", "action": "keep"}],
    )
    assert (result["confirmed"], result["rejected"]) == (0, 0)
    assert [f["rel_id"] for f in result["failed"]] == ["r9", "missing"]
    assert _row(db, "kg_relationships", "r9")["status"] == "pending"
    assert _row(db, "kg_relationships", "r1")["status"] == "pending"


def test_node_saved_with_adopted_ai_fields_records_ai_lineage(env):
    """采纳单节点 AI 核对的属性建议并保存：血缘记 ai，可整批回滚。"""
    service, kcs, db = env
    kcs.update_kg_node(
        "n1", name="急性心肌梗死", label="Disease", properties={"definition": "心肌的缺血性坏死"},
        status="active", ai_adopted_fields=["definition"],
    )
    node = _row(db, "kg_nodes", "n1")
    assert (node["status"], node["reviewed_by"], node["ai_verdict"]) == ("active", "ai", "approve")
    assert "definition" in node["ai_reason"]
    assert service.rollback_ai_adopted(node_ids=["n1"])["nodes"] == 1
    assert _row(db, "kg_nodes", "n1")["status"] == "pending"


def test_failed_precheck_batches_are_counted(env, monkeypatch):
    """模型调用失败时不再静默：响应里带上失败的批次数。"""
    service, _kcs, _db = env

    async def boom(*_args, **_kwargs):
        raise RuntimeError("model unavailable")

    monkeypatch.setattr(service.llm, "_chat", boom)
    stats = asyncio.run(service.review_pending("d1"))
    assert stats["failed_batches"] == 2  # 节点一批、关系一批
    assert (stats["reviewed_nodes"], stats["reviewed_relationships"]) == (0, 0)


def test_list_filters_nodes_by_ai_verdict(env):
    service, kcs, db = env
    with db.connect() as conn:
        conn.execute("UPDATE kg_nodes SET ai_verdict='uncertain' WHERE id='n1'")
    page = kcs.list_kg_nodes_page(status="pending", ai_verdict="uncertain")
    assert [n["id"] for n in page["items"]] == ["n1"]
    assert page["counts"]["ai_uncertain"] == 1
    assert kcs.list_kg_nodes_page(status="pending", ai_verdict="approve")["items"] == []


def test_reattached_node_drops_unattached_flag(env):
    """重新挂上主病种的节点入图时去掉「未挂接」，其余告警保留。"""
    _service, kcs, db = env
    _seed_pair(env, active=True)
    with db.connect() as conn:
        conn.execute(
            "UPDATE kg_nodes SET status='pending', quality_flags=? WHERE id='n2'",
            (json.dumps(["unattached", "basis_no_direction"]),),
        )
    kcs._refresh_graph_attachment("d1")
    node = _row(db, "kg_nodes", "n2")
    assert node["status"] == "active"
    assert node["quality_flags"] == '["basis_no_direction"]'


def test_single_node_review_prompts_are_editable(env):
    from app.services.prompt_service import PromptService

    service, _kcs, db = env
    prompts = PromptService(db)
    default_node = service._node_review_prompt()
    assert default_node and service._relation_review_prompt()
    prompts.save_config("ai_review_node_system", "自定义的节点审核指令")
    assert service._node_review_prompt() == "自定义的节点审核指令"
    assert "ai_review_node_system" in prompts.DEFAULTS
    assert "ai_review_relation_system" in prompts.DEFAULTS
