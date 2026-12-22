"""Generation-time guards, including failure patterns seen in guideline extractions."""
import pytest

from app.services.differential_rule_drafter import _decision_issue
from app.services.evidence_aligner import EvidenceAligner, literal_action_in
from app.services.knowledge_center.graph_semantic_extract import (
    ClinicalBundle, _clean_entity_name, _unsupported_fact, project_clinical_facts_to_graph,
)
from app.services.rule_generation_service import RuleGenerationService


def test_stemi_early_draft_requires_same_document_typical_symptom_and_anchored_exam():
    from app.services.ecg_criteria import DISEASE, early_ecg_candidates
    symptom = dict(doc_id="d", item_kind="symptom", explicit_typical=True, direction="POS",
                   lab_name="缺血性胸痛", evidence_text="STEMI典型的缺血性胸痛为胸骨后压榨性疼痛。")
    exam = dict(doc_id="d", item_kind="exam", concept_family="hyperacute_t", specificity="high",
                lab_name="超急性T波", standard_id="s", direction="POS",
                judgment={"kind": "direction", "direction": "POS"}, evidence_text="STEMI早期表现为超急性T波。")
    rule, = early_ecg_candidates(DISEASE, [symptom, exam])
    assert rule["basis"] == "inferred" and rule["min_hit"] == 2 and rule["groups"] == [1, 2]
    for change in (dict(doc_id="other"), dict(associated_only=True), dict(explicit_typical=False)):
        assert not list(early_ecg_candidates(DISEASE, [exam, {**symptom, **change}]))
    for change in (dict(standard_id=None), dict(specificity="low"), dict(direction="NEG"),
                   dict(evidence_text="STEMI早期未见超急性T波。")):
        assert not list(early_ecg_candidates(DISEASE, [symptom, {**exam, **change}]))
    assert not list(early_ecg_candidates("心肌梗死", [symptom, exam]))


def test_differential_synonym_is_local_and_individually_reviewed():
    from app.services.differential_rule_drafter import _local_symptom_exam_pair, _coherent_decisions
    vocab = {"basis": {"胸膜性胸痛": ("symptom", "s", "胸膜性胸痛", 4),
                       "pr段压低": ("exam", "e", "PR段压低", 3)}}
    text = "急性心包炎表现为发热、胸膜刺激性疼痛，部分患者可闻及心包摩擦音，心电图表现PR段压低。"
    target = "急性心包炎"
    pair = _local_symptom_exam_pair(text, target, vocab)
    assert [leaf["lab_name"] for leaf in _coherent_decisions(pair)] == ["胸膜性胸痛", "PR段压低"]
    assert pair[0]["source_phrase"] == "胸膜刺激性疼痛"
    assert all(leaf["evidence_text"] == text for leaf in pair)
    cond = {"logic_mode": "differential", "leaves": pair, "min_hit": 2}
    assert "diff_combination_review" in RuleGenerationService.own_flags(
        {"rule_category": "differential", "condition": cond})
    for bad in ("STEMI后心包炎的诊断标准与" + text, text.replace("表现PR", "未见PR"),
                text.replace("胸膜刺激性疼痛", "胸痛"), text.replace("，心电图", "。心电图")):
        assert not _local_symptom_exam_pair(bad, target, vocab)
    assert not _local_symptom_exam_pair(text, "肺栓塞", vocab)
    assert not _local_symptom_exam_pair(text, target, {})


@pytest.mark.parametrize("label,name", [
    ("Symptom", "胸部不适"), ("Symptom", "意识丧失"),
    ("Check", "动态心电图(24小时)"), ("Check", "磁共振(增强)"),
    ("ExamBasis", "心肌肥厚"), ("ExamBasis", "V2~V4导联T波深倒置"),
    ("LabBasis", "高敏肌钙蛋白"), ("LabBasis", "B型利钠肽或NT-proBNP"),
    ("LabCheck", "全外显子或全基因组测序"), ("LabCheck", "基因panel检测"),
])
def test_terms_keep_scope_and_measure(label, name):
    assert _clean_entity_name(label, name) == name


