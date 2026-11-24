"""质量升级回归测试：解析缓存 LRU、AI 预审自动分批与一致率统计、ExamBasis 一键补字典闭环。"""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path

import pytest

from app.clients.llm_client import LLMClient
from app.core.config import Settings
from app.db.database import Database, utc_now
from app.parsing.cache import ParseCache
from app.services.ai_review_service import AiReviewService
from app.services.exam_basis_dict import ExamBasisDict, list_exam_basis_terms
from app.services.knowledge_center_service import KnowledgeCenterService


@pytest.fixture
def review_env():
    with tempfile.TemporaryDirectory() as d:
        db = Database(Path(d) / "upgrade.db")
        settings = Settings(
            _env_file=None,
            data_dir=Path(d),
            sqlite_path=db.path,
            upload_dir=Path(d) / "u",
            parsed_dir=Path(d) / "p",
        )
        kcs = KnowledgeCenterService(db, settings)
        kcs.ensure_tables()
        ExamBasisDict.invalidate()
        service = AiReviewService(db, LLMClient(settings, kcs.sys_config))
        yield service, db
        ExamBasisDict.invalidate()


def test_parse_cache_lru_evicts_oldest_entries_and_protects_hot_hit(tmp_path: Path):
    cache = ParseCache(tmp_path / "cache", max_entries=2, max_bytes=None)
    p1 = cache.put("h1", {"doc": 1})
    p2 = cache.put("h2", {"doc": 2})
    # 显式拉大 mtime 间隔，避免 Windows 文件系统时间粒度导致同秒
    os.utime(p1, (1_000_000, 1_000_000))
    os.utime(p2, (1_000_010, 1_000_010))

    # 命中 h1，刷新其访问时间（比 h2 晚）
    assert cache.get("h1") == {"doc": 1}
    os.utime(p1, (1_000_020, 1_000_020))

    # 写入 h3 触发淘汰：h2 最旧应被删，热命中的 h1 和刚写入的 h3 存活
    p3 = cache.put("h3", {"doc": 3})
    assert p3.exists()
    assert cache.get("h1") == {"doc": 1}
    assert cache.get("h2") is None
    assert cache.get("h3") == {"doc": 3}


def test_parse_cache_evicts_by_max_bytes_and_skips_oversized_single_entry(tmp_path: Path):
    cache = ParseCache(tmp_path / "cache", max_entries=10, max_bytes=120)
    p1 = cache.put("b1", {"payload": "a" * 50})
    assert p1 is not None and p1.exists()
    os.utime(p1, (1_000_000, 1_000_000))
    # 第二条单条不超 120B，但与 b1 之和超 120B -> 淘汰旧的 b1，保留 b2
    p2 = cache.put("b2", {"payload": "b" * 50})
    assert p2 is not None and p2.exists()
    assert not p1.exists()
    # 单条本身超 max_bytes -> 直接跳过写盘返回 None，严格不突破上限
    p3 = cache.put("b3", {"payload": "c" * 200})
    assert p3 is None
    assert cache.get("b3") is None


@pytest.mark.asyncio
async def test_ai_review_writeback_rejects_stale_snapshot_when_edited_in_flight(review_env, monkeypatch):
    """P1-1 回归：送审后、LLM 返回前节点被修改，旧建议必须被乐观锁丢弃，不能放行新内容。"""
    service, db = review_env
    with db.connect() as conn:
        conn.execute(
            "INSERT INTO kg_nodes(id, doc_id, label, name, properties_json, status, created_at, updated_at) "
            "VALUES ('race1','d1','Symptom','旧症状名','{}','pending','2026-11-23T01:00:00Z','2026-11-23T01:00:00Z')"
        )

    async def fake_chat(prompt: str, **kwargs):
        # 模拟模型推理期间人工修改了该节点（updated_at 前进）
        with db.connect() as conn:
            conn.execute(
                "UPDATE kg_nodes SET name = '修改后的新症状', updated_at = '2026-11-23T05:00:00Z' "
                "WHERE id = 'race1'"
            )
        return json.dumps({
            "reviews": [{"id": "race1", "verdict": "approve", "reason": "基于旧内容通过", "confidence": 0.95}]
        })

    monkeypatch.setattr(service.llm, "_chat", fake_chat)

    res = await service.review_pending("d1")
    assert res["reviewed_nodes"] == 0

    # 即使随后一键采纳 approve，该节点也绝不能被激活
    adopted = service.review_batch("approve", doc_id="d1", only_ai_verdict="approve", reviewed_by="ai")
    assert adopted["nodes"] == 0
    with db.connect() as conn:
        row = conn.execute("SELECT status, ai_verdict FROM kg_nodes WHERE id = 'race1'").fetchone()
    assert row["status"] == "pending"
    assert row["ai_verdict"] is None


