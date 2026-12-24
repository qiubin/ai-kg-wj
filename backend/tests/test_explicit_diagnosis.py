import asyncio
from types import SimpleNamespace

from app.services.differential_rule_drafter import _explicit_pair
from app.services.explicit_diagnosis import differential_statements, statement
from app.services.knowledge_center.graph_semantic_extract import project_clinical_facts_to_graph, recover_exam_alternative
from app.services.judgment import judge_from_quote, standard_requires_context, unsafe_measure
from app.services.rule_evidence import execution_flags
from app.services.rule_generation_service import RuleGenerationService, format_condition_text
from tests.test_rule_category_and_differential import _env
from tests.test_rule_generation import _FakeLLM


def test_partial_or_needs_same_source_both_terms_and_local_alias(monkeypatch):
    from app.services.exam_basis_dict import ExamBasisDict

    quote = "如果同一导联甲征，或者前侧壁导联出现乙征，则倾向诊断ABC；"
    source = "主病（ABC）。对ABC鉴别诊断的研究发现，" + quote.replace("乙征", "乙\n征")
    terms = {"乙征": ("b", "乙征")}
    monkeypatch.setattr(ExamBasisDict, "lookup", lambda db, name: terms.get(name))
    props = {"polarity": "POS", "role": "DIAGNOSTIC", "evidence_text": quote}
    graph = {"nodes": [{"label": "Disease", "name": "主病", "properties": {"aliases": ["ABC"]}},
                       {"label": "ExamBasis", "name": "乙征"}],
             "relationships": [{"start": "主病", "type": "DISEASE_HAS_EXAM_BASIS", "end": "乙征",
                                "evidence": quote, "properties": props, "confidence": 0.85}]}

    def recover(text):
        recover_exam_alternative(graph, None, lambda: [{"content": text}])

    recover(source)
    assert len(graph["relationships"]) == 1
    terms["甲征"] = ("a", "甲征")
    for text in ("", source.replace("主病", "他病"), source.replace("或者", "伴"),
                 source.replace("同一导联", ""), source.replace("倾向诊断ABC", "倾向诊断其他病")):
        recover(text)
        assert len(graph["relationships"]) == 1
    recover(source)
    recover(source)
    _, recovered = graph["relationships"]
    assert recovered["end"] == "甲征" and recovered["evidence"] == quote
    assert graph["_entity_info_cache"]["ExamBasis\0甲征"]["evidence"] == quote
    assert standard_requires_context({"item_name": "甲征", "evidence_text": quote})
    assert not standard_requires_context({"item_name": "同一导联甲征", "evidence_text": quote})
    assert "rule_scope_incomplete" in execution_flags({}, {"leaves": [{"lab_name": "甲征", "evidence_text": quote}]})


def test_conditional_thresholds_cannot_fall_back_to_positive():
    text = "室壁厚度≥15 mm，检测阳性者室壁厚度≥13 mm。"
    assert judge_from_quote(text, "POS", item_name="室壁增厚", item_kind="exam")["kind"] == "review"
    assert unsafe_measure(text, "室壁增厚", {"kind": "direction", "direction": "POS"})
    assert unsafe_measure("静息时最大LVOTG<30mmHg，负荷试验最大LVOTG≥30mmHg", "梗阻", {})
    assert not unsafe_measure("室壁厚度≥15 mm。", "室壁增厚", {})
    assert not unsafe_measure("静息时厚度≥15 mm，直径≥13 mm。", "室壁增厚", {})


def test_recover_comparison_only_in_declared_differential_context():
    quote = "如果左心室壁增厚伴肢体导联低电压，则\n倾向诊断心脏淀粉样变[34]"
    text = "主病（ABC）。对ABC鉴别诊断的研究发现，如果甲征或乙征，则倾向诊断ABC；" + quote + "。"
    assert not list(differential_statements(text, ["他病"]))
    assert not list(differential_statements(quote, ["主病"]))
    assert not statement("如果甲征伴乙征，则倾向诊断丙病或丁病")
    assert not statement("如果甲征不伴乙征，则倾向诊断丙病")

    class Matcher:
        def match_nodes(self, probes, *args, **kwargs):
            return {n["id"]: SimpleNamespace(matched=True, exact=True, conflict=False,
                                             term_code="target", standard_term="心脏淀粉样变性")
                    for n in probes if n["name"] == "心脏淀粉样变性"}

    graph = project_clinical_facts_to_graph(
        [], doc_title="", focus_disease_name="主病", chunks=[{"content": text}],
        relation_templates=[], node_classes=[], dict_matcher=Matcher())
    edge, = graph["relationships"]
    assert edge["evidence"] == quote
    assert edge["end"] == "心脏淀粉样变性"
    vocab = {"basis": {s: ("exam", s, s, 1) for s in ("左心室壁增厚", "肢体导联低电压")}}
    assert len(_explicit_pair(quote, edge["end"], vocab)) == 2
    assert not _explicit_pair(quote, "其他病", vocab)
    vocab["basis"].pop("左心室壁增厚")
    assert not _explicit_pair(quote, edge["end"], vocab)


def test_or_review_draft_keeps_lead_qualifiers_and_is_idempotent(tmp_path):
    _, db = _env(str(tmp_path))
    service = RuleGenerationService(db, _FakeLLM(['{"candidates":[]}']))
    quote = "如果同一导联甲征，或者前侧壁导联出现乙征，则倾向诊断ABC；"
    edges = [dict(edge_id=name, doc_id="doc", standard_id=name, lab_name=name,
                  lab_code=name, disease_name="主病", disease_aliases=["ABC"], disease_code="A",
                  population_scope="adult", item_kind="exam", evidence_text=quote, strength=1,
                  judgment={"kind": "direction", "direction": "POS"}) for name in ("甲征", "乙征")]
    assert asyncio.run(service._generate(edges))["created"] == 1
    assert asyncio.run(service._generate(edges))["created"] == 0
    rule, = service.list_rules()["items"]
    cond = rule["condition"]
    assert cond["type"] == "or" and cond["min_hit"] == 1
    assert "同一导联甲征 或 前侧壁导联出现乙征" in format_condition_text(cond)
    assert "rule_scope_incomplete" in execution_flags(rule, cond)
    assert "rule_alternatives_changed" in execution_flags(rule, dict(cond, min_hit=2))
    assert not service.simulate_rule(rule["id"], rule["test_case"]["findings"])["triggered"]
    for field, value in [("doc_id", "other"), ("population_scope", "child"),
                         ("evidence_text", "如果甲征或者乙征，则倾向诊断其他病")]:
        mixed = [edges[0], dict(edges[1], **{field: value})]
        assert not list(service._explicit_alternatives({"disease_name": "主病"}, mixed, {}))