def test_duration_and_acronym():
    assert _clean_entity_name("Check", "24～48小时动态心电图监测") == "24~48小时动态心电图"
    assert _clean_entity_name("Check", "心脏磁共振成像（CMR）") == "心脏磁共振成像"


def test_rejected_claim_cannot_pollute_a_valid_node():
    quote = "检测生长激素及生长因子水平可以鉴别"
    data = {
        "symptoms": [
            dict(name="头晕", evidence_text="吸入药物后患者出现头晕", body_system="错误归属"),
            dict(name="头晕", evidence_text="患者头晕常劳累时加重"),
        ],
        "exams": [
            dict(name="心电图", evidence_text="心电图异常，应进一步行超声心动图"),
            dict(name="超声心动图", evidence_text="心电图异常，应进一步行超声心动图"),
            dict(name="生长激素及生长因子水平检测", evidence_text=quote),
            dict(name="负荷试验", evidence_text="不推荐采用负荷试验"),
        ],
        "labs": [dict(name="生长激素及生长因子水平", evidence_text=quote)],
        "lab_bases": [dict(name="基因检测", evidence_text="基因检测阳性者适用另一判定标准")],
    }
    graph = project_clinical_facts_to_graph(
        [(ClinicalBundle(1, "diagnosis", ""), data)], doc_title="", focus_disease_name="目标疾病",
        chunks=[], relation_templates=[], node_classes=[],
    )
    nodes = {n["name"]: n for n in graph["nodes"]}
    assert set(nodes) == {"目标疾病", "头晕", "超声心动图", "生长激素及生长因子水平"}
    assert not (nodes["头晕"].get("properties") or {}).get("bodySystem")
    assert nodes["生长激素及生长因子水平"]["label"] == "LabCheck"
    assert len(graph["relationships"]) == 3


def test_action_is_grounded_in_quote_and_document():
    assert _unsupported_fact("RECOMMEND_CHECK", "甲检查", "推荐甲检查", "不推荐甲检查", "推荐甲检查")
    assert _unsupported_fact("RECOMMEND_CHECK", "甲检查", "可行甲检查", "原文只说乙", "可行甲检查")
    assert _unsupported_fact("RECOMMEND_LAB_CHECK", "基因变异检测", "约60%的患者存在基因变异")
    assert not _unsupported_fact("RECOMMEND_LAB_CHECK", "基因检测", "约60%阳性，建议行基因检测")
    assert not _unsupported_fact("RECOMMEND_CHECK", "乙检查", "不推荐甲检查，建议行乙检查")
    assert _unsupported_fact("HAS_SYMPTOM", "晕厥", "常见不良反应主要包括胸痛、晕厥。")


def test_pdf_reference_line_preserves_quote_and_cannot_change_threshold():
    source = "建议行超声\n[7]\n心动图测量相关指标，阈值为30 mmHg。"
    action = source.replace("\n[7]\n", "")
    assert literal_action_in(source, action)
    match = EvidenceAligner([{"content": source}]).locate(action)
    assert match.status == "citation" and match.quote == source
    assert source[match.start:match.end] == source
    assert not literal_action_in(source, action.replace("30", "3"))
    assert not literal_action_in(source, action.replace("mmHg", "mm"))
    assert not literal_action_in("不" + source, action)
    assert not literal_action_in(source.replace("\n[7]\n", "[7]"), action)
    assert not literal_action_in("患者测量结果提示数值达到3\n[7]\n0 mmHg", "患者测量结果提示数值达到30 mmHg")


def test_subtype_ownership_and_explicit_target():
    quote = "可见预激综合征。"
    texts = ["4.4.9 糖原贮积病\n可见心肌肥厚。（1）Danon 病：" + quote]
    def issue(target):
        return _decision_issue("预激综合征", "预激综合征", quote, {}, "SUPPORT_TARGET", target, texts)
    assert issue("糖原贮积病") == "diff_other_subtype"
    assert not issue("Danon病")
    texts.append("4.4.9 糖原贮积病\n" + quote)
    assert not issue("糖原贮积病")