@pytest.mark.asyncio
async def test_ai_review_all_batches_and_prevents_infinite_loop(review_env, monkeypatch):
    service, db = review_env
    now = utc_now()
    with db.connect() as conn:
        for i in range(5):
            conn.execute(
                "INSERT INTO kg_nodes(id, doc_id, label, name, properties_json, status, created_at, updated_at) "
                "VALUES (?, 'd1', 'Symptom', ?, '{}', 'pending', ?, ?)",
                (f"n{i}", f"症状{i}", now, now),
            )

    # 故意漏掉 n4，验证 review_all 跑完 3 轮不会对 n4 死循环
    async def fake_chat(prompt: str, **kwargs):
        ids = []
        for line in prompt.splitlines():
            if line.startswith("- id="):
                nid = line.split()[1].split("=")[1]
                if nid != "n4":
                    ids.append(nid)
        return json.dumps({
            "reviews": [{"id": nid, "verdict": "approve", "reason": "ok", "confidence": 0.9} for nid in ids]
        })

    monkeypatch.setattr(service.llm, "_chat", fake_chat)

    stats = await service.review_pending("d1", node_limit=2, rel_limit=2, review_all=True, max_rounds=10)
    assert stats["rounds"] == 3
    assert stats["pending_nodes"] == 5
    assert stats["reviewed_nodes"] == 4
    assert stats["remaining_nodes"] == 1


@pytest.mark.asyncio
async def test_ai_review_only_unreviewed_includes_stale_rows(review_env, monkeypatch):
    service, db = review_env
    with db.connect() as conn:
        # 新鲜已预审行：应跳过
        conn.execute(
            "INSERT INTO kg_nodes(id, doc_id, label, name, properties_json, status, "
            "ai_verdict, ai_reviewed_at, created_at, updated_at) "
            "VALUES ('fresh', 'd1', 'Symptom', '胸痛', '{}', 'pending', 'approve', "
            "'2026-11-23T02:00:00Z', '2026-11-23T01:00:00Z', '2026-11-23T01:30:00Z')"
        )
        # 陈旧已预审行（updated_at > ai_reviewed_at）：应纳入重审
        conn.execute(
            "INSERT INTO kg_nodes(id, doc_id, label, name, properties_json, status, "
            "ai_verdict, ai_reviewed_at, created_at, updated_at) "
            "VALUES ('stale', 'd1', 'Symptom', '气促', '{}', 'pending', 'approve', "
            "'2026-11-23T01:00:00Z', '2026-11-23T01:00:00Z', '2026-11-23T02:00:00Z')"
        )

    called_ids: list[str] = []

    async def fake_chat(prompt: str, **kwargs):
        for line in prompt.splitlines():
            if line.startswith("- id="):
                called_ids.append(line.split()[1].split("=")[1])
        return json.dumps({
            "reviews": [{"id": "stale", "verdict": "uncertain", "reason": "updated", "confidence": 0.6}]
        })

    monkeypatch.setattr(service.llm, "_chat", fake_chat)

    stats = await service.review_pending("d1", only_unreviewed=True)
    assert called_ids == ["stale"]
    assert stats["reviewed_nodes"] == 1


