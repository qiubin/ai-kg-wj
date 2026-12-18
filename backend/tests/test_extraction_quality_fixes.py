"""Regression tests for data extraction quality fixes (P0 + P1)."""
from __future__ import annotations

import json
import tempfile
from pathlib import Path

import pytest

from app.core.config import Settings
from app.db.database import Database
from app.services.chunk_service import ChunkService
from app.services.judgment import derived_measure, judge_from_quote
from app.services.knowledge_center.graph_basis import GraphBasisMixin
from app.services.knowledge_center.graph_semantic_extract import (
    ClinicalBundle,
    _clean_entity_name,
    _split_compound_names,
    project_clinical_facts_to_graph,
)
from app.services.knowledge_center_service import KnowledgeCenterService


def _make_service(tmp: str) -> tuple[Database, KnowledgeCenterService]:
    settings = Settings(
        data_dir=Path(tmp),
        upload_dir=Path(tmp) / "uploads",
        parsed_dir=Path(tmp) / "parsed",
        sqlite_path=Path(tmp) / "sqlite" / "test.db",
    )
    db = Database(settings.sqlite_path)
    return db, KnowledgeCenterService(db, settings)


def test_differential_synonym_grounding_and_compound_split():
    """Synonym-normalized targets (e.g. 法布雷病->法布里病, 冠心病->冠状动脉粥样硬化性心脏病) must survive in_source."""
    bundle_text = (
        "【章节：4.4 鉴别诊断 > 4.4.8 法布雷病】\n"
        "法布雷病是一种X连锁遗传的溶酶体贮积病，α-半乳糖苷酶A活性降低。\n"
        "【章节：4.4 鉴别诊断 > 4.4.3 冠心病】\n"
        "冠心病患者冠状动脉造影可见明显狭窄。\n"
        "【章节：4.4 鉴别诊断 > 4.4.10 线粒体疾病】\n"
        "线粒体疾病常伴多系统病变及乳酸升高。\n"
        "【章节：4.4 鉴别诊断】\n"
        "糖原贮积病或法布雷病均可表现为左心室肥厚，基因检测可鉴别。\n"
        "Noonan综合征常伴特殊面容及身材矮小。\n"
        "生理性心肌肥厚(如运动员)停训后室壁厚度可回缩。\n"
    )
    bundle = ClinicalBundle(1, "differential", "4.4 鉴别诊断", text=bundle_text)
    data = {
        "differentials": [
            {
                "target_disease": "法布雷病",
                "diff_points": "α-半乳糖苷酶A活性降低",
                "evidence_text": "法布雷病是一种X连锁遗传的溶酶体贮积病，α-半乳糖苷酶A活性降低。",
            },
            {
                "target_disease": "冠心病",
                "diff_points": "冠状动脉造影可见明显狭窄",
                "evidence_text": "冠心病患者冠状动脉造影可见明显狭窄。",
            },
            {
                "target_disease": "线粒体疾病",
                "diff_points": "常伴多系统病变及乳酸升高",
                "evidence_text": "线粒体疾病常伴多系统病变及乳酸升高。",
            },
            {
                "target_disease": "糖原贮积病或法布雷病",
                "key_tests": "基因检测",
                "evidence_text": "糖原贮积病或法布雷病均可表现为左心室肥厚，基因检测可鉴别。",
            },
            {
                "target_disease": "Noonan综合征",
                "diff_points": "常伴特殊面容及身材矮小",
                "evidence_text": "Noonan综合征常伴特殊面容及身材矮小。",
            },
            {
                "target_disease": "生理性心肌肥厚(如运动员)",
                "diff_points": "停训后室壁厚度可回缩",
                "evidence_text": "生理性心肌肥厚(如运动员)停训后室壁厚度可回缩。",
            },
        ]
    }
    graph = project_clinical_facts_to_graph(
        [(bundle, data)],
        doc_title="中国成人肥厚型心肌病诊断与治疗指南2023",
        focus_disease_name="肥厚型心肌病",
        chunks=[{"content": bundle_text, "section_title": "4.4 鉴别诊断"}],
        relation_templates=[],
        node_classes=[],
    )
    diff_targets = {
        r["end"] for r in graph["relationships"] if r["type"] == "DISEASE_HAS_DIFFERENTIAL"
    }
    assert {
        "法布里病",
        "冠状动脉粥样硬化性心脏病",
        "线粒体脑肌病",
        "糖原贮积病",
        "努南综合征",
        "运动员心脏综合征",
    }.issubset(diff_targets)


