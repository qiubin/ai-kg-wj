"""Regression tests for extraction, dictionary matching, plan isolation, and rule quality gates."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from app.core.config import Settings
from app.db.database import Database, utc_now
from app.services import exam_basis_dict
from app.services.basis_standard_service import BasisStandardService
from app.services.dict_matcher import DictHit, DictMatcher, invalidate_dict_matcher
from app.services.knowledge_center.graph_basis import GraphBasisMixin
from app.services.knowledge_center.graph_consolidation import (
    consolidate_existing_graph,
    ensure_source_tables_exist,
    find_canonical_node,
)
from app.services.knowledge_center.graph_plans import build_plan_relations, extract_plan_sections
from app.services.knowledge_center_service import KnowledgeCenterService
from app.services.rule_generation_service import RuleGenerationService
from tests.test_rule_generation import _seed_symptom_relation_template


LEXICON_DDL = (
    "CREATE TABLE IF NOT EXISTS nlp_lexicon_terms ("
    "id TEXT PRIMARY KEY, code TEXT NOT NULL DEFAULT '', term TEXT NOT NULL, "
    "synonyms_json TEXT NOT NULL DEFAULT '[]', category TEXT NOT NULL DEFAULT 'disease', "
    "icd_category TEXT NOT NULL DEFAULT '', is_core INTEGER NOT NULL DEFAULT 0, "
    "extra_json TEXT NOT NULL DEFAULT '{}', created_at TEXT NOT NULL, updated_at TEXT NOT NULL, "
    "business_id TEXT NOT NULL DEFAULT '', metadata_json TEXT NOT NULL DEFAULT '{}')"
)


def _make_settings(root: Path) -> Settings:
    settings = Settings(
        _env_file=None,
        data_dir=root,
        upload_dir=root / "uploads",
        parsed_dir=root / "parsed",
        sqlite_path=root / "sqlite" / "test.db",
        llm_api_url="http://fake-llm.test/v1/chat/completions",
        llm_model="fake-test-model",
    )
    settings.ensure_dirs()
    return settings


class _FakeLLM:
    def __init__(self, responses: list[str]) -> None:
        self.responses = list(responses)

    async def chat_json(self, _user: str, **_kwargs):
        text = self.responses.pop(0) if self.responses else '{"candidates":[]}'
        return json.loads(text)


class PlanIsolationAndFollowupGuardTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        settings = _make_settings(Path(self._tmp.name))
        self.db = Database(settings.sqlite_path)
        KnowledgeCenterService(self.db, settings)

    def tearDown(self):
        self._tmp.cleanup()

    def test_uncoded_treatment_plan_isolated_by_document(self):
        now = utc_now()
        with self.db.connect() as conn:
            ensure_source_tables_exist(conn)
            conn.execute(
                "INSERT INTO kg_nodes(id, doc_id, label, name, code, dict_term_code, properties_json, status, created_at, updated_at) "
                "VALUES ('n_ami_plan', 'doc_ami', 'TREATMENT_PALN', '介入治疗', '', '', '{}', 'active', ?, ?)",
                (now, now),
            )
            conn.execute(
                "INSERT INTO kg_nodes(id, doc_id, label, name, code, dict_term_code, properties_json, status, created_at, updated_at) "
                "VALUES ('n_hcm_plan', 'doc_hcm', 'TREATMENT_PALN', '介入治疗', '', '', '{}', 'active', ?, ?)",
                (now, now),
            )
            # Same-doc lookup finds its own plan; cross-doc lookup stays isolated.
            self.assertIsNotNone(
                find_canonical_node(conn, "TREATMENT_PALN", "介入治疗", dict_term_code="", doc_id="doc_ami")
            )
            self.assertIsNone(
                find_canonical_node(conn, "TREATMENT_PALN", "介入治疗", dict_term_code="", doc_id="doc_other")
            )
        # Existing graph consolidation must NOT merge uncoded TREATMENT_PALN across docs.
        consolidate_existing_graph(self.db)
        with self.db.connect() as conn:
            count = conn.execute(
                "SELECT COUNT(*) FROM kg_nodes WHERE label='TREATMENT_PALN' AND name='介入治疗'"
            ).fetchone()[0]
        self.assertEqual(count, 2)

    def test_generic_plan_skipped_and_followup_excludes_procedures(self):
        chunks = [
            {"chunk_index": 0, "section_title": "1. 治疗", "content": "肥厚型心肌病可应用普萘洛尔。"},
            {
                "chunk_index": 1,
                "section_title": "2. 随访推荐",
                "content": "接受经皮室间隔心肌消融术或化学消融后的肥厚型心肌病患者应定期复查超声心动图与心电图。",
            },
        ]
        plans = extract_plan_sections(chunks)
        plan_names = {p.name for p in plans}
        self.assertNotIn("治疗", plan_names)
        self.assertIn("随访推荐", plan_names)

        def _hit(cat: str, name: str, code: str, idx: int) -> DictHit:
            return DictHit(
                category=cat,
                name=name,
                standard_term=name,
                codes=(code,),
                surfaces={name.lower(): 1},
                mentions=1,
                first_chunk=idx,
                context=chunks[idx]["content"],
                section=chunks[idx]["section_title"],
                chunk_indexes=(idx,),
            )

        hits = [
            _hit("disease", "肥厚型心肌病", "I42.200", 1),
            _hit("procedure", "经皮室间隔心肌消融术", "37.3301", 1),
            _hit("treatment", "化学消融", "T1001", 1),
            _hit("exam", "超声心动图", "E1001", 1),
            _hit("exam", "心电图", "E1002", 1),
        ]
        kept_nodes = [
            {"label": "Disease", "name": "肥厚型心肌病"},
            {"label": "TREATMENT_PALN", "name": "随访推荐"},
            {"label": "Operation", "name": "经皮室间隔心肌消融术"},
            {"label": "Treatment", "name": "化学消融"},
            {"label": "Check", "name": "超声心动图"},
            {"label": "Check", "name": "心电图"},
        ]
        rel_templates = [
            {"relationCode": "DISEASE_HAS_TREATMENT_PALN", "sourceClassCode": "Disease", "targetClassCode": "TREATMENT_PALN"},
            {"relationCode": "TREATMENT_PALN_HAS_OPERATION", "sourceClassCode": "TREATMENT_PALN", "targetClassCode": "Operation"},
            {"relationCode": "TREATMENT_PALN_HAS_TREATMENT", "sourceClassCode": "TREATMENT_PALN", "targetClassCode": "Treatment"},
            {"relationCode": "TREATMENT_PALN_HAS_EXAM", "sourceClassCode": "TREATMENT_PALN", "targetClassCode": "Check"},
        ]
        rels = build_plan_relations(plans, hits, kept_nodes, rel_templates, chunks)
        followup_ends = {r["end"] for r in rels if r["start"] == "随访推荐"}
        self.assertIn("超声心动图", followup_ends)
        self.assertIn("心电图", followup_ends)
        self.assertNotIn("经皮室间隔心肌消融术", followup_ends)
        self.assertNotIn("化学消融", followup_ends)


class DictMatcherQualityUpgradeTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.db = Database(Path(self._tmp.name) / "matcher.db")
        with self.db.connect() as conn:
            conn.execute(LEXICON_DDL)
            rows = [
                # Drugs (salt + dosage form full names)
                ("dr1", "D122770", "盐酸普萘洛尔", [], "drug"),
                ("dr2", "D112380", "盐酸普萘洛尔片", [], "drug"),
                ("dr3", "D112381", "盐酸普萘洛尔注射液", [], "drug"),
                ("dr4", "D103430", "复方普萘洛尔咖啡因片", [], "drug"),
                ("dr5", "D103859", "富马酸比索洛尔片", [], "drug"),
                ("dr6", "D121586", "地尔硫卓片", ["地尔硫卓"], "drug"),
                ("dr7", "D112085", "盐酸地尔硫\ue108控释胶囊", [], "drug"),
                ("dr8", "D106806", "硫酸氢氯吡格雷片", [], "drug"),
                ("dr9", "D104806", "华法林钠片", [], "drug"),
                ("dr10", "D101751", "达比加群酯胶囊", [], "drug"),
                # Procedures: ICD-9 87/88/89 diagnostic exams vs real cardiac surgery
                ("p1", "89.5200", "心电图", [], "procedure"),
                ("p2", "88.7201", "超声心动图", [], "procedure"),
                ("p3", "88.9201", "心脏磁共振检查", [], "procedure"),
                ("p3b", "92.0500x001", "心肌核素显像", [], "procedure"),
                ("p3c", "93.1900", "训练", [], "procedure"),
                ("p4", "37.3300x001", "肥厚型心肌病化学消融术", [], "procedure"),
                # Exams: VJC vs E duplicates + genuine E vs E conflict
                ("e1", "VJC000374", "冠状动脉造影", [], "exam"),
                ("e2", "E100178", "冠状动脉造影", [], "exam"),
                ("e3", "VJC000498", "动态心电图", [], "exam"),
                ("e4", "E120852", "动态心电图", [], "exam"),
                ("e5", "E100001", "特殊对比检查", [], "exam"),
                ("e6", "E100002", "特殊对比检查", [], "exam"),
            ]
            for rid, code, term, syns, cat in rows:
                conn.execute(
                    "INSERT INTO nlp_lexicon_terms(id, code, term, synonyms_json, category, created_at, updated_at) "
                    "VALUES (?, ?, ?, ?, ?, 'now', 'now')",
                    (rid, code, term, json.dumps(syns, ensure_ascii=False), cat),
                )
        self.matcher = DictMatcher(self.db)

    def tearDown(self):
        invalidate_dict_matcher()
        self._tmp.cleanup()

    def test_drug_generic_stems_and_variant_char_match(self):
        chunks = [
            {
                "chunk_index": 0,
                "section_title": "药物治疗",
                "content": "首选普萘洛尔或比索洛尔，不耐受者可换用地尔硫䓬；合并房颤需用华法林或达比加群，伴冠心病可用氯吡格雷。",
            }
        ]
        hits = {h.name: h for h in self.matcher.scan_chunks(chunks)}
        self.assertEqual(hits["普萘洛尔"].code, "D122770")
        self.assertEqual(hits["比索洛尔"].code, "D103859")
        self.assertEqual(hits["地尔硫䓬"].code, "D121586")
        self.assertIn("地尔硫䓬", hits["地尔硫䓬"].context)
        self.assertEqual(hits["氯吡格雷"].code, "D106806")
        self.assertEqual(hits["华法林"].code, "D104806")
        self.assertEqual(hits["达比加群"].code, "D101751")

        # Direct node matching also works with zero conflict (including PDF split '地尔硫草卓')
        matched = self.matcher.match_nodes(
            [
                {"id": "1", "label": "Drug", "name": "普萘洛尔"},
                {"id": "2", "label": "Drug", "name": "地尔硫䓬"},
                {"id": "3", "label": "Drug", "name": "地尔硫草卓"},
            ],
            "",
        )
        self.assertTrue(matched["1"].matched and matched["1"].term_code == "D122770")
        self.assertTrue(matched["2"].matched and matched["2"].term_code == "D121586")
        self.assertTrue(matched["3"].matched and matched["3"].term_code == "D121586")

    def test_icd9_chapter16_exams_excluded_from_procedure(self):
        chunks = [
            {
                "chunk_index": 0,
                "section_title": "检查与手术",
                "content": "术前完善心电图、超声心动图、心肌核素显像和心脏磁共振检查，避免剧烈训练，符合指征者行肥厚型心肌病化学消融术。",
            }
        ]
        hits = self.matcher.scan_chunks(chunks, category_whitelist={"procedure"})
        self.assertEqual([(h.name, h.code) for h in hits], [("肥厚型心肌病化学消融术", "37.3300x001")])

        matched = self.matcher.match_nodes(
            [
                {"id": "op1", "label": "Operation", "name": "心电图"},
                {"id": "op2", "label": "Operation", "name": "超声心动图"},
                {"id": "op3", "label": "Operation", "name": "肥厚型心肌病化学消融术"},
            ],
            "",
        )
        self.assertFalse(matched["op1"].matched)
        self.assertFalse(matched["op2"].matched)
        self.assertTrue(matched["op3"].matched and matched["op3"].term_code == "37.3300x001")

    def test_vjc_vs_standard_e_exam_disambiguation(self):
        chunks = [
            {
                "chunk_index": 0,
                "section_title": "检查",
                "content": "行冠状动脉造影、动态心电图及特殊对比检查。",
            }
        ]
        hits = {h.name: h for h in self.matcher.scan_chunks(chunks, category_whitelist={"exam"})}
        self.assertEqual(hits["冠状动脉造影"].code, "E100178")
        self.assertEqual(hits["动态心电图"].code, "E120852")
        # Genuine E vs E conflict must still stay unresolved
        self.assertEqual(hits["特殊对比检查"].code, "")
        self.assertEqual(sorted(hits["特殊对比检查"].codes), ["E100001", "E100002"])

        matched = self.matcher.match_nodes(
            [
                {"id": "c1", "label": "Check", "name": "冠状动脉造影"},
                {"id": "c2", "label": "Check", "name": "特殊对比检查"},
            ],
            "",
        )
        self.assertTrue(matched["c1"].matched and not matched["c1"].conflict)
        self.assertEqual(matched["c1"].term_code, "E100178")
        self.assertFalse(matched["c2"].matched)
        self.assertTrue(matched["c2"].conflict)


class EntityAndBasisHygieneTest(unittest.TestCase):
    def test_dosage_regimen_rejects_surgery_and_imageology_folds_spaces(self):
        mixin = GraphBasisMixin()
        self.assertTrue(mixin._looks_like_invalid_label_entity("DosageRegimen", "改良扩大Morrow手术"))
        self.assertTrue(mixin._looks_like_invalid_label_entity("DosageRegimen", "经皮室间隔心肌消融术"))
        self.assertTrue(mixin._looks_like_invalid_label_entity("DosageRegimen", "室间隔减容术"))
        self.assertFalse(mixin._looks_like_invalid_label_entity("DosageRegimen", "普萘洛尔起始剂量10mg tid"))

        nodes = [{"label": "Imageology", "name": "左室壁厚度 ≥ 15 mm"}]
        rels = [{"start": "肥厚型心肌病", "type": "HAS_IMAGEOLOGY", "end": "左室壁厚度 ≥ 15 mm"}]
        changed = mixin._normalize_imageology_names(nodes, rels)
        self.assertEqual(changed, 1)
        self.assertEqual(nodes[0]["name"], "左室壁厚度≥15mm")
        self.assertEqual(rels[0]["end"], "左室壁厚度≥15mm")

    def test_merge_english_full_name_in_parentheses_into_chinese_disease(self):
        mixin = GraphBasisMixin()
        data = {
            "nodes": [
                {"label": "Disease", "name": "肥厚型心肌病", "properties": {}},
                {"label": "Disease", "name": "hypertrophic cardiomyopathy", "properties": {}},
            ],
            "relationships": [
                {"start": "hypertrophic cardiomyopathy", "type": "HAS_SYMPTOM", "end": "晕厥"},
            ],
        }
        merged = mixin._merge_abbreviation_aliases(
            data, "肥厚型心肌病（hypertrophic cardiomyopathy，HCM）是一种常见心肌病。"
        )
        self.assertEqual(merged, 1)
        self.assertTrue(all(n["name"] == "肥厚型心肌病" for n in data["nodes"]))
        self.assertEqual(data["relationships"][0]["start"], "肥厚型心肌病")

    def test_exam_basis_lookup_strips_ascii_acronym_paren_and_judgment_unit(self):
        from app.services.judgment import judge_from_quote

        with tempfile.TemporaryDirectory() as tmp:
            db = Database(Path(tmp) / "eb.db")
            exam_basis_dict.ExamBasisDict.invalidate()
            exam_basis_dict.seed_into_mirror(db)
            hit = exam_basis_dict.ExamBasisDict.lookup(db, "钆对比剂延迟强化（LGE）")
            self.assertEqual(hit, ("钆对比剂延迟强化", "钆对比剂延迟强化"))
            hit2 = exam_basis_dict.ExamBasisDict.lookup(db, "室间隔异常增厚")
            self.assertEqual(hit2, ("室间隔肥厚", "室间隔肥厚"))
            # Chinese morphological qualifier in parens must NOT be stripped away
            self.assertIsNone(exam_basis_dict.ExamBasisDict.lookup(db, "ST段抬高(其他怪异形态)"))
            exam_basis_dict.ExamBasisDict.invalidate()

        j = judge_from_quote(
            "HCM患者中超过半数估算肾小球滤过率（eGFR）< 90 ml/ （min · 1.73 m 2 ）。",
            "LOW",
            item_name="肾小球滤过率",
            aliases=("eGFR",),
        )
        self.assertEqual(j["kind"], "absolute")
        self.assertEqual(j["value"], 90.0)
        self.assertEqual(j["unit"], "ml/(min·1.73m2)")

    def test_focus_scope_inherits_document_defined_disease_acronym(self):
        from app.services.knowledge_center.normalization import expand_focus_disease_context

        with tempfile.TemporaryDirectory() as tmp:
            settings = _make_settings(Path(tmp))
            db = Database(settings.sqlite_path)
            kc = KnowledgeCenterService(db, settings)
            chunks = [
                {"section_title": "1 定义", "content": "肥厚型心肌病（hypertrophic cardiomyopathy，HCM）是一种心肌病。"},
                {"section_title": "4 超声", "content": "HCM 患者超声心动图可见明显 SAM征。"},
            ]
            graph = {
                "nodes": [
                    {"name": "肥厚型心肌病", "label": "Disease"},
                    {"name": "SAM征", "label": "ExamBasis"},
                ],
                "relationships": [
                    {
                        "start": "肥厚型心肌病",
                        "type": "DISEASE_HAS_EXAM_BASIS",
                        "end": "SAM征",
                        "evidence": "HCM 患者超声心动图可见明显 SAM征。",
                    }
                ],
            }
            focus_ctx = expand_focus_disease_context(db, ["肥厚型心肌病"], strict=True)
            scoped = kc._scope_focused_graph(graph, chunks, focus_ctx)
            self.assertEqual(len(scoped["relationships"]), 1)
            self.assertEqual(scoped["relationships"][0]["end"], "SAM征")


class UniversalPlatformMechanismTest(unittest.IsolatedAsyncioTestCase):
    def test_filter_non_body_chunks_drops_bibliography_and_author_lists(self):
        from app.services.knowledge_center.graph_extract import filter_non_body_chunks

        chunks = [
            {"chunk_index": 0, "section_title": "1 诊断", "content": "临床诊断标准正文内容。"},
            {"chunk_index": 1, "section_title": "三、随访推荐", "content": "稳定患者每12个月复查超声心动图。"},
            {
                "chunk_index": 2,
                "section_title": "三、随访推荐",
                "content": "参考文献[1] Elliott PM, et al. 2014 ESC Guidelines [J]. Eur Heart J, 2014, 35(39):2733.",
            },
            {
                "chunk_index": 3,
                "section_title": "三、随访推荐",
                "content": "[2] Maron BJ, Spirito P, et al. Hypertrophic cardiomyopathy [J]. Circulation, 2016, 133(2):100.",
            },
        ]
        kept, body = filter_non_body_chunks(chunks, "raw")
        self.assertEqual([c["chunk_index"] for c in kept], [0, 1])
        self.assertNotIn("Elliott PM", body)

    def test_drug_chemical_prefix_boundary_blocks_false_substring_match(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = Database(Path(tmp) / "chem.db")
            with db.connect() as conn:
                conn.execute(LEXICON_DDL)
                for rid, code, term in (
                    ("d1", "D112423", "盐酸肾上腺素注射液"),
                    ("d2", "D121326", "去甲肾上腺素针"),
                    ("d3", "D125397", "硫酸羟氯喹"),
                    ("d4", "D100001", "磷酸氯喹片"),
                ):
                    conn.execute(
                        "INSERT INTO nlp_lexicon_terms(id, code, term, synonyms_json, category, created_at, updated_at) "
                        "VALUES (?, ?, ?, '[]', 'drug', 'now', 'now')",
                        (rid, code, term),
                    )
            matcher = DictMatcher(db)
            hits = matcher.scan_chunks([
                {
                    "chunk_index": 0,
                    "section_title": "药物治疗",
                    "content": "低血压时推荐静脉用苯肾上腺素，避免使用去甲肾上腺素；合并风湿病可用羟氯喹。",
                }
            ])
            names = {h.name for h in hits}
            self.assertNotIn("肾上腺素", names)
            self.assertNotIn("氯喹", names)
            self.assertIn("去甲肾上腺素", names)
            self.assertIn("羟氯喹", names)
            invalidate_dict_matcher(db)

    def test_class_iii_and_sentence_harm_negates_plan_member(self):
        from app.services.knowledge_center.graph_plans import _negated_clause

        s1 = "对有静息或可激发左心室流出道梗阻的HCM患者，采用硝苯地平或其他二氢吡啶类钙通道阻滞剂对症治疗有潜在的危险（Ⅲ，C）。"
        s2 = "4.Ⅲ类推荐：（1）对梗阻性HCM患者，采用多巴胺、多巴酚丁胺、去甲肾上腺素治疗急性低血压可能有害（Ⅲ，B）。"
        s3 = "对阿司匹林不能耐受者，可改用氯吡格雷。"
        self.assertTrue(_negated_clause(s1, "硝苯地平"))
        self.assertTrue(_negated_clause(s2, "多巴胺"))
        self.assertTrue(_negated_clause(s2, "多巴酚丁胺"))
        self.assertTrue(_negated_clause(s3, "阿司匹林"))
        self.assertFalse(_negated_clause(s3, "氯吡格雷"))

    def test_free_text_cross_ontology_and_whitespace_dedup(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = Database(Path(tmp) / "onto.db")
            with db.connect() as conn:
                conn.execute(LEXICON_DDL)
                conn.execute(
                    "INSERT INTO nlp_lexicon_terms(id, code, term, synonyms_json, category, created_at, updated_at) "
                    "VALUES ('s1', 'Z103231', '晕厥', '[]', 'symptom', 'now', 'now')"
                )
                conn.execute(
                    "INSERT INTO nlp_lexicon_terms(id, code, term, synonyms_json, category, created_at, updated_at) "
                    "VALUES ('d1', 'I47.200', '室性心动过速', '[]', 'disease', 'now', 'now')"
                )
            matcher = DictMatcher(db)
            mixin = GraphBasisMixin()
            # EXAM_PLAN rejects surgeries/PCI across both HCM & AMI
            self.assertTrue(mixin._looks_like_invalid_label_entity("EXAM_PLAN", "Morrow手术"))
            self.assertTrue(mixin._looks_like_invalid_label_entity("EXAM_PLAN", "直接PCI"))
            self.assertTrue(mixin._looks_like_invalid_label_entity("EXAM_PLAN", "PTSMA"))
            self.assertFalse(mixin._looks_like_invalid_label_entity("EXAM_PLAN", "12导联心电图"))
            # Multi-word uncoded English ghost nodes rejected
            self.assertTrue(mixin._looks_like_invalid_label_entity("Disease", "hypertrophic cardiomyopathy"))
            self.assertTrue(mixin._looks_like_invalid_label_entity("Imageology", "left ventricular hypertrophy"))
            self.assertFalse(mixin._looks_like_invalid_label_entity("Alias", "HCM"))
            # Imageology rejects pure Symptom / Disease terms without imaging cues
            self.assertTrue(
                mixin._looks_like_invalid_label_entity("Imageology", "不明原因的晕厥", dict_matcher=matcher)
            )
            self.assertTrue(
                mixin._looks_like_invalid_label_entity("Imageology", "非持续性室性心动过速（NSVT）", dict_matcher=matcher)
            )
            self.assertFalse(
                mixin._looks_like_invalid_label_entity("Imageology", "室壁厚度≥15mm", dict_matcher=matcher)
            )
            # Free-text whitespace normalization folds "12 导联心电图" -> "12导联心电图"
            nodes = [{"label": "EXAM_PLAN", "name": "12 导联心电图"}]
            rels = [{"start": "肥厚型心肌病", "type": "DISEASE_HAS_EXAM_PLAN", "end": "12 导联心电图"}]
            mixin._normalize_imageology_names(nodes, rels)
            self.assertEqual(nodes[0]["name"], "12导联心电图")
            self.assertEqual(rels[0]["end"], "12导联心电图")
            invalidate_dict_matcher(db)

    async def test_concept_family_merges_hypertrophy_leaves_into_single_or_group(self):
        with tempfile.TemporaryDirectory() as tmp:
            settings = _make_settings(Path(tmp))
            db = Database(settings.sqlite_path)
            KnowledgeCenterService(db, settings)
            BasisStandardService(db)
            exam_basis_dict.ExamBasisDict.invalidate()
            exam_basis_dict.seed_into_mirror(db)
            now = utc_now()
            with db.connect() as conn:
                conn.execute(
                    "INSERT INTO kg_nodes(id, doc_id, label, name, code, dict_term_code, properties_json, status, created_at, updated_at) "
                    "VALUES ('n_hcm', 'doc1', 'Disease', '肥厚型心肌病', 'I42.200', 'I42.200', '{}', 'active', ?, ?)",
                    (now, now),
                )
                for nid, nm, cd, q in (
                    ("n_ivh", "室间隔肥厚", "室间隔肥厚", "超声见室间隔肥厚"),
                    ("n_lvh", "左心室壁增厚", "左心室壁增厚", "超声见左心室壁增厚"),
                    ("n_sam", "SAM征", "sam征", "超声见SAM征阳性"),
                ):
                    conn.execute(
                        "INSERT INTO kg_nodes(id, doc_id, label, name, code, dict_term_code, properties_json, status, created_at, updated_at) "
                        "VALUES (?, 'doc1', 'ExamBasis', ?, ?, ?, '{}', 'active', ?, ?)",
                        (nid, nm, cd, cd, now, now),
                    )
                    rid = f"r_{nid}"
                    conn.execute(
                        "INSERT INTO kg_relationships(id, doc_id, start_node_id, start_node_name, end_node_id, end_node_name, "
                        "relation_type, relation_name, properties_json, status, created_at, updated_at) "
                        "VALUES (?, 'doc1', 'n_hcm', '肥厚型心肌病', ?, ?, 'DISEASE_HAS_EXAM_BASIS', '检查依据', ?, 'active', ?, ?)",
                        (rid, nid, nm, json.dumps({"polarity": "POS", "role": "DIAGNOSTIC", "evidence_text": q}, ensure_ascii=False), now, now),
                    )
                    conn.execute(
                        "INSERT INTO basis_standards(id, edge_id, doc_id, disease_code, disease_name, "
                        "item_kind, item_code, item_name, judgment_json, evidence_text, source_name, "
                        "status, content_hash, created_at, updated_at) "
                        "VALUES (?, ?, 'doc1', 'I42.200', '肥厚型心肌病', 'exam', ?, ?, ?, ?, 'HCM指南', 'active', ?, ?, ?)",
                        (f"std_{nid}", rid, cd, nm, json.dumps({"kind": "direction", "direction": "POS"}), q, f"h_{nid}", now, now),
                    )
            svc_probe = RuleGenerationService(db, None)
            loaded = sorted(
                svc_probe._load_basis_edges("doc1", include_pending_standards=True, include_symptoms=True),
                key=lambda x: (1 if x.get("item_kind") == "symptom" else 0, -x["strength"], x["lab_code"]),
            )
            pos = {e["lab_name"]: i + 1 for i, e in enumerate(loaded)}
            ivh_i, lvh_i, sam_i = pos["室间隔肥厚"], pos["左心室壁增厚"], pos["SAM征"]
            llm = _FakeLLM([
                json.dumps({
                    "candidates": [
                        # Same-family pair alone must be rejected (not a real combination)
                        {"leaf_indexes": [ivh_i, lvh_i], "groups": [1, 2], "tier": "confirm", "min_hit": 2, "reason": "仅肥厚两写法"},
                        # Same-family + SAM征 must auto-group (室间隔肥厚 OR 左心室壁增厚) AND SAM征
                        {"leaf_indexes": [ivh_i, lvh_i, sam_i], "groups": [1, 2, 3], "tier": "confirm", "min_hit": 2, "reason": "肥厚合并SAM征"},
                    ]
                }, ensure_ascii=False)
            ])
            svc = RuleGenerationService(db, llm)
            stats = await svc.generate_for_doc("doc1")
            self.assertEqual(stats["created"], 1)
            rule = svc.list_rules()["items"][0]
            self.assertEqual(rule["condition"]["logic_mode"], "all_groups")
            self.assertEqual(rule["min_hit"], 2)
            by_name = {lf["lab_name"]: lf["group_no"] for lf in rule["condition"]["leaves"]}
            self.assertEqual(by_name["室间隔肥厚"], by_name["左心室壁增厚"])
            self.assertNotEqual(by_name["室间隔肥厚"], by_name["SAM征"])
            self.assertIn(" 或 ", rule["condition_text"])
            exam_basis_dict.ExamBasisDict.invalidate()

    def test_quality_scorecard_runs_deterministically(self):
        from app.services.knowledge_center.quality_scorecard import evaluate_disease_quality

        with tempfile.TemporaryDirectory() as tmp:
            settings = _make_settings(Path(tmp))
            db = Database(settings.sqlite_path)
            KnowledgeCenterService(db, settings)
            BasisStandardService(db)
            RuleGenerationService(db, None)
            now = utc_now()
            with db.connect() as conn:
                conn.execute(
                    "INSERT INTO kg_nodes(id, doc_id, label, name, code, dict_term_code, properties_json, evidence_json, status, created_at, updated_at) "
                    "VALUES ('n1', 'doc1', 'Disease', '肺炎', 'J18.900', 'J18.900', '{}', '{\"mention\":{\"quote\":\"肺炎\"}}', 'active', ?, ?)",
                    (now, now),
                )
            report = evaluate_disease_quality(db, doc_ids=["doc1"], disease_code="J18.900")
            self.assertGreaterEqual(report["total_score"], 80.0)
            self.assertEqual(report["dimensions"]["coding_completeness"]["coding_rate"], 100.0)
            self.assertEqual(report["issues"], [])

    def test_basis_role_and_aliases_expanded_for_cardiology(self):
        mixin = GraphBasisMixin()
        self.assertNotIn("T波改变", mixin.BASIS_NAME_ALIASES)
        self.assertEqual(mixin._classify_basis_role("室间隔肥厚"), "DIAGNOSTIC")
        self.assertEqual(mixin._classify_basis_role("SAM征"), "DIAGNOSTIC")
        self.assertEqual(mixin._classify_basis_role("钆对比剂延迟强化"), "DIAGNOSTIC")
        self.assertEqual(mixin._classify_basis_role("总胆红素"), "MONITOR")

    def test_exam_basis_csv_seed_updated(self):
        rows = exam_basis_dict.load_csv_rows()
        by_code = {r["code"]: r for r in rows}
        for code in ("室间隔肥厚", "左心室壁增厚", "sam征", "左心室流出道梗阻", "钆对比剂延迟强化"):
            self.assertIn(code, by_code)
        self.assertNotIn("T波改变", by_code["t波倒置"]["aliases"])


class RuleConfirmGateTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        settings = _make_settings(Path(self._tmp.name))
        self.db = Database(settings.sqlite_path)
        KnowledgeCenterService(self.db, settings)
        _seed_symptom_relation_template(self.db)
        BasisStandardService(self.db)

    def tearDown(self):
        self._tmp.cleanup()

    def _seed_hcm(self):
        now = utc_now()
        with self.db.connect() as conn:
            conn.execute(
                "INSERT INTO kg_nodes(id, doc_id, label, name, code, dict_term_code, properties_json, status, created_at, updated_at) "
                "VALUES ('n_hcm', 'doc_hcm', 'Disease', '肥厚型心肌病', 'I42.200', 'I42.200', '{}', 'active', ?, ?)",
                (now, now),
            )
            conn.execute(
                "INSERT INTO kg_nodes(id, doc_id, label, name, code, dict_term_code, properties_json, status, created_at, updated_at) "
                "VALUES ('n_q', 'doc_hcm', 'ExamBasis', '病理性Q波', '病理性q波', '病理性q波', '{}', 'active', ?, ?)",
                (now, now),
            )
            conn.execute(
                "INSERT INTO kg_nodes(id, doc_id, label, name, code, dict_term_code, properties_json, status, created_at, updated_at) "
                "VALUES ('n_ivh', 'doc_hcm', 'ExamBasis', '室间隔肥厚', '室间隔肥厚', '室间隔肥厚', '{}', 'active', ?, ?)",
                (now, now),
            )
            conn.execute(
                "INSERT INTO kg_nodes(id, doc_id, label, name, code, dict_term_code, properties_json, status, created_at, updated_at) "
                "VALUES ('n_sym', 'doc_hcm', 'Symptom', '劳力性呼吸困难', 'S_DYSPNEA', 'S_DYSPNEA', '{}', 'active', ?, ?)",
                (now, now),
            )
            for rid, end_id, end_name, quote in (
                ("r_q", "n_q", "病理性Q波", "心电图可见异常Q波"),
                ("r_ivh", "n_ivh", "室间隔肥厚", "超声心动图示非对称性室间隔肥厚"),
            ):
                conn.execute(
                    "INSERT INTO kg_relationships(id, doc_id, start_node_id, start_node_name, end_node_id, end_node_name, "
                    "relation_type, relation_name, properties_json, status, created_at, updated_at) "
                    "VALUES (?, 'doc_hcm', 'n_hcm', '肥厚型心肌病', ?, ?, 'DISEASE_HAS_EXAM_BASIS', '检查依据', ?, 'active', ?, ?)",
                    (
                        rid,
                        end_id,
                        end_name,
                        json.dumps(
                            {"polarity": "POS", "role": "DIAGNOSTIC", "strength": 0.9, "evidence_text": quote},
                            ensure_ascii=False,
                        ),
                        now,
                        now,
                    ),
                )
                conn.execute(
                    "INSERT INTO basis_standards(id, edge_id, doc_id, disease_code, disease_name, "
                    "item_kind, item_code, item_name, judgment_json, evidence_text, source_name, "
                    "status, content_hash, created_at, updated_at) "
                    "VALUES (?, ?, 'doc_hcm', 'I42.200', '肥厚型心肌病', 'exam', ?, ?, ?, ?, 'HCM指南', 'active', ?, ?, ?)",
                    (
                        f"std_{rid}",
                        rid,
                        end_name.lower(),
                        end_name,
                        json.dumps({"kind": "direction", "direction": "POS"}, ensure_ascii=False),
                        quote,
                        f"hash_{rid}",
                        now,
                        now,
                    ),
                )
            conn.execute(
                "INSERT INTO kg_relationships(id, doc_id, start_node_id, start_node_name, end_node_id, end_node_name, "
                "relation_type, relation_name, properties_json, status, created_at, updated_at) "
                "VALUES ('r_sym', 'doc_hcm', 'n_hcm', '肥厚型心肌病', 'n_sym', '劳力性呼吸困难', 'HAS_SYMPTOM', '临床表现', ?, 'active', ?, ?)",
                (json.dumps({"evidence_text": "最常见症状为劳力性呼吸困难"}, ensure_ascii=False), now, now),
            )

    async def test_low_specificity_ecg_plus_symptom_downgraded_to_early(self):
        self._seed_hcm()
        # Edges loaded in order: 1=病理性Q波, 2=室间隔肥厚, 3=劳力性呼吸困难
        llm = _FakeLLM([
            json.dumps({
                "candidates": [
                    {"leaf_indexes": [1, 3], "tier": "confirm", "min_hit": 2, "reason": "Q波加呼吸困难"},
                    {"leaf_indexes": [2, 3], "tier": "confirm", "min_hit": 2, "reason": "室间隔肥厚加呼吸困难"},
                    {"leaf_indexes": [1, 2], "tier": "confirm", "min_hit": 2, "reason": "Q波加室间隔肥厚"},
                ]
            }, ensure_ascii=False)
        ])
        svc = RuleGenerationService(self.db, llm)
        stats = await svc.generate_for_doc("doc_hcm")
        self.assertEqual(stats["created"], 3)
        rules = svc.list_rules()["items"]
        by_leaves = {
            tuple(sorted(lf["lab_name"] for lf in r["condition"]["leaves"])): r
            for r in rules
        }
        q_sym = by_leaves[("劳力性呼吸困难", "病理性Q波")]
        self.assertEqual(q_sym["condition"]["tier"], "early")
        self.assertEqual(q_sym["condition"]["boost_score"], 25)

        ivh_sym = by_leaves[("劳力性呼吸困难", "室间隔肥厚")]
        self.assertEqual(ivh_sym["condition"]["tier"], "confirm")
        self.assertEqual(ivh_sym["condition"]["boost_score"], 35)

        q_ivh = by_leaves[("室间隔肥厚", "病理性Q波")]
        self.assertEqual(q_ivh["condition"]["tier"], "confirm")
        self.assertEqual(q_ivh["condition"]["boost_score"], 35)


class CoreExtractionClosureTest(unittest.TestCase):
    def test_node_evidence_and_section_backfilled_from_aligned_relationship(self):
        with tempfile.TemporaryDirectory() as tmp:
            settings = _make_settings(Path(tmp))
            db = Database(settings.sqlite_path)
            svc = KnowledgeCenterService(db, settings)
            now = utc_now()
            with db.connect() as conn:
                conn.execute(
                    "INSERT INTO documents(id, filename, title, status, file_path, created_at, updated_at) "
                    "VALUES ('doc_bf', 'bf.pdf', '肥厚型心肌病指南', 'parsed', '/tmp/bf.pdf', ?, ?)",
                    (now, now),
                )
                conn.execute(
                    "INSERT INTO chunks(id, doc_id, doc_title, chunk_index, page_no, section_title, content, metadata_json, created_at) "
                    "VALUES ('c0', 'doc_bf', '肥厚型心肌病指南', 0, 3, '4 药物治疗', "
                    "'对梗阻性肥厚型心肌病患者推荐首选普萘洛尔改善症状，部分患者伴有劳力性呼吸困难。', '{}', ?)",
                    (now,),
                )
            node_classes = [
                {"classCode": "Disease", "className": "疾病", "properties": []},
                {"classCode": "Drug", "className": "药品", "properties": []},
                {"classCode": "Symptom", "className": "症状", "properties": []},
            ]
            rel_templates = [
                {"relationCode": "HAS_DRUG", "relationName": "推荐用药", "sourceClassCode": "Disease", "targetClassCode": "Drug"},
                {"relationCode": "HAS_SYMPTOM", "relationName": "临床表现", "sourceClassCode": "Disease", "targetClassCode": "Symptom"},
            ]
            parsed = {
                "nodes": [
                    {"label": "Disease", "name": "肥厚型心肌病", "properties": {}},
                    {"label": "Drug", "name": "普萘洛尔", "properties": {}},
                    {"label": "Symptom", "name": "乏力", "properties": {}},
                ],
                "relationships": [
                    {
                        "start": "肥厚型心肌病",
                        "type": "HAS_DRUG",
                        "end": "普萘洛尔",
                        "evidence": "对梗阻性肥厚型心肌病患者推荐首选普萘洛尔改善症状",
                    },
                    {
                        "start": "肥厚型心肌病",
                        "type": "HAS_SYMPTOM",
                        "end": "乏力",
                        # 无关系引句：不应伪造证据
                    },
                ],
            }
            nodes, _ = svc._persist_graph(
                "doc_bf", parsed, node_classes, rel_templates,
                entity_info={("Disease", "肥厚型心肌病"): {"evidence": "对梗阻性肥厚型心肌病患者推荐首选普萘洛尔改善症状", "section": ""}},
            )
            by_name = {n["name"]: n for n in nodes}
            # 普萘洛尔虽无 entity_info，但通过关系原文回填了 mention 和 section
            self.assertNotIn("no_evidence", by_name["普萘洛尔"]["quality_flags"])
            self.assertIn("普萘洛尔", by_name["普萘洛尔"]["evidence"])
            self.assertEqual(by_name["普萘洛尔"]["section"], "4 药物治疗")
            # 主疾病即便 entity_info.section 为空，也从对齐切片补回 source_section
            self.assertEqual(by_name["肥厚型心肌病"]["section"], "4 药物治疗")
            # 无任何原文证据的乏力仍保持 no_evidence
            self.assertIn("no_evidence", by_name["乏力"]["quality_flags"])

    def test_universal_standard_code_priority_across_four_dictionaries(self):
        from app.services import dict_candidates

        with tempfile.TemporaryDirectory() as tmp:
            db = Database(Path(tmp) / "priority.db")
            now = utc_now()
            with db.connect() as conn:
                conn.execute(LEXICON_DDL)
                conn.execute(
                    "INSERT INTO documents(id, filename, title, status, file_path, created_at, updated_at) "
                    "VALUES ('d1', 'g.pdf', 'g', 'parsed', '/tmp/g.pdf', ?, ?)",
                    (now, now),
                )
                conn.execute(
                    "INSERT INTO chunks(id, doc_id, doc_title, chunk_index, page_no, section_title, content, metadata_json, created_at) "
                    "VALUES ('c1', 'd1', 'g', 0, 1, '诊断', "
                    "'恶性肿瘤、结核性脊膜炎、单克隆丙种球蛋白病需查可溶性转铁蛋白受体测定与糖类抗原153。', '{}', ?)",
                    (now,),
                )
                rows = [
                    # disease: ICD-10 > ICD-O morphology, ICD-10 > ICD10+morphology, combo(+*) > dagger(+) > asterisk(*)
                    ("dis1", "C80.x00", "恶性肿瘤", "disease", "b_c80"),
                    ("dis2", "M80000/3", "恶性肿瘤", "disease", "b_m80"),
                    ("dis3", "D47.200", "单克隆丙种球蛋白病", "disease", "b_d47"),
                    ("dis4", "D47.200M97650/1", "单克隆丙种球蛋白病", "disease", "b_d47m"),
                    ("dis5", "A17.000x001+", "结核性脊膜炎", "disease", "b_a17p"),
                    ("dis6", "A17.000x001+G05.0*", "结核性脊膜炎", "disease", "b_a17ps"),
                    ("dis7", "G05.0*", "结核性脊膜炎", "disease", "b_g05s"),
                    # genuine peer ICD-10 conflict must stay unresolved
                    ("dis8", "A49.800x008", "绿脓杆菌感染", "disease", "b_a49"),
                    ("dis9", "B96.501", "绿脓杆菌感染", "disease", "b_b96"),
                    # lab: L* > JC* > numeric
                    ("lab1", "JC00211", "可溶性转铁蛋白受体测定", "lab", "b_jc"),
                    ("lab2", "L101618", "可溶性转铁蛋白受体测定", "lab", "b_l101"),
                    ("lab3", "11408", "半乳甘露聚糖检测", "lab", "b_n1"),
                    ("lab4", "L103950", "半乳甘露聚糖检测", "lab", "b_l103"),
                    # lab_subitem: S* > numeric; peer S* stays conflict
                    ("sub1", "8211", "糖类抗原153", "lab_subitem", "b_8211"),
                    ("sub2", "S100486", "糖类抗原153", "lab_subitem", "b_s100"),
                    ("sub3", "S100302", "雌二醇", "lab_subitem", "b_e1"),
                    ("sub4", "S100354", "雌二醇", "lab_subitem", "b_e2"),
                ]
                for rid, code, term, cat, bid in rows:
                    conn.execute(
                        "INSERT INTO nlp_lexicon_terms(id, code, term, synonyms_json, category, business_id, created_at, updated_at) "
                        "VALUES (?, ?, ?, '[]', ?, ?, 'now', 'now')",
                        (rid, code, term, cat, bid),
                    )
            matcher = DictMatcher(db)
            matched = matcher.match_nodes(
                [
                    {"id": "d_mal", "label": "Disease", "name": "恶性肿瘤"},
                    {"id": "d_mono", "label": "Disease", "name": "单克隆丙种球蛋白病"},
                    {"id": "d_tb", "label": "Disease", "name": "结核性脊膜炎"},
                    {"id": "d_peer", "label": "Disease", "name": "绿脓杆菌感染"},
                    {"id": "l_jc", "label": "LabCheck", "name": "可溶性转铁蛋白受体测定"},
                    {"id": "l_num", "label": "LabCheck", "name": "半乳甘露聚糖检测"},
                    {"id": "s_ca", "label": "LabBasis", "name": "糖类抗原153"},
                    {"id": "s_peer", "label": "LabBasis", "name": "雌二醇"},
                ],
                "",
            )
            self.assertEqual(matched["d_mal"].term_code, "C80.x00")
            self.assertEqual(matched["d_mono"].term_code, "D47.200")
            self.assertEqual(matched["d_tb"].term_code, "A17.000x001+G05.0*")
            self.assertTrue(matched["d_peer"].conflict)
            self.assertEqual(matched["l_jc"].term_code, "L101618")
            self.assertEqual(matched["l_num"].term_code, "L103950")
            self.assertEqual(matched["s_ca"].term_code, "S100486")
            self.assertTrue(matched["s_peer"].conflict)

            # dict_candidates mirrors the same priority -> zero false ambiguous candidates
            added = dict_candidates.collect_document(
                db, "d1", include_persisted=False,
                nodes=[
                    {"id": "n1", "label": "Disease", "name": "恶性肿瘤", "dict_term_code": "C80.x00"},
                    {"id": "n2", "label": "Disease", "name": "结核性脊膜炎", "dict_term_code": "A17.000x001+G05.0*"},
                    {"id": "n3", "label": "LabCheck", "name": "可溶性转铁蛋白受体测定", "dict_term_code": "L101618"},
                    {"id": "n4", "label": "LabBasis", "name": "糖类抗原153", "dict_term_code": "S100486"},
                ],
            )
            self.assertEqual(added, 0)
            invalidate_dict_matcher(db)

    def test_consolidation_ignores_provenance_conflicts_and_unions_related_disease(self):
        from app.services.knowledge_center.graph_consolidation import reduce_node, upsert_node_source

        with tempfile.TemporaryDirectory() as tmp:
            settings = _make_settings(Path(tmp))
            db = Database(settings.sqlite_path)
            KnowledgeCenterService(db, settings)
            now = utc_now()
            with db.connect() as conn:
                conn.execute(
                    "INSERT INTO kg_nodes(id, doc_id, label, name, code, dict_term_code, properties_json, status, created_at, updated_at) "
                    "VALUES ('eb1', 'doc_ami', 'ExamBasis', '病理性Q波', '病理性q波', '病理性q波', '{}', 'active', ?, ?)",
                    (now, now),
                )
                upsert_node_source(
                    conn, node_id="eb1", doc_id="doc_ami", name="病理性Q波", label="ExamBasis",
                    dict_term_code="病理性q波",
                    properties={"polarity": "POS", "evidence_text": "心梗后病理性Q波形成", "source_name": "1 STEMI诊断"},
                    source_section="", doc_year=2024, now=now,
                )
                upsert_node_source(
                    conn, node_id="eb1", doc_id="doc_hcm", name="病理性Q波", label="ExamBasis",
                    dict_term_code="病理性q波",
                    properties={"polarity": "POS", "evidence_text": "HCM深窄病理性Q波", "source_name": "4 心电图检查"},
                    source_section="4 心电图检查", doc_year=2023, now=now,
                )
                reduce_node(conn, "eb1", now=now)
                eb = dict(conn.execute("SELECT * FROM kg_nodes WHERE id='eb1'").fetchone())
                self.assertEqual(json.loads(eb["conflicts_json"]), {})
                self.assertNotIn("multi_doc_conflict", json.loads(eb["quality_flags"] or "[]"))
                self.assertEqual(eb["source_section"], "4 心电图检查")

                # Complication.relatedOpDisease unions across diseases without raising conflict
                conn.execute(
                    "INSERT INTO kg_nodes(id, doc_id, label, name, code, dict_term_code, properties_json, status, created_at, updated_at) "
                    "VALUES ('c1', 'doc_ami', 'Complication', '心房颤动', 'I48', 'I48', '{}', 'active', ?, ?)",
                    (now, now),
                )
                upsert_node_source(
                    conn, node_id="c1", doc_id="doc_ami", name="心房颤动", label="Complication",
                    dict_term_code="I48", properties={"relatedOpDisease": "急性ST段抬高型心肌梗死"}, doc_year=2024, now=now,
                )
                upsert_node_source(
                    conn, node_id="c1", doc_id="doc_hcm", name="心房颤动", label="Complication",
                    dict_term_code="I48", properties={"relatedOpDisease": "肥厚型心肌病"}, doc_year=2023, now=now,
                )
                reduce_node(conn, "c1", now=now)
                comp = dict(conn.execute("SELECT * FROM kg_nodes WHERE id='c1'").fetchone())
                self.assertEqual(json.loads(comp["conflicts_json"]), {})
                props = json.loads(comp["properties_json"])
                self.assertIn("急性ST段抬高型心肌梗死", props["relatedOpDisease"])
                self.assertIn("肥厚型心肌病", props["relatedOpDisease"])

    def test_tightened_dosage_management_imageology_and_surgical_section_gates(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = Database(Path(tmp) / "hyg.db")
            with db.connect() as conn:
                conn.execute(LEXICON_DDL)
                conn.execute(
                    "INSERT INTO nlp_lexicon_terms(id, code, term, synonyms_json, category, created_at, updated_at) "
                    "VALUES ('dr1', 'D111087', '硝酸甘油片', '[\"硝酸甘油\"]', 'drug', 'now', 'now')"
                )
                conn.execute(
                    "INSERT INTO nlp_lexicon_terms(id, code, term, synonyms_json, category, created_at, updated_at) "
                    "VALUES ('dr2', 'D112001', '注射用阿替普酶', '[\"阿替普酶\"]', 'drug', 'now', 'now')"
                )
            matcher = DictMatcher(db)
            mixin = GraphBasisMixin()
            # DosageRegimen: reject procedures/devices & empty bare drugs/shells; keep structured dosing
            self.assertTrue(mixin._looks_like_invalid_label_entity("DosageRegimen", "心脏复律", props={"evidenceLevel": "Ⅱa"}))
            self.assertTrue(mixin._looks_like_invalid_label_entity("DosageRegimen", "ICD植入", props={}))
            self.assertTrue(mixin._looks_like_invalid_label_entity("DosageRegimen", "硝酸甘油", dict_matcher=matcher, props={}))
            self.assertTrue(mixin._looks_like_invalid_label_entity("DosageRegimen", "阿司匹林用药方案", props={}))
            self.assertFalse(mixin._looks_like_invalid_label_entity(
                "DosageRegimen", "阿替普酶", dict_matcher=matcher, props={"singleDoseDefault": "15 mg", "route": "静脉注射"},
            ))
            self.assertFalse(mixin._looks_like_invalid_label_entity(
                "DosageRegimen", "阿司匹林用药方案", props={"单次剂量下限": "150", "剂量单位": "mg"},
            ))
            # EXAM_PLAN & TREATMENT_MANAGEMENT reject bare cardioversion/PTCA/ventilation; keep timing protocols
            self.assertTrue(mixin._looks_like_invalid_label_entity("EXAM_PLAN", "同步直流电复律"))
            self.assertTrue(mixin._looks_like_invalid_label_entity("TREATMENT_MANAGEMENT", "直接PTCA"))
            self.assertTrue(mixin._looks_like_invalid_label_entity("TREATMENT_MANAGEMENT", "非同步直流电复律"))
            self.assertTrue(mixin._looks_like_invalid_label_entity("TREATMENT_MANAGEMENT", "人工机械通气"))
            self.assertFalse(mixin._looks_like_invalid_label_entity("TREATMENT_MANAGEMENT", "溶栓后2~24 h 进行冠状动脉造影检查"))
            self.assertFalse(mixin._looks_like_invalid_label_entity("TREATMENT_MANAGEMENT", "静脉肝素一般使用时间为24-72小时"))
            # Imageology rejects family/medical history
            self.assertTrue(mixin._looks_like_invalid_label_entity("Imageology", "早发猝死家族史"))
            self.assertFalse(mixin._looks_like_invalid_label_entity("Imageology", "室间隔厚度≥15mm"))
            # Surgical section regex covers 切除术 / 减容术
            self.assertIsNotNone(mixin._SURGICAL_OR_ENDSTAGE_SECTION_RE.search("（三）外科室间隔心肌切除术"))
            invalidate_dict_matcher(db)

    def test_cross_disease_contextual_props_isolated_and_projected(self):
        from app.services.knowledge_center.graph_consolidation import reduce_node, upsert_node_source

        with tempfile.TemporaryDirectory() as tmp:
            settings = _make_settings(Path(tmp))
            db = Database(settings.sqlite_path)
            svc = KnowledgeCenterService(db, settings)
            now = utc_now()
            with db.connect() as conn:
                conn.execute(
                    "INSERT INTO documents(id, filename, title, file_path, status, created_at, updated_at) VALUES "
                    "('doc_ami', 'stemi.pdf', '急性ST段抬高型心肌梗死指南2019', '/tmp/stemi.pdf', 'parsed', ?, ?),"
                    "('doc_hcm', 'hcm.pdf', '中国成人肥厚型心肌病诊断与治疗指南2023', '/tmp/hcm.pdf', 'parsed', ?, ?)",
                    (now, now, now, now),
                )
                conn.execute(
                    "INSERT INTO kg_nodes(id, doc_id, label, name, code, dict_term_code, properties_json, source_doc_ids_json, source_count, status, created_at, updated_at) VALUES "
                    "('d_ami', 'doc_ami', 'Disease', '急性ST段抬高型心肌梗死', 'I21.300x004', 'I21.300x004', '{}', '[\"doc_ami\"]', 1, 'active', ?, ?),"
                    "('d_hcm', 'doc_hcm', 'Disease', '肥厚型心肌病', 'I42.200', 'I42.200', '{}', '[\"doc_hcm\"]', 1, 'active', ?, ?),"
                    "('drug_dgx', 'doc_ami', 'Drug', '地高辛片', 'D102049', 'D102049', '{}', '[\"doc_ami\",\"doc_hcm\"]', 2, 'active', ?, ?)",
                    (now, now, now, now, now, now),
                )
                conn.execute(
                    "INSERT INTO kg_relationships(id, doc_id, start_node_id, start_node_name, end_node_id, end_node_name, relation_type, relation_name, properties_json, status, created_at, updated_at) VALUES "
                    "('r_ami', 'doc_ami', 'd_ami', '急性ST段抬高型心肌梗死', 'drug_dgx', '地高辛片', 'DISEASE_HAS_CONTRAINDICATED_DRUG', '禁忌用药', '{}', 'active', ?, ?),"
                    "('r_hcm', 'doc_hcm', 'd_hcm', '肥厚型心肌病', 'drug_dgx', '地高辛片', 'DISEASE_HAS_INDICATED_DRUG', '推荐用药', '{}', 'active', ?, ?)",
                    (now, now, now, now),
                )
                upsert_node_source(
                    conn, node_id="drug_dgx", doc_id="doc_ami", name="地高辛片", label="Drug",
                    dict_term_code="D102049",
                    properties={"clinicalManifestation": "洋地黄制剂在AMI发病24小时内使用有增加室性心律失常的危险", "singleDoseMin": "0.25"},
                    source_section="AMI药物治疗", doc_year=2024, now=now,
                )
                upsert_node_source(
                    conn, node_id="drug_dgx", doc_id="doc_hcm", name="地高辛片", label="Drug",
                    dict_term_code="D102049",
                    properties={"clinicalManifestation": "无左心室流出道梗阻的HCM合并房颤时可考虑控制室率", "indication": "非梗阻性HCM合并房颤"},
                    source_section="6.4.1.2 节律和室率控制", doc_year=2023, now=now,
                )
                reduce_node(conn, "drug_dgx", now=now)
                row = dict(conn.execute("SELECT * FROM kg_nodes WHERE id='drug_dgx'").fetchone())
                g_props = json.loads(row["properties_json"])
                # 全局共享节点不混入跨病种专属文案与剂量，也不报假跨病种冲突
                self.assertNotIn("clinicalManifestation", g_props)
                self.assertNotIn("singleDoseMin", g_props)
                self.assertEqual(json.loads(row["conflicts_json"]), {})

            # 专病全景（HCM）下，共享节点自动按 HCM 文档快照投影出 HCM 专属文案，零 STEMI/AMI 污染
            sub = svc.get_disease_subgraph("d_hcm", max_depth=2)
            dgx_nodes = [n for n in sub["nodes"] if n["id"] == "drug_dgx"]
            self.assertEqual(len(dgx_nodes), 1)
            self.assertIn("HCM", dgx_nodes[0]["properties"].get("clinicalManifestation", ""))
            self.assertNotIn("AMI", dgx_nodes[0]["properties"].get("clinicalManifestation", ""))
            self.assertEqual(dgx_nodes[0]["source_section"], "6.4.1.2 节律和室率控制")

    def test_differential_section_tree_and_focus_root_guards(self):
        from app.services.knowledge_center.graph_extract import classify_chunk_roles

        chunks = [
            {"section_title": "4.2.2 心电信息检查", "content": "HCM患者常见T波倒置。"},
            {"section_title": "4.4 鉴别诊断", "content": "HCM需要与以下引起左心室肥厚的疾病相鉴别。"},
            {"section_title": "4.4.6 药物因素", "content": "长期使用羟氯喹、他克莫司可导致左心室壁肥厚。"},
            {"section_title": "4.4.7 淀粉样变", "content": "淀粉样变常有尿蛋白或肾功能不全。"},
            {"section_title": "4.4.8 法布雷病", "content": "下壁导联ST段压低对该病诊断有提示作用。"},
            {"section_title": "4.5 诊断流程", "content": "肥厚型心肌病诊断流程推荐超声心动图。"},
            {"section_title": "6.2.2 介入治疗", "content": "心肌梗死：与前降支撕裂、酒精泄露、注入部位不当等有关。"},
        ]
        roles = classify_chunk_roles(chunks)
        self.assertEqual(roles["differential"], {1, 2, 3, 4})
        self.assertNotIn(0, roles["differential"])
        self.assertNotIn(5, roles["differential"])
        self.assertIn(6, roles["surgical_comp"])

        with tempfile.TemporaryDirectory() as tmp:
            settings = _make_settings(Path(tmp))
            db = Database(settings.sqlite_path)
            svc = KnowledgeCenterService(db, settings)
            focus_ctx = {"names": {"肥厚型心肌病"}, "codes": {"i42.200"}, "raw": {"肥厚型心肌病"}}
            # LLM 给上位泛称"心肌病"自填了 I42.200，不得将其拉成平行聚焦根
            nodes = [
                {"label": "Disease", "name": "肥厚型心肌病", "dict_term_code": "I42.200", "properties": {"icd10": "I42.200"}},
                {"label": "Disease", "name": "心肌病", "properties": {"icd10": "I42.200"}},
                {"label": "Disease", "name": "法布雷病", "properties": {}},
                {"label": "Drug", "name": "他克莫司", "properties": {}},
                {"label": "Complication", "name": "心肌梗死", "properties": {}},
                {"label": "Check", "name": "超声心动图", "properties": {}},
            ]
            roots = svc._focus_disease_names(nodes, focus_ctx)
            self.assertEqual(roots, {"肥厚型心肌病"})

            graph = {
                "nodes": nodes,
                "relationships": [
                    # 鉴别章节产出的非鉴别边 -> 拦
                    {"start": "肥厚型心肌病", "type": "DISEASE_HAS_CONTRAINDICATED_DRUG", "end": "他克莫司",
                     "evidence": "长期使用羟氯喹、他克莫司可导致左心室壁肥厚。"},
                    # 反向鉴别边 -> 拦
                    {"start": "法布雷病", "type": "DISEASE_HAS_DIFFERENTIAL", "end": "肥厚型心肌病",
                     "evidence": "HCM需要与以下引起左心室肥厚的疾病相鉴别。"},
                    # 正向鉴别边 -> 留
                    {"start": "肥厚型心肌病", "type": "DISEASE_HAS_DIFFERENTIAL", "end": "法布雷病",
                     "evidence": "HCM需要与以下引起左心室肥厚的疾病相鉴别。"},
                    # 手术并发症引句 -> 拦
                    {"start": "肥厚型心肌病", "type": "DISEASE_HAS_COMPLICATION", "end": "心肌梗死",
                     "evidence": "心肌梗死：与前降支撕裂、酒精泄露、注入部位不当等有关。"},
                    # 正常诊断流程推荐检查 -> 留
                    {"start": "肥厚型心肌病", "type": "RECOMMEND_CHECK", "end": "超声心动图",
                     "evidence": "肥厚型心肌病诊断流程推荐超声心动图。"},
                ],
            }
            scoped = svc._scope_focused_graph(graph, chunks, focus_ctx)
            kept_triples = {(r["start"], r["type"], r["end"]) for r in scoped["relationships"]}
            self.assertEqual(
                kept_triples,
                {
                    ("肥厚型心肌病", "DISEASE_HAS_DIFFERENTIAL", "法布雷病"),
                    ("肥厚型心肌病", "RECOMMEND_CHECK", "超声心动图"),
                },
            )

    def test_plan_relations_block_harm_anywhere_and_unintended_lab(self):
        from app.services.dict_matcher import DictHit
        from app.services.knowledge_center.graph_plans import PlanSection, _clean_body, build_plan_relations

        self.assertEqual(_clean_body("关于妊娠期药物治疗的建议"), "妊娠期药物治疗")

        chunks = [
            {
                "section_title": "6.2.1 药物治疗",
                "content": "梗阻性HCM患者应评估血管扩张剂使用情况，如卡托普利。梗阻性HCM使用卡托普利可能有害（Ⅲ，B）。",
            },
            {
                "section_title": "6.4.1 房颤的药物治疗",
                "content": "均建议口服抗凝药如维生素K拮抗剂（华法林），将INR控制在2.0~3.0。",
            },
        ]
        plans = [
            PlanSection(name="药物治疗", title="6.2.1 药物治疗", rank=2.0, first_chunk=0, chunks=[0]),
            PlanSection(name="房颤的药物治疗", title="6.4.1 房颤的药物治疗", rank=2.0, first_chunk=1, chunks=[1]),
        ]
        hits = [
            DictHit(name="卡托普利", category="drug", codes=("D1",), standard_term="卡托普利",
                    mentions=2, first_chunk=0, chunk_indexes=(0,), surfaces={"卡托普利": 2}, section="6.2.1 药物治疗", context=""),
            DictHit(name="维生素K", category="lab", codes=("L1",), standard_term="维生素K",
                    mentions=1, first_chunk=1, chunk_indexes=(1,), surfaces={"维生素K": 1}, section="6.4.1 房颤的药物治疗", context=""),
            DictHit(name="华法林", category="drug", codes=("D2",), standard_term="华法林",
                    mentions=1, first_chunk=1, chunk_indexes=(1,), surfaces={"华法林": 1}, section="6.4.1 房颤的药物治疗", context=""),
        ]
        nodes = [
            {"label": "TREATMENT_PALN", "name": "药物治疗"},
            {"label": "TREATMENT_PALN", "name": "房颤的药物治疗"},
            {"label": "Drug", "name": "卡托普利"},
            {"label": "Drug", "name": "华法林"},
            {"label": "LabCheck", "name": "维生素K"},
        ]
        rel_tpls = [
            {"relationCode": "TREATMENT_PALN_HAS_DRUG", "sourceClassCode": "TREATMENT_PALN", "targetClassCode": "Drug"},
            {"relationCode": "TREATMENT_PALN_HAS_LAB", "sourceClassCode": "TREATMENT_PALN", "targetClassCode": "LabCheck"},
            {"relationCode": "DISEASE_HAS_TREATMENT_PALN", "sourceClassCode": "Disease", "targetClassCode": "TREATMENT_PALN"},
        ]
        nodes_with_root = [*nodes, {"label": "Disease", "name": "肥厚型心肌病"}]
        rels = build_plan_relations(plans, hits, nodes_with_root, rel_tpls, chunks, focus_roots={"肥厚型心肌病"})
        triples = {(r["start"], r["type"], r["end"]) for r in rels}
        self.assertNotIn(("药物治疗", "TREATMENT_PALN_HAS_DRUG", "卡托普利"), triples)
        self.assertNotIn(("房颤的药物治疗", "TREATMENT_PALN_HAS_LAB", "维生素K"), triples)
        self.assertIn(("房颤的药物治疗", "TREATMENT_PALN_HAS_DRUG", "华法林"), triples)
        # 聚焦病种下，即使方案章节里只写英文缩写 HCM，也能精准挂到目标主病种
        self.assertIn(("肥厚型心肌病", "DISEASE_HAS_TREATMENT_PALN", "药物治疗"), triples)

    def test_extended_entity_and_polarity_gates(self):
        mixin = GraphBasisMixin()
        # 新增实体形态兜底闸
        self.assertTrue(mixin._looks_like_invalid_label_entity("DosageRegimen", "植入双腔起搏器", props={"evidenceLevel": "Ⅱb"}))
        self.assertTrue(mixin._looks_like_invalid_label_entity("EXAM_PLAN", "肥厚心肌切除"))
        self.assertTrue(mixin._looks_like_invalid_label_entity("AdverseReaction", "多巴胺、多巴酚丁胺、去甲肾上腺素"))
        self.assertFalse(mixin._looks_like_invalid_label_entity("AdverseReaction", "严重低血压、室性心律失常"))
        self.assertTrue(mixin._looks_like_invalid_label_entity("Complication", "呼吸困难", dict_term_code="R06.000"))
        self.assertFalse(mixin._looks_like_invalid_label_entity("Complication", "猝死", dict_term_code="R96.000"))
        self.assertTrue(mixin._looks_like_invalid_label_entity("Imageology", "NSVT"))
        self.assertTrue(mixin._looks_like_invalid_label_entity("TREATMENT_MANAGEMENT", "经过规范药物治疗3个月静息或轻度活动后仍出现临床症状"))
        self.assertIsNotNone(mixin._BASIS_NEGATION_RE.search("通常不合并左心房增大、严重的左心室舒张功能异常"))

        # 落库关系去重（HAS_DRUG 消去）+ 极性冲突硬闸（降 pending + polarity_conflict）
        with tempfile.TemporaryDirectory() as tmp:
            settings = _make_settings(Path(tmp))
            db = Database(settings.sqlite_path)
            svc = KnowledgeCenterService(db, settings)
            now = utc_now()
            with db.connect() as conn:
                conn.execute(
                    "INSERT INTO documents(id, filename, title, file_path, status, created_at, updated_at) VALUES "
                    "('doc_p', 'hcm.pdf', 'HCM指南2023', '/tmp/hcm.pdf', 'parsed', ?, ?)",
                    (now, now),
                )
            text = "肥厚型心肌病可使用地高辛片控制房颤室率，但梗阻性肥厚型心肌病禁用地高辛片。美托洛尔为肥厚型心肌病一线推荐用药。"
            with db.connect() as conn:
                conn.execute(
                    "INSERT INTO chunks(id, doc_id, doc_title, content, page_no, section_title, chunk_index, metadata_json, created_at) "
                    "VALUES ('c_p0', 'doc_p', 'HCM指南2023', ?, 1, '药物治疗', 0, '{}', ?)",
                    (text, now),
                )
            parsed = {
                "nodes": [
                    {"label": "Disease", "name": "肥厚型心肌病", "properties": {"icd10": "I42.200"}},
                    {"label": "Drug", "name": "地高辛片", "properties": {"route": "口服"}},
                    {"label": "Drug", "name": "美托洛尔", "properties": {"route": "口服"}},
                ],
                "relationships": [
                    {"start": "肥厚型心肌病", "type": "HAS_DRUG", "end": "美托洛尔",
                     "evidence": "美托洛尔为肥厚型心肌病一线推荐用药。"},
                    {"start": "肥厚型心肌病", "type": "DISEASE_HAS_INDICATED_DRUG", "end": "美托洛尔",
                     "evidence": "美托洛尔为肥厚型心肌病一线推荐用药。"},
                    {"start": "肥厚型心肌病", "type": "DISEASE_HAS_INDICATED_DRUG", "end": "地高辛片",
                     "evidence": "肥厚型心肌病可使用地高辛片控制房颤室率"},
                    {"start": "肥厚型心肌病", "type": "DISEASE_HAS_CONTRAINDICATED_DRUG", "end": "地高辛片",
                     "evidence": "梗阻性肥厚型心肌病禁用地高辛片"},
                ],
            }
            node_classes = [
                {"classCode": "Disease", "className": "疾病"},
                {"classCode": "Drug", "className": "药品"},
            ]
            relation_templates = [
                {"relationCode": "HAS_DRUG", "relationName": "相关用药", "sourceClassCode": "Disease", "targetClassCode": "Drug"},
                {"relationCode": "DISEASE_HAS_INDICATED_DRUG", "relationName": "推荐用药", "sourceClassCode": "Disease", "targetClassCode": "Drug"},
                {"relationCode": "DISEASE_HAS_CONTRAINDICATED_DRUG", "relationName": "禁忌用药", "sourceClassCode": "Disease", "targetClassCode": "Drug"},
            ]
            svc._persist_graph("doc_p", parsed, node_classes=node_classes, relation_templates=relation_templates)
            with db.connect() as conn:
                rels = [dict(r) for r in conn.execute("SELECT relation_type, end_node_name, status, quality_flags FROM kg_relationships WHERE status IN ('active','pending')").fetchall()]
            by_key = {(r["relation_type"], r["end_node_name"]): r for r in rels}
            # 冗余 HAS_DRUG 已被消去，只留 INDICATED
            self.assertNotIn(("HAS_DRUG", "美托洛尔"), by_key)
            self.assertEqual(by_key[("DISEASE_HAS_INDICATED_DRUG", "美托洛尔")]["status"], "active")
            # 地高辛片同时存在推荐与禁忌 -> 双方降 pending 且打 polarity_conflict
            self.assertEqual(by_key[("DISEASE_HAS_INDICATED_DRUG", "地高辛片")]["status"], "pending")
            self.assertEqual(by_key[("DISEASE_HAS_CONTRAINDICATED_DRUG", "地高辛片")]["status"], "pending")
            self.assertIn("polarity_conflict", by_key[("DISEASE_HAS_INDICATED_DRUG", "地高辛片")]["quality_flags"])
            self.assertIn("polarity_conflict", by_key[("DISEASE_HAS_CONTRAINDICATED_DRUG", "地高辛片")]["quality_flags"])


if __name__ == "__main__":
    unittest.main()
