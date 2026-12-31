"""专病发布批次闭环测试：断码修复、上游熔断、预检拦截、双病种发布/重试/验证、共享节点安全撤回。"""

from __future__ import annotations

import json
import tempfile
from pathlib import Path
from typing import Any

import pytest

from app.core.config import Settings
from app.db.database import Database, utc_now
from app.services.basis_standard_service import BasisStandardService
from app.services.business_sync_service import BusinessSyncService
from app.services.knowledge_center_service import KnowledgeCenterService
from app.services.publish_service import PublishService
from app.services.rule_generation_service import RuleGenerationService


@pytest.fixture
def pub_env():
    with tempfile.TemporaryDirectory() as d:
        db = Database(Path(d) / "pub.db")
        settings = Settings(
            _env_file=None,
            data_dir=Path(d),
            sqlite_path=db.path,
            upload_dir=Path(d) / "u",
            parsed_dir=Path(d) / "p",
        )
        kcs = KnowledgeCenterService(db, settings)
        kcs.ensure_tables()
        bstd = BasisStandardService(db)
        rgen = RuleGenerationService(db, kcs.llm)
        sync = BusinessSyncService(db, settings)
        pub = PublishService(db, settings, sync)
        yield {"db": db, "settings": settings, "kcs": kcs, "bstd": bstd, "rgen": rgen, "sync": sync, "pub": pub}


def _seed_ami_clean(db: Database) -> None:
    """播种干净的 AMI 双病种（I21.900 + I21.300x004）及共享的 cTn / ST段抬高依据节点。"""
    now = utc_now()
    with db.connect() as conn:
        conn.executemany(
            "INSERT INTO kg_nodes(id, doc_id, label, name, code, dict_code, dict_term_code, "
            "properties_json, status, created_at, updated_at) VALUES (?, 'doc_ami', ?, ?, '', ?, ?, '{}', 'active', ?, ?)",
            [
                ("dis_ami", "Disease", "急性心肌梗死", "ICD10_DICT", "I21.900", now, now),
                ("dis_stemi", "Disease", "急性ST段抬高型心肌梗死", "ICD10_DICT", "I21.300x004", now, now),
                ("lab_ctn", "LabBasis", "血清肌钙蛋白", "LAB_SUBITEM", "S100423", now, now),
                ("exam_st", "ExamBasis", "ST段抬高(弓背向上)", "EXAM_BASIS", "st段抬高(弓背向上)", now, now),
                ("sym_pain", "Symptom", "胸痛", "SYMPTOM_DICT", "Z100229", now, now),
            ],
        )
        conn.executemany(
            "INSERT INTO kg_relationships(id, doc_id, start_node_id, start_node_name, end_node_id, end_node_name, "
            "relation_type, relation_name, properties_json, status, created_at, updated_at) "
            "VALUES (?, 'doc_ami', ?, ?, ?, ?, ?, ?, ?, 'active', ?, ?)",
            [
                ("rel_ami_ctn", "dis_ami", "急性心肌梗死", "lab_ctn", "血清肌钙蛋白",
                 "DISEASE_HAS_LAB_BASIS", "疾病有检验依据",
                 json.dumps({"direction": "HIGH", "role": "DIAGNOSTIC", "evidence_text": "血清肌钙蛋白高于第99百分位上限"}),
                 now, now),
                ("rel_ami_st", "dis_ami", "急性心肌梗死", "exam_st", "ST段抬高(弓背向上)",
                 "DISEASE_HAS_EXAM_BASIS", "疾病有检查依据",
                 json.dumps({"polarity": "POS", "role": "DIAGNOSTIC", "evidence_text": "心电图ST段弓背向上抬高"}),
                 now, now),
                ("rel_stemi_ctn", "dis_stemi", "急性ST段抬高型心肌梗死", "lab_ctn", "血清肌钙蛋白",
                 "DISEASE_HAS_LAB_BASIS", "疾病有检验依据",
                 json.dumps({"direction": "HIGH", "role": "DIAGNOSTIC", "evidence_text": "血清肌钙蛋白高于第99百分位上限"}),
                 now, now),
                ("rel_stemi_st", "dis_stemi", "急性ST段抬高型心肌梗死", "exam_st", "ST段抬高(弓背向上)",
                 "DISEASE_HAS_EXAM_BASIS", "疾病有检查依据",
                 json.dumps({"polarity": "POS", "role": "DIAGNOSTIC", "evidence_text": "心电图ST段弓背向上抬高"}),
                 now, now),
            ],
        )


