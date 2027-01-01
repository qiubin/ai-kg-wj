"""Clinical claims must survive identity merging without broadening their scope."""
import json
from types import SimpleNamespace

import pytest

from test_graph_semantic_extract import (
    _make_settings, Database, utc_now, KnowledgeCenterService, ClinicalBundle,
    project_clinical_facts_to_graph,
)
from app.services.business_sync_service import BusinessSyncService
from app.services.recommendation_evidence import relation_support_flags

CLASSES = [dict(classCode=n) for n in ["Disease", "Drug", "TREATMENT_PALN"]]
RELATIONS = [
    dict(sourceClassCode=s, relationCode=r, targetClassCode=e) for s, r, e in [
        ("Disease", "DISEASE_HAS_INDICATED_DRUG", "Drug"),
        ("Disease", "DISEASE_HAS_CONTRAINDICATED_DRUG", "Drug"),
        ("Disease", "DISEASE_HAS_TREATMENT_PALN", "TREATMENT_PALN"),
        ("TREATMENT_PALN", "TREATMENT_PALN_HAS_DRUG", "Drug"),
    ]
]


def drug(name, quote, condition, pop="", plan="", pol="INDICATED"):
    return dict(drug_name=name, evidence_text=quote, applicable_condition=condition,
                population_stratum=pop, plan_name=plan, polarity=pol)


def project(drugs, matcher=None, plans=None):
    data = dict(drug_decisions=drugs, treatment_plans=plans or [])
    return project_clinical_facts_to_graph(
        [(ClinicalBundle(0, "treatment", "治疗"), data)],
        doc_title="合成指南", focus_disease_name="甲病", chunks=[],
        relation_templates=RELATIONS, node_classes=CLASSES, dict_matcher=matcher,
    )


class SameCode:
    def match_nodes(self, nodes, *args, **kwargs):
        return {n["id"]: SimpleNamespace(matched=True, term_code="X1", exact=True,
                                         standard_term="示例甲药")
                for n in nodes if n["label"] == "Drug"}



def test_same_code_does_not_discard_second_claim():
    adult = drug("示例甲药", "成年甲病患者可选用示例甲药（Ⅰ，B）。", "成年", "成年")
    child = drug("示例甲药别名", "儿童甲病患者可选用示例甲药别名（Ⅱa，C）。", "儿童", "儿童")
    for pair in ([adult, child], [child, adult]):
        edge, = project(pair, SameCode())["relationships"]
        claims = [edge, *edge["other_claims"]]
        assert {(c["properties"]["population"], c["properties"]["evidence_level"])
                for c in claims} == {("成年", "B"), ("儿童", "C")}


