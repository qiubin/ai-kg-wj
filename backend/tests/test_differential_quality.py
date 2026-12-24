"""Differential proposals must preserve the cited comparison and its scope."""
import asyncio
import json

import pytest

from app.services.differential_rule_drafter import _build_leaf_judgment, _coherent_decisions
from app.services.knowledge_center.graph_semantic_extract import ClinicalBundle, project_clinical_facts_to_graph
from app.services.rule_evidence import execution_flags
from app.services.rule_generation_service import RuleGenerationService
from tests.test_rule_category_and_differential import _env, _seed_diff_edge
from tests.test_rule_generation import _FakeLLM


def _support(name, quote):
    return dict(lab_name=name, lab_code=name, item_kind="exam", edge_id="edge",
                evidence_text=quote, leaf_role="SUPPORT_TARGET",
                judgment=dict(kind="direction", direction="POS"))


def _flags(*leaves):
    return execution_flags({}, dict(logic_mode="differential", leaves=leaves))


def test_only_one_comparison_and_no_counting_the_same_finding_twice():
    quote = "可见甲征，此外乙征及丙征对该病诊断有提示作用。"
    a, b, c = [_support(term, quote) for term in ("甲征", "乙征", "丙征")]
    assert _coherent_decisions([a, b, c]) == [b, c]
    assert "diff_separate_findings" in _flags(a, b)
    assert not _flags(b, c)
    assert "diff_scope_mismatch" in _flags(_support("甲征", "甲征或乙征"), _support("乙征", "甲征或乙征"))
    assert "diff_duplicate_concept" in _flags(
        _support("心电图低电压", "心电图低电压"), _support("肢体导联低电压", "肢体导联低电压"))


def test_rule_threshold_owned_by_source_and_not_adjacent_test():
    source = "aVL 导联 R 波电压≥1.1 mV 及下壁导联 ST 段压低对该病诊断有提示作用。"
    wrong = dict(operator="<", value=1.1, unit="V")
    expected = dict(kind="absolute", operator=">=", value=1.1, unit="mV")
    a, b = [_support(term, source) for term in ("aVL导联R波电压", "下壁导联ST段压低")]
    assert _build_leaf_judgment(source, a["lab_name"], "exam", "POS", raw_entry=wrong) == expected
    assert _build_leaf_judgment(source, b["lab_name"], "exam", "POS", raw_entry=wrong)["kind"] == "direction"
    assert not _flags(dict(a, judgment=expected), b)
    for bad in (dict(expected, operator="<"), dict(expected, unit="V"), a["judgment"]):
        assert "diff_threshold_mismatch" in _flags(dict(a, judgment=bad), b)


def test_graph_only_accepts_cited_phrases_from_this_bundle():
    quote = "乙病可见甲征及乙征。"
    facts = {"differentials": [
        dict(target_disease="乙病", evidence_text=quote, diff_points="甲征及乙征；另有丙征"),
        dict(target_disease="丙病", evidence_text="丙病可见丙征。", diff_points="丙征"),
        dict(target_disease="丁病", evidence_text=quote, diff_points="甲征及乙征"),
    ]}
    graph = project_clinical_facts_to_graph(
        [(ClinicalBundle(1, "differential", "", text=quote), facts)],
        doc_title="", focus_disease_name="主病", chunks=[], relation_templates=[], node_classes=[])
    assert [r["properties"]["diff_points"] for r in graph["relationships"]] == ["甲征及乙征"]
    assert not {"丙病", "丁病"}.intersection(n["name"] for n in graph["nodes"])


@pytest.mark.parametrize("items", [[], ["甲征"], ["甲征", "未见于原文"]])
def test_abstention_and_rejected_items_do_not_trigger_keyword_fallback(tmp_path, items):
    _, db = _env(str(tmp_path))
    _seed_diff_edge(db, rel_id="edge", src_code="A", src_name="主病", tgt_code="B", tgt_name="乙病",
                    diff_points="甲征、乙征", evidence_text="乙病可见甲征及乙征。")
    def response(names):
        return json.dumps({"items": [dict(item_name=n, item_kind="exam", source_phrase=n) for n in names]})
    svc = RuleGenerationService(db, _FakeLLM([response(["甲征", "乙征"]), "{}", response(items)]))
    def run():
        return asyncio.run(svc.generate_all(disease_code="A", rule_category="differential"))
    assert run()["created"] == 1
    rule = svc.list_rules()["items"][0]
    assert rule["min_hit"] == 2
    assert run()["staled"] == 0  # malformed model response preserves the previous draft
    assert svc.list_rules()["items"][0]["status"] == "pending"
    assert run()["staled"] == 1
    current = svc.list_rules()["items"][0]
    assert current["id"] == rule["id"]
    assert "diff_not_reproduced" in current["quality_flags"]
    assert not svc.approve_rule(rule["id"])["ok"]


def test_workup_is_not_support_and_one_of_three_cannot_decide():
    leaves = [_support(n, "乙病可见甲征、乙征及丙征。") for n in ("甲征", "乙征", "丙征")]
    leaves.append(dict(_support("检查", ""), leaf_role="SUGGEST_TEST"))
    for count in range(4):
        result = RuleGenerationService._simulate_differential(
            {}, dict(min_hit=1), leaves,
            lambda _, i: dict(available=i < count or i == 3, dir="POS"))
        assert result["hit_leaves"] == count
        assert result["triggered"] == (count == 3)


def test_differential_uses_source_document_population(tmp_path):
    _, db = _env(str(tmp_path))
    _seed_diff_edge(db, rel_id="edge", src_code="A", src_name="主病", tgt_code="B", tgt_name="乙病",
                    diff_points="甲征、乙征", evidence_text="乙病可见甲征及乙征。")
    with db.connect() as conn:
        conn.execute("INSERT INTO documents(id,filename,title,status,file_path,created_at,updated_at) "
                     "VALUES ('doc1','doc1.pdf','成人主病诊断指南','parsed','',CURRENT_TIMESTAMP,CURRENT_TIMESTAMP)")
    response = json.dumps({"items": [dict(item_name=n, item_kind="exam", source_phrase=n)
                                     for n in ("甲征", "乙征")]})
    svc = RuleGenerationService(db, _FakeLLM([response]))
    asyncio.run(svc.generate_all(disease_code="A", rule_category="differential"))
    rule, = svc.list_rules()["items"]
    assert rule["population_scope"] == rule["condition"]["population_scope"] == "adult"
    assert all(leaf["population_scope"] == "adult" for leaf in rule["condition"]["leaves"])
