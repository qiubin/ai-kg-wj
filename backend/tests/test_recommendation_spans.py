"""Boundary tests for recommendation evidence, including negative controls."""
import json
from dataclasses import asdict

import pytest

from app.services.evidence_aligner import EvidenceAligner
from app.services.recommendation_evidence import plan_population_unverified, relation_support_flags, table_quote_body


TITLE = "样本推荐意见"
HEADER = "[TABLE] 样本推荐意见\n推荐意见\t推荐类别\t证据水平\n"
QUOTE = "在规定条件下建议使用方案甲"


def chunk(text, idx=0, page=7, title=TITLE):
    return dict(content=text, chunk_index=idx, page_no=page, section_title=title)


@pytest.mark.parametrize("kind, start, end", [
    ("DISEASE_HAS_TREATMENT_PALN", "甲病", "方案"),
    ("TREATMENT_PLAN_BASED_ON_GUIDELINE", "方案", "指南"),
    ("TREATMENT_PALN_APPLIES_POPULATION_STRATUM", "方案", "甲病合并乙病"),
    ("TREATMENT_PALN_HAS_TREATMENT", "方案", "操作"),
])
def test_plan_subgroup_on_both_sides_of_the_plan(kind, start, end):
    nodes = {"方案": {"applicableDiseaseSubtype": "甲病合并乙病"}}
    assert plan_population_unverified(kind, start, end, nodes, "甲病合并丙病时推荐操作", {})
    assert not plan_population_unverified(kind, start, end, nodes, "甲病合并乙\n病时推荐操作", {})
    assert not plan_population_unverified(kind, start, end, {}, "推荐操作", {})


def complete(chunks, quote=QUOTE):
    aligner = EvidenceAligner(chunks)
    span = aligner.locate(quote)
    assert span
    return aligner.complete_recommendation(asdict(span))


def test_full_row_with_reference_and_grade_conflict():
    text = HEADER + QUOTE + "[23-24]\tⅡa\tB\n另一个推荐项\tⅠ\tA"
    hit = complete([chunk(text)])
    marker = hit["grade_marker"]
    assert hit["quote"] == text[hit["start"]:hit["end"]] == QUOTE + "[23-24]\tⅡa\tB"
    assert marker["quote"] == text[marker["start"]:marker["end"]]
    assert marker["header_page"] == 7
    props = dict(recommendation_class="IIa", evidence_level="B")
    assert not relation_support_flags("R", hit["quote"], "甲", "乙", props, grade_marker=marker)
    assert "grade_not_in_quote" in relation_support_flags("R", hit["quote"], "甲", "乙", props)
    assert relation_support_flags("R", hit["quote"], "甲", "乙", dict(props, evidence_level="A"),
                                  grade_marker=marker) == ["grade_conflicts_with_quote"]
    assert table_quote_body(QUOTE + "(IIa,B)。") == (QUOTE, "Ⅱa", "B")
    assert table_quote_body(QUOTE + "(IIa,B)，其他条件。") is None


@pytest.mark.parametrize("text", [
    HEADER + QUOTE + "\n另一个条目\tⅠ\tA",
    HEADER + QUOTE + "，除外特殊情况\tⅠ\tA",
    HEADER + "不" + QUOTE + "\tⅠ\tA",
    HEADER + QUOTE + "\tⅠ\tA\t备注",
    HEADER.replace("推荐类别", "其他列") + QUOTE + "\tⅠ\tA",
    QUOTE + "。\n（Ⅰ，A）", QUOTE + "，另一种方案（Ⅰ，A）",
    "若条件不同，" + QUOTE + "（Ⅰ，A）", QUOTE + "\n\n（Ⅰ，A）",
    QUOTE + "（Ⅰ，A）仅限某种情况",
])
def test_do_not_borrow_grades(text):
    assert complete([chunk(text)]) is None


def test_inline_wrap_and_repeated_quotes():
    first = chunk("6." + QUOTE + "[32]\n（Ⅱb，C）。")
    assert complete([first])["grade_marker"]["evidence_level"] == "C"
    assert complete([first, chunk(QUOTE + "（Ⅰ，A）", 1)]) is None
    first["source_page_offsets"] = [[0, 7], [2 + len(QUOTE), 8]]
    assert complete([first]) is None


def test_continuation_requires_identity_and_adjacent_page():
    first = chunk(HEADER + "其他建议\tⅠ\tA")
    second = chunk("[TABLE]\n" + QUOTE + "\tⅢ\tB", 1, 8)
    result = complete([first, second])
    assert result["grade_marker"]["header_chunk_index"] == 0
    assert result["page_no"] == 8
    for bad in [dict(second, section_title="其他"), dict(second, page_no=9),
                dict(second, content=second["content"].replace("[TABLE]", "[TABLE] 新表"))]:
        assert complete([first, bad]) is None