def test_ai_review_stats_calibration_metrics(review_env):
    service, db = review_env
    now = utc_now()
    with db.connect() as conn:
        # pending: 1 新鲜已预审 approve, 1 陈旧过期 approve (ai_reviewed_at < updated_at), 1 未预审
        conn.execute(
            "INSERT INTO kg_nodes(id, doc_id, label, name, properties_json, status, "
            "ai_verdict, ai_reviewed_at, created_at, updated_at) "
            "VALUES ('p1','d1','Symptom','A','{}','pending','approve','2026-11-23T02:00:00Z',"
            "'2026-11-23T01:00:00Z','2026-11-23T01:30:00Z')"
        )
        conn.execute(
            "INSERT INTO kg_nodes(id, doc_id, label, name, properties_json, status, "
            "ai_verdict, ai_reviewed_at, created_at, updated_at) "
            "VALUES ('p_stale','d1','Symptom','A2','{}','pending','approve','2026-11-23T01:00:00Z',"
            "'2026-11-23T01:00:00Z','2026-11-23T02:30:00Z')"
        )
        conn.execute(
            "INSERT INTO kg_nodes(id, doc_id, label, name, properties_json, status, ai_verdict, created_at, updated_at) "
            "VALUES ('p2','d1','Symptom','B','{}','pending',NULL,?,?)", (now, now)
        )
        # settled: 1 ai_adopted, 2 human_agreed (approve->active, reject->rejected), 1 human_overridden (approve->rejected)
        conn.execute(
            "INSERT INTO kg_nodes(id, doc_id, label, name, properties_json, status, ai_verdict, reviewed_by, created_at, updated_at) "
            "VALUES ('s1','d1','Symptom','C','{}','active','approve','ai',?,?)", (now, now)
        )
        conn.execute(
            "INSERT INTO kg_nodes(id, doc_id, label, name, properties_json, status, ai_verdict, reviewed_by, created_at, updated_at) "
            "VALUES ('s2','d1','Symptom','D','{}','active','approve','human',?,?)", (now, now)
        )
        conn.execute(
            "INSERT INTO kg_nodes(id, doc_id, label, name, properties_json, status, ai_verdict, reviewed_by, created_at, updated_at) "
            "VALUES ('s3','d1','Symptom','E','{}','rejected','reject','human',?,?)", (now, now)
        )
        conn.execute(
            "INSERT INTO kg_nodes(id, doc_id, label, name, properties_json, status, ai_verdict, reviewed_by, created_at, updated_at) "
            "VALUES ('s4','d1','Symptom','F','{}','rejected','approve','human',?,?)", (now, now)
        )

    stats = service.review_stats("d1")
    # 过期条目 p_stale 与服务端 _UNREVIEWED_CLAUSE 同口径：计入 unreviewed & stale，不计入 reviewed
    assert stats["pending"] == {
        "total": 3,
        "reviewed": 1,
        "unreviewed": 2,
        "stale": 1,
        "verdicts": {"approve": 1, "reject": 0, "uncertain": 0},
    }
    assert stats["calibration"] == {
        "ai_adopted": 1,
        "human_agreed": 2,
        "human_overridden": 1,
        "human_total": 3,
        "agreement_rate": round(2 / 3, 4),
    }


