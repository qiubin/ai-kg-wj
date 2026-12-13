"""Source fidelity and local extraction regression checks."""
import pytest

from app.parsing.diagnostics import _native_ranges, _reference_parts
from app.parsing.native_prose import _inline_fragments, _restore_inline_glyphs
from app.services.evidence_aligner import EvidenceAligner, align_in_text
from app.services.judgment import evaluate_judgment
from app.services.knowledge_center.graph_basis import GraphBasisMixin
from app.services.knowledge_center.graph_semantic_extract import _clean_entity_name
from app.services.recommendation_evidence import recommendation_markers, relation_support_flags


def test_exam_names_do_not_imply_duration_or_lead_count():
    for name in ("常规心电图", "动态心电图", "动态心电图监测"):
        assert _clean_entity_name("Check", name) == name
    assert _clean_entity_name("Check", "48h动态心电图") == "48小时动态心电图"


def test_exam_project_is_not_an_exam_finding():
    nodes = [dict(name=name, label="Check") for name in
             ("12导联心电图", "18导联心电图", "胸导联ST段抬高")]
    assert GraphBasisMixin()._normalize_basis_labels({"nodes": nodes}) == 1
    assert [n["label"] for n in nodes] == ["Check", "Check", "ExamBasis"]
    lab = {"label": "LabCheck", "name": "肌钙蛋白检测"}
    GraphBasisMixin()._normalize_basis_labels({"nodes": [lab]}, allowed_labels={"LabCheck"})
    assert lab["label"] == "LabCheck"


@pytest.mark.parametrize("source, claim", [
    ("每次25mg", "5mg"), ("每次0.5mg", "5mg"), ("测量结果为123 45", "12345"),
    ("满足条件的项目需要达到≥50%以后才能通过", "满足条件的项目需要达到<50%以后才能通过"),
    ("满足条件的项目需要达到50mg以后才能通过", "满足条件的项目需要达到50g以后才能通过"),
    ("对于这一人群不推荐使用该方案", "对于这一人群推荐使用该方案"),
    ("此时不建议继续试验", "建议继续试验"),
    ("核对数值为125.5mg以后继续观察", "核对数值为125.6mg以后继续观察"),
])
def test_change_in_critical_value_never_fuzzy_matches(source,claim):
    assert align_in_text(source,claim) is None
    assert EvidenceAligner([dict(content=source)]).locate(claim) is None


def test_exact_width_preserves_positions_and_source_page():
    source = "正文开头\n正文，第二段（Ⅱa，B）结束。"
    a = EvidenceAligner([dict(chunk_index=4,content=source,page_no=8,source_page_offsets=[[0,8],[5,9]])])
    m = a.locate("正文,第 二段(IIa,B)")
    assert m.status == "exact_ws" and m.page_no == 9
    assert source[m.start:m.end] == m.quote == "正文，第二段（Ⅱa，B）"
    assert align_in_text("Ⅱ", "I") is None


def test_page_mapping_across_wrapped_text():
    blocks = {"a":dict(text="first\npage", page_no=1), "b":dict(text="second",page_no=2)}
    assert _native_ranges("firstpage\nsecond", ["a","b"], blocks) == [[0,1],[10,2]]


def test_reference_keeps_exception_and_suffix_quarantined():
    body = "本段记录了完整的独立观察，并分别核对了每项指标、记录时间与最终原始测量结果。\n"
    assert _reference_parts(body+"但存在以下例外，见表1。") is None
    assert _reference_parts(body+"另一个章节见图2。") == (body,"另一个章节见图2。")
    assert _reference_parts("见图2。\n"+body) is None


def test_citation_does_not_invert_text_or_bridge_gutter():
    rows = [dict(x0=x,x1=x+10,y0=y,y1=y+h,parts=[(x,t)])
            for x,y,h,t in [(12,9,6,"[3]"),(23,10,12,"right"),(60,10,12,"next"),(1,10.1,12,"left")]]
    ordered = _inline_fragments(rows,lambda r:(r["y0"],r["x0"]))
    assert [[v for _,v in r["parts"]] for r in ordered] == [["left","[3]","right"],["next"]]