def test_standard_drafting_uses_dict_term_code_and_upstream_cascade(pub_env):
    db, bstd, rgen = pub_env["db"], pub_env["bstd"], pub_env["rgen"]
    _seed_ami_clean(db)

    # 1. 起草标准：必须取 dict_term_code='S100423' 和各自准确的 ICD10 码，绝不退化成中文
    drafted = bstd.generate_from_edges("doc_ami")
    assert drafted["created"] == 4
    with db.connect() as conn:
        rows = {
            r["edge_id"]: dict(r)
            for r in conn.execute("SELECT id, edge_id, disease_code, item_code, status FROM basis_standards").fetchall()
        }
    assert rows["rel_ami_ctn"]["disease_code"] == "I21.900"
    assert rows["rel_ami_ctn"]["item_code"] == "S100423"
    assert rows["rel_stemi_ctn"]["disease_code"] == "I21.300x004"
    assert rows["rel_stemi_ctn"]["item_code"] == "S100423"

    # 激活标准并插入一条引用 rel_ami_ctn 的组合规则
    now = utc_now()
    for row in rows.values():
        bstd.approve(row["id"])
    with db.connect() as conn:
        conn.execute(
            "INSERT INTO generated_rules(id, doc_id, disease_code, disease_name, rule_type, condition_json, "
            "min_hit, dedup_key, source_edge_ids, evidence_texts, status, content_hash, created_at, updated_at) "
            "VALUES ('rule_ami_1', 'doc_ami', 'I21.900', '急性心肌梗死', 'combination', ?, 2, 'k1', ?, '[]', "
            "'pending', 'h1', ?, ?)",
            (
                json.dumps({
                    "type": "k_of_n",
                    "min_hit": 2,
                    "leaves": [
                        {"lab_code": "S100423", "lab_name": "血清肌钙蛋白", "standard_id": rows["rel_ami_ctn"]["id"]},
                        {"lab_code": "st段抬高(弓背向上)", "lab_name": "ST段抬高(弓背向上)", "standard_id": rows["rel_ami_st"]["id"]},
                    ],
                }),
                json.dumps(["rel_ami_ctn", "rel_ami_st"]),
                now, now,
            ),
        )
    # 规则启用通过
    assert rgen.approve_rule("rule_ami_1")["ok"] is True

    # 2. 上游依据边退审 -> 联动熔断下游标准和组合规则置 stale
    with db.connect() as conn:
        conn.execute("UPDATE kg_relationships SET status = 'pending' WHERE id = 'rel_ami_ctn'")
        cascaded = BasisStandardService.invalidate_for_graph_entities(conn, [], ["rel_ami_ctn"])
    assert cascaded == {"staled_standards": 1, "staled_rules": 1}

    # 3. 上游边未 active 时，尝试重新审批该规则必须被强依赖门禁拒绝
    res = rgen.approve_rule("rule_ami_1")
    assert res["ok"] is False
    assert "上游依据边" in res["error"]