def test_clinical_evidence_gates(tmp_path):
    adult = drug("示例甲药", "成年甲病患者可选用示例甲药（Ⅰ，B）。", "成年", "成年")
    plan = "合并乙病的治疗"
    pq = "甲病合并乙病的治疗可根据情况选择不同方案。"
    drugs = [
        adult, drug("示例甲药", "儿童甲病患者可选用示例甲药（Ⅱa，C）。", "儿童", "儿童"),
        drug("示例丙药", "甲病患者可使用示例丙药改善症状。", "甲病合并乙病", "合并乙病", plan),
        drug("示例丁药", "甲病患者可使用示例丁药改善症状。", "甲病", "甲病", plan),
        drug("示例戊药", "示例戊药在甲病合并乙病患者中的疗效尚不确切。", "合并乙病", "合并乙病", plan),
        drug("示例己药", "若无禁忌证，甲病患者可考虑示例己药。", ""),
        drug("示例庚药", "成年甲病患者推荐使用示例庚药。", "成年甲病患者"),
        drug("示例庚药", "成年甲病患者禁用示例庚药。", "甲病成人", pol="CONTRAINDICATED"),
    ]
    text = pq + "".join(d["evidence_text"] for d in drugs)
    graph = project(drugs, plans=[dict(name=plan, applicable_subtype="甲病合并乙病", evidence_text=pq)])
    settings = _make_settings(tmp_path)
    db = Database(settings.sqlite_path)
    svc = KnowledgeCenterService(db, settings)
    sync = BusinessSyncService(db, settings)
    now = utc_now()
    with db.connect() as conn:
        conn.execute(
            "INSERT INTO documents(id,filename,title,file_path,status,created_at,updated_at) "
            "VALUES('t','t.pdf','合成指南','/tmp/t.pdf','parsed',?,?)", (now, now))
        conn.execute(
            "INSERT INTO chunks(id,doc_id,doc_title,content,page_no,section_title,chunk_index,"
            "metadata_json,created_at) VALUES('ch','t','合成指南',?,1,'治疗',0,'{}',?)", (text, now))
    svc._persist_graph("t", graph, node_classes=CLASSES, relation_templates=RELATIONS)

    with db.connect() as conn:
        rows = [dict(r) for r in conn.execute("SELECT * FROM kg_relationships")]
    for r in rows:
        ev = json.loads(r["evidence_json"])
        if r["end_node_name"] == "示例甲药":
            assert len(ev["unreviewed_claims"]) == 1
            assert ev["unreviewed_claims"][0]["properties"]["population"] == "儿童"
        elif r["end_node_name"] == "示例庚药":
            assert "polarity_conflict" in r["quality_flags"]
            assert ev["support_status"] == "CONFLICTED"
        elif r["relation_type"] == "DISEASE_HAS_TREATMENT_PALN" or (
            r["end_node_name"] == "示例丁药" and r["relation_type"] == "DISEASE_HAS_INDICATED_DRUG"
        ):
            assert ev["support_status"] == "SUPPORTED"
            continue
        assert r["status"] == "pending", r
        assert ev["support_status"] != "SUPPORTED"
    # Status-only or AI approval cannot silently promote contested content.
    with db.connect() as conn:
        conn.execute("UPDATE kg_relationships SET status='active',reviewed_by='ai'")
    for ids, doc in [(None, None), (None, "t"), ([rows[0]["start_node_id"]], None)]:
        for pending in (True, False):
            _, selected = sync._load_graph_data(ids, doc, include_pending=pending)
            assert {r["end_node_name"] for r in selected} == {plan, "示例丁药"}
    view = svc.list_kg_node_relationships(rows[0]["start_node_id"], scope="usable")
    assert view["usable_total"] == view["total"] == 2
    review = svc.list_kg_node_relationships(rows[0]["start_node_id"], scope="unsupported")
    target = next(r for r in review["items"] if r["end_node_name"] == "示例甲药")
    confirm = dict(status="active", review_token=target["review_token"], confirm_claim=1)
    chosen = svc.update_kg_relationship(target["id"], **confirm)
    evidence = json.loads(chosen["evidence_json"])
    assert chosen["reviewed_by"] == "human"
    assert chosen["properties"]["population"] == "儿童"
    assert evidence["scope"]["population"] == "儿童"
    assert evidence["support_status"] == "SUPPORTED"
    assert evidence["review_history"][0]["properties"]["population"] == "成年"
    assert "儿童" in evidence["quote"]
    with pytest.raises(ValueError, match="刷新"):
        svc.update_kg_relationship(target["id"], **confirm)
    _, selected = sync._load_graph_data(None, None)
    assert target["id"] in {r["id"] for r in selected}
    svc.update_kg_relationship(target["id"], status="active", properties={"population": "其他"})
    assert target["id"] not in {r["id"] for r in sync._load_graph_data(None, None)[1]}


@pytest.mark.parametrize("quote,props", [
    ("若无禁忌证，甲病患者可考虑示例药。", {}),
    ("其他治疗无效或不耐受的患者可使用示例药。", {}),
    ("甲病患者只要无禁忌证均可使用示例药。", {}),
    ("甲病患者可使用示例药。", {"population": "儿童"}),
    ("仅限非梗阻性甲病患者，推荐示例药。", {"condition": "梗阻性甲病"}),
    ("甲病患者发作>5min时考虑示例药。", {"condition": "发作<5min"}),
    ("示例药疗效尚不确切。", {}),
    ("既往使用示例药。", {}),
    ("甲病患者可使用示例药（Ⅲ，C）。", {"recommendation_class": "Ⅲ"}),
    ("甲病患者不推荐使用示例药。", {}),
])
def test_unsupported_recommendation(quote, props):
    assert relation_support_flags("DISEASE_HAS_INDICATED_DRUG", quote, "甲病", "示例药", props)

