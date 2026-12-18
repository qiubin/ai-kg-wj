"""Tests for dictionary closed-loop (auto-synonyms, candidate recall, dict gate)
and rule center upgrades (conditional threshold splitting, single-threshold rules,
per-disease evidence stats, and differential unlocalized-leaf pruning).
"""
from __future__ import annotations

import asyncio
import json

from app.db.database import Database, utc_now
from app.services import dict_bindings, dict_candidates, dict_local_synonyms
from app.services.basis_standard_service import BasisStandardService, invalid_standard_ids
from app.services.dict_matcher import get_dict_matcher, invalidate_dict_matcher
from app.services.judgment import derived_measure, split_conditional_thresholds
from app.services.knowledge_center_service import KnowledgeCenterService
from app.services.rule_evidence import execution_flags
from app.services.rule_generation_service import RuleGenerationService
from tests.test_counter_evidence_gates import _settings
from tests.test_rule_category_and_differential import _env, _seed_diff_edge
from tests.test_rule_generation import _FakeLLM, _seed_basis_edge


def _seed_lexicon(db: Database, rows: list[tuple[str, str, str, str]]) -> None:
    """rows: [(category, code, term, business_id)]"""
    now = utc_now()
    with db.connect() as conn:
        dict_candidates.ensure_tables(conn)
        for cat, code, term, bid in rows:
            conn.execute(
                "INSERT INTO nlp_lexicon_terms(id, category, code, term, business_id, synonyms_json, metadata_json, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, '[]', '{}', ?, ?)",
                (f"{cat}:{code}:{term}", cat, code, term, bid, now, now),
            )
    invalidate_dict_matcher()


def test_auto_register_document_synonyms_packaging_and_explicit_acronym(tmp_path):
    settings = _settings(tmp_path)
    db = Database(settings.sqlite_path)
    dict_bindings.load_bindings(db)
    _seed_lexicon(db, [
        ("procedure", "37.3301", "经皮室间隔心肌消融术（PTSMA）", "P1"),
        ("lab", "L104996", "N端-B型钠尿肽前体(NT-ProBNP)测定", "L1"),
        ("disease", "I42.200", "肥厚型心肌病", "D1"),
        # Ambiguous / one-to-many: must NOT auto-register
        ("exam", "E1001", "心脏磁共振平扫", "E1"),
        ("exam", "E1002", "心脏磁共振增强扫描", "E2"),
        # Scope qualifier conflict: must NOT auto-register
        ("exam", "E1003", "常规心电图检查", "E3"),
    ])

    nodes = [
        {"label": "Operation", "name": "经皮室间隔心肌消融术"},
        {"label": "LabCheck", "name": "N端-B型钠尿肽前体"},
        {"label": "Check", "name": "心脏磁共振成像"},
        {"label": "Check", "name": "12导联心电图"},
    ]
    doc_text = "肥厚型心肌病（hypertrophic cardiomyopathy，HCM）是一种遗传性心肌病。"

    res = dict_local_synonyms.auto_register_document_synonyms(db, nodes, doc_text=doc_text)
    registered = {(item["category"], item["synonym"]): item["target_code"] for item in res["items"]}

    assert registered[("procedure", "经皮室间隔心肌消融术")] == "37.3301"
    assert registered[("lab", "N端-B型钠尿肽前体")] == "L104996"
    assert registered[("disease", "HCM")] == "I42.200"
    assert ("exam", "心脏磁共振成像") not in registered
    assert ("exam", "12导联心电图") not in registered

    # Subsequent DictMatcher immediately picks up auto-registered synonyms
    matcher = get_dict_matcher(db)
    matches = matcher.match_nodes(
        [
            {"id": "1", "label": "Operation", "name": "经皮室间隔心肌消融术"},
            {"id": "2", "label": "LabCheck", "name": "N端-B型钠尿肽前体"},
            {"id": "3", "label": "Disease", "name": "HCM"},
        ],
        "",
    )
    assert matches["1"].matched and matches["1"].term_code == "37.3301"
    assert matches["2"].matched and matches["2"].term_code == "L104996"
    assert matches["3"].matched and matches["3"].term_code == "I42.200"

    # Idempotent on repeat run
    res2 = dict_local_synonyms.auto_register_document_synonyms(db, nodes, doc_text=doc_text)
    assert res2["registered"] == 0