def test_precheck_blocks_dangling_edges_and_chinese_item_codes(pub_env):
    db, pub = pub_env["db"], pub_env["pub"]
    _seed_ami_clean(db)
    now = utc_now()
    with db.connect() as conn:
        # 1) 悬空断链标准
        conn.execute(
            "INSERT INTO basis_standards(id, edge_id, doc_id, disease_code, disease_name, item_kind, "
            "item_code, item_name, judgment_json, status, content_hash, created_at, updated_at) "
            "VALUES ('bstd_dangling', 'kg_rel_missing', 'doc_old', 'I21.900', '急性心肌梗死', 'lab', "
            "'S100423', '肌钙蛋白', '{}', 'active', 'h0', ?, ?)", (now, now)
        )
        # 2) 中文 item_code + disease_code 错位
        conn.execute(
            "INSERT INTO basis_standards(id, edge_id, doc_id, disease_code, disease_name, item_kind, "
            "item_code, item_name, judgment_json, status, content_hash, created_at, updated_at) "
            "VALUES ('bstd_badcode', 'rel_stemi_ctn', 'doc_ami', 'I21.900', '急性心肌梗死', 'lab', "
            "'血清肌钙蛋白', '血清肌钙蛋白', '{}', 'active', 'h1', ?, ?)", (now, now)
        )

    pre = pub.precheck(["I21.900", "I21.300x004"], include_dry_run=False)
    assert pre["passed"] is False
    blocker_codes = {b["code"] for b in pre["blockers"]}
    assert "dangling_standard_edge" in blocker_codes
    assert "standard_disease_mismatch" in blocker_codes
    assert "standard_item_code_mismatch" in blocker_codes


def test_ami_dual_disease_publish_retry_verify_and_shared_node_safe_rollback(pub_env, monkeypatch):
    db, bstd, pub, sync = pub_env["db"], pub_env["bstd"], pub_env["pub"], pub_env["sync"]
    _seed_ami_clean(db)
    bstd.generate_from_edges("doc_ami")
    with db.connect() as conn:
        for r in conn.execute("SELECT id FROM basis_standards").fetchall():
            conn.execute("UPDATE basis_standards SET status = 'active' WHERE id = ?", (r["id"],))
        # 另外建一个已上线的「心肌炎」病种，也共享 lab_ctn (S100423) 节点！
        now = utc_now()
        conn.execute(
            "INSERT INTO kg_nodes(id, doc_id, label, name, code, dict_code, dict_term_code, "
            "properties_json, status, created_at, updated_at) "
            "VALUES ('dis_myo', 'doc_myo', 'Disease', '心肌炎', '', 'ICD10_DICT', 'I40.900', '{}', 'active', ?, ?)",
            (now, now),
        )
        conn.execute(
            "INSERT INTO kg_relationships(id, doc_id, start_node_id, start_node_name, end_node_id, end_node_name, "
            "relation_type, relation_name, properties_json, status, created_at, updated_at) "
            "VALUES ('rel_myo_ctn', 'doc_myo', 'dis_myo', '心肌炎', 'lab_ctn', '血清肌钙蛋白', "
            "'DISEASE_HAS_LAB_BASIS', '疾病有检验依据', '{\"direction\":\"HIGH\",\"role\":\"DIAGNOSTIC\"}', 'active', ?, ?)",
            (now, now),
        )

    # 1. 预检双病种全部通过，且必匹配挂码率 100%
    pre = pub.precheck(["I21.900", "I21.300x004"], include_dry_run=True)
    assert pre["passed"] is True
    assert pre["matchable_coding"]["coded_rate"] == 1.0

    # 2. 模拟首次发布时 sync_standards 出现 1 条失败 -> 批次为 partial_failed
    std_calls = {"n": 0}

    def fake_sync_graph(node_ids=None, doc_id=None, dry_run=False):
        return {
            "total_nodes": len(node_ids or []), "inserted_nodes": len(node_ids or []), "updated_nodes": 0,
            "total_relationships": 4, "inserted_relationships": 4, "updated_relationships": 0,
            "failed": [], "term_center_refreshed": True,
        }

    def fake_sync_standards(standard_ids=None, disease_code=None, dry_run=False):
        if dry_run:
            return {"total": len(standard_ids or []), "failed": []}
        std_calls["n"] += 1
        if std_calls["n"] == 1 and standard_ids:
            return {"total": len(standard_ids), "failed": [{"id": standard_ids[0], "reason": "transient oracle lock"}]}
        return {"total": len(standard_ids or []), "failed": []}

    monkeypatch.setattr(sync, "sync_graph", fake_sync_graph)
    monkeypatch.setattr(sync, "sync_standards", fake_sync_standards)
    monkeypatch.setattr(sync, "sync_rules", lambda **kw: {"total": 0, "failed": []})

    batch = pub.publish(["I21.900", "I21.300x004"], name="AMI双病种首发", dry_run=False)
    assert batch["status"] == "partial_failed"
    assert sum(1 for it in batch["items"] if it["status"] == "failed") == 1

    # 3. 局部重试失败项 -> 批次推进至 synced_pending_verify
    retried = pub.retry_failed(batch["id"])
    assert retried["status"] == "synced_pending_verify"
    assert retried["stages"]["oracle_sync"] == "done"

    # 4. CDSS 消费验证（模拟返回命中 I21.300x004）-> 批次推进至 verified
    import httpx

    class _CdssResp:
        status_code = 200
        text = json.dumps({"diseases": [{"dictId": "I21.300x004", "name": "急性ST段抬高型心肌梗死"}]}, ensure_ascii=False)

    monkeypatch.setattr(httpx, "post", lambda url, json=None, timeout=15.0: _CdssResp())
    v_res = pub.verify_cdss(batch["id"], verify_url="http://cdss.local/api/recommend")
    assert v_res["verified"] is True
    assert v_res["batch"]["status"] == "verified"
    assert v_res["batch"]["stages"]["cdss_verify"] == "done"

    # 5. 安全撤回本批：共享节点 lab_ctn 被心肌炎 rel_myo_ctn 引用，必须跳过保护绝不失效！
    invalidated_calls: list[list[str]] = []

    def fake_invalidate(local_ids):
        invalidated_calls.append(list(local_ids))
        return {"invalidated": len(local_ids), "failed": 0}

    monkeypatch.setattr(sync, "invalidate_local_entities", fake_invalidate)
    rb = pub.rollback_batch(batch["id"])
    assert rb["invalidated"] > 0
    skipped_ids = {s["local_id"] for s in rb["skipped_shared_nodes"]}
    assert "lab_ctn" in skipped_ids
    assert "lab_ctn" not in invalidated_calls[0]
    assert "dis_ami" in invalidated_calls[0]
    assert "dis_stemi" in invalidated_calls[0]
    assert pub.get_batch(batch["id"])["status"] == "rolled_back"


