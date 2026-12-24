"""Production regressions. Synthetic excerpts only, no model, network or user database."""
import json

import pytest

from app.db.database import Database, utc_now
from app.parsing.native_prose import _split_gutter_rows
from app.services.basis_standard_service import BasisStandardService
from app.services.business_sync_service import BusinessSyncService
from app.services.document_service import DocumentService
from app.services.judgment import evaluate_judgment, judge_from_quote
from app.services.knowledge_center_service import KnowledgeCenterService
from app.services.recommendation_evidence import source_context_flags
from app.services.rule_evidence import execution_flags
from app.services.rule_generation_service import RuleGenerationService
from tests.test_counter_evidence_gates import _settings
from tests.test_rule_generation import _seed_basis_edge


@pytest.fixture
def env(tmp_path):
    settings = _settings(tmp_path)
    db = Database(settings.sqlite_path)
    graph = KnowledgeCenterService(db, settings)
    standards = BasisStandardService(db)
    return db, graph, standards, BusinessSyncService(db, settings)


def test_narrow_gutter_requires_matching_neighbour_lines():
    first = dict(parts=[(50, "左栏"), (286, "右栏")], part_ends=[277, 515],
                 x0=50, x1=515, y0=500, y1=512)
    neighbours = [
        dict(parts=[(x, "正文")], part_ends=[end], x0=x, x1=end, y0=y, y1=y+12)
        for x, end in [(47, 272), (290, 514)] for y in (516, 532)
    ]
    assert list(_split_gutter_rows([first], 281)) == [first]
    result = list(_split_gutter_rows([first, *neighbours], 281))
    assert result[0]["parts"] + result[1]["parts"] == first["parts"]
    assert result[0]["x1"] == 277 and result[1]["x0"] == 286


def test_excluded_page_is_visible_on_old_document_without_altering_snapshot(tmp_path):
    settings = _settings(tmp_path)
    db = Database(settings.sqlite_path)
    documents = DocumentService(db, settings)
    now = utc_now()
    quality = json.dumps(dict(needs_review=False, extraction_scope=dict(
        mode="partial", affected_pages=[], excluded_chunks=1, eligible_chunks=1)))
    with db.connect() as c:
        c.execute("INSERT INTO documents(id,filename,title,file_path,status,parse_quality_json,created_at,updated_at) "
                  "VALUES('d','d.pdf','合成指南','d.pdf','parsed',?,?,?)", (quality, now, now))
        for i in (1, 2):
            c.execute("INSERT INTO chunks(id,doc_id,doc_title,content,page_no,chunk_index,metadata_json,created_at) "
                      "VALUES(?,'d','合成指南','正文',?,?,?,?)", (str(i), i, i-1, json.dumps(
                          dict(extraction_eligible=i == 1)), now))
    for doc in (documents.get_document("d"), documents.list_documents()[0]):
        assert doc["parse_quality"]["needs_review"]
        assert doc["parse_quality"]["extraction_scope"]["affected_pages"] == [2]
    with db.connect() as c:
        assert c.execute("SELECT parse_quality_json FROM documents").fetchone()[0] == quality