def test_split_proof_retains_local_offsets_and_page_changes():
    a = chunk("前文。连续句的第一部分文字", 1)
    b = chunk("紧接第二部分文字并结束。后文", 2, 8)
    quote = "连续句的第一部分文字紧接第二部分文字并结束。"
    a["source_page_offsets"] = [[0, 7], [3, 8]]
    match = EvidenceAligner([a, b]).locate_continuation(quote)
    assert match["status"] == "split"
    assert match["page_no"] == 8
    assert "".join(f["quote"] for f in match["fragments"]) == quote
    for part, source in zip(match["fragments"], (a, b)):
        assert part["quote"] == source["content"][part["start"]:part["end"]]
    for bad in [dict(b, chunk_index=3), dict(b, page_no=10), dict(b, section_title="另一种情况"),
                dict(b, content="[TABLE]\n" + b["content"])]:
        assert EvidenceAligner([a, bad]).locate_continuation(quote) is None


def test_digit_groups_require_same_boundaries():
    aligner = EvidenceAligner([chunk("记录最大值4 000 U，持续时间需记录。")])
    assert aligner.locate("记录最大值4 000 U,持续时间需记录。").status == "exact_ws"
    for altered in ["4000", "40 00", "4\t000"]:
        assert not aligner.locate(f"记录最大值{altered} U,持续时间需记录。")


def test_continuous_match_links_all_pages_without_changing_status():
    source = chunk("开头。第一段内容第二段内容第三段内容。")
    source["source_page_offsets"] = [[0, 7], [3, 8], [8, 9], [13, 10], [18, 11]]
    aligner = EvidenceAligner([source])
    span = asdict(aligner.locate("第一段内容第二段内容第三段内容"))
    fragments = aligner.page_fragments(span)
    assert span["status"] == "exact"
    assert [p["page_no"] for p in fragments] == [8, 9, 10]
    assert "".join(p["quote"] for p in fragments) == span["quote"]
    assert not aligner.page_fragments(asdict(aligner.locate("第二段内容")))
    assert not aligner.page_fragments({"status": "split"})


def test_surgical_evaluation_is_not_a_recommendation_to_operate():
    flags = relation_support_flags("RECOMMEND_OPERATION", "建议进行示例术前评估", "甲", "示例术", {})
    assert flags == ["preoperative_evaluation_only"]
    assert not relation_support_flags("RECOMMEND_OPERATION", "评估后建议行示例术", "甲", "示例术", {})


def test_explicit_prerequisite_cannot_disappear_from_a_graded_relation():
    text = "如无风险因素，可使用方案甲（Ⅰ，B）"
    props = {"recommendation_class": "Ⅰ", "condition": " "}
    assert relation_support_flags("CUSTOM", text, "甲", "乙", props) == ["recommendation_condition_missing"]
    props["condition"] = "无风险因素"
    assert not relation_support_flags("CUSTOM", text, "甲", "乙", props)
    assert not relation_support_flags("CUSTOM", "可使用方案甲（Ⅰ，B）", "甲", "乙", dict(props, condition=""))


@pytest.mark.parametrize("kind, plan, quote, supported, reason", [
    ("DRUG", "院前治疗", "操作前给予甲", "院前即给予甲", "plan_phase_unverified"),
    ("REGIMEN", "院前治疗", "出院前给予甲", "入院前给予甲", "plan_phase_unverified"),
    ("OPERATION", "复发预防", "可考虑操作甲", "可考虑操作甲预防复发", "plan_prevention_unverified"),
    ("DRUG", "计划乙", "推荐低剂量甲，高剂量甲有风险", "推荐低剂量甲", "multiple_dose_scopes"),
])
def test_plan_scope_does_not_follow_from_an_intervention_alone(kind, plan, quote, supported, reason):
    for prefix in ("TREATMENT_PALN_HAS_", "TREATMENT_PLAN_HAS_"):
        assert relation_support_flags(prefix + kind, quote, plan, "甲", {}) == [reason]
        assert not relation_support_flags(prefix + kind, supported, plan, "甲", {})


@pytest.mark.parametrize("level, expected", [("C", "active"), ("A", "pending")])
def test_persist_rendered_grade_requires_matching_cells(tmp_path, monkeypatch, level, expected):
    from tests.test_graph_paginated_queries import _make_service

    service, db = _make_service(str(tmp_path))
    row = QUOTE + "[25]\tⅡa\tC"
    aligner = EvidenceAligner([chunk(HEADER + row)])
    monkeypatch.setattr(service, "_build_evidence_aligner", lambda *args: aligner)
    citation = QUOTE + f"（Ⅱa，{level}）。"
    graph = {
        "nodes": [{"label": "Disease", "name": "疾病甲"}, {"label": "Check", "name": "方案甲"}],
        "relationships": [{
            "start": "疾病甲", "end": "方案甲", "type": "RECOMMEND_CHECK",
            "evidence": citation,
            "properties": {"recommendation_class": "Ⅱa", "evidence_level": level},
        }],
    }
    service._persist_graph(
        "doc", graph, [{"classCode": "Disease"}, {"classCode": "Check"}],
        [dict(relationCode="RECOMMEND_CHECK", sourceClassCode="Disease",
              targetClassCode="Check", relationName="推荐检查")],
    )
    with db.connect() as conn:
        status, raw = conn.execute("SELECT status, evidence_json FROM kg_relationships").fetchone()
    proof = json.loads(raw)
    assert status == expected
    if expected == "active":
        assert proof["quote"] == row
        assert proof["submitted_quote"] == citation
        assert proof["grade_marker"]["header_page"] == 7
    else:
        assert "grade_marker" not in proof
