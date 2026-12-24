"""Evidence checks use template labels and raw quotes, never model review scores."""
import pytest

from app.services.rule_evidence import rule_evidence_flag
from app.services.recommendation_evidence import relation_support_flags


def _leaf(name, text, doc="A", role="MATCH"):
    return dict(lab_name=name, source_doc_id=doc, evidence_text=text, leaf_role=role,
                judgment={"kind": "direction", "direction": "HIGH"})


def _combo(text):
    return dict(logic_mode="k_of_n", min_hit=2, leaves=[_leaf(name, text) for name in ("甲", "乙")])


def test_complete_and_requires_every_item_and_correct_direction():
    cond = _combo("判定需同时满足甲升高、乙升高。")
    assert not rule_evidence_flag(cond, "suspected")
    assert rule_evidence_flag(dict(cond, min_hit=1), "suspected") == "rule_complex_logic_review"
    assert rule_evidence_flag(dict(cond, logic_mode="all_groups"), "suspected") == "rule_complex_logic_review"
    cond["leaves"][1]["source_doc_id"] = "B"
    assert rule_evidence_flag(cond, "suspected") == "rule_mixed_documents"


@pytest.mark.parametrize("text", [
    "甲升高和乙升高均有报道。", "无需同时满足甲升高和乙升高。",
    "判定需同时满足甲升高或乙升高。", "判定需同时满足甲升高、乙升高和丙升高。",
    "判定需同时满足甲升高和乙降低。", "对象需同时符合甲升高。另一句为乙升高。",
    "仅限儿童，需同时符合甲升高和乙升高。", "判定需同时具备甲升高和甲升高。",
])
def test_do_not_infer_a_conjunction(text):
    assert rule_evidence_flag(_combo(text), "suspected") == "rule_combination_unverified"


def test_differential_suggestions_not_counted_as_decisions():
    text = "某型可出现甲升高、乙升高。"
    test = _leaf("某检查", "", "B", "SUGGEST_TEST")
    a = _leaf("甲", text, role="SUPPORT_TARGET")
    b = _leaf("乙", text, role="SUPPORT_TARGET")
    assert rule_evidence_flag({"leaves": [test]}, "differential") == "diff_no_decision"
    assert not rule_evidence_flag({"leaves": [a, b, test]}, "differential")
    b["evidence_text"] = "另有乙升高。"
    assert rule_evidence_flag({"leaves": [a, b, test]}, "differential") == "diff_separate_findings"


@pytest.mark.parametrize("relation,start,end,quote,flag", [
    ("DISEASE_HAS_INDICATED_DRUG", "病甲", "药品甲", "若使用药品甲，需监测指标。", "drug_is_precondition"),
    ("DISEASE_HAS_INDICATED_DRUG", "病甲", "药乙", "治疗期间使用药乙减少其他风险。", "drug_is_risk_prevention"),
    ("DISEASE_HAS_IMAGEOLOGY", "病甲", "征象", "术后可能导致该征象。", "image_secondary_cause"),
    ("TREATMENT_PLAN_HAS_DRUG", "甲型控制", "药甲", "采用乙型控制策略时可考虑药甲。", "plan_strategy_mismatch"),
    ("TREATMENT_PALN_HAS_OPERATION", "方案", "操作甲", "操作甲时应注意异常。", "operation_as_context"),
    ("TREATMENT_PLAN_HAS_OPERATION", "甲型药物治疗", "手术乙", "可考虑手术乙。", "operation_plan_scope"),
])
def test_relation_scope_needs_review(relation, start, end, quote, flag):
    assert flag in relation_support_flags(relation, quote, start, end, {})
    assert not relation_support_flags("CUSTOM_EDGE", quote, start, end, {})


def test_strategy_itself_is_supported():
    assert not relation_support_flags("TREATMENT_PLAN_HAS_DRUG", "采用乙型控制策略时考虑药甲。", "乙型控制", "药甲", {})


def test_differential_blank_codes_dont_overwrite_distinct_targets(tmp_path):
    from app.db.database import Database
    from app.services.rule_generation_service import RuleGenerationService

    db = Database(tmp_path / "rules.db")
    svc = RuleGenerationService(db)
    for name, code in [("对象甲", ""), ("对象乙", ""), ("", "X"), ("", "Y")]:
        draft = dict(doc_id="doc", disease_code="D", disease_name="测试", rule_category="differential",
                     rule_type="differential", target_disease_code=code, target_disease_name=name,
                     leaves=[dict(lab_code="p", lab_name="条件", leaf_role="SUPPORT_TARGET")],
                     min_hit=1, source_edge_ids=[], evidence_texts=[], llm_reason="", test_case={})
        assert svc._persist(draft) == "created"
        assert svc._persist(draft) == "skipped"
    with db.connect() as conn:
        assert conn.execute("SELECT count(*) FROM generated_rules").fetchone()[0] == 4


def test_percentile_requires_the_bound_and_operator():
    cond = _combo("需同时具备甲高于参考上限第98百分位和乙升高。")
    judgment = {"kind": "percentile", "percentile": 99}
    cond["leaves"][0]["judgment"] = judgment
    assert rule_evidence_flag(cond, "suspected") == "rule_combination_unverified"
    judgment["percentile"] = 98
    assert not rule_evidence_flag(cond, "suspected")
    for leaf in cond["leaves"]:
        leaf["evidence_text"] = "需同时具备甲不低于参考上限第98百分位和乙升高。"
    assert rule_evidence_flag(cond, "suspected") == "rule_combination_unverified"