@pytest.mark.parametrize("kind,heading,quote,end,flag", [
    ("DISEASE_HAS_IMAGEOLOGY", "4.4.1 高血压", "高血压导致的肥厚，厚度比小于1.3。", "厚度比小于1.3", "other_disease_section"),
    ("DISEASE_HAS_IMAGEOLOGY", "4.4.2 甲病和乙病", "甲病中部分患者室壁厚度≤15 mm。", "室壁厚度≤15mm", "other_disease_section"),
    ("DISEASE_HAS_IMAGEOLOGY", "4.2 检查", "致病基因阳性者室壁厚度≥13mm。", "室壁厚度≥13mm", "image_condition_missing"),
    ("DISEASE_HAS_COMPLICATION", "6.2.3.6 手术并发症", "术中可能出现穿孔。", "穿孔", "treatment_complication_attribution"),
    ("RECOMMEND_CHECK", "表2 诊治中心能力评价表", "某项检查\t√", "某项检查", "non_clinical_recommendation"),
    ("RECOMMEND_CHECK", "附件1", "超声负荷试验方法:", "超声负荷试验", "non_clinical_recommendation"),
    ("RECOMMEND_CHECK", "5.1 术后随访", "推荐术后3至6个月复查超声。", "超声", None),
    ("DISEASE_HAS_IMAGEOLOGY", "4.4.1 丙病", "丙病患者可见某种影像表现。", "影像表现", None),
    ("DISEASE_HAS_EXAM_BASIS", "4.4.1 高血压", "高血压导致的心肌肥厚，室间隔与左心室游离壁的厚度比多小于1.3。", "室间隔肥厚", "other_disease_section"),
    ("DISEASE_HAS_IMAGEOLOGY", "4.4.4 强化运动", "运动可诱发生理性心肌肥厚，超声心动图可显示左心室壁轻度均匀增厚。", "左心室壁轻度均匀增厚", "other_disease_section"),
    ("DISEASE_HAS_IMAGEOLOGY", "4.4.6 药物因素", "长期使用一些药物，包括羟氯喹等，可以导致左心室壁肥厚，但室壁厚度很少会超过15 mm。", "室壁厚度很少会超过15mm", "other_disease_section"),
    ("DISEASE_HAS_EXAM_BASIS", "（二）主动脉夹层", "主动脉夹层患者常表现为突发剧烈撕裂样胸痛，主动脉CTA可见内膜片。", "内膜片", "other_disease_section"),
    ("DISEASE_HAS_LAB_BASIS", "1. 心脏淀粉样变", "心脏淀粉样变患者多有血清游离轻链异常升高。", "游离轻链", "other_disease_section"),
    ("DISEASE_HAS_IMAGEOLOGY", "4.4.4 强化运动", "长期剧烈训练可诱发生理性心肌肥厚，停止训练后肥厚减轻。", "左心室壁轻度均匀增厚", "other_disease_section"),
    ("DISEASE_HAS_EXAM_BASIS", "4.2.1 超声心动图", "超声心动图是诊断丙病的重要检查，左心室壁厚度≥15 mm。", "左心室壁增厚", None),
])
def test_physical_context(kind, heading, quote, end, flag):
    ev = dict(quote=quote, start=len(heading)+1)
    assert source_context_flags(kind, "丙病", end, {}, ev, heading+"\n"+quote) == ([flag] if flag else [])


def test_physical_context_uses_section_title_for_split_differential_chunk():
    quote = "超声显示肥厚心肌为均匀的低回声，一般室壁厚度≤15 mm。"
    ev = dict(quote=quote, start=0)
    assert source_context_flags(
        "DISEASE_HAS_EXAM_BASIS", "肥厚型心肌病", "室壁厚度≤15mm", {}, ev, quote,
        section_title="4.4 鉴别诊断",
    ) == ["other_disease_section"]
    # When the quote explicitly attributes the finding to the focus disease itself, do not false-positive.
    own_quote = "肥厚型心肌病患者超声多呈非对称性肥厚。"
    assert source_context_flags(
        "DISEASE_HAS_EXAM_BASIS", "肥厚型心肌病", "室间隔肥厚", {}, dict(quote=own_quote, start=0), own_quote,
        section_title="4.4 鉴别诊断",
    ) == []


def test_physical_context_catches_repeated_heading_subject_after_mid_paragraph_offset():
    content = (
        "4.4.1 高血压\n"
        "高血压导致的心肌肥厚，患者多有长期的高血压病史，心肌肥厚通常呈对称性，"
        "超声显示肥厚心肌为均匀的低回声，一般室壁厚度≤15 mm，室间隔与左心室游离壁的厚度比多小于1.3。"
    )
    quote = "一般室壁厚度≤15 mm"
    ev = dict(quote=quote, start=content.index(quote))
    assert source_context_flags("DISEASE_HAS_IMAGEOLOGY", "肥厚型心肌病", "室壁厚度≤15mm", {}, ev, content) == [
        "other_disease_section"
    ]
    quote2 = "室间隔与左心室游离壁的厚度比多小于1.3"
    ev2 = dict(quote=quote2, start=content.index(quote2))
    assert source_context_flags("DISEASE_HAS_EXAM_BASIS", "肥厚型心肌病", "室间隔肥厚", {}, ev2, content) == [
        "other_disease_section"
    ]


def test_differential_drafter_fixes_lvef_kind_tautology_and_local_quote():
    from app.services.differential_rule_drafter import (
        _EXAM_METRIC_OVERRIDES, _is_disease_like, _local_finding_quote, _same_disease_surface,
    )

    assert "lvef" in _EXAM_METRIC_OVERRIDES
    assert _same_disease_surface("高血压病", "高血压")
    assert _is_disease_like("高血压病", {"高血压"})
    text = (
        "4.4.8 Danon病\n"
        "心肌肥厚的患者中0.7%~2.7%经基因检测诊断为该病。男性主要表现为严重的左心室对称性肥厚。\n"
        "心电图左心室高电压明显，80%以上患者合并预激综合征。\n"
        "4.4.9 糖原贮积病\n"
        "糖原贮积病可见室壁肥厚。"
    )
    anchor = "心肌肥厚的患者中0.7%~2.7%经基因检测诊断为该病。男性主要表现为严重的左心室对称性肥厚。"
    found = _local_finding_quote(text, anchor, "Danon病", "左心室高电压")
    assert "左心室高电压" in found
    assert "糖原贮积病" not in found
    assert _local_finding_quote(text, anchor, "Danon病", "室壁肥厚") == ""