def test_dict_candidates_recalls_similar_options_for_unmatched_terms(tmp_path):
    settings = _settings(tmp_path)
    db = Database(settings.sqlite_path)
    dict_bindings.load_bindings(db)
    _seed_lexicon(db, [
        ("exam", "E1001", "心脏磁共振平扫", "E1"),
        ("exam", "E1002", "心脏磁共振增强扫描", "E2"),
        ("exam", "E1003", "心电图运动负荷试验", "E3"),
        ("drug", "D1001", "酒石酸美托洛尔片", "D1"),
    ])
    now = utc_now()
    with db.connect() as conn:
        conn.execute(
            "INSERT INTO documents(id,filename,title,file_path,status,created_at,updated_at) "
            "VALUES('doc1','g.pdf','指南','g.pdf','parsed',?,?)",
            (now, now),
        )
        conn.execute(
            "INSERT INTO chunks(id,doc_id,doc_title,content,page_no,section_title,chunk_index,metadata_json,created_at) "
            "VALUES('c1','doc1','指南','建议行心脏磁共振成像及运动负荷试验评估，必要时使用玛伐凯泰。',1,'检查',0,'{}',?)",
            (now,),
        )
        conn.execute(
            "CREATE VIEW IF NOT EXISTS extraction_chunks AS SELECT * FROM chunks"
        )

    nodes = [
        {"id": "n1", "label": "Check", "name": "心脏磁共振成像", "evidence": "建议行心脏磁共振成像及运动负荷试验评估"},
        {"id": "n2", "label": "Check", "name": "运动负荷试验", "evidence": "建议行心脏磁共振成像及运动负荷试验评估"},
        {"id": "n3", "label": "Drug", "name": "玛伐凯泰", "evidence": "必要时使用玛伐凯泰。"},
    ]
    count = dict_candidates.collect_document(db, "doc1", nodes=nodes, include_persisted=False)
    assert count == 3

    with db.connect() as conn:
        rows = {
            r["raw"]: (r["kind"], json.loads(r["options_json"]))
            for r in conn.execute("SELECT raw, kind, options_json FROM dict_candidates").fetchall()
        }
    assert rows["心脏磁共振成像"][0] == "suggest"
    assert {o["code"] for o in rows["心脏磁共振成像"][1]} >= {"E1001", "E1002"}
    assert rows["运动负荷试验"][0] == "suggest"
    assert rows["运动负荷试验"][1][0]["code"] == "E1003"
    # Genuine dictionary gap stays missing with empty options
    assert rows["玛伐凯泰"][0] == "missing"
    assert rows["玛伐凯泰"][1] == []


