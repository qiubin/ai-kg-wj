import json
import sqlite3

import pytest

from app.services.criteria_review import document_criteria_review, review_passages
from app.services.recommendation_evidence import source_context_flags
from app.services.rule_generation_service import _typical_danger_symptom


LIST = "AMI 的诊断标准-必须至少具备以下3 条标准中的2 条：\n①甲；\n②乙；\n③丙。"


def test_count_kept_for_source_review_not_as_an_executable_condition():
    db = sqlite3.connect(":memory:")
    db.execute("create table chunks(doc_id,chunk_index,content,page_no,metadata_json)")
    db.executemany("insert into chunks values(?,?,?,?,?)", [
        ("archive", 4, LIST, 3, json.dumps({"extraction_eligible": True})),
        ("other", 1, LIST, 1, "{}"),
    ])
    row, = document_criteria_review(db, "archive")
    assert row["review_only"] and row["page_no"] == 3 and row["chunk_index"] == 4
    assert (row["minimum"], row["items"]) == (2, ["甲", "乙", "丙"])
    assert "AMI" in row["quote"]
    assert not set(row) & {"condition_json", "rule_category", "status", "disease_code"}
    assert document_criteria_review(db, "other")[0]["kind"] == "blocked"


@pytest.mark.parametrize("broken", [
    LIST.replace("②", "③"), LIST[:-2], LIST.replace("2 条", "4 条"),
    LIST.replace("；\n②乙", ""), LIST + "④丁。", LIST.replace("甲", "甲②乙"),
])
def test_never_complete_damaged_criteria(broken):
    assert list(review_passages(broken, True)) == []


def test_diagnostic_context_is_not_a_numeric_condition():
    row, = review_passages("X的初始诊断通常是基于甲和乙。", True)
    assert row["kind"] == "context" and not row["items"] and row["minimum"] is None


def test_interrupted_ecg_sentence_has_locator_only():
    row, = review_passages("典型的STEMI心电图诊断标准为至少２个相邻导联，图 1 20022003。", False)
    assert row["kind"] == "blocked" and not row["items"]
    assert "2002" not in row["quote"]


def test_typical_symptom_keeps_long_form_and_does_not_admit_all_danger_signs():
    quote = "STEMI典型的缺血性胸痛为胸骨后或心前区剧烈的压榨性疼痛，常伴恶心。"
    assert _typical_danger_symptom("急性ST段抬高型心肌梗死", ["STEMI"],
                                   "胸骨后或心前区剧烈的压榨性疼痛", quote, "通用")
    assert _typical_danger_symptom("STEMI", [], "缺血性胸痛", quote, "成人")
    assert not _typical_danger_symptom("STEMI", [], "缺血性胸痛", quote, "成人合并休克")
    assert not _typical_danger_symptom("其他疾病", [], "缺血性胸痛", quote, "")
    assert not _typical_danger_symptom("STEMI", [], "恶心", quote, "")
    assert not _typical_danger_symptom("STEMI", [], "缺血性胸痛", quote, "合并室间隔穿孔")


@pytest.mark.parametrize("quote", [
    "STEMI患者若有反复胸痛应尽快检查。",
    "STEMI患者观察有无胸痛。",
    "STEMI合并症的典型表现为胸痛。",
    "STEMI典型表现不是胸痛。",
    "STEMI典型表现为无胸痛。",
])
def test_non_diagnostic_danger_signs_are_not_promoted(quote):
    assert not _typical_danger_symptom("STEMI", [], "胸痛", quote, "通用")


@pytest.mark.parametrize("kind,quote,flag", [
    ("LAB", "某指标的特异性及敏感性均高于其它指标。", "test_performance_only"),
    ("EXAM", "某检查诊断AMI特异性为91%，敏感性为46%。", "test_performance_only"),
    ("EXAM", "左室游离壁破裂引起心包填塞时可突然死亡，临床表现为停搏", "complication_finding"),
    ("LAB", "指标升高时诊断的敏感性为90%。", None),
])
def test_performance_or_complication_does_not_prove_a_positive_result(kind, quote, flag):
    flags = source_context_flags("DISEASE_HAS_" + kind + "_BASIS", "急性心肌梗死", "指标", {}, {"quote": quote})
    assert flags == ([flag] if flag else [])
