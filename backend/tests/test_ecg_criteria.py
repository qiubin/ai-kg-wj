import json
import sqlite3

import pytest

from app.services.criteria_review import document_criteria_review
from app.services.ecg_criteria import DISEASE, draft
from app.services.page_continuation import split_chart_footer
from app.services.recommendation_evidence import source_context_flags
from app.services.rule_evidence import execution_flags
from app.services.rule_generation_service import format_condition_text

BASIS = "STEMI的早期快速诊断通常是基于持续性心肌缺血症状和快速心电图检查。"
ECG = ("典型的STEMI心电图诊断标准\n为至少２个相邻导联新出现ST段抬高（抬高幅度满足以下任意一条）："
       "（1）相邻胸导联（非V2~V3导联）或肢体导联ST段抬高≥1 mm；（2）Ｖ2~V3导\n"
       "联ST段抬高≥2.5 mm（＜40岁，男性）或≥2 mm（≥40岁，男性）或≥1.5 ｍm（女性）。")


def chunks():
    return [dict(section_title="1 STEMI早期快速诊断", page_no=2, chunk_index=i + 5,
                 content=text, metadata_json=json.dumps(dict(extraction_eligible=True,
                 page_range=[2, 3] if i else [2], content_type="text")))
            for i, text in enumerate((BASIS, ECG))]


def test_combination_preserves_thresholds_and_cannot_score():
    rule = draft(chunks(), "doc", "guideline", "code")
    assert rule["boost_score"] == 0 and rule["min_hit"] == 2
    symptom, exam = rule["leaves"]
    assert symptom["judgment"]["kind"] == "persistent_ischemia"
    assert exam["source_pages"] == [2, 3]
    value = exam["judgment"]
    assert value["minimum_adjacent_leads"] == 2 and value["new_onset"] and value["same_exam"]
    assert value["unit"] == "mm" and value["operator"] == ">="
    assert value["other_limb_or_chest_except_v2_v3"] == 1
    assert value["v2_v3"] == dict(male_below=2.5, male_at_or_above=2, male_age_cutoff=40, female=1.5)
    assert "仅供审核" in format_condition_text(rule)
    for leaves in ([exam], [symptom], [exam, symptom]):
        assert "rule_structured_ecg_review" in execution_flags({}, {"leaves": leaves})


@pytest.mark.parametrize("before,after", [
    ("2.5", "2.6"), ("≥40", "≥41"), ("＜40", "≤40"), ("≥2 mm", ">2 mm"),
    ("男性", "女性"), ("新出现", ""), ("相邻", ""), ("mm", "mV"), ("。", ""),
    ("典型", "不典型"), ("或≥", "且≥"), ("非V2", "V2"), ("２个", "１个"),
])
def test_incomplete_or_changed_criteria(before, after):
    rows = chunks()
    rows[1]["content"] = ECG.replace(before, after)
    assert not draft(rows, "doc", "edge", "code")


@pytest.mark.parametrize("change", [
    {"section_title": "鉴别诊断"}, {"chunk_index": 7}, {"page_no": 4},
    {"metadata_json": "{}"}, {"metadata_json": "null"}, {"metadata_json": "{"},
    {"metadata_json": '{"extraction_eligible": true, "content_type": "table"}'},
    {"metadata_json": '{"extraction_eligible": false, "content_type": "text"}'},
])
def test_reject_out_of_scope(change):
    rows = chunks()
    rows[1].update(change)
    assert not draft(rows, "doc", "edge", "code")


def test_no_weak_or_duplicate_basis():
    rows = chunks()
    assert not draft(rows * 2, "doc", "edge", "code")
    rows[0]["content"] = BASIS.replace("持续性心肌缺血症状", "胸痛")
    assert not draft(rows, "doc", "edge", "code")


def test_review_pages_track_whitespace():
    conn = sqlite3.connect(":memory:")
    conn.execute("create table chunks(doc_id,chunk_index,content,page_no,metadata_json)")
    meta = dict(extraction_eligible=True, source_page_offsets=[[0, 2], [ECG.index("联ST段抬高≥2"), 3]])
    conn.execute("insert into chunks values('doc',6,?,2,?)", (ECG, json.dumps(meta)))
    item, = document_criteria_review(conn, "doc")
    assert (item["page_no"], item["page_end"], item["kind"]) == (2, 3, "context")
    assert "女性" in item["quote"]


def chart():
    def row(text, n, y):
        return dict(page_no=n, text=text, metadata=dict(bbox=[0, y, 90, y + 10]))
    rows = [row("诊断标准为V2~V3导", 2, 0), row("2002200320042005", 2, 100),
            row("图1", 2, 120), row("联ST段抬高≥2.5mm。", 3, 10)]
    engine = [dict(type="text", text=rows[0]["text"], page_no=2),
              dict(type="text", text=rows[-1]["text"], page_no=2, metadata={"page_range": [2, 3]})]
    return rows, engine


def test_chart_is_separated_not_deleted():
    rows, engine = chart()
    prose, charts = split_chart_footer(rows, engine)
    assert charts == [rows[1:3]] and prose[0]["paragraph_start"]
    assert [r["text"] for r in prose] == [rows[0]["text"], rows[-1]["text"]]


