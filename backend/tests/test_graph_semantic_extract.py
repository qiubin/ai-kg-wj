import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.core.config import Settings
from app.db.database import Database, utc_now
from app.services.dict_matcher import DictMatcher, invalidate_dict_matcher
from app.services.knowledge_center.graph_semantic_extract import (
    ClinicalBundle,
    build_clinical_bundles,
    project_clinical_facts_to_graph,
)
from app.services.knowledge_center_service import KnowledgeCenterService


LEXICON_DDL = """
CREATE TABLE IF NOT EXISTS nlp_lexicon_terms (
    id TEXT PRIMARY KEY,
    code TEXT,
    term TEXT,
    synonyms_json TEXT,
    category TEXT,
    icd_category TEXT,
    is_core INTEGER DEFAULT 0,
    extra_json TEXT,
    created_at TEXT,
    updated_at TEXT,
    business_id TEXT,
    metadata_json TEXT
);
CREATE TABLE IF NOT EXISTS dict_synonyms (
    id TEXT PRIMARY KEY,
    category TEXT,
    target_code TEXT,
    target_term TEXT,
    synonym TEXT,
    norm_synonym TEXT,
    source TEXT,
    enabled INTEGER DEFAULT 1,
    created_at TEXT,
    updated_at TEXT
);
CREATE TABLE IF NOT EXISTS dict_bindings (
    class_code TEXT PRIMARY KEY,
    category TEXT,
    dict_code TEXT,
    dict_table TEXT,
    dict_name TEXT,
    dict_seq INTEGER,
    source TEXT,
    enabled INTEGER DEFAULT 1,
    created_at TEXT,
    updated_at TEXT
);
"""


def _make_settings(tmp_dir: Path) -> Settings:
    return Settings(
        data_dir=tmp_dir,
        sqlite_path=tmp_dir / "semantic_test.db",
        chroma_dir=tmp_dir / "chroma",
        upload_dir=tmp_dir / "uploads",
        parsed_dir=tmp_dir / "parsed",
    )