def test_partial_evidence_excluded_across_downstream_stages(pub_env):
    db, standards = pub_env["db"], pub_env["bstd"]
    _seed_ami_clean(db)
    assert standards.generate_from_edges("doc_ami")["created"] == 4
    with db.connect() as conn:
        conn.execute("UPDATE basis_standards SET status='active'")
        conn.execute("UPDATE kg_relationships SET evidence_json=? WHERE id='rel_ami_ctn'",
                     (json.dumps({"quote": "原文", "support_status": "PARTIALLY_SUPPORTED"}),))
        conn.execute(
            "INSERT INTO generated_rules(id, doc_id, disease_code, disease_name, rule_type, condition_json, "
            "min_hit, dedup_key, source_edge_ids, evidence_texts, status, content_hash, created_at, updated_at) "
            "VALUES ('rule1','doc_ami','I21.900','病种','AND','{}',1,'test',?,'[]','active','hash','1','1')",
            (json.dumps(["rel_ami_ctn"]),))
    edges = pub_env["rgen"]._load_basis_edges()
    assert "rel_ami_ctn" not in {r["edge_id"] for r in edges}
    assert "rel_ami_st" in {r["edge_id"] for r in edges}
    sync = pub_env["sync"]
    assert {r["edge_id"] for r in sync._load_active_standards()} == {
        "rel_stemi_ctn", "rel_stemi_st", "rel_ami_st"}
    pre = pub_env["pub"].precheck(["I21.900"], include_dry_run=False)
    assert not pre["passed"]
    codes = {b["code"] for b in pre["blockers"]}
    assert {"unsupported_standard_edge", "unsupported_rule_edge"} <= codes
    assert not {"dangling_standard_edge", "dangling_rule_edge"} & codes
    assert pre["counts"]["pending_relationships"] == 0
    assert pre["counts"]["evidence_blocked_relationships"] == 1
    assert "unsupported_relationships_excluded" in {w["code"] for w in pre["warnings"]}
    assert "rel_ami_ctn" not in pre["scope_ids"]["rel_ids"]
    assert "rel_ami_st" in pre["scope_ids"]["rel_ids"]


