import json
from unittest.mock import patch

import pytest

from app.services.clinical_support import assessment
from app.services.knowledge_center import graph_queries
from app.services.knowledge_center.graph_consolidation import reduce_rel, upsert_rel_source
from app.services.recommendation_evidence import relation_support_flags
from scripts.audit_therapy_rollout import audit
from test_publish_pipeline import pub_env, _seed_ami_clean
from test_semantic_verification import setup_graph, persist, drug, project

ADULT = "成年甲病患者推荐使用示例甲药。"
CHILD = "儿童甲病患者推荐使用示例甲药。"


def seed(tmp_path):
    svc, sync = setup_graph(tmp_path, ADULT)
    row, = persist(svc, project([drug("示例甲药", ADULT, "成年", "成年")]))
    assert row["status"] == "active"
    return svc, sync, row


def test_sync_summary_does_not_treat_blocked_as_pending_or_orphan(tmp_path):
    svc, sync, row = seed(tmp_path)
    assert sync.reconcile_summary()["relationships"]["pending_sync"] == 1
    with svc.db.connect() as conn:
        conn.execute("UPDATE kg_relationships SET evidence_json='{}'")
        conn.execute("INSERT INTO business_sync_log(local_id, entity_type, business_table, business_id, batch_id, synced_at) "
                     "VALUES (?, 'kg_relationship','rel','1','b','2020')", (row["id"],))
    for doc in (None, "t"):
        stats = sync.reconcile_summary(doc)["relationships"]
        assert stats["active"] == len(sync._load_graph_data(None, doc)[1]) == 0
        assert stats["pending_sync"] == stats["outdated_sync"] == stats["synced"] == stats["orphan_mappings"] == 0
        assert stats["evidence_blocked"] == stats["blocked_synced"] == 1


@pytest.mark.parametrize("change", ["none", "different_quote", "different_props", "explicit_status", "wrong_page"])
def test_locked_legacy_only_rechecks_identical_source(tmp_path, change):
    svc, sync, row = seed(tmp_path)
    old = dict(quote=CHILD if change == "different_quote" else ADULT, page_no=2 if change == "wrong_page" else 1)
    if change == "explicit_status":
        old["support_status"] = "UNVERIFIED"
    with svc.db.connect() as conn:
        conn.execute("UPDATE kg_relationships SET reviewed_by='human', evidence_json=?", (json.dumps(old),))
        if change == "different_props":
            conn.execute("UPDATE kg_relationships SET properties_json=?", (json.dumps({"population": "儿童"}),))
    assert audit(svc.db.path)["legacy_locked"] == (change != "explicit_status")
    with svc.db.connect() as conn:
        reduce_rel(conn, row["id"])
        after = dict(conn.execute("SELECT * FROM kg_relationships").fetchone())
    ev = json.loads(after["evidence_json"])
    assert after["reviewed_by"] == "human" and ev["quote"] == old["quote"]
    assert bool(sync._load_graph_data(None, None)[1]) == (change == "none")
    if change == "none":
        assert ev["legacy_recheck"]["previous"]["quote"] == ADULT
        assert after["properties_json"] == row["properties_json"]


def test_published_legacy_in_read_only_inventory(pub_env):
    db = pub_env["db"]
    _seed_ami_clean(db)
    with db.connect() as conn:
        conn.execute("UPDATE kg_relationships SET relation_type='HAS_DRUG' WHERE id='rel_ami_st'")
        conn.execute("INSERT INTO publish_batches(id,name,status,created_at,updated_at) VALUES('b','b','verified','1','1')")
        conn.execute("INSERT INTO publish_batch_items(batch_id,entity_type,local_id,status,updated_at) "
                     "VALUES('b','kg_relationship','rel_ami_st','synced','1')")
    assert audit(db.path)["legacy_published"] == 1
    assert audit(db.path)["legacy_locked"] == 1


def test_distinct_sources_hold_sync_and_switch_document(tmp_path):
    svc, sync, row = seed(tmp_path)
    with svc.db.connect() as conn:
        upsert_rel_source(conn, rel_id=row["id"], doc_id="other", doc_year=2000,
                          properties={"condition": "儿童", "population": "儿童"},
                          evidence=dict(quote=CHILD, status="exact", support_status="SUPPORTED", page_no=3, section_title="儿童治疗"))
        conn.execute("UPDATE kg_rel_sources SET doc_year=2025 WHERE doc_id='t'")
        reduce_rel(conn, row["id"])
    assert sync.reconcile_summary("other")["relationships"]["active"] == 0
    assert not sync._load_graph_data(None, None, include_pending=True)[1]
    item, = svc.list_kg_node_relationships(row["start_node_id"], scope="unsupported")["items"]
    claim, = json.loads(item["evidence_json"])["unreviewed_claims"]
    assert claim["span"]["doc_id"] == "other" and claim["quote"] == CHILD
    selected = svc.update_kg_relationship(row["id"], status="active", confirm_claim=1,
                                          review_token=item["review_token"])
    assert selected["doc_id"] == "other"
    assert selected["source_section"] == "儿童治疗"
    assert selected["properties"]["population"] == "儿童"
    with svc.db.connect() as conn:
        reduce_rel(conn, row["id"])
    assert len(sync._load_graph_data(None, None)[1]) == 1
    assert sync.reconcile_summary("t")["relationships"]["active"] == 1
    with svc.db.connect() as conn:
        upsert_rel_source(conn, rel_id=row["id"], doc_id="third", properties={"population": "老年"},
                          evidence=dict(quote="老年患者推荐使用示例甲药", support_status="SUPPORTED"))
        reduce_rel(conn, row["id"])
    assert not sync._load_graph_data(None, None)[1]