def test_real_persistence_and_historical_perfect_score_cannot_bypass_sync(env):
    db, graph, _, sync = env
    now = utc_now()
    quote = "高血压导致的心肌肥厚，一般室壁厚度≤15 mm。"
    source = "4.4.1 高血压\n" + quote
    with db.connect() as c:
        c.execute("INSERT INTO documents(id,filename,title,file_path,status,created_at,updated_at) "
                  "VALUES('d','d.pdf','合成指南','d.pdf','parsed',?,?)", (now, now))
        c.execute("INSERT INTO chunks(id,doc_id,doc_title,content,page_no,chunk_index,metadata_json,created_at) "
                  "VALUES('ch','d','合成指南',?,1,0,'{}',?)", (source, now))
    kind = "DISEASE_HAS_IMAGEOLOGY"
    start, end = "肥厚型心肌病", "室壁厚度≤15mm"
    graph._persist_graph("d", {
        "nodes": [dict(label="Disease", name=start), dict(label="Imageology", name=end)],
        "relationships": [dict(start=start, type=kind, end=end, evidence=quote)],
    }, [dict(classCode=k, className=k, properties=[]) for k in ("Disease", "Imageology")],
        [dict(relationCode=kind, relationName="影像表现", sourceClassCode="Disease", targetClassCode="Imageology")])
    with db.connect() as c:
        row = c.execute("SELECT * FROM kg_relationships").fetchone()
        assert row["status"] == "pending" and "other_disease_section" in row["quality_flags"]
        c.execute("UPDATE kg_nodes SET status='active'")
        c.execute("UPDATE kg_relationships SET status='active',quality_score=1,quality_flags='[]',"
                  "evidence_json=json_set(evidence_json,'$.support_status','SUPPORTED')")
    for pending in (True, False):
        for ids, doc in [(None, None), (None, "d"), ([row["start_node_id"]], None)]:
            assert not sync._load_graph_data(ids, doc, include_pending=pending)[1]
    for all_rows in (True, False):
        view = graph.list_kg_node_relationships(row["start_node_id"], scope="unsupported", all_rows=all_rows)
        assert view["total"] == 1 and not view["items"][0]["usable"]
        assert "other_disease_section" in view["items"][0]["quality_flags"]
    with pytest.raises(ValueError):
        graph.update_kg_relationship(row["id"], status="active", clear_review_flags=True)


@pytest.mark.parametrize("quote,measure", [
    ("儿童壁厚比均值高两个标准差（Z 值＞2），并除外负荷增加", "z_score"),
    ("室间隔厚度/左室后壁厚度≥1.5∶1", "ratio"),
    ("室间隔厚度／左室后壁厚度 ≥ 1.5", "ratio"),
    ("壁厚 Z-score > 2", "z_score"),
])
def test_derived_threshold_never_accepts_raw_mm(env, quote, measure):
    db, _, standards, sync = env
    j = judge_from_quote(quote, "POS", item_kind="exam")
    assert j["derived_measure"] == measure
    value = dict(value=10, unit="mm")
    assert evaluate_judgment(j, value)["matched"] is None
    old = dict(kind="absolute", operator=">", value=2, unit="")
    assert evaluate_judgment(old, value)["matched"] is None
    _seed_basis_edge(db, rel_id="r1", evidence=quote, standard_status="pending")
    with db.connect() as c:
        c.execute("UPDATE basis_standards SET judgment_json=?,quality_flags='[]'", (json.dumps(old),))
        assert standards.auto_confirm(c, None, utc_now())["blocked"] == 1
    assert not standards.approve("bstd_r1")["ok"]
    assert not standards.update_judgment("bstd_r1", old, approve_immediately=True)["ok"]
    assert standards.batch_approve(disease_code="I21.0")["approved"] == 0
    with db.connect() as c:
        c.execute("UPDATE basis_standards SET status='active',human_locked=1")
    assert not sync._load_active_standards()