def test_resolve_exam_basis_new_and_alias_with_gate_protection(review_env):
    service, db = review_env
    now = utc_now()
    with db.connect() as conn:
        # active 根疾病
        conn.execute(
            "INSERT INTO kg_nodes(id, doc_id, label, name, properties_json, status, dict_term_code, created_at, updated_at) "
            "VALUES ('dis1','d1','Disease','肺栓塞','{}','active','I26.900',?,?)", (now, now)
        )
        # 三个待审无码 ExamBasis 节点
        conn.execute(
            "INSERT INTO kg_nodes(id, doc_id, label, name, code, properties_json, status, quality_flags, created_at, updated_at) "
            "VALUES ('ex1','d1','ExamBasis','肺动脉充盈缺损','old_code','{\"code\":\"old_code\"}','pending','[\"basis_no_dict_code\"]',?,?)", (now, now)
        )
        conn.execute(
            "INSERT INTO kg_nodes(id, doc_id, label, name, properties_json, status, quality_flags, created_at, updated_at) "
            "VALUES ('ex2','d1','ExamBasis','肺动脉内充盈缺损','{}','pending','[\"basis_no_dict_code\"]',?,?)", (now, now)
        )
        conn.execute(
            "INSERT INTO kg_nodes(id, doc_id, label, name, properties_json, status, quality_flags, created_at, updated_at) "
            "VALUES ('ex3','d1','ExamBasis','右心室扩大','{}','pending','[\"basis_no_dict_code\"]',?,?)", (now, now)
        )
        # ex1 关联的干净依据边（唯一阻断是 basis_endpoint_no_code）
        conn.execute(
            "INSERT INTO kg_relationships(id, doc_id, start_node_id, start_node_name, end_node_id, end_node_name, "
            "relation_type, relation_name, properties_json, status, quality_flags, created_at, updated_at) "
            "VALUES ('rel1','d1','dis1','肺栓塞','ex1','肺动脉充盈缺损','DISEASE_HAS_EXAM_BASIS','疾病有检查依据',"
            "'{\"polarity\":\"POS\"}','pending','[\"basis_endpoint_no_code\"]',?,?)", (now, now)
        )
        # ex2 关联的带否定语境告警的依据边
        conn.execute(
            "INSERT INTO kg_relationships(id, doc_id, start_node_id, start_node_name, end_node_id, end_node_name, "
            "relation_type, relation_name, properties_json, status, quality_flags, created_at, updated_at) "
            "VALUES ('rel2','d1','dis1','肺栓塞','ex2','肺动脉内充盈缺损','DISEASE_HAS_EXAM_BASIS','疾病有检查依据',"
            "'{\"polarity\":\"POS\"}','pending','[\"basis_endpoint_no_code\",\"basis_negation_context\"]',?,?)", (now, now)
        )
        # P1-2 回归：ex3 关联的缺原文证据的依据边（带 no_relation_evidence，即使补码也绝不能自动激活！）
        conn.execute(
            "INSERT INTO kg_relationships(id, doc_id, start_node_id, start_node_name, end_node_id, end_node_name, "
            "relation_type, relation_name, properties_json, status, quality_flags, created_at, updated_at) "
            "VALUES ('rel3','d1','dis1','肺栓塞','ex3','右心室扩大','DISEASE_HAS_EXAM_BASIS','疾病有检查依据',"
            "'{\"polarity\":\"POS\"}','pending','[\"basis_endpoint_no_code\",\"no_relation_evidence\"]',?,?)", (now, now)
        )

    # 1. mode='new' 补入标准词 -> ex1 和 rel1 自动挂码并激活，且旧 code/properties_json.code 被新码覆盖
    res1 = service.resolve_exam_basis_node(
        "ex1", mode="new", canonical_name="肺动脉充盈缺损", canonical_code="pa_filling_defect", activate=True
    )
    assert res1["term"]["code"] == "pa_filling_defect"
    assert res1["matched_nodes"] == 1
    assert res1["activated_nodes"] == 1
    assert res1["activated_relationships"] == 1
    assert ExamBasisDict.lookup(db, "肺动脉充盈缺损") == ("pa_filling_defect", "肺动脉充盈缺损")

    # 2. mode='alias' 将 ex2 归入刚才的标准词别名 -> 挂码成功，但 rel2 因仍有 basis_negation_context 保持 pending
    terms = list_exam_basis_terms(db)
    assert len(terms) == 1
    res2 = service.resolve_exam_basis_node(
        "ex2", mode="alias", target_term_id=terms[0]["id"], activate=True
    )
    assert res2["matched_nodes"] == 1
    assert res2["updated_relationships"] == 1
    assert res2["activated_relationships"] == 0
    assert res2["activated_nodes"] == 0
    assert ExamBasisDict.lookup(db, "肺动脉内充盈缺损") == ("pa_filling_defect", "肺动脉充盈缺损")

    # 3. P1-2：ex3 补码后 rel3 仍有 no_relation_evidence，绝不能被激活
    res3 = service.resolve_exam_basis_node(
        "ex3", mode="new", canonical_name="右心室扩大", canonical_code="rv_enlargement", activate=True
    )
    assert res3["matched_nodes"] == 1
    assert res3["activated_relationships"] == 0
    assert res3["activated_nodes"] == 0

    with db.connect() as conn:
        n1 = conn.execute("SELECT status, code, dict_term_code, properties_json, quality_flags FROM kg_nodes WHERE id = 'ex1'").fetchone()
        n2 = conn.execute("SELECT status, dict_term_code, quality_flags FROM kg_nodes WHERE id = 'ex2'").fetchone()
        r1 = conn.execute("SELECT status, quality_flags FROM kg_relationships WHERE id = 'rel1'").fetchone()
        r2 = conn.execute("SELECT status, quality_flags FROM kg_relationships WHERE id = 'rel2'").fetchone()
        r3 = conn.execute("SELECT status, quality_flags FROM kg_relationships WHERE id = 'rel3'").fetchone()
    assert (n1["status"], n1["code"], n1["dict_term_code"], json.loads(n1["properties_json"])["code"], json.loads(n1["quality_flags"])) == (
        "active", "pa_filling_defect", "pa_filling_defect", "pa_filling_defect", []
    )
    assert (n2["status"], n2["dict_term_code"], json.loads(n2["quality_flags"])) == ("pending", "pa_filling_defect", [])
    assert (r1["status"], json.loads(r1["quality_flags"])) == ("active", [])
    assert (r2["status"], json.loads(r2["quality_flags"])) == ("pending", ["basis_negation_context"])
    assert (r3["status"], json.loads(r3["quality_flags"])) == ("pending", ["no_relation_evidence"])

    # 4. P1-3 回归：已归属 A 的别名（含全半角变体）绝不能再归属给 B
    all_terms = {t["code"]: t for t in list_exam_basis_terms(db)}
    with pytest.raises(ValueError, match="已归属于标准词"):
        service.resolve_exam_basis_node(
            "ex2", mode="alias", target_term_id=all_terms["rv_enlargement"]["id"], activate=True
        )
    # 冲突拒绝后，字典查询仍准确指向原主 pa_filling_defect
    assert ExamBasisDict.lookup(db, "肺动脉内充盈缺损") == ("pa_filling_defect", "肺动脉充盈缺损")

    # 5. 非 ExamBasis 节点应被拒绝
    with pytest.raises(ValueError):
        service.resolve_exam_basis_node("dis1", mode="new", canonical_name="肺栓塞")