def test_simultaneous_flags_and_target_specific_negation():
    flags = relation_support_flags("TREATMENT_PALN_HAS_OPERATION",
                                   "采用乙控制策略，示例术前评估。", "甲控制策略", "示例术", {})
    assert {"preoperative_evaluation_only", "plan_strategy_mismatch"}.issubset(flags)
    assert assessment(flags, {"quote": "原文"}) == "CONFLICTED"
    kind = "DISEASE_HAS_INDICATED_DRUG"
    flags = relation_support_flags(kind, "推荐甲药，不推荐乙药。", "甲病", "示例甲药", {}, aliases=["甲药"])
    assert "positive_recommendation_negated" not in flags
    flags = relation_support_flags(kind, "不推荐甲药，推荐乙药。", "甲病", "示例甲药", {}, aliases=["甲药"])
    assert "positive_recommendation_negated" in flags
    assert not relation_support_flags(kind, "推荐甲药，目标心率<60次/min。", "甲病", "甲药", {})
    assert "recommendation_condition_missing" in relation_support_flags(
        kind, "若将心率控制在<60次/min时推荐甲药。", "甲病", "甲药", {})
    assert "recommendation_condition_missing" in relation_support_flags(
        kind, "心率<60次/min时推荐甲药。", "甲病", "甲药", {})


def test_page_only_signs_and_screens_visible_rows(pub_env):
    _seed_ami_clean(pub_env["db"])
    svc = pub_env["kcs"]
    with patch.object(graph_queries, "review_token", wraps=graph_queries.review_token) as token, \
            patch.object(graph_queries, "screen_relation", wraps=graph_queries.screen_relation) as screen:
        data = svc.list_kg_node_relationships("dis_ami", page=2, page_size=1)
        assert data["total"] == 2 and len(data["items"]) == 1
        assert token.call_count == screen.call_count == 1
    assert data["items"][0]["review_token"] == svc.list_kg_node_relationships(
        "dis_ami", all_rows=True)["items"][1]["review_token"]


def test_inbound_orphaned_endpoint_sort_consistent_between_paged_and_full(tmp_path):
    svc, _, row = seed(tmp_path)
    target_id = row["end_node_id"]
    with svc.db.connect() as conn:
        conn.execute("UPDATE kg_nodes SET status='rejected' WHERE id=?", (row["start_node_id"],))
        conn.execute(
            "INSERT INTO kg_relationships(id, doc_id, start_node_id, start_node_name, end_node_id, end_node_name, "
            "relation_type, relation_name, properties_json, evidence_json, status, quality_score, quality_flags, "
            "confidence, source_section, created_at, updated_at) "
            "VALUES('r_in_a', 't', 'missing_a', 'A病', ?, ?, 'DISEASE_HAS_INDICATED_DRUG', '推荐用药', '{}', ?, 'active', 1.0, '[]', 1.0, '', '2026', '2026')",
            (target_id, row["end_node_name"], row["evidence_json"]),
        )
        conn.execute(
            "INSERT INTO kg_relationships(id, doc_id, start_node_id, start_node_name, end_node_id, end_node_name, "
            "relation_type, relation_name, properties_json, evidence_json, status, quality_score, quality_flags, "
            "confidence, source_section, created_at, updated_at) "
            "VALUES('r_in_z', 't', 'missing_z', 'Z病', ?, ?, 'DISEASE_HAS_INDICATED_DRUG', '推荐用药', '{}', ?, 'active', 1.0, '[]', 1.0, '', '2026', '2026')",
            (target_id, row["end_node_name"], row["evidence_json"]),
        )
    paged_ids = [item["id"] for item in svc.list_kg_node_relationships(target_id, page=1, page_size=10)["items"]]
    full_ids = [item["id"] for item in svc.list_kg_node_relationships(target_id, all_rows=True)["items"]]
    assert paged_ids == full_ids
    assert paged_ids.index("r_in_a") < paged_ids.index("r_in_z")

def test_updated_alternative_replaces_stale_choice(tmp_path):
    svc, sync, row = seed(tmp_path)
    with svc.db.connect() as conn:
        conn.execute("UPDATE kg_relationships SET reviewed_by='human'")
        for level in ("A", "B"):
            upsert_rel_source(conn, rel_id=row["id"], doc_id="new", properties={"evidence_level": level},
                              evidence=dict(quote=ADULT, support_status="SUPPORTED"))
            reduce_rel(conn, row["id"])
            ev = json.loads(conn.execute("SELECT evidence_json FROM kg_relationships").fetchone()[0])
            candidate, = ev["unreviewed_claims"]
            assert candidate["properties"]["evidence_level"] == level
            assert ev["support_status"] == "PARTIALLY_SUPPORTED"
    assert not sync._load_graph_data(None, None)[1]
