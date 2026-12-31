"""Unit & integration tests for HCM 4D clinical scope, Golden Rules, ESC HCM Risk-SCD,
evidence gates, and disease-node merge cascade."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from app.core.config import Settings
from app.db.database import Database
from app.services.clinical_scope import enrich_clinical_scope, scopes_are_disjoint
from app.services.clinical_support import disjoint_scope_edges, scope_details
from app.services.hcm_golden_rules import (
    CLINICAL_PRESET_CASES,
    HCM_GOLDEN_RULE_SPECS,
    calculate_esc_hcm_risk_scd,
    evaluate_hcm_patient_pathway,
    evaluate_single_golden_rule,
    sync_specialist_pack_rules,
)
from app.services.knowledge_center_service import KnowledgeCenterService
from app.services.rule_evidence import execution_flags


def make_db_and_service(root: str) -> tuple[Database, KnowledgeCenterService]:
    settings = Settings(
        data_dir=Path(root),
        upload_dir=Path(root) / "uploads",
        parsed_dir=Path(root) / "parsed",
        sqlite_path=Path(root) / "sqlite" / "test.db",
    )
    settings.ensure_dirs()
    db = Database(settings.sqlite_path)
    return db, KnowledgeCenterService(db, settings)


class ClinicalScope4DTest(unittest.TestCase):
    def test_enrich_isolates_provocation_emergency_and_resolves_strata(self):
        # 1. Provocation test CPR emergency drugs must be isolated from routine outpatient management
        for drug in ("肾上腺素", "利多卡因", "胸外按压", "面罩通气", "电复律或电除颤"):
            info = enrich_clinical_scope(
                "DISEASE_HAS_INDICATED_DRUG" if drug in ("肾上腺素", "利多卡因") else "RECOMMEND_TREATMENT",
                drug,
                {"population": "HCM负荷超声心动图试验中出现频发室早或室速", "condition": "出现频发室早或室速时"},
                quote="出现频发室早或室速时,静脉给予利多卡因后必要时进行电复律或电除颤",
                doc_title="肥厚型心肌病激发负荷超声心动图临床应用指南2024",
            )
            self.assertEqual(info["care_setting"], "provocation_test_emergency", msg=drug)

        # 2. Non-obstructive HFrEF ACEI indication
        acei_pos = enrich_clinical_scope(
            "DISEASE_HAS_INDICATED_DRUG",
            "血管紧张素转化酶抑制剂",
            {"condition": "无严重流出道梗阻者推荐应用ACEI", "population": "HFrEF"},
            quote="无严重流出道梗阻者推荐应用ACEI(I,A)",
        )
        self.assertEqual(acei_pos["hemodynamic_subtype"], "non_obstructive")
        self.assertEqual(acei_pos["heart_function_stage"], "end_stage_hfref")
        self.assertEqual(acei_pos["clinical_polarity"], "RECOMMEND")

        # 3. Obstructive HCM ACEI contraindication
        acei_neg = enrich_clinical_scope(
            "DISEASE_HAS_CONTRAINDICATED_DRUG",
            "血管紧张素转化酶抑制剂",
            {"condition": "梗阻性HCM患者，使用ACEI可能有害，加重流出道梗阻", "population": "梗阻性HCM", "recommendation_class": "Ⅲ"},
            quote="梗阻性HCM 患者使用ACEI可能有害(III,C)",
        )
        self.assertEqual(acei_neg["hemodynamic_subtype"], "resting_obstruction")
        self.assertEqual(acei_neg["clinical_polarity"], "CONTRAINDICATED")
        self.assertTrue(scopes_are_disjoint(acei_pos, acei_neg, target_name="血管紧张素转化酶抑制剂"))

        # 4. Severe obstruction crisis verapamil contraindication vs beta-blocker-intolerant oHCM verapamil
        vera_neg = enrich_clinical_scope(
            "DISEASE_HAS_CONTRAINDICATED_DRUG",
            "盐酸维拉帕米片",
            {"condition": "严重梗阻性HCM患者，静息时LVOTG >100 mmHg，出现低血压时维拉帕米可能有害", "population": "严重梗阻性HCM", "recommendation_class": "Ⅲ"},
        )
        vera_pos = enrich_clinical_scope(
            "DISEASE_HAS_INDICATED_DRUG",
            "盐酸维拉帕米片",
            {"condition": "β受体阻滞剂无效或不耐受的梗阻性HCM患者，可选用维拉帕米", "population": "梗阻性HCM", "recommendation_class": "Ⅰ"},
        )
        self.assertEqual(vera_neg["hemodynamic_subtype"], "severe_obstruction_crisis")
        self.assertTrue(scopes_are_disjoint(vera_pos, vera_neg, target_name="盐酸维拉帕米片"))

        # 5. Same-scope positive vs negative must NOT be treated as disjoint
        same_pos = {"condition": "梗阻性HCM患者", "population": "梗阻性HCM"}
        same_neg = {"condition": "梗阻性HCM患者禁用", "population": "梗阻性HCM"}
        self.assertFalse(scopes_are_disjoint(same_pos, same_neg, target_name="测试药"))

        # 6. scope_details embeds 4D dimensions
        sd = scope_details({"condition": "玛伐凯泰初始治疗阶段HCM患者"}, relation_type="DISEASE_HAS_INDICATED_DRUG", target_name="玛伐凯泰")
        self.assertEqual(sd["heart_function_stage"], "cmi_initiation_ef55")
        for k in ("hemodynamic_subtype", "heart_function_stage", "care_setting", "polarity"):
            self.assertIn(k, sd)


class EscHcmRiskScdTest(unittest.TestCase):
    def test_exact_formula_and_caveats(self):
        # Reference case: age=42, MWT=24, LAD=46, maxLVOTG=62, fam=0, nsvt=1, syncope=0
        calc = calculate_esc_hcm_risk_scd(
            {
                "age_years": 42, "confirmed_hcm": True, "prior_septal_reduction_therapy": False,
                "max_lv_wall_thickness_mm": 24,
                "left_atrial_diameter_mm": 46,
                "resting_lvotg_mmhg": 62,
                "scd_family_history": False,
                "holter_nsvt": True,
                "unexplained_syncope_6m": False,
                "prior_arrest_vf_unstable_sustained_vt": False,
            }
        )
        self.assertEqual(calc["status"], "HIT")
        self.assertIsNotNone(calc["risk_5y_percent"])
        # Compute manually to verify exact formula match
        pi = (
            0.15939858 * 24
            - 0.00294271 * (24 ** 2)
            + 0.0259082 * 46
            + 0.00446131 * 62
            + 0.0
            + 0.82639195
            + 0.0
            - 0.01799934 * 42
        )
        expected = round((1.0 - (0.998 ** (2.718281828459045 ** pi))) * 100.0, 1)
        self.assertAlmostEqual(calc["risk_5y_percent"], expected, delta=0.1)

    def test_three_valued_logic_and_out_of_scope_guards(self):
        # Missing inputs -> INSUFFICIENT_DATA
        missing = calculate_esc_hcm_risk_scd({"age_years": 40, "max_lv_wall_thickness_mm": 20})
        self.assertEqual(missing["status"], "INSUFFICIENT_DATA")
        self.assertIn("left_atrial_diameter_mm", missing["missing_fields"])

        # Pediatric <16 -> NOT_APPLICABLE
        ped = calculate_esc_hcm_risk_scd(
            {
                "age_years": 11,
                "max_lv_wall_thickness_mm": 18,
                "left_atrial_diameter_mm": 34,
                "resting_lvotg_mmhg": 20,
                "scd_family_history": True,
                "holter_nsvt": False,
                "unexplained_syncope_6m": False,
            }
        )
        self.assertEqual(ped["status"], "NOT_APPLICABLE")
        self.assertEqual(ped["tier"], "PEDIATRIC_USE_RISK_KIDS")

        # Secondary prevention -> NOT_APPLICABLE (goes to HCM-G08)
        sec = calculate_esc_hcm_risk_scd({"age_years": 40, "prior_arrest_vf_unstable_sustained_vt": True})
        self.assertEqual(sec["status"], "NOT_APPLICABLE")
        self.assertEqual(sec["tier"], "SECONDARY_PREVENTION_CLASS_I")

        # Extreme wall thickness >35 mm caveat
        extreme = calculate_esc_hcm_risk_scd(
            {
                "age_years": 35, "confirmed_hcm": True, "prior_septal_reduction_therapy": False, "prior_arrest_vf_unstable_sustained_vt": False,
                "max_lv_wall_thickness_mm": 38,
                "left_atrial_diameter_mm": 42,
                "resting_lvotg_mmhg": 25,
                "scd_family_history": False,
                "holter_nsvt": False,
                "unexplained_syncope_6m": False,
            }
        )
        self.assertEqual(extreme["status"], "NOT_APPLICABLE")
        self.assertTrue(any("35 mm" in c for c in extreme["caveats"]))


class HcmGoldenRules15Test(unittest.TestCase):
    def test_all_15_rules_defined_and_presets_behave_clinically(self):
        self.assertEqual(len(HCM_GOLDEN_RULE_SPECS), 15)
        self.assertEqual([r["id"] for r in HCM_GOLDEN_RULE_SPECS], [f"HCM-G{i:02d}" for i in range(1, 16)])

        by_id = {p["id"]: p["inputs"] for p in CLINICAL_PRESET_CASES}
        # Preset 1: oHCM with vasodilator order + NSVT + syncope + AF without anticoagulant
        r1 = evaluate_hcm_patient_pathway(by_id["case_ohcm_vasodilator_alert"])
        st1 = {x["rule_id"]: x["status"] for x in r1["results"]}
        self.assertEqual(st1["HCM-G02"], "HIT")
        self.assertEqual(st1["HCM-G03"], "HIT")
        self.assertEqual(st1["HCM-G11"], "HIT")  # vasodilator block
        self.assertEqual(st1["HCM-G13"], "HIT")  # AF anticoagulation
        self.assertEqual(st1["HCM-G08"], "NO_MATCH")
        self.assertEqual(st1["HCM-G09"], "HIT")
        self.assertEqual(r1["scd_calculator"]["status"], "HIT")
        self.assertGreaterEqual(r1["counts"]["CRITICAL_ALERTS"], 2)

        # Preset 2: Mavacamten initiation phase with LVEF drop to 47% -> HCM-G15 CRITICAL stop
        r2 = evaluate_hcm_patient_pathway(by_id["case_mavacamten_lvef_drop"])
        st2 = {x["rule_id"]: x["status"] for x in r2["results"]}
        self.assertEqual(st2["HCM-G15"], "HIT")
        self.assertEqual(st2["HCM-G10"], "NO_MATCH")
        g15 = next(x for x in r2["results"] if x["rule_id"] == "HCM-G15")
        self.assertIn("立即暂停", g15["summary"])

        # Preset 3: Unconfirmed LVH with amyloid + Fabry red flags
        r3 = evaluate_hcm_patient_pathway(by_id["case_amyloid_fabry_screening"])
        st3 = {x["rule_id"]: x["status"] for x in r3["results"]}
        self.assertEqual(st3["HCM-G01"], "HIT")
        self.assertEqual(st3["HCM-G04"], "HIT")  # Cardiac amyloidosis
        self.assertEqual(st3["HCM-G05"], "HIT")  # Fabry (female -> GLA gene)
        g05 = next(x for x in r3["results"] if x["rule_id"] == "HCM-G05")
        self.assertIn("GLA 基因", g05["summary"])

    def test_diagnostic_threshold_branching_and_medication_redlines(self):
        # Adult 14 mm without family/genetic -> missing => INSUFFICIENT_DATA
        self.assertEqual(
            evaluate_single_golden_rule(
                "HCM-G02",
                {"age_years": 45, "max_lv_wall_thickness_mm": 14.0, "secondary_hypertrophy_excluded": True},
            )["status"],
            "INSUFFICIENT_DATA",
        )
        # Adult 14 mm + family history + excluded => HIT
        self.assertEqual(
            evaluate_single_golden_rule(
                "HCM-G02",
                {
                    "age_years": 45,
                    "max_lv_wall_thickness_mm": 14.0,
                    "secondary_hypertrophy_excluded": True,
                    "hcm_family_history": True,
                    "sarcomere_pathogenic_variant": False,
                },
            )["status"],
            "HIT",
        )
        # Pediatric Z > 2 + excluded => HIT
        self.assertEqual(
            evaluate_single_golden_rule(
                "HCM-G02",
                {"age_years": 9, "pediatric_wall_thickness_z_score": 2.4, "secondary_hypertrophy_excluded": True},
            )["status"],
            "HIT",
        )
        # Severe obstruction LVOTG >100 + hypotension + verapamil => HIT
        self.assertEqual(
            evaluate_single_golden_rule(
                "HCM-G12",
                {
                    "resting_lvotg_mmhg": 112, "confirmed_hcm": True, "age_years": 40,
                    "hypotension_or_resting_severe_dyspnea": True,
                    "active_verapamil_order": True,
                },
            )["status"],
            "HIT",
        )
        # Propafenone in HCM => HIT
        self.assertEqual(
            evaluate_single_golden_rule(
                "HCM-G14",
                {"age_years": 40, "confirmed_hcm": True, "clinical_atrial_fibrillation": True, "active_propafenone_order": True},
            )["status"],
            "HIT",
        )
        # Secondary prevention ICD => HIT
        self.assertEqual(
            evaluate_single_golden_rule(
                "HCM-G08",
                {"age_years": 40, "confirmed_hcm": True, "prior_arrest_vf_unstable_sustained_vt": True},
            )["status"],
            "HIT",
        )


class EvidenceGateAndPackSyncTest(unittest.TestCase):
    def test_diagnostic_threshold_narrowed_gate(self):
        cond = {
            "logic_mode": "k_of_n",
            "min_hit": 2,
            "leaves": [
                {
                    "item_kind": "exam",
                    "lab_name": "左心室壁增厚",
                    "evidence_text": "超声心动图或者磁共振检查左心室舒张末期任意部位室壁厚度≥15 mm 可确诊",
                    "judgment": {"kind": "absolute", "operator": ">=", "value": 15.0, "unit": "mm"},
                },
                {
                    "item_kind": "symptom",
                    "lab_name": "乏力",
                    "evidence_text": "HCM患者最常见的症状是劳力性呼吸困难和乏力,部分患者会出现胸痛、心悸和晕厥等症状。",
                    "judgment": {"kind": "direction", "direction": "POS"},
                },
            ],
        }
        flags = execution_flags({"rule_category": "suspected"}, cond)
        self.assertIn("rule_diagnostic_threshold_narrowed", flags)

    def test_specialist_pack_persists_15_rules(self):
        with tempfile.TemporaryDirectory() as tmp:
            db, _ = make_db_and_service(tmp)
            stats = sync_specialist_pack_rules(db, disease_code="I42.200")
            self.assertEqual(stats["created"], 15)
            self.assertEqual(sync_specialist_pack_rules(db)["skipped"], 15)
            with db.connect() as conn:
                cnt = conn.execute("SELECT COUNT(*) FROM clinical_pathway_rules WHERE status='pending'").fetchone()[0]
                self.assertEqual(cnt, 15)


class MergeDiseaseCascadeTest(unittest.TestCase):
    def test_merge_disease_node_cascades_standards_rules_and_preserves_active_sources(self):
        with tempfile.TemporaryDirectory() as tmp:
            db, svc = make_db_and_service(tmp)
            now = "2026-12-25T00:00:00Z"
            with db.connect() as conn:
                conn.execute(
                    "INSERT INTO kg_nodes(id, doc_id, label, name, properties_json, status, evidence_json, dict_code, dict_term_code, created_at, updated_at) "
                    "VALUES ('n_main','d1','Disease','肥厚型心肌病','{}','active','{}','ICD10_DICT','I42.200',?,?)",
                    (now, now),
                )
                conn.execute(
                    "INSERT INTO kg_nodes(id, doc_id, label, name, properties_json, status, evidence_json, dict_code, dict_term_code, created_at, updated_at) "
                    "VALUES ('n_dup','d1','Disease','肥厚性心肌病','{}','active','{}','ICD10_DICT','I42.200x002',?,?)",
                    (now, now),
                )
                conn.execute(
                    "INSERT INTO kg_nodes(id, doc_id, label, name, properties_json, status, created_at, updated_at) "
                    "VALUES ('n_drug','d1','Drug','美托洛尔','{}','active',?,?)",
                    (now, now),
                )
                # main node has active edge; dup node has pending duplicate edge for same target
                conn.execute(
                    "INSERT INTO kg_relationships(id, doc_id, start_node_id, start_node_name, end_node_id, end_node_name, relation_type, relation_name, properties_json, status, evidence_json, created_at, updated_at) "
                    "VALUES ('r_active','d1','n_main','肥厚型心肌病','n_drug','美托洛尔','DISEASE_HAS_INDICATED_DRUG','推荐','{}','active','{}',?,?)",
                    (now, now),
                )
                conn.execute(
                    "INSERT INTO kg_relationships(id, doc_id, start_node_id, start_node_name, end_node_id, end_node_name, relation_type, relation_name, properties_json, status, evidence_json, created_at, updated_at) "
                    "VALUES ('r_pending','d1','n_dup','肥厚性心肌病','n_drug','美托洛尔','DISEASE_HAS_INDICATED_DRUG','推荐','{}','pending','{}',?,?)",
                    (now, now),
                )
                conn.execute(
                    "CREATE TABLE IF NOT EXISTS basis_standards (id TEXT PRIMARY KEY, edge_id TEXT, population_scope TEXT, doc_id TEXT, disease_code TEXT, disease_name TEXT, item_kind TEXT, item_code TEXT, item_name TEXT, judgment_json TEXT, reference_range TEXT, evidence_text TEXT, source_name TEXT, status TEXT, content_hash TEXT, source_hash TEXT, human_locked INTEGER, quality_flags TEXT, reviewed_by TEXT, reviewed_at TEXT, reject_reason TEXT, created_at TEXT, updated_at TEXT)"
                )
                conn.execute(
                    "INSERT INTO basis_standards(id, edge_id, population_scope, doc_id, disease_code, disease_name, item_kind, item_code, item_name, judgment_json, status, created_at, updated_at) "
                    "VALUES ('b1','r_pending','child','d1','I42.200x002','肥厚性心肌病','exam','sam','SAM征','{}','active',?,?)",
                    (now, now),
                )
                conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS test_basis_scope ON basis_standards(edge_id,population_scope)")
                for edge in ("r_active", "r_pending"):
                    conn.execute("INSERT INTO basis_standards(id,edge_id,population_scope,status,created_at,updated_at) "
                                 "VALUES(?,?,'adult','active',?,?)", ("std_"+edge,edge,now,now))
            res = svc.merge_graph_nodes("n_dup", "n_main", also_dict_synonym=False, invalidate_remote=False)
            self.assertEqual(res["canonical"], "肥厚型心肌病")
            self.assertGreaterEqual(res["deduplicated_relationships"], 1)
            with db.connect() as conn:
                self.assertEqual(conn.execute("SELECT status FROM basis_standards WHERE id='std_r_active'").fetchone()[0], "pending")
                self.assertEqual(conn.execute("SELECT retained_id FROM merged_basis_archive WHERE original_id='std_r_pending'").fetchone()[0], "std_r_active")
                # Kept edge must remain r_active with status='active'!
                rel = conn.execute("SELECT id, status FROM kg_relationships WHERE id='r_active'").fetchone()
                self.assertIsNotNone(rel)
                self.assertEqual(rel[1], "active")
                # basis_standards re-pointed to kept edge & disease code cascaded
                bs = conn.execute("SELECT edge_id, disease_code, disease_name FROM basis_standards WHERE id='b1'").fetchone()
                self.assertEqual(bs[0], "r_active")
                self.assertEqual(bs[1], "I42.200")
                self.assertEqual(bs[2], "肥厚型心肌病")


if __name__ == "__main__":
    unittest.main()


def test_strict_patient_and_scd_scope():
    import pytest
    from app.api.knowledge.hcm_lab import PatientPathwayPayload
    for data in ({"secondary_hypertrophy_excluded": "false"}, {"age_years": "abc"},
                 {"age_years": True}, {"lvef_percent":101}, {"resting_lvotg_mmhg":-1},
                 {"age_years":float("nan")}, {"hcm_or_scd_family_history":True}):
        with pytest.raises(ValueError):
            PatientPathwayPayload(inputs=data)
    with pytest.raises(ValueError):
        PatientPathwayPayload(inputs={"max_lv_wall_thickness_mm":2}, units={"max_lv_wall_thickness_mm":"cm"})
    patient = {"confirmed_hcm":False,"hcm_family_history":True}
    assert evaluate_single_golden_rule("HCM-G09", patient)["status"] == "NOT_APPLICABLE"
    patient.update(confirmed_hcm=True, prior_arrest_vf_unstable_sustained_vt=False)
    assert evaluate_single_golden_rule("HCM-G09", patient)["status"] == "INSUFFICIENT_DATA"
    patient.update(age_years=40)
    assert evaluate_single_golden_rule("HCM-G09", patient)["status"] != "HIT"
    patient.update(scd_family_history=True)
    assert evaluate_single_golden_rule("HCM-G09", patient)["status"] != "HIT"
    patient.update(hcm_scd_first_degree_le50=True)
    assert evaluate_single_golden_rule("HCM-G09", patient)["status"] == "HIT"