def test_normalize_basis_labels_preserves_lab_checks_imageology_and_bp_exam_basis():
    """RECOMMEND_LAB_CHECK endpoints, Imageology thresholds, and 异常血压反应 must not be hijacked into LabBasis."""
    data = {
        "nodes": [
            {"label": "Disease", "name": "肥厚型心肌病"},
            {"label": "LabCheck", "name": "N端-B型钠尿肽前体(NT-ProBNP)测定"},
            {"label": "LabCheck", "name": "血清肌酸激酶"},
            {"label": "LabCheck", "name": "肌钙蛋白检测"},
            {"label": "ExamBasis", "name": "异常血压反应"},
            {"label": "Imageology", "name": "静息状态时最大LVOTG≥30mmHg"},
            {"label": "Check", "name": "胸导联ST段抬高"},
        ],
        "relationships": [
            {"start": "肥厚型心肌病", "type": "RECOMMEND_LAB_CHECK", "end": "N端-B型钠尿肽前体(NT-ProBNP)测定"},
            {"start": "肥厚型心肌病", "type": "RECOMMEND_LAB_CHECK", "end": "血清肌酸激酶"},
            {"start": "肥厚型心肌病", "type": "RECOMMEND_LAB_CHECK", "end": "肌钙蛋白检测"},
            {"start": "肥厚型心肌病", "type": "DISEASE_HAS_EXAM_BASIS", "end": "异常血压反应"},
            {"start": "肥厚型心肌病", "type": "DISEASE_HAS_IMAGEOLOGY", "end": "静息状态时最大LVOTG≥30mmHg"},
        ],
    }
    changed = GraphBasisMixin()._normalize_basis_labels(data)
    by_name = {n["name"]: n["label"] for n in data["nodes"]}
    assert changed == 1
    assert by_name["N端-B型钠尿肽前体(NT-ProBNP)测定"] == "LabCheck"
    assert by_name["血清肌酸激酶"] == "LabCheck"
    assert by_name["肌钙蛋白检测"] == "LabCheck"
    assert by_name["异常血压反应"] == "ExamBasis"
    assert by_name["静息状态时最大LVOTG≥30mmHg"] == "Imageology"
    assert by_name["胸导联ST段抬高"] == "ExamBasis"


def test_cross_role_disambiguation_preserves_operation_and_lab_check():
    """Same-name TREATMENT_PALN vs Operation and LabCheck vs LabBasis must both survive with valid edges."""
    ev_op = "对药物难治性梗阻性HCM患者推荐行室间隔心肌切除术，常见术后并发症为完全性房室阻滞。"
    ev_lab = "建议所有HCM患者检测肌钙蛋白，超半数HCM患者存在肌钙蛋白升高。"
    bundle = ClinicalBundle(1, "general", "治疗与诊断", text=ev_op + "\n" + ev_lab)
    data = {
        "treatment_plans": [{"name": "室间隔心肌切除术", "applicable_subtype": "梗阻性HCM", "evidence_text": ev_op}],
        "procedures_and_treatments": [{
            "name": "室间隔心肌切除术",
            "kind": "Operation",
            "polarity": "INDICATED",
            "plan_name": "室间隔心肌切除术",
            "post_complications": ["完全性房室阻滞"],
            "evidence_text": ev_op,
        }],
        "labs": [{"name": "肌钙蛋白", "action_quote": "建议所有HCM患者检测肌钙蛋白", "evidence_text": ev_lab}],
        "lab_bases": [{"name": "肌钙蛋白", "direction": "HIGH", "role": "SUPPORT", "evidence_text": ev_lab}],
    }
    graph = project_clinical_facts_to_graph(
        [(bundle, data)],
        doc_title="成人指南2023",
        focus_disease_name="肥厚型心肌病",
        chunks=[{"content": bundle.text, "section_title": "治疗与诊断"}],
        relation_templates=[],
        node_classes=[],
    )
    node_pairs = {(n["label"], n["name"]) for n in graph["nodes"]}
    rel_triples = {(r["start"], r["type"], r["end"]) for r in graph["relationships"]}

    assert ("Operation", "室间隔心肌切除术") in node_pairs
    assert ("TREATMENT_PALN", "室间隔心肌切除术方案") in node_pairs
    assert ("肥厚型心肌病", "RECOMMEND_OPERATION", "室间隔心肌切除术") in rel_triples
    assert ("室间隔心肌切除术方案", "TREATMENT_PALN_HAS_OPERATION", "室间隔心肌切除术") in rel_triples
    assert ("室间隔心肌切除术", "OPERATION_POST_COMPLICATION", "完全性房室阻滞") in rel_triples

    assert ("LabBasis", "肌钙蛋白") in node_pairs
    assert ("LabCheck", "肌钙蛋白检测") in node_pairs
    assert ("肥厚型心肌病", "DISEASE_HAS_LAB_BASIS", "肌钙蛋白") in rel_triples
    assert ("肥厚型心肌病", "RECOMMEND_LAB_CHECK", "肌钙蛋白检测") in rel_triples