def test_displaced_glyphs_need_a_unique_gap_and_vertical_overlap():
    def orphan(text, x, y):
        return dict(x0=x, x1=x+4, y0=y, y1=y+6, parts=[(x, text)], part_ends=[x+4])

    def line():
        return dict(x0=0, x1=44, y0=10, y1=21,
                    parts=[(0, "V"), (14, "与m"), (30, "。")], part_ends=[10, 26, 44])

    merged = _restore_inline_glyphs([orphan("-2", 26, 8), line(), orphan("3", 10, 15)])
    assert len(merged) == 1
    assert "".join(t for _, t in merged[0]["parts"]) == "V3与m-2。"
    assert len(_restore_inline_glyphs([line(), orphan("β", 10, 10), orphan("δ", 10, 10)])) == 3
    assert len(_restore_inline_glyphs([line(), line(), orphan("β", 10, 10)])) == 3
    assert len(_restore_inline_glyphs([line(), orphan("3", 10, 22)])) == 2
    assert len(_restore_inline_glyphs([line(), orphan("3", 12, 10)])) == 2
    closing = line()
    closing["parts"][2] = (28.5, "）")
    assert len(_restore_inline_glyphs([closing, orphan("6", 26, 14)])) == 1


def test_grades_require_pairs_in_the_same_marker():
    text = "方法甲（Ⅱa，B），方法乙 (III,C)，Ⅱa因子。"
    pairs = list(recommendation_markers(text))
    assert [(m["recommendation_class"], m["evidence_level"]) for m in pairs] == [("Ⅱa","B"),("Ⅲ","C")]
    assert all(text[m["start"]:m["end"]]==m["quote"] for m in pairs)
    assert relation_support_flags("RECOMMEND_CHECK",text,"A","B",
                                  {"recommendation_class":"III","evidence_level":"B"}) == ["grade_conflicts_with_quote"]


def test_missing_endpoint_and_precondition_need_review():
    check = lambda q: relation_support_flags("DRUG_HAS_ADVERSE_REACTION", q, "甲药", "反应乙", {})
    assert check("甲药可能导致反应乙。") == []
    assert check("可以使用甲药。") == ["reaction_endpoint_not_in_quote"]
    assert check("出现反应乙时，甲药可能有害。") == ["reaction_may_be_precondition"]


@pytest.mark.parametrize("v,unit,match",[(14.99,"mm",False),(15,"mm",True),(15,"cm",None),("NaN","mm",None)])
def test_absolute_units_and_boundaries(v,unit,match):
    rule = dict(kind="absolute", operator=">=",value=15,unit="mm")
    assert evaluate_judgment(rule,dict(value=v,unit=unit))["matched"] is match


def test_citation_and_explicit_records_have_separate_provenance():
    source = "研究报告描述了数据采集方法[12-14]，并核对了结果。"
    match = EvidenceAligner([dict(content=source)]).locate(source.replace("[12-14]", ""))
    assert match.status == "citation" and match.quote == source
    a = EvidenceAligner([dict(content="疾病：甲型病\n症状：症状甲、症状乙\n疾病：乙型病\n症状：症状丙")])
    assert a.structured_relation("甲型病", "HAS_SYMPTOM","症状甲") == "疾病：甲型病\n症状：症状甲、症状乙"
    assert not a.structured_relation("甲型病", "HAS_SYMPTOM","症状丙")
    assert a.locate_mention("甲型病","缺失的长引句").status == "name_only"


def test_no_acronym_or_negated_subtype_leakage():
    assert align_in_text("NSTEMI", "STEMI") is None
    assert align_in_text("非ST段抬高型心肌梗死", "ST段抬高型心肌梗死") is None