def test_split_conditional_thresholds_and_single_threshold_rule(tmp_path):
    settings = _settings(tmp_path)
    db = Database(settings.sqlite_path)
    KnowledgeCenterService(db, settings)
    standards = BasisStandardService(db)
    now = utc_now()

    quote = (
        "超声心动图或者磁共振检查左心室舒张末期任意部位室壁厚度≥15 mm 可确诊,"
        "致病基因检测阳性者或者遗传受累家系成员检查发现左心室壁厚度≥13 mm 也可确诊。"
    )
    assert derived_measure(quote, "左心室壁增厚") == "conditional_threshold"
    branches = split_conditional_thresholds(quote, "左心室壁增厚", "POS", item_kind="exam", base_scope="adult")
    assert len(branches) == 2
    by_sc = {b["population_scope"]: b for b in branches}
    assert by_sc["adult"]["judgment"] == {"kind": "absolute", "operator": ">=", "value": 15.0, "unit": "mm"}
    assert by_sc["genetic_family"]["judgment"] == {"kind": "absolute", "operator": ">=", "value": 13.0, "unit": "mm"}

    with db.connect() as conn:
        conn.execute(
            "INSERT INTO documents(id,filename,title,file_path,status,created_at,updated_at) "
            "VALUES('doc1','adult.pdf','中国成人肥厚型心肌病诊断与治疗指南2023','a.pdf','parsed',?,?)",
            (now, now),
        )
        conn.execute(
            "INSERT INTO documents(id,filename,title,file_path,status,created_at,updated_at) "
            "VALUES('child','child.pdf','中国儿童肥厚型心肌病诊断专家共识2019','c.pdf','parsed',?,?)",
            (now, now),
        )
    _seed_basis_edge(
        db,
        rel_id="r_lvwt",
        disease_code="I42.200",
        disease_name="肥厚型心肌病",
        lab_code="左心室壁增厚",
        lab_name="左心室壁增厚",
        evidence=quote,
        standard_status=None,
    )
    with db.connect() as conn:
        conn.execute(
            "INSERT INTO kg_rel_sources(rel_id,doc_id,properties_json,updated_at) VALUES('r_lvwt','child',?,?)",
            (json.dumps({"evidence_text": "儿童左心室壁厚度Z值>2"}), now),
        )

    res = standards.generate_from_edges()
    assert res["created"] == 3
    items = {s["population_scope"]: s for s in standards.list_standards()["items"]}
    assert set(items) == {"adult", "genetic_family", "child"}
    assert items["adult"]["judgment"] == {"kind": "absolute", "operator": ">=", "value": 15.0, "unit": "mm"}
    assert not items["adult"]["blocking_reasons"]
    assert items["genetic_family"]["judgment"] == {"kind": "absolute", "operator": ">=", "value": 13.0, "unit": "mm"}
    assert not items["genetic_family"]["blocking_reasons"]
    assert items["child"]["judgment"]["derived_measure"] == "z_score"

    # Provenance check accepts contiguous verbatim sub-clauses
    with db.connect() as conn:
        invalid = invalid_standard_ids(conn, [s["id"] for s in items.values()])
    assert not invalid

    # Single-criterion explicit threshold rules drafted even when LLM returns empty candidates
    rule_svc = RuleGenerationService(db, _FakeLLM(['{"candidates":[]}']))
    gen = asyncio.run(rule_svc.generate_all(disease_code="I42.200", rule_category="suspected"))
    assert gen["created"] == 2
    rules = rule_svc.list_rules(disease_code="I42.200")["items"]
    assert len(rules) == 2
    for r in rules:
        assert r["min_hit"] == 1
        assert len(r["condition"]["leaves"]) == 1
        assert not execution_flags(r, r["condition"])
        assert rule_svc.approve_rule(r["id"])["ok"]
    for active in rule_svc.list_rules(disease_code="I42.200")["items"]:
        assert active["status"] == "active"
        assert active["min_hit"] == active["condition"]["min_hit"] == 1

    # Per-disease stats only count the requested disease
    _seed_basis_edge(
        db,
        rel_id="r_ohcm",
        disease_code="I42.100",
        disease_name="梗阻性肥厚型心肌病",
        lab_code="左心室流出道梗阻",
        lab_name="左心室流出道梗阻",
        evidence="静息状态时最大LVOTG≥30mmHg,判断为梗阻性肥厚型心肌病",
        standard_status=None,
    )
    standards.generate_from_edges()
    all_counts = rule_svc.evidence_eligible_counts("suspected")
    hcm_counts = rule_svc.evidence_eligible_counts("suspected", disease_code="I42.200")
    ohcm_counts = rule_svc.evidence_eligible_counts("suspected", disease_code="I42.100")
    assert hcm_counts["lab"] == 2
    assert ohcm_counts["lab"] == 1
    assert all_counts["lab"] == 3