def test_compound_splitting_and_noise_guards():
    assert _split_compound_names("LabCheck", "血常规、血生化指标、铁代谢指标") == ["血常规", "血生化指标", "铁代谢指标"]
    assert _split_compound_names("LabCheck", "B型利钠肽或NT-proBNP") == ["B型利钠肽", "NT-proBNP"]
    assert _split_compound_names("LabCheck", "全外显子或全基因组测序") == ["全外显子或全基因组测序"]
    assert _split_compound_names("LabCheck", "轻链测定(包括轻链KAPPA、LAMBDA)") == ["轻链测定(包括轻链KAPPA、LAMBDA)"]
    assert _split_compound_names("Drug", "ACEI/ARB") == ["ACEI", "ARB"]
    assert _split_compound_names("Check", "冠状动脉计算机断层血管成像/冠状动脉造影") == ["冠状动脉计算机断层血管成像", "冠状动脉造影"]
    assert _split_compound_names("Check", "平板运动试验或踏车试验") == ["平板运动试验", "踏车试验"]
    assert _split_compound_names("Check", "激发/负荷超声心动图") == ["激发/负荷超声心动图"]
    assert _clean_entity_name("PopulationStratum", "HCM妊娠女性") == "妊娠女性"
    assert _clean_entity_name("PopulationStratum", "流出道梗阻HCM") == "梗阻性HCM"

    text = (
        "推荐所有疑诊HCM患者行血常规、血生化指标、铁代谢指标及B型利钠肽或NT-proBNP检测。\n"
        "检测生长激素及生长因子水平有助于鉴别。\n"
        "当心内膜边界显示不清时可采用声学增强剂。\n"
        "合并特殊并发症的患者，还应考虑检测可能独立于HCM而单独导致这些并发症的遗传学病因检测。\n"
    )
    bundle = ClinicalBundle(1, "diagnosis", "诊断", text=text)
    data = {
        "exams": [
            {"name": "声学增强剂", "action_quote": "采用声学增强剂", "evidence_text": "当心内膜边界显示不清时可采用声学增强剂。"},
            {"name": "生长激素及生长因子水平检测", "action_quote": "检测生长激素及生长因子水平", "evidence_text": "检测生长激素及生长因子水平有助于鉴别。"},
        ],
        "labs": [
            {"name": "血常规、血生化指标、铁代谢指标", "action_quote": "行血常规、血生化指标、铁代谢指标", "evidence_text": "推荐所有疑诊HCM患者行血常规、血生化指标、铁代谢指标及B型利钠肽或NT-proBNP检测。"},
            {"name": "B型利钠肽或NT-proBNP", "action_quote": "B型利钠肽或NT-proBNP检测", "evidence_text": "推荐所有疑诊HCM患者行血常规、血生化指标、铁代谢指标及B型利钠肽或NT-proBNP检测。"},
            {"name": "可能独立于HCM而单独导致这些并发症的遗传学病因检测", "action_quote": "检测可能独立于HCM而单独导致这些并发症的遗传学病因检测", "evidence_text": "合并特殊并发症的患者，还应考虑检测可能独立于HCM而单独导致这些并发症的遗传学病因检测。"},
        ],
    }
    graph = project_clinical_facts_to_graph(
        [(bundle, data)],
        doc_title="成人指南2023",
        focus_disease_name="肥厚型心肌病",
        chunks=[{"content": text, "section_title": "诊断"}],
        relation_templates=[],
        node_classes=[],
    )
    nodes_by_lbl = {(n["label"], n["name"]) for n in graph["nodes"]}
    assert ("Check", "声学增强剂") not in nodes_by_lbl
    assert ("LabCheck", "可能独立于HCM而单独导致这些并发症的遗传学病因检测") not in nodes_by_lbl
    assert ("LabCheck", "生长激素及生长因子水平检测") in nodes_by_lbl
    assert ("LabCheck", "血常规") in nodes_by_lbl
    assert ("LabCheck", "血生化检查") in nodes_by_lbl
    assert ("LabCheck", "铁代谢") in nodes_by_lbl
    assert ("LabCheck", "B型钠尿肽(BNP)测定") in nodes_by_lbl
    assert ("LabCheck", "N端-B型钠尿肽前体") in nodes_by_lbl