def test_projection_does_not_assume_positive_polarity():
    from app.services.knowledge_center.graph_semantic_extract import ClinicalBundle, project_clinical_facts_to_graph
    payload = {"drug_decisions": [{"drug_name":"甲药", "polarity":"unknown", "evidence_text":"记录甲药"}],
               "procedures_and_treatments":[{"name":"甲型手术", "kind":"Operation"}],
               "exam_bases":[{"name":"室壁异常", "evidence_text":"报告室壁异常"}],
               "exams":[{"name":"项目检查", "evidence_text":"推荐进行项目检查（Ⅱa，B）。"}]}
    result = project_clinical_facts_to_graph(
        [(ClinicalBundle(0,"diagnosis",""),payload)], doc_title="测试", focus_disease_name="甲型病",
        chunks=[],relation_templates=[],node_classes=[])
    edges = {r["type"]:r for r in result["relationships"]}
    assert "DISEASE_HAS_INDICATED_DRUG" not in edges and "RECOMMEND_OPERATION" not in edges
    assert not edges["DISEASE_HAS_EXAM_BASIS"]["properties"].get("polarity")
    assert edges["RECOMMEND_CHECK"]["properties"]["recommendation_class"] == "Ⅱa"
    assert edges["RECOMMEND_CHECK"]["properties"]["evidence_level"] == "B"


def test_alias_must_be_defined_and_claims_keep_their_own_grades():
    from app.services.knowledge_center.graph_semantic_extract import ClinicalBundle, project_clinical_facts_to_graph
    payload = {"disease_profile": {"aliases": ["ABC", "家族性ABC", "XYZ"]},
               "exams": [{"name": "检查甲", "evidence_text": "初诊进行检查甲。"},
                         {"name": "检查甲", "evidence_text": "复查进行检查甲（Ⅱa，B）。"}]}
    result = project_clinical_facts_to_graph(
        [(ClinicalBundle(0, "diagnosis", ""), payload)], doc_title="测试", focus_disease_name="甲型病",
        chunks=[{"content": "甲型病（ABC）需与XYZ鉴别。家族性ABC另述。"}],
        relation_templates=[], node_classes=[])
    assert [n["name"] for n in result["nodes"] if n["label"] == "Alias"] == ["ABC"]
    edge = next(r for r in result["relationships"] if r["type"] == "RECOMMEND_CHECK")
    assert not (edge["properties"] or {}).get("recommendation_class")
    assert edge["other_claims"][0]["properties"]["recommendation_class"] == "Ⅱa"


def test_no_unverified_precision_in_synonyms():
    from app.services.dict_local_synonyms import synonym_scope_conflict
    from app.services.knowledge_center.graph_semantic_extract import _safe_name_merge
    assert synonym_scope_conflict("心脏磁共振成像", "心脏磁共振平扫")
    assert synonym_scope_conflict("常规检查", "检查")
    assert not _safe_name_merge("Check", "12导联心电图", "18导联心电图")
    assert not _safe_name_merge("Check", "经食管超声心动图", "超声心动图")
    assert _safe_name_merge("Check", "胸片检查", "胸片")


def test_differential_section_and_treatment_scope():
    from app.services.recommendation_evidence import other_disease_section
    text = "4.4.3 乙型病\n乙型病是另一种疾病。临床表现为乏力。"
    assert other_disease_section(text, text.index("临床"), "甲型病", [])
    assert not other_disease_section(text, text.index("临床"), "乙型病", [])
    assert "treatment_complication_attribution" in relation_support_flags(
        "DISEASE_HAS_COMPLICATION", "手术的主要风险是出血。", "甲病", "出血", {})
    assert "contraindication_not_explicit" in relation_support_flags(
        "DISEASE_HAS_CONTRAINDICATED_DRUG", "不建议常规应用甲药。", "甲病", "甲药", {})


def test_candidate_source_multipage_and_acronym():
    from app.services.dict_candidates import _find_source
    chunks = [dict(content="正文。\n检查提示ABC。", page_no=3, metadata={"source_page_offsets": [[0, 3], [4, 4]]})]
    assert _find_source(chunks, "ABC")[0]["page_no"] == 4
    assert _find_source(chunks, "BC") is None