def test_exam_basis_sync_payload_uses_dict_term_code_over_stale_props_code(tmp_path: Path):
    """P1-4 回归：本地已挂新 dict_term_code 时，同步载荷 code 必须用新码，绝不能发旧属性码。"""
    from app.services.business_sync_service import BusinessSyncService

    db = Database(tmp_path / "payload.db")
    settings = Settings(
        _env_file=None,
        data_dir=tmp_path,
        sqlite_path=db.path,
        upload_dir=tmp_path / "u",
        parsed_dir=tmp_path / "p",
    )
    sync_svc = BusinessSyncService(db, settings)
    payload = json.loads(sync_svc._node_properties({
        "id": "ex1",
        "doc_id": "d1",
        "label": "ExamBasis",
        "name": "肺动脉充盈缺损",
        "code": "legacy_col_code",
        "dict_term_code": "pa_filling_defect",
        "properties_json": json.dumps({"code": "legacy_prop_code"}),
        "evidence_json": "",
    }))
    assert payload["code"] == "pa_filling_defect"


def test_template_schema_hash_and_drift_detection(tmp_path: Path):
    from app.services.document_service import DocumentService
    from app.services.task_service import TaskService

    db = Database(tmp_path / "drift.db")
    settings = Settings(
        _env_file=None,
        data_dir=tmp_path,
        sqlite_path=db.path,
        upload_dir=tmp_path / "u",
        parsed_dir=tmp_path / "p",
    )
    kcs = KnowledgeCenterService(db, settings)
    kcs.ensure_tables()
    doc_svc = DocumentService(db, settings)
    task_svc = TaskService(db, settings, doc_svc, kcs)
    now = utc_now()

    with db.connect() as conn:
        conn.execute(
            "INSERT INTO knowledge_templates(id, name, template_type, payload_json, created_at, updated_at) "
            "VALUES ('tpl1', '疾病图谱', 'graph', ?, ?, ?)",
            (json.dumps({"node_classes": [{"classCode": "Disease"}], "relationships": []}), now, now),
        )
        h1 = TaskService._compute_template_schema_hash(conn, None, "tpl1")
        assert len(h1) == 16
        conn.execute(
            "INSERT INTO knowledge_extraction_jobs(id, doc_id, doc_ids_json, graph_template_id, "
            "template_schema_hash, status, message, progress, created_at, updated_at) "
            "VALUES ('job1', 'd1', '[\"d1\"]', 'tpl1', ?, 'success', 'ok', 100, ?, ?)",
            (h1, now, now),
        )
        # 历史任务无指纹：绝不误报 outdated
        conn.execute(
            "INSERT INTO knowledge_extraction_jobs(id, doc_id, doc_ids_json, graph_template_id, "
            "template_schema_hash, status, message, progress, created_at, updated_at) "
            "VALUES ('job_legacy', 'd1', '[\"d1\"]', 'tpl1', NULL, 'success', 'ok', 100, ?, ?)",
            (now, now),
        )

    assert task_svc.get_job("job1")["template_outdated"] is False
    assert task_svc.get_job("job1")["template_status"] == "current"
    assert task_svc.get_job("job_legacy")["template_outdated"] is False
    assert task_svc.get_job("job_legacy")["template_status"] == "unknown"

    # 修改模板结构后，job1 自动标出 template_outdated=True / template_status='outdated'
    with db.connect() as conn:
        conn.execute(
            "UPDATE knowledge_templates SET payload_json = ? WHERE id = 'tpl1'",
            (json.dumps({"node_classes": [{"classCode": "Disease"}, {"classCode": "Symptom"}], "relationships": []}),),
        )

    hist = task_svc.list_history(page=1, page_size=10, doc_id="d1", status=None)
    by_id = {item["id"]: item for item in hist["items"]}
    assert by_id["job1"]["template_outdated"] is True
    assert by_id["job1"]["template_status"] == "outdated"
    assert by_id["job_legacy"]["template_outdated"] is False
    assert by_id["job_legacy"]["template_status"] == "unknown"

    # 删除模板后，job1 明确标出 template_status='deleted'
    with db.connect() as conn:
        conn.execute("DELETE FROM knowledge_templates WHERE id = 'tpl1'")
    deleted_job = task_svc.get_job("job1")
    assert deleted_job["template_status"] == "deleted"
    assert deleted_job["template_outdated"] is False