def test_redraft_does_not_overwrite_scoped_threshold_with_other_document(env):
    db, _, standards, _ = env
    _seed_basis_edge(db, rel_id="r1", evidence="成人室壁厚度≥15 mm", standard_status=None)
    with db.connect() as c:
        c.execute("INSERT INTO kg_rel_sources(rel_id,doc_id,properties_json,updated_at) VALUES('r1','child',?,?)",
                  (json.dumps(dict(evidence_text="儿童室壁厚度 Z值＞2")), utc_now()))
    first = standards.generate_from_edges()
    assert first["created"] == 2
    assert standards.generate_from_edges()["skipped"] == 2
    by_scope = {item["population_scope"]: item for item in standards.list_standards()["items"]}
    assert set(by_scope) == {"adult", "child"}
    assert by_scope["child"]["doc_id"] == "child" and by_scope["child"]["blocking_reasons"]
    assert by_scope["child"]["judgment"]["derived_measure"] == "z_score"
    assert by_scope["adult"]["doc_id"] == "doc1" and not by_scope["adult"]["blocking_reasons"]
    assert by_scope["adult"]["judgment"] == dict(kind="absolute", operator=">=", value=15.0, unit="mm")


def test_unscoped_threshold_never_bypasses_child_derived_measure_block(env):
    db, _, standards, _ = env
    _seed_basis_edge(db, rel_id="r1", evidence="室壁厚度≥15 mm", standard_status=None)
    with db.connect() as c:
        c.execute("INSERT INTO kg_rel_sources(rel_id,doc_id,properties_json,updated_at) VALUES('r1','child',?,?)",
                  (json.dumps(dict(evidence_text="儿童室壁厚度 Z值＞2")), utc_now()))
    standards.generate_from_edges()
    items = standards.list_standards()["items"]
    assert len(items) == 1
    assert items[0]["population_scope"] == "child"
    assert items[0]["judgment"]["derived_measure"] == "z_score" and items[0]["blocking_reasons"]


def test_population_scoped_standards_unblock_adult_rules_and_reject_mixed_scopes(env):
    import asyncio
    from tests.test_rule_generation import _FakeLLM

    db, _, standards, _ = env
    now = utc_now()
    with db.connect() as c:
        c.execute("INSERT INTO documents(id,filename,title,file_path,status,created_at,updated_at) "
                  "VALUES('doc1','adult.pdf','中国成人肥厚型心肌病诊断与治疗指南2023','a.pdf','parsed',?,?)", (now, now))
        c.execute("INSERT INTO documents(id,filename,title,file_path,status,created_at,updated_at) "
                  "VALUES('child','child.pdf','中国儿童肥厚型心肌病诊断专家共识2019','c.pdf','parsed',?,?)", (now, now))
    _seed_basis_edge(db, rel_id="r1", disease_code="I42.2", disease_name="肥厚型心肌病",
                     lab_code="lvwt", lab_name="左心室壁增厚",
                     evidence="左心室舒张末期任意部位室壁厚度≥15 mm可确诊", standard_status=None)
    _seed_basis_edge(db, rel_id="r2", disease_code="I42.2", disease_name="肥厚型心肌病",
                     lab_code="sam", lab_name="SAM征",
                     evidence="超声心动图可见SAM征阳性", standard_status=None)
    with db.connect() as c:
        c.execute("INSERT INTO kg_rel_sources(rel_id,doc_id,properties_json,updated_at) VALUES('r1','child',?,?)",
                  (json.dumps(dict(evidence_text="儿童左心室壁厚度Z值>2")), now))
    standards.generate_from_edges()
    by_scope = {(s["edge_id"], s["population_scope"]): s for s in standards.list_standards()["items"]}
    assert ("r1", "adult") in by_scope and ("r1", "child") in by_scope
    assert by_scope[("r1", "adult")]["judgment"] == dict(kind="absolute", operator=">=", value=15.0, unit="mm")
    assert by_scope[("r1", "child")]["judgment"]["derived_measure"] == "z_score"

    rules = RuleGenerationService(
        db, _FakeLLM(['{"candidates":[{"leaf_indexes":[1,2],"min_hit":2,"tier":"confirm","reason":"成人确诊组合"}]}']),
    )
    res = asyncio.run(rules.generate_all(disease_code="I42.2", rule_category="suspected"))
    assert res["created"] == 1
    rule = rules.list_rules(disease_code="I42.2")["items"][0]
    assert rule["population_scope"] == "adult"
    assert rule["population_scope_label"] == "成人"
    assert rule["condition_text"].startswith("[成人] ")

    # Hard gate must reject combining conflicting explicit population scopes (adult + child) in one rule.
    mixed = rules._build_rule(
        {"disease_code": "I42.2", "disease_name": "肥厚型心肌病"},
        [
            {"edge_id": "r1", "doc_id": "doc1", "item_kind": "exam", "lab_code": "a", "lab_name": "甲",
             "standard_id": "s1", "population_scope": "adult", "evidence_text": "成人甲阳性",
             "judgment": {"kind": "direction", "direction": "POS"}},
            {"edge_id": "r2", "doc_id": "child", "item_kind": "exam", "lab_code": "b", "lab_name": "乙",
             "standard_id": "s2", "population_scope": "child", "evidence_text": "儿童乙阳性",
             "judgment": {"kind": "direction", "direction": "POS"}},
        ],
        [1, 2], 2, "混拼测试",
    )
    assert mixed is None