def test_heading_scope_stops_at_new_section():
    from app.services.clinical_support import source_heading, scope_details
    from app.services.recommendation_evidence import plan_population_unverified
    chunk = {"content": "1.1 成人\n甲病推荐甲药。\n1.2 儿童\n甲病推荐乙药。"}
    nodes = {"方案": {"applicableDiseaseSubtype": "成人"}}
    for drug_name, missing in [("甲药", False), ("乙药", True)]:
        span = {"start": chunk["content"].index(drug_name), "status": "exact"}
        heading = source_heading(chunk, span)
        assert plan_population_unverified("TREATMENT_PLAN_HAS_DRUG", "方案", drug_name,
                                          nodes, heading + "甲病推荐" + drug_name, {}) == missing
    bounds = scope_details({"condition": "发作 > 5 min 但 < 24 h"})["bounds"]
    assert bounds == [{"operator": ">", "value": "5", "unit": "min"},
                      {"operator": "<", "value": "24", "unit": "h"}]


def test_scope_not_inferred_across_bundles():
    name = "合并乙病的治疗"
    one = dict(treatment_plans=[dict(name=name, applicable_subtype="甲病合并乙病")])
    two = dict(drug_decisions=[drug("甲药", "甲病患者可使用甲药。", "甲病", plan=name)])
    result = project_clinical_facts_to_graph(
        [(ClinicalBundle(0, "treatment", "第一节"), one), (ClinicalBundle(1, "treatment", "第二节"), two)],
        doc_title="甲病指南", focus_disease_name="甲病", chunks=[], relation_templates=RELATIONS, node_classes=CLASSES)
    assert "TREATMENT_PALN_HAS_DRUG" not in {r["type"] for r in result["relationships"]}


def test_legacy_and_conflicting_claims_cannot_be_synced_by_changing_status():
    from app.services.clinical_support import eligible
    for kind in ("DISEASE_HAS_INDICATED_DRUG", "TREATMENT_PLAN_HAS_OPERATION"):
        for evidence in ({}, {"quote": "旧引文"}, {"support_status": "CONFLICTED"},
                         {"support_status": "SUPPORTED", "unreviewed_claims": [{"quote": "第二组"}]}):
            assert not eligible(evidence, kind)
    assert "contraindication_not_explicit" in relation_support_flags(
        "DISEASE_HAS_CONTRAINDICATED_DRUG", "无禁忌证可使用甲药", "甲病", "甲药", {})
    assert "multiple_grade_scopes" in relation_support_flags(
        "DISEASE_HAS_INDICATED_DRUG", "成人推荐甲药（Ⅰ，B），儿童可选甲药（Ⅱa，C）", "甲病", "甲药", {})


def test_new_hcm_relation_scope_in_properties_and_snapshot(tmp_path):
    settings = _make_settings(tmp_path)
    db = Database(settings.sqlite_path)
    svc = KnowledgeCenterService(db, settings)
    quote = "成年甲病患者可选用示例甲药（Ⅰ，B）。"
    graph = project([drug("示例甲药", quote, "成年", "成年")])
    graph = json.loads(json.dumps(graph, ensure_ascii=False).replace("甲病", "肥厚型心肌病"))
    now = utc_now()
    with db.connect() as conn:
        conn.execute("INSERT INTO documents(id,filename,title,file_path,status,created_at,updated_at) "
                     "VALUES('t','t.pdf','合成指南','/tmp/t.pdf','parsed',?,?)", (now, now))
        conn.execute("INSERT INTO chunks(id,doc_id,doc_title,content,page_no,section_title,chunk_index,"
                     "metadata_json,created_at) VALUES('ch','t','合成指南',?,1,'治疗',0,'{}',?)",
                     (quote.replace("甲病", "肥厚型心肌病"), now))
    svc._persist_graph("t", graph, node_classes=CLASSES, relation_templates=RELATIONS)
    with db.connect() as conn:
        row = conn.execute("SELECT r.properties_json,s.properties_json FROM kg_relationships r "
                           "JOIN kg_rel_sources s ON s.rel_id=r.id").fetchone()
        for raw in row:
            assert {"hemodynamic_subtype","heart_function_stage","care_setting","clinical_polarity"} <= json.loads(raw).keys()