class SemanticFactExtractionTest(unittest.TestCase):
    def test_build_clinical_bundles_preserves_breadcrumbs_and_isolates_differential(self):
        chunks = [
            {"section_title": "4.1 临床表现", "content": "劳力性呼吸困难和胸痛常见。"},
            {"section_title": "4.4 鉴别诊断", "content": "需与以下左室肥厚疾病鉴别。"},
            {"section_title": "4.4.6 药物因素", "content": "长期使用羟氯喹、他克莫司可引起肥厚。"},
            {"section_title": "4.4.7 淀粉样变", "content": "淀粉样变可有尿蛋白。"},
            {"section_title": "6 治疗", "content": "HCM治疗旨在缓解症状预防猝死。"},
            {"section_title": "6.2 梗阻性HCM治疗", "content": "缓解流出道梗阻。"},
            {"section_title": "6.2.1.1 常规药物治疗", "content": "一线推荐非血管扩张性β受体阻滞剂。"},
        ]
        bundles = build_clinical_bundles(chunks, max_chars=3800)
        roles = [b.role for b in bundles]
        self.assertEqual(roles, ["diagnosis", "differential", "treatment"])
        self.assertEqual(bundles[1].chunk_indexes, [1, 2, 3])
        # 面包屑保留父章节，使 6.2.1.1 明确处于「6 治疗 > 6.2 梗阻性HCM治疗」之下
        self.assertIn("6 治疗 > 6.2 梗阻性HCM治疗 > 6.2.1.1 常规药物治疗", bundles[2].text)

    def test_project_clinical_facts_high_precision_and_single_landing(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = Database(Path(tmp) / "dict.db")
            with db.connect() as conn:
                conn.executescript(LEXICON_DDL)
                conn.execute(
                    "INSERT INTO nlp_lexicon_terms(id, code, term, synonyms_json, category, created_at, updated_at) VALUES "
                    "('d1', 'I42.200', '肥厚型心肌病', '[\"HCM\"]', 'disease', 'now', 'now'),"
                    "('dr1', 'D100001', '盐酸普萘洛尔', '[\"普萘洛尔\"]', 'drug', 'now', 'now'),"
                    "('dr2', 'D100002', '地高辛片', '[\"地高辛\"]', 'drug', 'now', 'now')"
                )
            matcher = DictMatcher(db)
            b_diag = ClinicalBundle(1, "diagnosis", "4 诊断", [0], "正文")
            b_treat = ClinicalBundle(2, "treatment", "6.2 梗阻性HCM治疗", [1], "正文")
            bundle_outputs = [
                (
                    b_diag,
                    {
                        "disease_profile": {"aliases": ["HCM", "梗阻性HCM"], "diagnostic_criteria": "左室壁厚度≥15mm", "specialty": "心内科"},
                        "symptoms": [
                            {"name": "劳力性呼吸困难", "body_system": "心血管系统", "is_danger_signal": False, "evidence_text": "劳力性呼吸困难是最常见症状"},
                            {"name": "晕厥", "body_system": "心血管系统", "is_danger_signal": True, "evidence_text": "不明原因晕厥是SCD重要危险因素"},
                            # 伪症状应被硬净闸剔除
                            {"name": "SCD", "evidence_text": "SCD"},
                            {"name": "房颤", "evidence_text": "房颤"},
                            {"name": "不适", "evidence_text": "不适"},
                        ],
                        "complications": [
                            {"name": "心衰", "typical_manifestation": "进展至终末期", "evidence_text": "HCM可并发心力衰竭"},
                            {"name": "肥胖", "evidence_text": "合并肥胖"},  # 独立合并症应剔除
                            {"name": "胸痛", "evidence_text": "胸痛"},       # 纯症状应剔除
                        ],
                        "exams": [
                            {"name": "CMR", "exam_class": "影像学", "indication": "评估LGE与室壁厚度", "recommendation_class": "Ⅰ", "evidence_level": "B", "evidence_text": "推荐行CMR评估"},
                            {"name": "心脏磁共振成像检查", "exam_class": "影像学", "indication": "明确诊断", "evidence_text": "心脏磁共振成像检查"},
                            {"name": "体重指数", "evidence_text": "体重指数"},  # 边缘词应剔除
                        ],
                        "labs": [
                            {"name": "基因检测", "lab_class": "遗传学检测", "clinical_meaning": "筛查致病突变", "evidence_text": "推荐基因检测"},
                            {"name": "脱氧核糖核酸（DNA）", "evidence_text": "DNA样本"},  # 应剔除
                        ],
                        "exam_bases": [
                            {"name": "室间隔肥厚", "polarity": "POS", "role": "DIAGNOSTIC", "strength": 0.95, "quant_imageology": "左心室舒张末室壁厚度≥15mm", "evidence_text": "室壁厚度≥15mm可诊断HCM"},
                        ],
                        "lab_bases": [
                            {"name": "肌钙蛋白", "direction": "HIGH", "role": "SUPPORT", "strength": 0.7, "evidence_text": "超半数HCM患者肌钙蛋白升高"},
                            # LVEF 不是血液检验，应自动纠偏到 ExamBasis
                            {"name": "LVEF", "direction": "LOW", "role": "MONITOR", "evidence_text": "终末期LVEF≤50%"},
                        ],
                    },
                ),
                (
                    b_treat,
                    {
                        "treatment_plans": [
                            {"name": "梗阻性HCM药物治疗", "applicable_subtype": "梗阻性HCM", "treatment_principle": "缓解流出道梗阻", "evidence_text": "梗阻性HCM首选药物治疗"},
                        ],
                        "drug_decisions": [
                            {
                                "drug_name": "普萘洛尔",
                                "polarity": "INDICATED",
                                "recommendation_class": "Ⅰ",
                                "evidence_level": "B",
                                "applicable_condition": "有症状梗阻性HCM一线治疗",
                                "population_stratum": "梗阻性HCM",
                                "dosage": {"summary": "起始10mg/次，3~4次/d，最大200mg/d", "single_dose_min": "10mg", "single_dose_max": "200mg", "dose_unit": "mg", "freq_code": "3~4次/d", "route": "口服"},
                                "plan_name": "梗阻性HCM药物治疗",
                                "evidence_text": "普萘洛尔起始10mg/次，3~4次/d，最大可达每日200mg",
                            },
                            {
                                "drug_name": "地高辛",
                                "polarity": "CONTRAINDICATED",
                                "recommendation_class": "Ⅲ",
                                "evidence_level": "C",
                                "applicable_condition": "梗阻性HCM禁用（加重流出道梗阻）",
                                "population_stratum": "梗阻性HCM",
                                "dosage": None,
                                "plan_name": "梗阻性HCM药物治疗",
                                "evidence_text": "梗阻性HCM避免使用地高辛",
                            },
                            {
                                "drug_name": "地高辛",
                                "polarity": "INDICATED",
                                "recommendation_class": "Ⅱa",
                                "evidence_level": "C",
                                "applicable_condition": "无左心室流出道梗阻合并房颤控制室率",
                                "population_stratum": "非梗阻性HCM合并房颤",
                                "dosage": None,
                                "evidence_text": "无流出道梗阻时地高辛可作为潜在选择",
                            },
                            {
                                "drug_name": "Mavacamten",
                                "polarity": "INDICATED",
                                "recommendation_class": "Ⅱa",
                                "evidence_level": "A",
                                "applicable_condition": "一线药物无效的梗阻性HCM",
                                "dosage": None,  # 无剂量时不造空壳 DosageRegimen！
                                "evidence_text": "玛伐凯泰可显著降低LVOTG",
                            },
                            {
                                "drug_name": "无水酒精",  # 非治疗药应拦截
                                "polarity": "INDICATED",
                                "applicable_condition": "PTSMA注入",
                                "evidence_text": "通过导管注入无水酒精",
                            },
                        ],
                        "procedures_and_treatments": [
                            {
                                "name": "PTSMA",
                                "kind": "Operation",
                                "polarity": "INDICATED",
                                "recommendation_class": "Ⅰ",
                                "evidence_level": "B",
                                "indication": "药物难治性梗阻性HCM",
                                "post_complications": ["心肌梗死", "Ⅲ度房室传导阻滞"],
                                "evidence_text": "PTSMA并发症包括心肌梗死与Ⅲ度房室传导阻滞",
                            },
                        ],
                    },
                ),
            ]
            node_classes = [
                {"classCode": c}
                for c in (
                    "Disease", "Alias", "Symptom", "Complication", "Check", "EXAM_PLAN",
                    "LabCheck", "ExamBasis", "LabBasis", "Imageology", "TREATMENT_PALN",
                    "Drug", "DosageRegimen", "PopulationStratum", "Operation", "Treatment",
                    "CLINICAL_GUIDELINES", "AssessmentScale", "TREATMENT_MANAGEMENT", "RehabPrescription",
                )
            ]
            rel_templates = [
                {"relationCode": rc}
                for rc in (
                    "ALIAS_IS", "DISEASE_HAS_CLINICAL_GUIDELINES", "HAS_SYMPTOM", "DISEASE_HAS_DANGER_SYMPTOM",
                    "DISEASE_HAS_COMPLICATION", "RECOMMEND_CHECK", "RECOMMEND_LAB_CHECK",
                    "DISEASE_HAS_EXAM_BASIS", "DISEASE_HAS_LAB_BASIS", "DISEASE_HAS_IMAGEOLOGY",
                    "DISEASE_HAS_TREATMENT_PALN", "TREATMENT_PALN_HAS_DRUG", "TREATMENT_PALN_HAS_REGIMEN",
                    "TREATMENT_PALN_APPLIES_POPULATION_STRATUM", "TREATMENT_PALN_BASED_ON_GUIDELINE",
                    "DISEASE_HAS_INDICATED_DRUG", "DISEASE_HAS_CONTRAINDICATED_DRUG",
                    "DRUG_HAS_DOSAGE_REGIMEN", "DISEASE_HAS_DOSAGE_REGIMEN",
                    "DOSAGE_REGIMEN_APPLIES_POPULATION_STRATUM", "DRUG_CONTRAINDICATED_FOR_POPULATION_STRATUM",
                    "RECOMMEND_OPERATION", "OPERATION_POST_COMPLICATION",
                )
            ]
            graph = project_clinical_facts_to_graph(
                bundle_outputs,
                doc_title="中国成人肥厚型心肌病诊断与治疗指南2023",
                focus_disease_name="肥厚型心肌病",
                focus_disease_code="I42.200",
                chunks=[{"section_title": "摘要", "content": "肥厚型心肌病指南2023"}],
                relation_templates=rel_templates,
                node_classes=node_classes,
                dict_matcher=matcher,
            )
            by_label = {}
            for n in graph["nodes"]:
                by_label.setdefault(n["label"], []).append(n["name"])
            # 伪症状/合并症/非治疗药/样本词全被拦截
            self.assertEqual(set(by_label.get("Symptom", [])), {"劳力性呼吸困难", "晕厥"})
            self.assertNotIn("肥胖", by_label.get("Complication", []))
            self.assertNotIn("胸痛", by_label.get("Complication", []))
            self.assertIn("心力衰竭", by_label.get("Complication", []))
            # 检查单一归口 Check，EXAM_PLAN 零重复抄作业，CMR 与 心脏磁共振成像检查 合并为 1 个
            self.assertEqual(by_label.get("Check"), ["心脏磁共振成像"])
            self.assertNotIn("EXAM_PLAN", by_label)
            self.assertEqual(by_label.get("LabCheck"), ["基因检测"])
            # LVEF 已从 LabBasis 自动纠偏到 ExamBasis
            self.assertEqual(by_label.get("LabBasis"), ["肌钙蛋白"])
            self.assertIn("LVEF", by_label.get("ExamBasis", []))
            # 普萘洛尔字典对齐到 盐酸普萘洛尔；Mavacamten 归一进 Drug 玛伐凯泰且不造空壳 DosageRegimen；无水酒精被拦
            self.assertIn("盐酸普萘洛尔", by_label.get("Drug", []))
            self.assertIn("玛伐凯泰", by_label.get("Drug", []))
            self.assertNotIn("无水酒精", by_label.get("Drug", []))
            self.assertEqual(len(by_label.get("DosageRegimen", [])), 1)
            # 手术并发症挂到 Operation -[OPERATION_POST_COMPLICATION]-> Complication，而不是直接挂肥厚型心肌病！
            triples = {(r["start"], r["type"], r["end"]) for r in graph["relationships"]}
            self.assertIn(("经皮室间隔心肌消融术", "OPERATION_POST_COMPLICATION", "心肌梗死"), triples)
            self.assertNotIn(("肥厚型心肌病", "DISEASE_HAS_COMPLICATION", "心肌梗死"), triples)
            # 禁忌药地高辛不挂入梗阻性HCM正向治疗方案
            self.assertNotIn(("梗阻性HCM药物治疗", "TREATMENT_PALN_HAS_DRUG", "地高辛片"), triples)
            self.assertIn(("肥厚型心肌病", "DISEASE_HAS_CONTRAINDICATED_DRUG", "地高辛片"), triples)
            self.assertIn(("肥厚型心肌病", "DISEASE_HAS_INDICATED_DRUG", "地高辛片"), triples)
            self.assertIn(("肥厚型心肌病", "DISEASE_HAS_DANGER_SYMPTOM", "晕厥"), triples)
            invalidate_dict_matcher(db)

    def test_conditional_polarity_preserves_active_when_distinct_conditions_exist(self):
        with tempfile.TemporaryDirectory() as tmp:
            settings = _make_settings(Path(tmp))
            db = Database(settings.sqlite_path)
            svc = KnowledgeCenterService(db, settings)
            now = utc_now()
            text = "无左心室流出道梗阻的HCM合并房颤时可考虑地高辛片（Ⅱa，C）。梗阻性肥厚型心肌病禁用地高辛片（Ⅲ，C）。"
            with db.connect() as conn:
                conn.execute(
                    "INSERT INTO documents(id, filename, title, file_path, status, created_at, updated_at) "
                    "VALUES ('doc_c', 'hcm.pdf', 'HCM指南2023', '/tmp/hcm.pdf', 'parsed', ?, ?)",
                    (now, now),
                )
                conn.execute(
                    "INSERT INTO chunks(id, doc_id, doc_title, content, page_no, section_title, chunk_index, metadata_json, created_at) "
                    "VALUES ('ch_c0', 'doc_c', 'HCM指南2023', ?, 1, '药物治疗', 0, '{}', ?)",
                    (text, now),
                )
            parsed = {
                "nodes": [
                    {"label": "Disease", "name": "肥厚型心肌病", "properties": {"icd10": "I42.200"}},
                    {"label": "Drug", "name": "地高辛片", "properties": {"route": "口服"}},
                ],
                "relationships": [
                    {
                        "start": "肥厚型心肌病", "type": "DISEASE_HAS_INDICATED_DRUG", "end": "地高辛片",
                        "evidence": "无左心室流出道梗阻的HCM合并房颤时可考虑地高辛片（Ⅱa，C）",
                        "properties": {"condition": "无左心室流出道梗阻合并房颤", "recommendation_class": "Ⅱa", "evidence_level": "C"},
                    },
                    {
                        "start": "肥厚型心肌病", "type": "DISEASE_HAS_CONTRAINDICATED_DRUG", "end": "地高辛片",
                        "evidence": "梗阻性肥厚型心肌病禁用地高辛片（Ⅲ，C）",
                        "properties": {"condition": "梗阻性HCM禁忌", "recommendation_class": "Ⅲ", "evidence_level": "C"},
                    },
                ],
            }
            node_classes = [{"classCode": "Disease"}, {"classCode": "Drug"}]
            rel_templates = [
                {"relationCode": "DISEASE_HAS_INDICATED_DRUG", "sourceClassCode": "Disease", "targetClassCode": "Drug"},
                {"relationCode": "DISEASE_HAS_CONTRAINDICATED_DRUG", "sourceClassCode": "Disease", "targetClassCode": "Drug"},
            ]
            svc._persist_graph("doc_c", parsed, node_classes=node_classes, relation_templates=rel_templates)
            with db.connect() as conn:
                rows = [
                    dict(r) for r in conn.execute(
                        "SELECT relation_type, status, quality_flags, properties_json FROM kg_relationships WHERE status IN ('active','pending')"
                    ).fetchall()
                ]
            self.assertEqual(len(rows), 2)
            for row in rows:
                self.assertEqual(row["status"], "active")
                self.assertIn("conditional_polarity", row["quality_flags"])
                props = json.loads(row["properties_json"])
                self.assertTrue(props.get("condition"))
                self.assertTrue(props.get("recommendation_class"))


    def test_salvage_truncated_multi_key_json(self):
        from app.services.knowledge_center.graph_semantic_extract import _salvage_truncated_fact_json

        broken = (
            '{"treatment_plans": [{"name": "梗阻性HCM药物治疗", "stage": "一线"}], '
            '"drug_decisions": ['
            '{"drug_name": "普萘洛尔", "polarity": "INDICATED"}, '
            '{"drug_name": "地高辛", "polarity": "CONTRAINDICATED"}, '
            '{"drug_name": "硝苯地平", "polarity": "CONTRA'
        )
        got = _salvage_truncated_fact_json(broken)
        self.assertEqual(len(got.get("treatment_plans", [])), 1)
        self.assertEqual(len(got.get("drug_decisions", [])), 2)
        self.assertEqual(got["drug_decisions"][1]["drug_name"], "地高辛")

    def test_llm_consolidation_respects_distinct_code_redline(self):
        import asyncio
        from app.services.knowledge_center.graph_semantic_extract import consolidate_semantic_graph_llm

        class _FakeGate:
            async def __aenter__(self): return self
            async def __aexit__(self, *a): return False
            def on_success(self): pass
            def on_failure(self): pass

        class _FakeLLM:
            async def _chat(self, *a, **kw):
                return json.dumps({
                    "merges": [
                        {"label": "TREATMENT_PALN", "canonical": "合并房颤的室率控制", "aliases": ["合并房颤的心室率控制"]},
                        # 故意尝试合并两个拥有不同标准码的疾病 -> 必须被红线拦截！
                        {"label": "Disease", "canonical": "高血压", "aliases": ["主动脉瓣狭窄"]},
                    ]
                }, ensure_ascii=False)

        class _FakeSvc:
            _llm_gate = _FakeGate()
            llm = _FakeLLM()

        graph = {
            "nodes": [
                {"label": "Disease", "name": "肥厚型心肌病", "dict_term_code": "I42.200", "properties": {}},
                {"label": "Disease", "name": "高血压", "dict_term_code": "I10", "properties": {}},
                {"label": "Disease", "name": "主动脉瓣狭窄", "dict_term_code": "I35.0", "properties": {}},
                {"label": "TREATMENT_PALN", "name": "合并房颤的室率控制", "properties": {}},
                {"label": "TREATMENT_PALN", "name": "合并房颤的心室率控制", "properties": {}},
                *[
                    {"label": "Check", "name": f"检查{i}", "properties": {}}
                    for i in range(8)
                ],
            ],
            "relationships": [
                {"start": "肥厚型心肌病", "type": "DISEASE_HAS_TREATMENT_PALN", "end": "合并房颤的心室率控制", "evidence": "ev"},
            ],
        }
        out = asyncio.run(consolidate_semantic_graph_llm(_FakeSvc(), graph, focus_disease_name="肥厚型心肌病", model="fake"))
        plan_names = [n["name"] for n in out["nodes"] if n["label"] == "TREATMENT_PALN"]
        disease_names = {n["name"] for n in out["nodes"] if n["label"] == "Disease"}
        self.assertEqual(plan_names, ["合并房颤的室率控制"])
        self.assertEqual(disease_names, {"肥厚型心肌病", "高血压", "主动脉瓣狭窄"})
        self.assertEqual(out["relationships"][0]["end"], "合并房颤的室率控制")


if __name__ == "__main__":
    unittest.main()