def test_objective_rule_cannot_use_symptoms_alone():
    from app.services.rule_generation_service import RuleGenerationService
    edges = [dict(item_kind=kind, lab_name=name, lab_code=name, standard_id="std" if kind=="exam" else None,
                  judgment={"kind": "direction", "direction": "POS"}, edge_id=name, doc_id="doc",
                  evidence_text="原文" + name) for kind, name in
             [("exam", "检查甲"), ("symptom", "头痛"), ("symptom", "乏力")]]
    rule = RuleGenerationService._build_rule(RuleGenerationService, {"disease_code": "A", "disease_name": "甲病"},
                                             edges, [1, 2, 3], 2, "组合")
    assert rule["logic_mode"] == "all_groups"
    assert [x["group_no"] for x in rule["leaves"]] == [1, 2, 2]
    assert rule["leaves"][0]["evidence_text"] == "原文检查甲"


def test_no_grade_without_literal_marker():
    assert "grade_not_in_quote" in relation_support_flags(
        "RECOMMEND_CHECK", "推荐检查甲。", "甲病", "检查甲", {"recommendation_class": "Ⅰ"})


def test_semantic_response_preserves_outer_object_with_literal_newline():
    from app.services.knowledge_center.graph_semantic_extract import _salvage_truncated_fact_json
    raw = '{"disease_profile":{"aliases":["AB"]},"exams":[{"name":"检查甲","evidence_text":"第一行\n第二行"}]}'
    parsed = _salvage_truncated_fact_json(raw)
    assert parsed["disease_profile"]["aliases"] == ["AB"]
    assert parsed["exams"][0]["evidence_text"] == "第一行\n第二行"


def test_finding_cannot_cross_subsection():
    from app.services.differential_rule_drafter import _local_finding_quote
    anchor = "乙病主要表现为异常。"
    content = anchor + "还可表现为头痛。（2）丙病表现为乏力。"
    assert _local_finding_quote(content, anchor, "乙病", "头痛") == anchor + "还可表现为头痛。"
    assert not _local_finding_quote(content, anchor, "乙病", "乏力")


def test_long_input_is_bounded_without_losing_text():
    import unicodedata
    from app.services.knowledge_center.graph_semantic_extract import build_clinical_bundles
    content = "示例行。数据列甲，数据列乙。\n" * 500 + "尾行"
    bundles = build_clinical_bundles([{"content": content}], max_chars=1400)
    assert len(bundles) > 1
    assert all(len(b.text) <= 1400 and b.chunk_indexes == [0] for b in bundles)
    expected = unicodedata.normalize("NFKC", content)
    assert "".join(b.text.split("\n", 1)[1] for b in bundles) == expected


def test_ratio_does_not_assign_a_threshold_to_a_different_finding():
    from app.services.judgment import judge_from_quote
    result = judge_from_quote("波形出现改变、第二项R/S >1", "POS", item_name="波形异常", item_kind="exam")
    assert result == {"kind": "direction", "direction": "POS"}


def test_custom_template_keeps_only_grounded_entities_and_declared_direction():
    import asyncio
    from contextlib import nullcontext
    from app.services.knowledge_center.graph_extract import GraphExtractionMixin

    class Service(GraphExtractionMixin):
        _llm_gate = nullcontext()

        def _get_config(self, key, default):
            return default

        async def _gather_bounded(self, calls, limit):
            assert limit <= 4
            return await asyncio.gather(*calls)

        async def _llm_graph_segment(self, *args):
            return {"nodes": [dict(label="Place", name="甲区"), dict(label="Site", name="乙站"),
                              dict(label="Place", name="虚构"), dict(label="Other", name="乙站")],
                    "relationships": [dict(start=a, end=b, type="HAS_SITE", evidence="甲区设有乙站。")
                                      for a, b in [("甲区", "乙站"), ("乙站", "甲区")]]}

    result = asyncio.run(Service()._extract_template_bundles(
        [dict(content="甲区设有乙站。")], {}, [dict(classCode="Place"), dict(classCode="Site")],
        [dict(sourceClassCode="Place", relationCode="HAS_SITE", targetClassCode="Site")],
        "fake", [], None))
    assert len(result["nodes"]) == 2
    assert [r["start"] for r in result["relationships"]] == ["甲区"]