def test_differential_drops_single_unlocalized_leaf_and_keeps_valid_pair(tmp_path):
    _, db = _env(str(tmp_path))
    _seed_lexicon(db, [
        ("exam_basis", "左心室对称性肥厚", "左心室对称性肥厚", ""),
        ("exam_basis", "左心室增大", "左心室增大", ""),
        ("exam_basis", "室壁运动异常", "室壁运动异常", ""),
    ])
    dict_local_synonyms.add_synonyms(
        db, category="exam_basis", target_code="左心室对称性肥厚",
        target_term="左心室对称性肥厚", synonyms=["均匀性心肌肥厚"],
    )
    dict_local_synonyms.add_synonyms(
        db, category="exam_basis", target_code="左心室增大",
        target_term="左心室增大", synonyms=["心腔扩大"],
    )
    quote = "嗜铬细胞瘤常导致均匀性心肌肥厚伴心腔扩大和室壁运动异常。"
    _seed_diff_edge(
        db,
        rel_id="edge_pheo",
        src_code="I42.200",
        src_name="肥厚型心肌病",
        tgt_code="M87000/0",
        tgt_name="嗜铬细胞瘤",
        diff_points="常导致均匀性心肌肥厚伴心腔扩大和室壁运动异常",
        evidence_text=quote,
    )
    svc = RuleGenerationService(db, None)
    res = asyncio.run(svc.generate_all(disease_code="I42.200", rule_category="differential"))
    assert res["created"] == 1
    rule = svc.list_rules(disease_code="I42.200")["items"][0]
    names = {lf["lab_name"] for lf in rule["condition"]["leaves"]}
    assert names == {"左心室对称性肥厚", "室壁运动异常"}
    assert not execution_flags(rule, rule["condition"])


def test_graph_require_dict_code_classes_holds_uncoded_nodes_pending(tmp_path):
    settings = _settings(tmp_path)
    db = Database(settings.sqlite_path)
    dict_bindings.load_bindings(db)
    _seed_lexicon(db, [
        ("disease", "I42.200", "肥厚型心肌病", "D1"),
        ("symptom", "Z103045", "胸痛", "S1"),
    ])
    now = utc_now()
    with db.connect() as conn:
        conn.execute(
            "INSERT INTO documents(id,filename,title,file_path,status,created_at,updated_at) "
            "VALUES('d1','g.pdf','肥厚型心肌病指南','g.pdf','parsed',?,?)",
            (now, now),
        )
        conn.execute(
            "INSERT INTO chunks(id,doc_id,doc_title,content,page_no,section_title,chunk_index,metadata_json,created_at) "
            "VALUES('c1','d1','肥厚型心肌病指南','肥厚型心肌病患者常见胸痛和罕见未收录体征。',1,'临床表现',0,'{}',?)",
            (now,),
        )
        conn.execute(
            "INSERT OR REPLACE INTO sys_configs(key, value, description, updated_at) "
            "VALUES('graph_require_dict_code_classes', 'Symptom', '', ?)",
            (now,),
        )

    kc = KnowledgeCenterService(db, settings)
    kc._persist_graph(
        "d1",
        {
            "nodes": [
                {"label": "Disease", "name": "肥厚型心肌病"},
                {"label": "Symptom", "name": "胸痛"},
                {"label": "Symptom", "name": "罕见未收录体征"},
            ],
            "relationships": [
                {"start": "肥厚型心肌病", "type": "HAS_SYMPTOM", "end": "胸痛", "evidence": "肥厚型心肌病患者常见胸痛和罕见未收录体征。"},
                {"start": "肥厚型心肌病", "type": "HAS_SYMPTOM", "end": "罕见未收录体征", "evidence": "肥厚型心肌病患者常见胸痛和罕见未收录体征。"},
            ],
            "_document_text": "肥厚型心肌病患者常见胸痛和罕见未收录体征。",
        },
        [{"classCode": "Disease", "properties": []}, {"classCode": "Symptom", "properties": []}],
        [{"relationCode": "HAS_SYMPTOM", "relationName": "症状", "sourceClassCode": "Disease", "targetClassCode": "Symptom"}],
    )
    with db.connect() as conn:
        nodes = {r["name"]: (r["status"], json.loads(r["quality_flags"] or "[]")) for r in conn.execute("SELECT name, status, quality_flags FROM kg_nodes")}
        rels = {r["end_node_name"]: (r["status"], json.loads(r["quality_flags"] or "[]")) for r in conn.execute("SELECT end_node_name, status, quality_flags FROM kg_relationships")}

    assert nodes["胸痛"][0] == "active"
    assert nodes["罕见未收录体征"][0] == "pending"
    assert "dict_code_required" in nodes["罕见未收录体征"][1]
    assert rels["胸痛"][0] == "active"
    assert rels["罕见未收录体征"][0] == "pending"
    assert "endpoint_no_dict_code" in rels["罕见未收录体征"][1]