def test_pathway_review_batch_and_rollback(pub_env, monkeypatch):
    from app.services.hcm_golden_rules import bind_and_persist_hcm_golden_rules, review_pathway
    from app.api.knowledge.hcm_lab import PatientPathwayPayload, evaluate_golden_rules
    import httpx

    db, pub, sync = pub_env["db"], pub_env["pub"], pub_env["sync"]
    _seed_ami_clean(db)
    quote = "ＨＣＭ家族史、不明原因的症状如晕厥、收缩期喷射性杂音和心电图异\n常，需进一步行超声心动图"
    with db.connect() as conn:
        conn.execute("UPDATE kg_nodes SET name='肥厚型心肌病',dict_term_code='I42.200' WHERE id='dis_ami'")
        conn.execute("UPDATE kg_nodes SET name='心电图异常' WHERE id='exam_st'")
        conn.execute("UPDATE kg_relationships SET end_node_name='心电图异常' WHERE end_node_id='exam_st'")
        conn.execute("UPDATE kg_relationships SET start_node_name='肥厚型心肌病', reviewed_by='human', evidence_json=? WHERE start_node_id='dis_ami'",
                     (json.dumps({"quote":quote}, ensure_ascii=False),))
    rule = bind_and_persist_hcm_golden_rules(db)[0]
    assert rule["status"] == "pending" and rule["bound_edges"]
    patient = PatientPathwayPayload(inputs={"confirmed_hcm":False, "hcm_family_history":True})
    def run():
        return evaluate_golden_rules(patient, db)["results"]
    assert not run()
    review_pathway(db, rule["id"], rule["version"], "active", "QA")
    assert not run()
    monkeypatch.setattr(sync, "sync_graph", lambda **kw: {"failed":[]})
    monkeypatch.setattr(sync, "sync_standards", lambda **kw: {"failed":[]})
    monkeypatch.setattr(sync, "sync_rules", lambda **kw: {"failed":[]})
    monkeypatch.setattr(sync, "invalidate_local_entities", lambda ids: {})
    monkeypatch.setattr(httpx, "post", lambda *a, **kw: httpx.Response(200, text="I42.200"))
    # Separate engine contract from the mocked downstream CDSS verification.
    from app.services import clinical_drools
    def drools(payload):
        assert payload == {"facts": patient.inputs, "enabled": ["HCM-G01"]}
        return {"version": clinical_drools.artifact_version(), "results": [
            {"rule_id":"HCM-G01","status":"HIT","missing_fields":[],"triggered_factors":["hcm_family_history"]}
        ]}
    monkeypatch.setattr(clinical_drools, "invoke", drools)
    def publish():
        batch = pub.publish(["I42.200"])
        assert not run()
        pub.verify_cdss(batch["id"], verify_url="http://cdss.local")
        assert run()[0]["status"] == "HIT"
        return batch["id"]
    batch = publish()
    pub.rollback_batch(batch)
    assert not run()
    publish()
    review_pathway(db, rule["id"], rule["version"], "rejected", "QA")
    assert not run()
    review_pathway(db, rule["id"], rule["version"], "active", "QA")
    assert not run()
    publish()
    with db.connect() as conn:
        conn.execute("UPDATE kg_relationships SET status='pending' WHERE start_node_id='dis_ami'")
    assert not run()
    with pytest.raises(ValueError):
        review_pathway(db, rule["id"], rule["version"], "active", "QA")