def test_business_sync_reconcile_summary_and_snapshot_hook(tmp_path: Path, monkeypatch):
    from app.services.business_sync_service import BusinessSyncService

    db = Database(tmp_path / "sync.db")
    settings = Settings(
        _env_file=None,
        data_dir=tmp_path,
        sqlite_path=db.path,
        upload_dir=tmp_path / "u",
        parsed_dir=tmp_path / "p",
        cdss_term_center_refresh_url="http://cdss.local/refresh",
    )
    kcs = KnowledgeCenterService(db, settings)
    kcs.ensure_tables()
    sync_svc = BusinessSyncService(db, settings)

    with db.connect() as conn:
        # n1: active, 已挂码, 已同步且未变更
        conn.execute(
            "INSERT INTO kg_nodes(id, doc_id, label, name, properties_json, status, dict_term_code, created_at, updated_at) "
            "VALUES ('n1','d1','Disease','高血压','{}','active','I10','2026-11-23T01:00:00Z','2026-11-23T01:00:00Z')"
        )
        # n2: active, 未挂码, 已同步但本地更新晚于 synced_at -> outdated_sync
        conn.execute(
            "INSERT INTO kg_nodes(id, doc_id, label, name, properties_json, status, dict_term_code, created_at, updated_at) "
            "VALUES ('n2','d1','Symptom','头痛','{}','active','','2026-11-23T01:00:00Z','2026-11-23T03:00:00Z')"
        )
        # n3: active, 已挂码, 未同步 -> pending_sync
        conn.execute(
            "INSERT INTO kg_nodes(id, doc_id, label, name, properties_json, status, dict_term_code, created_at, updated_at) "
            "VALUES ('n3','d1','Drug','氨氯地平','{}','active','D001','2026-11-23T01:00:00Z','2026-11-23T01:00:00Z')"
        )
        # n4: pending 但同步日志残留 -> orphan_mappings
        conn.execute(
            "INSERT INTO kg_nodes(id, doc_id, label, name, properties_json, status, dict_term_code, created_at, updated_at) "
            "VALUES ('n4','d1','Symptom','头晕','{}','pending','','2026-11-23T01:00:00Z','2026-11-23T01:00:00Z')"
        )
        conn.executemany(
            "INSERT INTO business_sync_log(local_id, entity_type, business_table, business_id, batch_id, synced_at) "
            "VALUES (?, 'kg_node', 'zycdss.neo4j_node', ?, 'b1', '2026-11-23T02:00:00Z')",
            [("n1", "101"), ("n2", "102"), ("n4", "104"), ("deleted_node", "105")],
        )

    full = sync_svc.reconcile_summary()
    assert full["nodes"] == {
        "active": 3,
        "synced": 2,
        "pending_sync": 1,
        "outdated_sync": 1,
        "orphan_mappings": 2,  # n4 + deleted_node
    }
    assert full["dict_coverage"] == {
        "active_nodes": 3,
        "coded_nodes": 2,
        "uncoded_nodes": 1,
        "coded_rate": round(2 / 3, 4),
    }

    doc_scoped = sync_svc.reconcile_summary(doc_id="d1")
    assert doc_scoped["nodes"]["orphan_mappings"] == 1  # 仅统计该文档内非 active 残留 n4

    # 验证术语中心刷新 hook：200 -> True；异常 -> False（不抛错）
    import httpx

    class _OkResp:
        status_code = 200

    monkeypatch.setattr(httpx, "post", lambda url, timeout=5.0: _OkResp())
    assert sync_svc._refresh_term_center_snapshot() is True

    def _boom(url, timeout=5.0):
        raise RuntimeError("network down")

    monkeypatch.setattr(httpx, "post", _boom)
    assert sync_svc._refresh_term_center_snapshot() is False