def rule_edges():
    return [dict(doc_id="a", edge_id=k, lab_code=k, lab_name=k, item_kind="exam",
                 standard_id=k, judgment={"kind": "direction", "direction": "POS"},
                 evidence_text="需要同时满足甲、乙、丙", strength=0.9) for k in "甲乙丙"]


def test_required_group_is_not_any_two_and_documents_stay_separate():
    service = object.__new__(RuleGenerationService)
    edges = rule_edges()
    def build(groups):
        return service._build_rule(dict(disease_code="A", disease_name="病"), edges,
                                   [1, 2, 3], 2, "甲联合乙或丙", groups)
    assert build([1, 2, 3]) is None
    assert build([1, 2, 2])["logic_mode"] == "all_groups"
    edges[-1]["doc_id"] = "other"
    assert build([1, 2, 2]) is None


def test_model_combination_quote_must_exist_in_every_source():
    import asyncio

    class Fake:
        async def chat_json(self, *args, **kwargs):
            return {"candidates": [
                dict(leaf_indexes=[1, 2], combination_quote="需要同时满足甲、乙、丙"),
                dict(leaf_indexes=[1, 3], combination_quote="需要同时满足甲、乙、丙"),
                dict(leaf_indexes=[1, 2], combination_quote="指南中未出现"),
            ]}

    service = object.__new__(RuleGenerationService)
    service.llm = Fake()
    edges = rule_edges()
    edges[-1]["evidence_text"] = "单独的引句"
    candidates = asyncio.run(service._draft_via_llm("A", "病", edges))
    assert [item["leaf_indexes"] for item in candidates] == [[1, 2]]


def test_inferred_drafts_need_independent_sources_and_mandatory_groups():
    import asyncio

    class Fake:
        async def chat_json(self, *args, **kwargs):
            valid = dict(basis="inferred", leaf_indexes=[1, 2, 3], groups=[1, 1, 2],
                         min_hit=2, reason="甲或乙须联合丙", combination_quote="")
            return {"candidates": [
                dict(valid, groups=[1, 2, 3]), dict(valid, combination_quote="虚构原文"),
                dict(valid, leaf_indexes=[1, 2, 4]), valid,
            ]}

    service = object.__new__(RuleGenerationService)
    service.llm = Fake()
    edges = rule_edges()
    edges[-1]["evidence_text"] = "单独的引句"
    accepted = asyncio.run(service._draft_via_llm("A", "病", edges))
    assert len(accepted) == 1
    assert accepted[0]["groups"] == [1, 1, 2]
    edges[-1]["evidence_text"] = ""
    assert not asyncio.run(service._draft_via_llm("A", "病", edges))


def test_recheck_legacy_threshold_and_differential_scope():
    from app.services.rule_evidence import differential_finding_issue, execution_flags, subtype_only
    quote = "部分患者可进展至HCM终末期，表现为严重左心室收缩功能障碍，主要诊断标准是LVEF≤50%"
    row = {"llm_reason": "指南原文明确给出单条件定量判定标准：" + quote}
    assert set(execution_flags(row, {"leaves": [{"evidence_text": quote}]})) == {
        "rule_non_initial", "rule_single_threshold",
    }
    assert subtype_only("压差≥30mmHg，判断为梗阻性肥厚型心肌病", "肥厚型心肌病")
    assert not subtype_only("压差≥30mmHg，判断为梗阻性肥厚型心肌病", "梗阻性肥厚型心肌病")
    for name, phrase, issue in [
        ("右心室壁肥厚", "双心室壁肥厚", "diff_location_unverified"),
        ("右心室流出道梗阻", "双心室流出道梗阻", "diff_location_unverified"),
        ("左心室增大", "可合并左心室腔内径增大", "diff_optional_finding"),
        ("心包摩擦音", "部分患者可闻及心包摩擦音", "diff_optional_finding"),
        ("肢体导联低电压", "肢体导联低电压", ""),
    ]:
        assert differential_finding_issue(dict(leaf_role="SUPPORT_TARGET", lab_name=name,
                                               source_phrase=phrase, evidence_text=phrase)) == issue