@pytest.mark.parametrize("change", ["number", "gap", "order", "caption", "page", "review", "prefix"])
def test_chart_needs_independent_confirmation(change):
    rows, engine = chart()
    if change == "number":
        engine[-1]["text"] = engine[-1]["text"].replace("2.5", "2")
    elif change == "gap":
        rows[1]["metadata"]["bbox"][1] = 11
    elif change == "order":
        rows.reverse()
    elif change == "page":
        rows[-1]["page_no"] = 4
    elif change == "review":
        engine[-1]["metadata"]["needs_review"] = True
    elif change == "prefix":
        rows[0]["text"] = "无明确诊断标准导"
    else:
        rows[2]["text"] = "其他正文"
    assert split_chart_footer(rows, engine) == (rows, [])


@pytest.mark.parametrize("name,quote,flag", [
    ("ST段抬高(弓背向上)", ECG, "ecg_morphology_missing"),
    ("ST段抬高", ECG, "ecg_lead_scope"),
    ("病理性Q波", "病理性Ｑ波或Ｒ波振幅减低非必需。", "optional_ecg_finding"),
    ("R波减低", "伴或不伴病理性Q波、R波减低。", "optional_ecg_finding"),
    ("ST段抬高(弓背向上)", "STEMI的特征性心电图表现为ST段弓背向上型抬高。", None),
])
def test_finding_owner(name, quote, flag):
    issues = source_context_flags("DISEASE_HAS_EXAM_BASIS", DISEASE, name, {}, {"quote": quote})
    assert (issues[0] if issues else None) == flag


def test_heading_does_not_override_definition():
    prefix = "1 STEMI早期快速诊断\n心肌梗死是指急性心肌损伤，"
    quote = "同时有急性心肌缺血的证据，包括病理性Q波。"
    for disease, expected in [(DISEASE, True), ("急性心肌梗死", False)]:
        flags = source_context_flags("DISEASE_HAS_EXAM_BASIS", disease, "病理性Q波", {},
                                     {"quote": quote, "start": len(prefix)}, prefix + quote)
        assert ("general_mi_definition" in flags) == expected


def test_document_scope_and_repeat_generation(tmp_path):
    import asyncio
    from app.db.database import Database
    from app.services.basis_standard_service import BasisStandardService
    from app.services.ecg_criteria import guideline_drafts
    from app.services.rule_generation_service import RuleGenerationService
    from app.services.business_sync_service import BusinessSyncService

    db = Database(tmp_path / "draft.db")
    service = RuleGenerationService(db)
    BasisStandardService(db)
    with db.connect() as conn:
        conn.execute("CREATE TABLE IF NOT EXISTS kg_nodes(id, name, status, dict_term_code)")
        conn.execute("CREATE TABLE IF NOT EXISTS kg_relationships("
                     "id,doc_id,start_node_id,status,relation_type,evidence_json,"
                     "start_node_name,end_node_name,properties_json)")
        conn.execute("INSERT INTO kg_nodes(id,name,status,dict_term_code) VALUES('s',?,'active','TEST')", (DISEASE,))
        conn.execute("INSERT INTO kg_relationships(id,doc_id,start_node_id,status,relation_type,evidence_json,"
                     "start_node_name,end_node_name,properties_json) VALUES('edge','doc','s','active',"
                     "'DISEASE_HAS_CLINICAL_GUIDELINES','{}',?,'指南','{}')", (DISEASE,))
        conn.execute("INSERT INTO documents(id,filename,title,status,file_path,created_at,updated_at) "
                     "VALUES('doc','guide.pdf','指南','parsed','guide.pdf','now','now')")
        for row in chunks():
            conn.execute("INSERT INTO chunks(id,doc_id,doc_title,section_title,page_no,chunk_index,"
                         "content,metadata_json,created_at) VALUES(:chunk_index,'doc','指南',:section_title,"
                         ":page_no,:chunk_index,:content,:metadata_json,'now')", row)
    for docs, codes, edges in [(["else"], None, None), (None, {"OTHER"}, None), (["doc"], {"TEST"}, {})]:
        assert not list(guideline_drafts(db, docs, codes, edges))
    service._load_basis_edges = lambda *args, **kwargs: []
    service._touched_diseases_for_docs = lambda docs: {"TEST": DISEASE}
    single = asyncio.run(service.generate_for_doc("doc", rule_category="suspected"))
    assert single["created"] == 1
    batch = asyncio.run(service.generate_for_docs_by_disease(
        ["doc"], edge_ids_by_doc={"doc": {"edge"}}, rule_category="suspected"))
    assert batch["skipped"] == 1
    with db.connect() as conn:
        conn.execute("UPDATE kg_relationships SET id='new-edge' WHERE id='edge'")
    assert asyncio.run(service.generate_all("TEST", "suspected"))["skipped"] == 1
    with db.connect() as conn:
        row, = conn.execute("SELECT * FROM generated_rules").fetchall()
        assert json.loads(row["source_edge_ids"]) == ["new-edge"]
        assert row["status"] == "pending" and json.loads(row["condition_json"])["boost_score"] == 0
    assert not service.approve_rule(row["id"])["ok"]
    assert not service.simulate_rule(row["id"], [])["triggered"]
    # A stale externally activated snapshot must also be excluded at export.
    with db.connect() as conn:
        conn.execute("UPDATE generated_rules SET status='active' WHERE id=?", (row["id"],))
    sync = BusinessSyncService.__new__(BusinessSyncService)
    sync.db = db
    assert sync.sync_rules(rule_ids=[row["id"]], dry_run=True)["total"] == 0