def test_persist_keeps_imageology_thresholds_and_pending_basis_nodes():
    """Imageology quantitative thresholds survive _looks_like_measurement; pending basis nodes are not purged."""
    with tempfile.TemporaryDirectory() as tmp:
        db, svc = _make_service(tmp)
        now = "2026-12-17T00:00:00Z"
        doc_text = (
            "静息状态时最大LVOTG≥30mmHg,判断为梗阻性肥厚型心肌病。\n"
            "HCM患者心电图出现左心室高电压，这可为与其他疾病的鉴别诊断提供依据。\n"
            "HCM终末期表现为LVEF≤50%,伴或者不伴左心室扩大。\n"
            "肾功能异常时血肌酐水平>265 μmol/L。\n"
        )
        with db.connect() as conn:
            conn.execute(
                "INSERT INTO documents(id, filename, title, mime_type, status, file_path, created_at, updated_at) "
                "VALUES ('doc_hcm', 'hcm.pdf', 'HCM指南', 'application/pdf', 'parsed', 'hcm.pdf', ?, ?)",
                (now, now),
            )
            conn.execute(
                "INSERT INTO chunks(id, doc_id, doc_title, content, page_no, section_title, chunk_index, metadata_json, created_at) "
                "VALUES ('c1', 'doc_hcm', 'HCM指南', ?, 1, '诊断', 0, '{}', ?)",
                (doc_text, now),
            )
        parsed = {
            "_document_text": doc_text,
            "nodes": [
                {"label": "Disease", "name": "肥厚型心肌病", "properties": {"aliases": ["HCM"]}},
                {"label": "Imageology", "name": "静息状态时最大LVOTG≥30mmHg", "properties": {"description": "梗阻性HCM"}},
                {"label": "ExamBasis", "name": "左心室高电压", "properties": {"polarity": "POS"}},
                {"label": "ExamBasis", "name": "左心室射血分数降低", "properties": {"polarity": "POS"}},
                {"label": "LabBasis", "name": "血肌酐水平>265 μmol/L", "properties": {"direction": "HIGH"}},
            ],
            "relationships": [
                {
                    "start": "肥厚型心肌病",
                    "type": "DISEASE_HAS_IMAGEOLOGY",
                    "end": "静息状态时最大LVOTG≥30mmHg",
                    "evidence": "静息状态时最大LVOTG≥30mmHg,判断为梗阻性肥厚型心肌病。",
                },
                {
                    "start": "肥厚型心肌病",
                    "type": "DISEASE_HAS_EXAM_BASIS",
                    "end": "左心室高电压",
                    "evidence": "HCM患者心电图出现左心室高电压，这可为与其他疾病的鉴别诊断提供依据。",
                    "properties": {"polarity": "POS", "role": "DIAGNOSTIC"},
                },
                {
                    "start": "肥厚型心肌病",
                    "type": "DISEASE_HAS_EXAM_BASIS",
                    "end": "左心室射血分数降低",
                    "evidence": "HCM终末期表现为LVEF≤50%,伴或者不伴左心室扩大。",
                    "properties": {"polarity": "POS", "role": "DIAGNOSTIC"},
                },
                {
                    "start": "肥厚型心肌病",
                    "type": "DISEASE_HAS_LAB_BASIS",
                    "end": "血肌酐水平>265 μmol/L",
                    "evidence": "肾功能异常时血肌酐水平>265 μmol/L。",
                    "properties": {"direction": "HIGH"},
                },
            ],
        }
        node_classes = [
            {"classCode": "Disease"},
            {"classCode": "Imageology"},
            {"classCode": "ExamBasis"},
            {"classCode": "LabBasis"},
        ]
        rel_templates = [
            {"relationCode": "DISEASE_HAS_IMAGEOLOGY", "sourceClassCode": "Disease", "targetClassCode": "Imageology"},
            {"relationCode": "DISEASE_HAS_EXAM_BASIS", "sourceClassCode": "Disease", "targetClassCode": "ExamBasis"},
            {"relationCode": "DISEASE_HAS_LAB_BASIS", "sourceClassCode": "Disease", "targetClassCode": "LabBasis"},
        ]
        nodes, rels = svc._persist_graph("doc_hcm", parsed, node_classes=node_classes, relation_templates=rel_templates)
        by_node = {n["name"]: n["status"] for n in nodes}
        by_rel = {r["end_node_name"]: (r["status"], r["quality_flags"]) for r in rels}

        assert by_node["静息状态时最大LVOTG≥30mmHg"] == "active"
        assert by_node["血肌酐水平>265 μmol/L"] == "rejected"
        # "鉴别诊断" puts 左心室高电压 into pending, and it must remain pending for review rather than being purged
        assert by_rel["左心室高电压"][0] == "pending"
        assert "basis_negation_context" in by_rel["左心室高电压"][1]
        assert by_node["左心室高电压"] == "pending"
        # "伴或者不伴" must NOT trigger basis_negation_context
        assert "basis_negation_context" not in by_rel["左心室射血分数降低"][1]