@pytest.mark.parametrize("name,direction,role,source", [
    ("左心室流出道梗阻", "NEG", "RULE_OUT_TARGET", "目标疾病大多数不伴有左心室流出道梗阻。"),
    ("血压升高", "POS", "SUPPORT_TARGET", "可伴血压升高。"),
    ("生长激素", "HIGH", "SUPPORT_TARGET", "生长激素和其他指标可用于鉴别。"),
])
def test_differential_does_not_promote_one_descriptive_finding(name, direction, role, source):
    leaf = dict(lab_name=name, leaf_role=role, evidence_text=source,
                judgment=dict(kind="direction", direction=direction))
    cond = dict(logic_mode="differential", leaves=[leaf])
    flags = execution_flags({}, cond)
    expected = "diff_negative_direction" if role == "RULE_OUT_TARGET" else "diff_single_finding"
    assert flags == [expected]
    result = RuleGenerationService._simulate_differential({}, cond, [leaf], lambda *_: dict(dir=direction))
    assert result["diff_status"] == "PENDING_CHECK" and not result["triggered"]
    assert not result["supports"] and not result["againsts"]


def test_legacy_differential_cannot_be_released_even_with_a_human_lock(env):
    db, _, _, sync = env
    rules = RuleGenerationService(db)
    payload = dict(disease_code="A", disease_name="甲病", rule_category="differential",
                   target_disease_code="B", target_disease_name="乙病",
                   diff_summary="乙病大多不伴甲表现，不能排除乙病。",
                   leaves=[dict(item_kind="exam", item_code="X", item_name="甲表现",
                                leaf_role="RULE_OUT_TARGET", judgment=dict(kind="direction", direction="NEG"))])
    assert not rules.save_rule(dict(payload, approve=True))["ok"]
    draft = rules.save_rule(payload)
    assert draft["ok"] and not rules.approve_rule(draft["id"])["ok"]
    with db.connect() as c:
        c.execute("UPDATE generated_rules SET status='active',human_locked=1")
    assert not sync._load_active_rules()

@pytest.mark.parametrize("kind,owner,target,quote,expected", [
    ("DISEASE_HAS_EXAM_BASIS", "急性ST段抬高型心肌梗死", "PR段压低",
     "急性心包炎表现为发热，心电图表现PR段压低。", "other_disease_section"),
    ("DISEASE_HAS_EXAM_BASIS", "肥厚型心肌病", "SAM征",
     "但冠心病患者超声心动图通常不出现明显的室壁肥厚或SAM征。", "other_disease_section"),
    ("DISEASE_HAS_EXAM_BASIS", "肥厚型心肌病", "SAM征",
     "超声心动图未见明显的室壁肥厚或SAM征。", "positive_exam_negated"),
    ("HAS_SYMPTOM", "急性ST段抬高型心肌梗死", "心包摩擦音",
     "STEMI后心包炎的诊断标准与急性心包炎相同，患者可出现心包摩擦音。", "other_disease_section"),
    ("HAS_SYMPTOM", "急性ST段抬高型心肌梗死", "烦躁不安", "观察患者有无烦躁不安。", "symptom_checklist"),
    ("DISEASE_HAS_DIFFERENTIAL", "急性ST段抬高型心肌梗死", "急性心包炎",
     "急性心包炎表现为发热，心电图表现PR段压低。", None),
    ("DISEASE_HAS_EXAM_BASIS", "急性心包炎", "PR段压低", "急性心包炎表现为发热，心电图表现PR段压低。", None),
    ("HAS_SYMPTOM", "肥厚型心肌病", "胸痛", "成人肥厚型心肌病患者可有胸痛。", None),
])
def test_finding_owner_without_section_heading(kind, owner, target, quote, expected):
    content = "上段。"+quote+"其他段落还提到"+owner+"。"
    ev = {"quote": quote, "start": 3}
    flags = source_context_flags(kind, owner, target, {"polarity": "POS"}, ev, content)
    assert flags == ([expected] if expected else [])