def test_chinese_ratio_comparator_is_detected_as_derived_measure():
    quote = "高血压导致的心肌肥厚,一般室壁厚度≤15 mm,室间隔与左心室游离壁的厚度比多小于1.3。"
    assert derived_measure(quote, "室间隔与左心室游离壁厚度比") == "ratio"
    j = judge_from_quote(quote, "POS", item_name="室间隔与左心室游离壁厚度比", item_kind="exam")
    assert j == {"kind": "review", "derived_measure": "ratio"}


def test_derived_measure_does_not_falsely_block_unrelated_clause_findings():
    # SAM征 appears in its own clause after ';', unrelated to the 1.5:1 ratio earlier in the sentence.
    child_quote = (
        "超声心动图的主要表现为左室壁(任何节段或多个节段)、室间隔异常增厚、室间隔运动幅度明显降低、"
        "室间隔厚度/左室后壁厚度≥1.5∶1,左心室收缩末内径变小;二尖瓣前叶收缩期前向运动(SAM征)阳性。"
    )
    assert derived_measure(child_quote, "SAM征") == ""
    assert judge_from_quote(child_quote, "POS", item_name="SAM征", item_kind="exam") == {
        "kind": "direction",
        "direction": "POS",
    }
    # The ratio itself (室间隔肥厚) is still caught.
    assert derived_measure(child_quote, "室间隔肥厚") == "ratio"
    # Restrictive HCM sentence: 双心房明显扩大 / 心室腔缩小或正常 are separate clauses from E/A比值≥2.
    restrictive = (
        "临床上有部分HCM患者呈限制型表现,超声心动图诊断标准为:"
        "(1)双心房明显扩大,超声多普勒提示E/A比值≥2和减速时间≤150 ms;(2)无或轻度左心室肥厚;(3)心室腔缩小或正常。"
    )
    assert derived_measure(restrictive, "双心房明显扩大") == ""
    assert derived_measure(restrictive, "心室腔缩小或正常") == ""


def test_prose_reconciliation_ignores_citation_spacing_and_punct_width_without_weakening_safety():
    def block(bid: str, text: str, native: bool = False):
        return {
            "id": bid,
            "type": "text",
            "page_no": 1,
            "text": text,
            "metadata": {"native_prose": native, "bbox": [30, 40, 410, 68]},
        }

    # Punctuation width + spaced/repositioned bibliography bracket [16-17] should NOT isolate duplicate text
    original = "HCM 负荷超声心动图各试验方法整体安全性均较高 , 严重心律失常十分罕见 [ 16 -1 7 ] 。"
    rebuilt = "HCM负荷超声心动图各试验方法整体安全性均较高，严重心律失常十分罕见[16-17]。"
    doc = {
        "quality": {"source_page_count": 1, "coverage_ratio": 1},
        "blocks": [block("b1", original, False)],
        "source_pdf": {"sha256": "abc", "pages": [{"page_no": 1, "reading_blocks": [block("n1", rebuilt, True)]}]},
    }
    chunks = ChunkService(Settings()).build_chunks(doc, "sample")
    assert len(chunks) == 1
    assert chunks[0].metadata.get("extraction_eligible", True) is True
    assert not chunks[0].metadata.get("review_region")
