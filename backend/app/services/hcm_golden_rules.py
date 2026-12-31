"""HCM 15 Golden Clinical Pathway Rules & ESC HCM Risk-SCD Quantitative Engine.

Implements the "Human-authored clinical skeleton + Machine-bound guideline evidence
& hospital dictionary coding" (人定骨架，机器填肉) architecture for Hypertrophic
Cardiomyopathy (HCM, I42.200):

- Module A: Screening, Diagnosis & Hemodynamic Subtyping (3 rules: HCM-G01..G03)
- Module B: Phenocopy "Red Flags -> Targeted Workup" Differential Diagnosis (4 rules: HCM-G04..G07)
- Module C: Sudden Cardiac Death (SCD) Risk Stratification & ICD Decision (3 rules: HCM-G08..G10,
            including the exact ESC HCM Risk-SCD 5-year quantitative formula)
- Module D: High-Risk Medication Safety Red-Lines & CMI (Mavacamten) Closed-Loop (5 rules: HCM-G11..G15)

All evaluations strictly follow three-valued clinical logic:
- ``HIT`` (命中)
- ``NO_MATCH`` (未命中)
- ``INSUFFICIENT_DATA`` (资料不足 — missing inputs never default to negative)
- ``NOT_APPLICABLE`` (人群或前置范围不适用)
"""

from __future__ import annotations

import hashlib
import json
import math
import re
from typing import Any

from app.db.database import Database, utc_now
from app.db.schema import ensure_once

SPECIALIST_HCM_CODES = frozenset({"I42.200", "I42.200x002"})

# Standard clinical input dictionary for EMR / Echocardiography / CMR / ECG / Order binding
CLINICAL_INPUT_FIELDS: dict[str, dict[str, Any]] = {
    "age_years": {"label": "年龄", "unit": "岁", "source": "EMR人口学", "type": "number"},
    "symptomatic_obstructive_hcm": {"label": "已核实有症状梗阻性HCM", "unit": "", "source": "EMR诊断", "type": "boolean"},
    "young_population_confirmed": {"label": "已核实为青少年或青年", "unit": "", "source": "EMR人口学", "type": "boolean"},
    "sex": {"label": "性别", "unit": "", "source": "EMR人口学", "type": "enum", "options": ["male", "female"]},
    "confirmed_hcm": {"label": "已确诊HCM", "unit": "", "source": "EMR诊断(I42.200)", "type": "boolean"},
    "hcm_family_history": {"label": "一级亲属HCM家族史", "unit": "", "source": "EMR家族史", "type": "boolean"},
    "hcm_scd_first_degree_le50": {"label": "一级亲属≤50岁时发生归因或可能归因于HCM的猝死", "unit": "", "source": "EMR家族史", "type": "boolean"},
    "recent_arrhythmic_syncope": {"label": "近期疑似心律失常性晕厥（已排除神经源性及流出道梗阻原因）", "unit": "", "source": "EMR病史", "type": "boolean"},
    "scd_family_history": {"label": "一级亲属明确HCM相关猝死家族史", "unit": "", "source": "EMR家族史", "type": "boolean"},
    "sarcomere_pathogenic_variant": {"label": "肌小节致病/可能致病基因变异阳性", "unit": "", "source": "分子遗传报告", "type": "boolean"},
    "unexplained_syncope_6m": {"label": "近6个月内不明原因晕厥", "unit": "", "source": "EMR病史", "type": "boolean"},
    "unexplained_syncope": {"label": "不明原因晕厥", "unit": "", "source": "EMR症状(Z103231)", "type": "boolean"},
    "exertional_dyspnea_or_chest_pain": {"label": "不明原因劳力性呼吸困难或胸痛", "unit": "", "source": "EMR症状(Z101546)", "type": "boolean"},
    "left_sternal_ejection_murmur": {"label": "胸骨左缘3-4肋间喷射性收缩期杂音", "unit": "", "source": "体格检查", "type": "boolean"},
    "ecg_giant_inverted_t_or_q_upright_t": {"label": "心电图前侧壁巨大倒置T波(≥1.0mV)或同导联病理性Q波伴正向T波", "unit": "", "source": "12导联心电图(E100992)", "type": "boolean"},
    "max_lv_wall_thickness_mm": {"label": "舒张末左室最大室壁厚度(MWT)", "unit": "mm", "source": "TTE/CMR结构化指标", "type": "number"},
    "pediatric_wall_thickness_z_score": {"label": "儿童室壁厚度BSA校正Z值", "unit": "SD", "source": "儿童超声报告", "type": "number"},
    "secondary_hypertrophy_excluded": {"label": "已排除足以解释肥厚的负荷或系统性病因", "unit": "", "source": "专科病因核查", "type": "boolean"},
    "resting_lvotg_mmhg": {"label": "静息左室流出道峰值压差(LVOTG)", "unit": "mmHg", "source": "TTE多普勒指标", "type": "number"},
    "valsalva_lvotg_mmhg": {"label": "Valsalva激发后LVOTG", "unit": "mmHg", "source": "超声报告", "type": "number"},
    "exercise_lvotg_mmhg": {"label": "运动负荷后LVOTG", "unit": "mmHg", "source": "运动负荷超声", "type": "number"},
    "provoked_lvotg_mmhg": {"label": "激发/运动负荷后LVOTG峰值", "unit": "mmHg", "source": "激发/负荷超声(E121006)", "type": "number"},
    "refractory_symptoms_on_medical_therapy": {"label": "药物治疗后仍有劳力受限症状", "unit": "", "source": "门诊随访记录", "type": "boolean"},
    "lvef_percent": {"label": "左室射血分数(LVEF)", "unit": "%", "source": "TTE/CMR结构化指标", "type": "number"},
    "left_atrial_diameter_mm": {"label": "左心房前后径(LAD)", "unit": "mm", "source": "TTE结构化指标", "type": "number"},
    "lv_apical_aneurysm": {"label": "左心室心尖室壁瘤", "unit": "", "source": "CMR/造影超声", "type": "boolean"},
    "cmr_lge_percent": {"label": "CMR钆延迟强化(LGE)占左室质量比例", "unit": "%", "source": "CMR定量报告", "type": "number"},
    "holter_nsvt": {"label": "动态心电图非持续性室速(NSVT)", "unit": "", "source": "24-48h Holter(I47.200x007)", "type": "boolean"},
    "prior_arrest_vf_unstable_sustained_vt": {"label": "既往心脏骤停复苏/室颤/导致意识丧失或血流动力学不稳定的持续性室速", "unit": "", "source": "EMR既往事件", "type": "boolean"},
    "prior_septal_reduction_therapy": {"label": "既往已行室间隔减容术", "unit": "", "source": "手术史", "type": "boolean"},
    "ecg_limb_low_voltage_or_mismatch": {"label": "肢体导联低电压或肥厚-电压不匹配", "unit": "", "source": "12导联心电图", "type": "boolean"},
    "biatrial_enlargement_pericardial_effusion": {"label": "双心房扩大伴少量心包积液或颗粒样回声", "unit": "", "source": "TTE结构化指标", "type": "boolean"},
    "carpal_tunnel_or_neuropathy": {"label": "双侧腕管综合征/腰椎管狭窄/周围神经病变", "unit": "", "source": "EMR病史", "type": "boolean"},
    "persistent_mild_troponin_elevation": {"label": "肌钙蛋白持续轻度升高", "unit": "", "source": "LIS检验(S100423)", "type": "boolean"},
    "echo_apical_sparing": {"label": "超声斑点追踪纵向应变心尖保留征", "unit": "", "source": "TTE应变报告", "type": "boolean"},
    "short_pr_without_preexcitation": {"label": "短PR间期(<120ms)不伴预激波或房室传导阻滞", "unit": "", "source": "12导联心电图", "type": "boolean"},
    "fabry_extracardiac_red_flags": {"label": "蛋白尿/肾衰/少汗/肢端灼痛/血管角质瘤", "unit": "", "source": "EMR/LIS尿蛋白", "type": "boolean"},
    "ventricular_preexcitation_wpw": {"label": "心室预激波(WPW综合征)", "unit": "", "source": "12导联心电图", "type": "boolean"},
    "marked_ck_or_transaminase_elevation": {"label": "血清肌酸激酶(CK)/转氨酶显著升高或骨骼肌/智力受累", "unit": "", "source": "LIS生化检验", "type": "boolean"},
    "long_standing_hypertension": {"label": "长期高血压病史", "unit": "", "source": "EMR慢病史(I10.x00x002)", "type": "boolean"},
    "symmetric_lvh_ivs_free_wall_lt_1_3": {"label": "对称性左室肥厚(室间隔/左室游离壁比<1.3)", "unit": "", "source": "TTE结构化指标", "type": "boolean"},
    "clinical_atrial_fibrillation": {"label": "合并临床心房颤动", "unit": "", "source": "EMR诊断(I48.x01)", "type": "boolean"},
    "active_anticoagulation_order": {"label": "当前已开具抗凝治疗(DOAC/华法林/低分子肝素)", "unit": "", "source": "CPOE医嘱", "type": "boolean"},
    "anticoagulation_contraindicated": {"label": "存在明确抗凝出血禁忌证", "unit": "", "source": "EMR禁忌记录", "type": "boolean"},
    "active_vasodilator_or_digoxin_order": {"label": "医嘱含二氢吡啶CCB/硝酸酯/地高辛/大剂量利尿剂/ACEI/ARB", "unit": "", "source": "CPOE处方拦截", "type": "boolean"},
    "active_verapamil_order": {"label": "医嘱拟用或在用维拉帕米", "unit": "", "source": "CPOE处方(D112477)", "type": "boolean"},
    "hypotension_or_resting_severe_dyspnea": {"label": "伴低血压或静息状态严重呼吸困难", "unit": "", "source": "生命体征/症状", "type": "boolean"},
    "active_propafenone_order": {"label": "医嘱拟用或在用普罗帕酮(心律平)", "unit": "", "source": "CPOE处方(D126121)", "type": "boolean"},
    "mavacamten_status": {"label": "玛伐凯泰(CMI)用药阶段", "unit": "", "source": "CPOE处方", "type": "enum", "options": ["none", "initiating", "initiation_phase_12w", "maintenance"]},
    "cyp2c19_strong_or_cyp3a4_mod_strong_inhibitor": {"label": "联用强效CYP2C19抑制剂或中强效CYP3A4抑制剂", "unit": "", "source": "CPOE相互作用", "type": "boolean"},
    "weeks_since_last_echo": {"label": "距上次经胸超声复查周数", "unit": "周", "source": "PACS检查时间", "type": "number"},
}


HCM_GOLDEN_RULE_SPECS: list[dict[str, Any]] = [
    # ── 模块 A：分型与诊断核对（3 条）───────────────────────────────────
    {
        "id": "HCM-G01",
        "module": "diagnosis_subtyping",
        "module_label": "分型与诊断核对",
        "category": "suspected",
        "severity": "RECOMMEND",
        "grade": "Ⅰ, B",
        "title": "疑似 HCM 四类早期线索初筛入口",
        "hemodynamic_subtype": "all",
        "heart_function_stage": "all",
        "care_setting": "outpatient_screening",
        "polarity": "RECOMMEND",
        "population": "尚未确诊 HCM 的就诊患者",
        "required_inputs": [
            "confirmed_hcm",
            "hcm_family_history", "scd_family_history",
            "unexplained_syncope",
            "exertional_dyspnea_or_chest_pain",
            "left_sternal_ejection_murmur",
            "ecg_giant_inverted_t_or_q_upright_t",
        ],
        "logic_summary": "未确诊 HCM 且满足以下任一线索：(1) HCM/早发猝死家族史；(2) 不明原因晕厥或劳力性呼吸困难；(3) 胸骨左缘喷射性收缩期杂音；(4) 心电图前侧壁巨大倒置 T 波或同导联病理性 Q 波伴正向 T 波",
        "action": "触发疑似 HCM 初筛提示：推荐行常规 12 导联心电图及经胸二维/多普勒超声心动图（含静息与 Valsalva 动作）完成初始评估。",
        "evidence_keywords": ["收缩期喷射性杂音和心电图异常", "推荐采用经胸超声心动图进行初始评估"],
    },
    {
        "id": "HCM-G02",
        "module": "diagnosis_subtyping",
        "module_label": "分型与诊断核对",
        "category": "diagnosis",
        "severity": "HIGH",
        "grade": "Ⅰ, B",
        "title": "形态学诊断与 13–14 mm 家系/基因双分支核对（含儿童 Z 值分层）",
        "hemodynamic_subtype": "all",
        "heart_function_stage": "all",
        "care_setting": "outpatient_screening",
        "polarity": "RECOMMEND",
        "population": "成人（≥18 岁）或儿童（<18 岁）超声/CMR 受检者",
        "required_inputs": [
            "age_years",
            "max_lv_wall_thickness_mm",
            "pediatric_wall_thickness_z_score",
            "secondary_hypertrophy_excluded",
            "hcm_family_history",
            "sarcomere_pathogenic_variant",
        ],
        "logic_summary": "排除继发负荷/浸润病因前提下：成人舒张末最大壁厚 ≥15 mm，或 13–14 mm 合并一级亲属家族史/致病肌小节基因阳性；儿童按 BSA 校正室壁厚度 Z 值 >2",
        "action": "满足 HCM 临床形态学诊断标准：提示专科医生确认舒张末期测量规范与继发病因排除记录，切勿将此形态阈值与乏力等症状做 AND 过滤。",
        "evidence_keywords": ["左心室舒张末任意节段室壁厚度≥15 mm", "13~14 mm", "Z 值＞2"],
    },
    {
        "id": "HCM-G03",
        "module": "diagnosis_subtyping",
        "module_label": "分型与诊断核对",
        "category": "subtype",
        "severity": "RECOMMEND",
        "grade": "Ⅰ, B",
        "title": "左室流出道梗阻血流动力学分型与激发负荷超声指征",
        "hemodynamic_subtype": "all",
        "heart_function_stage": "all",
        "care_setting": "outpatient_screening",
        "polarity": "RECOMMEND",
        "population": "成人确诊 HCM 患者",
        "required_inputs": [
            "confirmed_hcm", "age_years", "valsalva_lvotg_mmhg", "exercise_lvotg_mmhg",
            "resting_lvotg_mmhg",
            "provoked_lvotg_mmhg",
            "refractory_symptoms_on_medical_therapy",
        ],
        "logic_summary": "静息 LVOTG ≥30 mmHg 判为静息梗阻型(oHCM)；静息 <30 且激发 ≥30 mmHg 判为隐匿梗阻型；静息不足50 mmHg 时分开核对 Valsalva 和运动负荷结果，缺项不视为阴性。",
        "action": "核实压差测量方式及适用条件，结合症状和检查禁忌由专科复核。",
        "evidence_keywords": ["静息梗阻性和隐匿梗阻性", "LVOTG<50mmHg且药物治疗效果不佳"],
    },
    # ── 模块 B：拟态病“红旗征 → 靶向检验”鉴别（4 条）────────────────────
    {
        "id": "HCM-G04",
        "module": "phenocopy_differential",
        "module_label": "拟态病红旗征鉴别",
        "category": "differential",
        "target_disease_name": "心脏淀粉样变性",
        "target_disease_code": "E85.400x028+I43.1*",
        "severity": "HIGH",
        "grade": "Ⅰ, B",
        "title": "心脏淀粉样变（ATTR-CM / AL-CM）多维红旗征筛查",
        "hemodynamic_subtype": "all",
        "heart_function_stage": "all",
        "care_setting": "outpatient_screening",
        "polarity": "RECOMMEND",
        "population": "成人左室壁增厚（≥12 mm）受检者",
        "required_inputs": [
            "max_lv_wall_thickness_mm",
            "ecg_limb_low_voltage_or_mismatch",
            "biatrial_enlargement_pericardial_effusion",
            "carpal_tunnel_or_neuropathy",
            "persistent_mild_troponin_elevation",
            "echo_apical_sparing",
        ],
        "logic_summary": "左室壁增厚（疑诊或鉴别 HCM 场景）合并任一红旗征：肢体导联低电压/电压-质量不匹配、双房大伴心包积液或颗粒回声、双侧腕管综合征/神经病变、肌钙蛋白持续轻度升高、超声纵向应变心尖保留征",
        "action": "高度警惕心脏淀粉样变（ATTR/AL）：一键推荐【血清游离轻链 κ/λ (L104375/L104376) + 血尿免疫固定电泳 (L104883) + 99mTc-PYP 核素心肌显像 + CMR LGE/T1 mapping】。",
        "evidence_keywords": ["肢体导联低电压", "99Tcm-PYP显像", "免疫固定电泳"],
    },
    {
        "id": "HCM-G05",
        "module": "phenocopy_differential",
        "module_label": "拟态病红旗征鉴别",
        "category": "differential",
        "target_disease_name": "法布里病",
        "target_disease_code": "E75.205",
        "severity": "HIGH",
        "grade": "Ⅰ, C",
        "title": "法布雷病（Fabry）红旗征与性别分层靶向检验",
        "hemodynamic_subtype": "all",
        "heart_function_stage": "all",
        "care_setting": "outpatient_screening",
        "polarity": "RECOMMEND",
        "population": "左室壁增厚（疑诊或鉴别 HCM 场景）受检者",
        "required_inputs": [
            "sex",
            "max_lv_wall_thickness_mm",
            "short_pr_without_preexcitation",
            "fabry_extracardiac_red_flags",
        ],
        "logic_summary": "左室肥厚（疑诊或鉴别 HCM 场景）合并短 PR 间期(不伴预激)/传导阻滞，或合并蛋白尿/肾衰/少汗/肢端灼痛/血管角质瘤等心外红旗征",
        "action": "提示排查法布雷病（X 连锁）：按性别分层推荐——男性检测【α-半乳糖苷酶 A 活性 + GLA 基因】；女性因酶活性常在正常范围，必须直接行【GLA 基因测序】+ 血浆 Lyso-GL-3。",
        "evidence_keywords": ["法布雷病", "短PR", "α-半乳糖苷酶A"],
    },
    {
        "id": "HCM-G06",
        "module": "phenocopy_differential",
        "module_label": "拟态病红旗征鉴别",
        "category": "differential",
        "target_disease_name": "Danon病",
        "target_disease_code": "E74.000x016+I43.1*",
        "severity": "HIGH",
        "grade": "Ⅰ, C",
        "title": "糖原贮积与代谢心肌病（Danon 病 / PRKAG2 综合征）红旗征筛查",
        "hemodynamic_subtype": "all",
        "heart_function_stage": "all",
        "care_setting": "outpatient_screening",
        "polarity": "RECOMMEND",
        "population": "青少年或青年显著心肌肥厚受检者",
        "required_inputs": [
            "max_lv_wall_thickness_mm",
            "ventricular_preexcitation_wpw",
            "marked_ck_or_transaminase_elevation",
        ],
        "logic_summary": "青少年或青年心肌肥厚合并心室预激波（WPW）或同时伴血清肌酸激酶(CK)/转氨酶升高、骨骼肌无力或智力受累",
        "action": "提示重点鉴别 Danon 病（LAMP2 基因）与 PRKAG2 心脏综合征：推荐含 LAMP2、PRKAG2、GAA 的多基因深度靶向测序及肌酶谱核查，不可仅归为普通肌小节 HCM。",
        "evidence_keywords": ["心室预激波", "糖原贮积病", "Danon"],
    },
    {
        "id": "HCM-G07",
        "module": "phenocopy_differential",
        "module_label": "拟态病红旗征鉴别",
        "category": "differential",
        "target_disease_name": "高血压",
        "target_disease_code": "I10.x00x002",
        "severity": "RECOMMEND",
        "grade": "Ⅱa, C",
        "title": "高血压性心脏肥厚与 HCM 共病重叠纵向鉴别",
        "hemodynamic_subtype": "all",
        "heart_function_stage": "all",
        "care_setting": "outpatient_screening",
        "polarity": "RECOMMEND",
        "population": "合并长期高血压的左室壁增厚（≤15 mm）成人",
        "required_inputs": [
            "max_lv_wall_thickness_mm",
            "long_standing_hypertension",
            "symmetric_lvh_ivs_free_wall_lt_1_3",
        ],
        "logic_summary": "成人室壁厚度 ≤15 mm + 长期高血压病史 + 对称性肥厚（室间隔/左室游离壁厚度比 <1.3）",
        "action": "提示高血压性肥厚鉴别路径：高血压与 HCM 常并存，严禁单凭高血压史排除 HCM；建议严格控压 6–12 个月后复查超声观察肥厚是否消退，并结合 CMR LGE 与致病基因辅助鉴别。",
        "evidence_keywords": ["长期的高血压病史", "6~12 个月"],
    },
    # ── 模块 C：SCD 心脏性猝死风险分层与 ICD 决策（3 条）─────────────────
    {
        "id": "HCM-G08",
        "module": "scd_risk_icd",
        "module_label": "SCD猝死分层与ICD",
        "category": "risk",
        "severity": "CRITICAL",
        "grade": "Ⅰ, B",
        "title": "ICD 二级预防强指征核查",
        "hemodynamic_subtype": "all",
        "heart_function_stage": "all",
        "care_setting": "routine_management",
        "polarity": "RECOMMEND",
        "population": "所有确诊 HCM 患者",
        "required_inputs": ["confirmed_hcm", "prior_arrest_vf_unstable_sustained_vt"],
        "logic_summary": "确诊 HCM 且既往发生过心脏骤停复苏、室颤（VF）或导致意识丧失/血流动力学不稳定的持续性室速（VT）",
        "action": "【Ⅰ类强推荐】满足 SCD 二级预防绝对指征：推荐立即由电生理专科评估植入 ICD（经静脉或全皮下 ICD）。",
        "evidence_keywords": ["心脏骤停", "SCD二级预防", "植入型心律转复除颤器"],
    },
    {
        "id": "HCM-G09",
        "module": "scd_risk_icd",
        "module_label": "SCD猝死分层与ICD",
        "category": "risk",
        "severity": "HIGH",
        "grade": "Ⅱa, B",
        "title": "成人 SCD 一级预防五大主要高危因素与 CMR/Holter 修饰因子分层",
        "hemodynamic_subtype": "all",
        "heart_function_stage": "all",
        "care_setting": "routine_management",
        "polarity": "RECOMMEND",
        "population": "≥16 岁无既往心脏骤停/室颤史的 HCM 患者",
        "required_inputs": [
            "age_years",
            "confirmed_hcm",
            "prior_arrest_vf_unstable_sustained_vt",
            "max_lv_wall_thickness_mm",
            "hcm_scd_first_degree_le50",
            "recent_arrhythmic_syncope",
            "lv_apical_aneurysm",
            "lvef_percent",
            "holter_nsvt",
            "cmr_lge_percent",
        ],
        "logic_summary": "五大主要高危因素（最大壁厚 ≥30 mm、一级亲属≤50岁时发生HCM相关或疑似相关猝死、近期疑似心律失常性晕厥、左室心尖室壁瘤、终末期 LVEF <50%）命中 ≥1 项为Ⅱa 类 ICD 指征；无主要因素但合并 NSVT 或 CMR 广泛 LGE ≥15% 为Ⅱb 类修饰评估",
        "action": "输出一级预防主要高危因素清单与 CMR LGE / Holter NSVT 修饰结论，启动医患共享决策（SDM）评估 ICD 一级预防获益。",
        "evidence_keywords": ["左心室壁最大厚度≥30mm", "心尖室壁瘤", "LGE定量≥左心室质量的15%"],
    },
    {
        "id": "HCM-G10",
        "module": "scd_risk_icd",
        "module_label": "SCD猝死分层与ICD",
        "category": "risk",
        "severity": "HIGH",
        "grade": "Ⅰ, B",
        "title": "ESC HCM Risk-SCD 5 年猝死风险定量计算模型",
        "hemodynamic_subtype": "all",
        "heart_function_stage": "all",
        "care_setting": "routine_management",
        "polarity": "RECOMMEND",
        "population": "≥16 岁、无既往室颤/骤停、非减容术后、壁厚 ≤35 mm 的成人 HCM",
        "required_inputs": [
            "age_years",
            "max_lv_wall_thickness_mm",
            "left_atrial_diameter_mm",
            "resting_lvotg_mmhg",
            "scd_family_history",
            "holter_nsvt",
            "unexplained_syncope_6m",
        ],
        "logic_summary": "代入年龄、MWT、左房内径、最大 LVOTG、SCD 家族史、NSVT、近6个月不明原因晕厥计算 5 年 SCD 风险：<4% 低危，4%–<6% 中危（Ⅱb 类可考虑 ICD），≥6% 高危（Ⅱa 类应考虑 ICD）",
        "action": "自动输出精确 5 年猝死概率百分比与风险分层等级；任何必需超声或 Holter 参数缺失时严格返回「资料不足」并列出待补查项。",
        "evidence_keywords": ["HCM Risk-SCD", "每1~2 年进行系统的、全面的非侵入性的SCD 风险评估"],
    },
    # ── 模块 D：高危用药安全红线与靶向药闭环（5 条）─────────────────────
    {
        "id": "HCM-G11",
        "module": "medication_safety",
        "module_label": "高危用药安全红线",
        "category": "medication",
        "severity": "CRITICAL",
        "grade": "Ⅲ, C",
        "title": "梗阻性 HCM 扩血管药与地高辛/大剂量利尿剂处方强拦截",
        "hemodynamic_subtype": "resting_obstruction",
        "heart_function_stage": "preserved_ef",
        "care_setting": "routine_management",
        "polarity": "CONTRAINDICATED",
        "population": "静息或激发 LVOTG ≥30 mmHg 且 LVEF ≥50% 的梗阻性 HCM 患者",
        "required_inputs": [
            "resting_lvotg_mmhg",
            "lvef_percent",
            "active_vasodilator_or_digoxin_order",
        ],
        "logic_summary": "存在静息或激发流出道梗阻（最大 LVOTG ≥30 mmHg）且非终末期 HFrEF（LVEF ≥50%），处方中含二氢吡啶类 CCB、硝酸酯类、ACEI/ARB、地高辛或大剂量利尿剂",
        "action": "【Ⅲ类有害处方强拦截】梗阻性 HCM 使用扩血管药、正性肌力药（地高辛）或过度利尿会显著加重 SAM 征与流出道压差，诱发晕厥或低血压休克！建议停用并改用 β 受体阻滞剂或非二氢吡啶类 CCB。",
        "evidence_keywords": ["二氢吡啶钙拮抗剂", "地高辛或大剂量利尿剂可能有害", "加重流出道梗阻"],
    },
    {
        "id": "HCM-G12",
        "module": "medication_safety",
        "module_label": "高危用药安全红线",
        "category": "medication",
        "severity": "CRITICAL",
        "grade": "Ⅲ, C",
        "title": "极重度流出道梗阻伴低血压或静息严重呼吸困难的维拉帕米风险核查",
        "hemodynamic_subtype": "severe_obstruction_crisis",
        "heart_function_stage": "all",
        "care_setting": "routine_management",
        "polarity": "CONTRAINDICATED",
        "population": "静息 LVOTG >100 mmHg 且伴低血压或静息严重呼吸困难的成人 oHCM 患者",
        "required_inputs": [
            "resting_lvotg_mmhg",
            "hypotension_or_resting_severe_dyspnea",
            "active_verapamil_order",
        ],
        "logic_summary": "静息 LVOTG >100 mmHg 且伴低血压或静息严重呼吸困难，医嘱拟用或在用维拉帕米",
        "action": "极重度梗阻伴低血压或静息严重呼吸困难时，维拉帕米可能有害，请专科复核。",
        "evidence_keywords": ["LVOTG >100 mmHg", "维拉帕米可能有害"],
    },
    {
        "id": "HCM-G13",
        "module": "medication_safety",
        "module_label": "高危用药安全红线",
        "category": "treatment",
        "severity": "CRITICAL",
        "grade": "Ⅰ, A",
        "title": "HCM 合并临床房颤强制抗凝闭环核查（豁免 CHA₂DS₂-VASc 评分限制）",
        "hemodynamic_subtype": "all",
        "heart_function_stage": "all",
        "care_setting": "routine_management",
        "polarity": "RECOMMEND",
        "population": "合并临床心房颤动的成人 HCM 患者",
        "required_inputs": [
            "confirmed_hcm",
            "clinical_atrial_fibrillation",
            "active_anticoagulation_order",
            "anticoagulation_contraindicated",
        ],
        "logic_summary": "确诊 HCM + 合并临床心房颤动 + 当前无有效抗凝医嘱 + 无明确出血禁忌证（不论 CHA₂DS₂-VASc 评分高低）",
        "action": "【Ⅰ类抗凝漏开提醒】HCM 合并临床房颤卒中风险极高，无需计算 CHA₂DS₂-VASc 评分（即使 0 分亦须抗凝）！在评估出血风险后推荐一线启动直接口服抗凝药（DOAC），二线维生素 K 拮抗剂（妊娠期按孕周个体化抗凝）。",
        "evidence_keywords": ["无论CHA2DS2-VASc评分情况", "直接口服抗凝剂作为一线选择"],
    },
    {
        "id": "HCM-G14",
        "module": "medication_safety",
        "module_label": "高危用药安全红线",
        "category": "medication",
        "severity": "CRITICAL",
        "grade": "Ⅲ, B",
        "title": "HCM 合并临床房颤的普罗帕酮处方核查",
        "hemodynamic_subtype": "all",
        "heart_function_stage": "all",
        "care_setting": "routine_management",
        "polarity": "CONTRAINDICATED",
        "population": "合并临床房颤的成人 HCM 患者",
        "required_inputs": [
            "confirmed_hcm",
            "active_propafenone_order",
        ],
        "logic_summary": "确诊 HCM 合并临床房颤且医嘱拟用或在用盐酸普罗帕酮（心律平）",
        "action": "HCM 合并房颤时一般禁用普罗帕酮，请复核节律控制处方。",
        "evidence_keywords": ["心律平禁用", "1∶1下传", "急性恶性血流动力学改变"],
    },
    {
        "id": "HCM-G15",
        "module": "medication_safety",
        "module_label": "高危用药安全红线",
        "category": "medication",
        "severity": "CRITICAL",
        "grade": "Ⅰ, B (2024共识/说明书安全红线)",
        "title": "心肌肌球蛋白抑制剂（玛伐凯泰 Mavacamten）LVEF<50% 停药与监测闭环",
        "hemodynamic_subtype": "resting_obstruction",
        "heart_function_stage": "cmi_initiation_ef55",
        "care_setting": "routine_management",
        "polarity": "CAUTION",
        "population": "拟启动或正在使用玛伐凯泰的成人有症状梗阻性 HCM 患者",
        "required_inputs": [
            "mavacamten_status",
            "lvef_percent",
            "cyp2c19_strong_or_cyp3a4_mod_strong_inhibitor",
            "weeks_since_last_echo",
        ],
        "logic_summary": "(1) 拟启动时 LVEF <55% 禁止启动；(2) 用药期任意复查 LVEF <50% 必须立即暂停给药；(3) 联用强效 CYP2C19 或中强效 CYP3A4 抑制剂触发禁忌/减量拦截；(4) 初始期 >4 周或维持期 >12 周未复查超声触发闭环提醒",
        "action": "执行玛伐凯泰全周期安全闭环：核验 LVEF 安全阈值（启动 ≥55%、维持 ≥50%）、CYP2C19/3A4 药物相互作用及初始每 4 周（4、8、12 周）/ 维持每 12 周超声心动图监测。",
        "evidence_keywords": ["玛伐凯泰初始治疗阶段", "玛伐凯泰药物维持阶段", "CMI初始治疗阶段"],
    },
]


def has_specialist_golden_pack(disease_code: str | None = "", disease_name: str | None = "") -> bool:
    code = str(disease_code or "").strip()
    if code:
        return code in SPECIALIST_HCM_CODES
    name = str(disease_name or "").strip()
    return name in ("肥厚型心肌病", "肥厚性心肌病")


def validate_patient(patient, units=None):
    for key, unit in (units or {}).items():
        if key not in patient or unit != CLINICAL_INPUT_FIELDS.get(key, {}).get("unit"):
            raise ValueError(f"{key} 单位不匹配")
    for key, value in patient.items():
        meta = CLINICAL_INPUT_FIELDS.get(key)
        if not meta:
            raise ValueError(f"未知指标 {key}")
        if value is None:
            continue
        if meta["type"] == "number":
            low, high = {"岁": (0, 130), "%": (0, 100), "mm": (0.01, 200),
                         "mmHg": (0, 500), "SD": (-30, 30), "周": (0, 7000)}[meta["unit"]]
            valid = type(value) in (float, int) and low <= value <= high and math.isfinite(value)
        elif meta["type"] == "boolean":
            valid = type(value) is bool
        else:
            valid = value in meta["options"]
        if not valid:
            raise ValueError(f"{key} 类型或范围错误，单位 {meta['unit']}")
    return patient


def calculate_esc_hcm_risk_scd(patient: dict[str, Any]) -> dict[str, Any]:
    """Exact ESC HCM Risk-SCD 5-year Sudden Cardiac Death probability calculator.

    Reference: O'Mahony C, et al. Eur Heart J 2014;35:2010-2020 & ESC 2023 / Chinese 2023 HCM Guidelines.
    Strictly preserves three-valued logic: missing clinical parameters return ``INSUFFICIENT_DATA``.
    """
    validate_patient(patient)
    if patient.get("confirmed_hcm") is False:
        return {"status":"NOT_APPLICABLE","reason":"未确诊HCM","risk_5y_percent":None,"tier":"OUT_OF_SCOPE","missing_fields":[]}
    if patient.get("prior_arrest_vf_unstable_sustained_vt") is True:
        return {
            "status": "NOT_APPLICABLE",
            "reason": "既往事件超出一级预防评分适用范围。",
            "risk_5y_percent": None,
            "tier": "SECONDARY_PREVENTION_CLASS_I",
            "missing_fields": [],
        }
    if patient.get("prior_septal_reduction_therapy") is True:
        return {
            "status": "NOT_APPLICABLE",
            "reason": "ESC HCM Risk-SCD 公式未在室间隔切除/消融减容术后人群中校准，需结合临床主要高危因素（HCM-G09）个体化评估。",
            "risk_5y_percent": None,
            "tier": "OUT_OF_SCOPE",
            "missing_fields": [],
        }

    age = patient.get("age_years")
    if age is not None and float(age) < 16:
        return {
            "status": "NOT_APPLICABLE",
            "reason": "年龄 <16 岁儿童不适用成人 HCM Risk-SCD 公式，请切换至儿童专属 HCM Risk-Kids / PRIMACY 模型（基于 BSA 校正 Z 值）。",
            "risk_5y_percent": None,
            "tier": "PEDIATRIC_USE_RISK_KIDS",
            "missing_fields": [],
        }

    required_keys = [
        "confirmed_hcm", "prior_arrest_vf_unstable_sustained_vt", "prior_septal_reduction_therapy",
        "age_years",
        "max_lv_wall_thickness_mm",
        "left_atrial_diameter_mm",
        "resting_lvotg_mmhg",
        "scd_family_history",
        "holter_nsvt",
        "unexplained_syncope_6m",
    ]
    missing = [k for k in required_keys if patient.get(k) is None]
    if missing:
        return {
            "status": "INSUFFICIENT_DATA",
            "reason": "缺少计算 ESC HCM Risk-SCD 所需的必需指标："
            + "、".join(CLINICAL_INPUT_FIELDS[k]["label"] for k in missing),
            "risk_5y_percent": None,
            "tier": "UNKNOWN",
            "missing_fields": missing,
        }

    age_f = float(patient["age_years"])
    mwt = float(patient["max_lv_wall_thickness_mm"])
    lad = float(patient["left_atrial_diameter_mm"])
    rest_g = float(patient["resting_lvotg_mmhg"])
    prov_g = float(patient["provoked_lvotg_mmhg"]) if patient.get("provoked_lvotg_mmhg") is not None else rest_g
    max_lvotg = max(rest_g, prov_g)

    caveats: list[str] = []
    if mwt > 35:
        return {"status": "NOT_APPLICABLE", "reason": "最大壁厚超出模型适用范围",
                "risk_5y_percent": None, "tier": "OUT_OF_SCOPE", "missing_fields": [],
                "caveats": ["最大壁厚 >35 mm"]}
    if mwt < 10:
        return {
            "status": "NOT_APPLICABLE",
            "reason": "最大室壁厚度 <10 mm 未达成人 HCM Risk-SCD 模型输入下限（10–35 mm）。",
            "risk_5y_percent": None,
            "tier": "OUT_OF_SCOPE",
            "missing_fields": [],
        }

    fam = 1.0 if bool(patient["scd_family_history"]) else 0.0
    nsvt = 1.0 if bool(patient["holter_nsvt"]) else 0.0
    syncope = 1.0 if bool(patient["unexplained_syncope_6m"]) else 0.0

    pi = (
        0.15939858 * mwt
        - 0.00294271 * (mwt ** 2)
        + 0.0259082 * lad
        + 0.00446131 * max_lvotg
        + 0.4583082 * fam
        + 0.82639195 * nsvt
        + 0.71650361 * syncope
        - 0.01799934 * age_f
    )
    risk = 1.0 - (0.998 ** math.exp(pi))
    pct = round(risk * 100.0, 2)

    if risk >= 0.06:
        tier = "HIGH_RISK_GE_6"
        recommendation = f"5 年 SCD 风险 {pct}%（≥6% 高危）：应考虑植入 ICD 进行一级预防（Ⅱa, B）。"
    elif risk >= 0.04:
        tier = "INTERMEDIATE_4_TO_6"
        recommendation = f"5 年 SCD 风险 {pct}%（4%–<6% 中危）：可结合 CMR LGE ≥15%、心尖室壁瘤或 LVEF <50% 综合考虑植入 ICD（Ⅱb, B）。"
    else:
        tier = "LOW_RISK_LT_4"
        recommendation = f"5 年 SCD 风险 {pct}%（<4% 低危）：一般不单凭评分推荐 ICD，仍需核对是否合并心尖室壁瘤、LVEF <50% 或广泛 LGE（HCM-G09）。"

    return {
        "status": "HIT" if risk >= 0.04 else "NO_MATCH",
        "prognostic_index": round(pi, 4),
        "risk_5y_percent": pct,
        "max_lvotg_used_mmhg": max_lvotg,
        "tier": tier,
        "recommendation": recommendation,
        "caveats": caveats,
        "missing_fields": [],
    }


def evaluate_single_golden_rule(rule_id: str, patient: dict[str, Any]) -> dict[str, Any]:
    """Evaluate one HCM golden rule against a structured patient context using 3-valued logic."""
    spec = next((r for r in HCM_GOLDEN_RULE_SPECS if r["id"] == rule_id), None)
    if spec is None:
        raise ValueError(f"未知的 HCM 黄金规则 ID: {rule_id}")

    def _missing(*keys: str) -> list[str]:
        return [k for k in keys if patient.get(k) is None]

    def _resp(status: str, summary: str, *, triggered: list[str] | None = None, missing: list[str] | None = None, extra: dict[str, Any] | None = None) -> dict[str, Any]:
        payload = {
            "rule_id": spec["id"],
            "title": spec["title"],
            "module": spec["module"],
            "module_label": spec["module_label"],
            "category": spec["category"],
            "severity": spec["severity"],
            "polarity": spec["polarity"],
            "grade": spec["grade"],
            "status": status,  # HIT | NO_MATCH | INSUFFICIENT_DATA | NOT_APPLICABLE
            "summary": summary,
            "recommended_action": spec["action"] if status == "HIT" else "",
            "triggered_factors": triggered or [],
            "missing_fields": missing or [],
            "missing_labels": [CLINICAL_INPUT_FIELDS[k]["label"] for k in (missing or []) if k in CLINICAL_INPUT_FIELDS],
        }
        if extra:
            payload.update(extra)
        return payload

    validate_patient(patient)
    if rule_id in {"HCM-G04", "HCM-G07"}:
        if patient.get("age_years") is None:
            return _resp("INSUFFICIENT_DATA", "需核实成人适用范围", missing=["age_years"])
        if patient["age_years"] < 18:
            return _resp("NOT_APPLICABLE", "仅限成人")
    if rule_id == "HCM-G06":
        if patient.get("young_population_confirmed") is None:
            return _resp("INSUFFICIENT_DATA", "需核实青少年或青年适用范围", missing=["young_population_confirmed"])
        if not patient["young_population_confirmed"]:
            return _resp("NOT_APPLICABLE", "超出青少年或青年范围")
    if rule_id in {"HCM-G03", "HCM-G08", "HCM-G09", "HCM-G10", "HCM-G11", "HCM-G12", "HCM-G13", "HCM-G14", "HCM-G15"}:
        if patient.get("confirmed_hcm") is False:
            return _resp("NOT_APPLICABLE", "未确诊HCM")
        required = ["confirmed_hcm", "age_years"]
        if rule_id in {"HCM-G09", "HCM-G10"}:
            required.append("prior_arrest_vf_unstable_sustained_vt")
        missing = _missing(*required)
        if missing:
            return _resp("INSUFFICIENT_DATA", "请补充适用人群信息", missing=missing)
        if patient["age_years"] < (16 if rule_id in {"HCM-G09", "HCM-G10"} else 18):
            return _resp("NOT_APPLICABLE", "超出当前规则年龄范围")

    # ── HCM-G01: Early Screening Entry ──
    if rule_id == "HCM-G01":
        if patient.get("confirmed_hcm") is None:
            return _resp("INSUFFICIENT_DATA", "需核实确诊状态", missing=["confirmed_hcm"])
        if patient.get("confirmed_hcm") is True:
            return _resp("NOT_APPLICABLE", "患者已确诊 HCM，跳过初筛入口规则。")
        clue_keys = [
            ("hcm_family_history", "一级亲属HCM家族史"),
            ("scd_family_history", "HCM相关猝死家族史"),
            ("unexplained_syncope", "不明原因晕厥"),
            ("exertional_dyspnea_or_chest_pain", "不明原因劳力性呼吸困难/胸痛"),
            ("left_sternal_ejection_murmur", "胸骨左缘喷射性收缩期杂音"),
            ("ecg_giant_inverted_t_or_q_upright_t", "特征性异常心电图(巨大倒置T波或同导联Q+正向T波)"),
        ]
        hits = [label for k, label in clue_keys if patient.get(k) is True]
        if hits:
            return _resp("HIT", f"命中疑似 HCM 早期筛查线索：{ '、'.join(hits) }。", triggered=hits)
        miss = [k for k, _ in clue_keys if patient.get(k) is None]
        if miss:
            return _resp("INSUFFICIENT_DATA", "当前无阳性初筛线索，但部分病史/查体/心电图记录缺失。", missing=miss)
        return _resp("NO_MATCH", "四类疑似 HCM 初筛线索均为明确阴性。")

    # ── HCM-G02: Morphological Diagnosis & 13-14mm Family/Genetic Dual-Branch ──
    if rule_id == "HCM-G02":
        age = patient.get("age_years")
        if age is None:
            return _resp("INSUFFICIENT_DATA", "缺少患者年龄，无法区分成人（毫米绝对阈值）与儿童（BSA Z 值）诊断标准。", missing=["age_years"])
        if float(age) < 18:
            miss = _missing("pediatric_wall_thickness_z_score", "secondary_hypertrophy_excluded")
            if miss:
                return _resp("INSUFFICIENT_DATA", "儿童形态学核对缺少室壁厚度 Z 值或继发病因排除记录。", missing=miss)
            z = float(patient["pediatric_wall_thickness_z_score"])
            excl = bool(patient["secondary_hypertrophy_excluded"])
            if z > 2.0 and excl:
                return _resp("HIT", f"儿童左室壁厚度 BSA 校正 Z 值 = {z} (>2) 且已排除继发负荷/系统病因，符合儿童 HCM 诊断标准。", triggered=[f"室壁厚度 Z 值={z} (>2)", "已排除继发病因"])
            return _resp("NO_MATCH", f"儿童室壁厚度 Z 值 = {z} 或尚未排除继发负荷病因，未达儿童 HCM 确诊标准。")

        mwt = patient.get("max_lv_wall_thickness_mm")
        if mwt is None:
            return _resp("INSUFFICIENT_DATA", "缺少超声/CMR 舒张末左室最大室壁厚度(mm)。", missing=["max_lv_wall_thickness_mm"])
        mwt_f = float(mwt)
        if mwt_f < 13.0:
            return _resp("NO_MATCH", f"成人舒张末最大室壁厚度 {mwt_f} mm (<13 mm)，未达 HCM 形态学诊断界值。")
        if patient.get("secondary_hypertrophy_excluded") is False:
            return _resp("NO_MATCH", "存在足以解释室壁增厚的其他已知心血管/系统性病因，不能直接诊断原发性 HCM。")
        if mwt_f >= 15.0:
            if patient.get("secondary_hypertrophy_excluded") is None:
                return _resp("INSUFFICIENT_DATA", f"最大室壁厚度已达 {mwt_f} mm (≥15 mm)，但缺少“已排除其他肥厚病因”的核查确认。", triggered=[f"最大室壁厚度 {mwt_f} mm (≥15 mm)"], missing=["secondary_hypertrophy_excluded"])
            return _resp("HIT", f"成人舒张末最大室壁厚度 {mwt_f} mm (≥15 mm) 且已排除继发病因，符合成人 HCM 临床诊断标准。", triggered=[f"最大室壁厚度 {mwt_f} mm (≥15 mm)", "已排除其他肥厚病因"])
        # Borderline 13 - 14.9 mm branch
        fam_pos = patient.get("hcm_family_history") is True
        gen_pos = patient.get("sarcomere_pathogenic_variant") is True
        if fam_pos or gen_pos:
            if patient.get("secondary_hypertrophy_excluded") is None:
                return _resp("INSUFFICIENT_DATA", f"临界室壁厚度 {mwt_f} mm 合并家系/基因阳性，但需确认已排除继发肥厚病因。", missing=["secondary_hypertrophy_excluded"])
            factors = [f"临界室壁厚度 {mwt_f} mm (13–14 mm)"]
            if fam_pos:
                factors.append("HCM 家族史阳性")
            if gen_pos:
                factors.append("致病肌小节基因变异阳性")
            return _resp("HIT", f"成人临界室壁厚度 {mwt_f} mm 合并家系/致病基因证据且排除其他病因，符合 HCM 诊断标准。", triggered=factors)
        miss = _missing("hcm_family_history", "sarcomere_pathogenic_variant")
        if miss:
            return _resp("INSUFFICIENT_DATA", f"成人临界室壁厚度 {mwt_f} mm (13–14 mm)，需补充家族史与致病基因检测结果方可判定。", missing=miss)
        return _resp("NO_MATCH", f"成人临界室壁厚度 {mwt_f} mm (13–14 mm)，且无 HCM 家族史及致病基因变异，未满足诊断标准。")

    # ── HCM-G03: LVOTO Hemodynamic Subtyping & Provocation Echo Indication ──
    if rule_id == "HCM-G03":
        rest = patient.get("resting_lvotg_mmhg")
        if rest is None:
            return _resp("INSUFFICIENT_DATA", "缺少静息左室流出道峰值压差(LVOTG)。", missing=["resting_lvotg_mmhg"])
        valsalva = patient.get("valsalva_lvotg_mmhg")
        exercise = patient.get("exercise_lvotg_mmhg")
        values = [v for v in (valsalva, exercise, patient.get("provoked_lvotg_mmhg")) if v is not None]
        peak = max([rest, *values])
        refractory = patient.get("refractory_symptoms_on_medical_therapy") is True
        follow_up = []
        if peak < 50 and exercise is None:
            if valsalva is None and not values:
                follow_up.append("核对 Valsalva 激发结果")
            if refractory and (valsalva is not None or not values):
                follow_up.append("症状持续且药物疗效不佳，请评估运动负荷超声适用性")
        threshold = True if peak >= 50 else (None if follow_up or not values else False)
        extra = {"reaches_srt_gradient_50": threshold,
                 "follow_up": follow_up, "peak_lvotg_mmhg": peak}
        if rest >= 30:
            subtype, label = "resting_obstruction", "静息梗阻"
        elif peak >= 30:
            subtype, label = "latent_obstruction", "隐匿梗阻"
        elif not values or (valsalva is not None and exercise is None and refractory):
            missing = "exercise_lvotg_mmhg" if valsalva is not None else "provoked_lvotg_mmhg"
            return _resp("INSUFFICIENT_DATA", "；".join(["尚不能排除隐匿梗阻", *follow_up]),
                         missing=[missing], extra=extra)
        else:
            subtype, label = "non_obstructive", "现有测量未见梗阻"
        factors = [f"{label}，静息 {rest} mmHg，已测峰值 {peak} mmHg"]
        if peak >= 50:
            factors.append("已测峰值达到 50 mmHg 界值")
        return _resp("NO_MATCH" if subtype == "non_obstructive" else "HIT",
                     "；".join(factors + follow_up), triggered=[] if subtype == "non_obstructive" else factors,
                     extra={**extra, "inferred_subtype": subtype})

    # ── HCM-G04: Cardiac Amyloidosis Red Flags ──
    if rule_id == "HCM-G04":
        mwt = patient.get("max_lv_wall_thickness_mm")
        if mwt is None:
            return _resp("INSUFFICIENT_DATA", "缺少左室壁厚度测量值。", missing=["max_lv_wall_thickness_mm"])
        if float(mwt) <= 0:
            return _resp("NOT_APPLICABLE", f"左室最大壁厚 {mwt} mm 无效，未进入心肌肥厚拟态病鉴别路径。")
        flags_map = [
            ("ecg_limb_low_voltage_or_mismatch", "心电图肢体导联低电压或电压-肥厚程度不匹配"),
            ("biatrial_enlargement_pericardial_effusion", "双心房明显扩大伴心包积液/心肌颗粒回声"),
            ("carpal_tunnel_or_neuropathy", "双侧腕管综合征/腰椎管狭窄/周围神经病变"),
            ("persistent_mild_troponin_elevation", "肌钙蛋白持续轻度升高"),
            ("echo_apical_sparing", "超声纵向应变心尖保留征(Apical Sparing)"),
        ]
        hits = [lbl for k, lbl in flags_map if patient.get(k) is True]
        if hits:
            return _resp("HIT", f"左室壁增厚({mwt} mm)合并心脏淀粉样变红旗征：{ '、'.join(hits) }。", triggered=[f"室壁厚度 {mwt} mm", *hits])
        miss = [k for k, _ in flags_map if patient.get(k) is None]
        if miss:
            return _resp("INSUFFICIENT_DATA", "暂未命中淀粉样变阳性红旗征，部分心电/超声应变/检验指标待核。", missing=miss)
        return _resp("NO_MATCH", "五项心脏淀粉样变红旗征均明确阴性。")

    # ── HCM-G05: Fabry Disease Red Flags & Sex-Stratified Testing ──
    if rule_id == "HCM-G05":
        mwt = patient.get("max_lv_wall_thickness_mm")
        if mwt is None:
            return _resp("INSUFFICIENT_DATA", "缺少左室壁厚度测量值。", missing=["max_lv_wall_thickness_mm"])
        if float(mwt) <= 0:
            return _resp("NOT_APPLICABLE", f"左室最大壁厚 {mwt} mm 无效，未进入左室肥厚鉴别路径。")
        hits: list[str] = []
        if patient.get("short_pr_without_preexcitation") is True:
            hits.append("短 PR 间期(<120 ms 不伴预激波)或房室传导受累")
        if patient.get("fabry_extracardiac_red_flags") is True:
            hits.append("心外多系统红旗征(蛋白尿/肾衰/少汗/肢端灼痛/血管角质瘤)")
        if hits:
            sex = patient.get("sex")
            sex_test = (
                "女性患者 α-Gal A 酶活性常正常，必须直接行【GLA 基因测序 + 血浆 Lyso-GL-3】"
                if sex == "female"
                else "男性患者推荐【α-半乳糖苷酶 A 酶活性测定 + GLA 基因测序】"
                if sex == "male"
                else "请按性别选择检验（男性测 α-Gal A 酶活性+GLA 基因；女性直接测 GLA 基因）"
            )
            return _resp("HIT", f"命中法布雷病鉴别红旗征（{ '；'.join(hits) }）：{sex_test}。", triggered=[f"室壁厚度 {mwt} mm", *hits])
        miss = _missing("short_pr_without_preexcitation", "fabry_extracardiac_red_flags")
        if miss:
            return _resp("INSUFFICIENT_DATA", "缺少 PR 间期或肾脏/皮肤神经系统红旗征记录。", missing=miss)
        return _resp("NO_MATCH", "法布雷病心电与心外红旗征均阴性。")

    # ── HCM-G06: Danon / PRKAG2 Glycogen Storage Red Flags ──
    if rule_id == "HCM-G06":
        mwt = patient.get("max_lv_wall_thickness_mm")
        if mwt is None:
            return _resp("INSUFFICIENT_DATA", "缺少左室壁厚度测量值。", missing=["max_lv_wall_thickness_mm"])
        if float(mwt) <= 0:
            return _resp("NOT_APPLICABLE", f"左室最大壁厚 {mwt} mm 无效。")
        wpw = patient.get("ventricular_preexcitation_wpw")
        ck = patient.get("marked_ck_or_transaminase_elevation")
        hits = []
        if wpw is True:
            hits.append("心室预激综合征(WPW)")
        if ck is True:
            hits.append("血清肌酸激酶(CK)/转氨酶显著升高或骨骼肌/认知受累")
        if hits:
            return _resp("HIT", f"显著左室肥厚({mwt} mm)合并 { ' + '.join(hits) }，高度警惕 Danon 病(LAMP2)或 PRKAG2 综合征！", triggered=[f"室壁厚度 {mwt} mm", *hits])
        miss = _missing("ventricular_preexcitation_wpw", "marked_ck_or_transaminase_elevation")
        if miss:
            return _resp("INSUFFICIENT_DATA", "显著肥厚患者尚未完整核查心电预激波与血清肌酸激酶(CK)。", missing=miss)
        return _resp("NO_MATCH", "无心室预激波及肌酶异常。")

    # ── HCM-G07: Hypertensive LVH Overlap ──
    if rule_id == "HCM-G07":
        miss = _missing("max_lv_wall_thickness_mm", "long_standing_hypertension", "symmetric_lvh_ivs_free_wall_lt_1_3")
        if miss:
            return _resp("INSUFFICIENT_DATA", "高血压肥厚重叠鉴别缺少壁厚、高血压病史或对称性比值信息。", missing=miss)
        mwt_f = float(patient["max_lv_wall_thickness_mm"])
        if not (0 < mwt_f <= 15.0):
            return _resp("NO_MATCH", f"室壁厚度 {mwt_f} mm 超出指南所述高血压肥厚常见上限（≤15 mm）。")
        if patient["long_standing_hypertension"] is True and patient["symmetric_lvh_ivs_free_wall_lt_1_3"] is True:
            return _resp("HIT", f"室壁厚度 {mwt_f} mm 伴长期高血压及对称性肥厚(室间隔/左室游离壁 <1.3)：需严格控压 6–12 个月复评超声，切勿单凭高血压史直接排除合并 HCM。", triggered=[f"室壁厚度 {mwt_f} mm", "长期高血压史", "对称性肥厚(室间隔/左室游离壁<1.3)"])
        return _resp("NO_MATCH", "未呈现典型对称性轻中度高血压肥厚灰区特征。")

    # ── HCM-G08: Secondary Prevention ICD (Class I) ──
    if rule_id == "HCM-G08":
        if patient.get("confirmed_hcm") is False:
            return _resp("NOT_APPLICABLE", "非确诊 HCM 患者。")
        miss = _missing("confirmed_hcm", "prior_arrest_vf_unstable_sustained_vt")
        if miss:
            return _resp("INSUFFICIENT_DATA", "缺少确诊状态或既往心脏骤停/室颤/持续性室速病史记录。", missing=miss)
        if patient["prior_arrest_vf_unstable_sustained_vt"] is True:
            return _resp("HIT", "患者既往发生过心脏骤停复苏/室颤/血流动力学不稳定持续性室速，符合 ICD 二级预防Ⅰ类绝对指征！", triggered=["既往心脏骤停/室颤/持续性室速"])
        return _resp("NO_MATCH", "无既往心脏骤停、室颤或持续性室速事件（请继续核对一级预防规则 HCM-G09 与 HCM-G10）。")

    # ── HCM-G09: Primary Prevention Major SCD Risk Factors ──
    if rule_id == "HCM-G09":
        if patient.get("prior_arrest_vf_unstable_sustained_vt") is True:
            return _resp("NOT_APPLICABLE", "已符合二级预防Ⅰ类 ICD 指征（HCM-G08）。")
        age = patient.get("age_years")
        if age is not None and float(age) < 16:
            return _resp("NOT_APPLICABLE", "年龄 <16 岁请采用儿童猝死风险分层模型。")
        major_hits: list[str] = []
        mwt = patient.get("max_lv_wall_thickness_mm")
        if mwt is not None and float(mwt) >= 30.0:
            major_hits.append(f"极重度左室肥厚(最大壁厚 {mwt} mm ≥30 mm)")
        if patient.get("hcm_scd_first_degree_le50") is True:
            major_hits.append("一级亲属≤50岁时发生HCM相关或疑似相关猝死")
        if patient.get("recent_arrhythmic_syncope") is True:
            major_hits.append("近期疑似心律失常性晕厥")
        if patient.get("lv_apical_aneurysm") is True:
            major_hits.append("左心室心尖室壁瘤")
        lvef = patient.get("lvef_percent")
        if lvef is not None and float(lvef) < 50.0:
            major_hits.append(f"左室收缩功能障碍(LVEF {lvef}% <50%)")

        modifiers: list[str] = []
        if patient.get("holter_nsvt") is True:
            modifiers.append("Holter 检出非持续性室速(NSVT)")
        lge = patient.get("cmr_lge_percent")
        if lge is not None and float(lge) >= 15.0:
            modifiers.append(f"CMR 广泛心肌纤维化(LGE {lge}% ≥15%)")

        if major_hits:
            all_f = [*major_hits, *modifiers]
            return _resp("HIT", f"命中成人 SCD 一级预防主要高危因素 {len(major_hits)} 项（{ '、'.join(major_hits) }），属 ICD 植入Ⅱa 类推荐指征！", triggered=all_f, extra={"icd_class": "IIa"})
        if modifiers:
            unknown = _missing("max_lv_wall_thickness_mm", "hcm_scd_first_degree_le50", "recent_arrhythmic_syncope",
                               "lv_apical_aneurysm", "lvef_percent")
            if unknown:
                return _resp("INSUFFICIENT_DATA", "部分主要因素未核实，不能进入仅修饰因素分支", missing=unknown)
            return _resp("HIT", f"未见五大主要因素，但命中风险修饰因子（{ '、'.join(modifiers) }），建议结合 ESC Risk-SCD 评分评估Ⅱb 类 ICD 指征。", triggered=modifiers, extra={"icd_class": "IIb"})

        miss = _missing(
            "max_lv_wall_thickness_mm",
            "hcm_scd_first_degree_le50",
            "recent_arrhythmic_syncope",
            "lv_apical_aneurysm",
            "lvef_percent",
            "holter_nsvt",
            "cmr_lge_percent",
        )
        if miss:
            return _resp("INSUFFICIENT_DATA", "当前已知项未见高危因素，但部分一级预防评估指标缺失。", missing=miss)
        return _resp("NO_MATCH", "五大主要 SCD 高危因素及 NSVT/广泛 LGE 修饰因子均为阴性。")

    # ── HCM-G10: ESC HCM Risk-SCD 5-Year Quantitative Calculator ──
    if rule_id == "HCM-G10":
        calc = calculate_esc_hcm_risk_scd(patient)
        status = calc["status"]
        if status in ("NOT_APPLICABLE", "INSUFFICIENT_DATA"):
            return _resp(status, calc["reason"], missing=calc.get("missing_fields", []), extra={"calculator": calc})
        summary = calc["recommendation"]
        if calc.get("caveats"):
            summary += " 注意：" + " ".join(calc["caveats"])
        return _resp(
            status,
            summary,
            triggered=[f"5年SCD预测风险 = {calc['risk_5y_percent']}%", f"预后指数 PI = {calc['prognostic_index']}"],
            extra={"calculator": calc},
        )

    # ── HCM-G11: oHCM Vasodilator / Digoxin / High-Dose Diuretic Block ──
    if rule_id == "HCM-G11":
        rest = patient.get("resting_lvotg_mmhg")
        prov = patient.get("provoked_lvotg_mmhg")
        if rest is None and prov is None:
            return _resp("INSUFFICIENT_DATA", "缺少 LVOTG 压差数据，无法核验梗阻性禁忌药风险。", missing=["resting_lvotg_mmhg"])
        max_g = max(x for x in (float(rest) if rest is not None else -1.0, float(prov) if prov is not None else -1.0) if x >= 0)
        if max_g < 30.0:
            return _resp("NOT_APPLICABLE", f"最大 LVOTG = {max_g} mmHg (<30 mmHg，非梗阻性)，不触发梗阻性扩血管药硬禁忌。")
        lvef = patient.get("lvef_percent")
        if lvef is None:
            return _resp("INSUFFICIENT_DATA", "需核对射血分数", missing=["lvef_percent"])
        if float(lvef) < 50.0:
            return _resp("NOT_APPLICABLE", f"患者已进入终末期 HFrEF (LVEF {lvef}% <50%)，需由专科个体化权衡GDMT与残余梗阻。")
        order = patient.get("active_vasodilator_or_digoxin_order")
        if order is None:
            return _resp("INSUFFICIENT_DATA", "梗阻性 HCM 患者缺少当前扩血管药/地高辛/利尿剂处方核查输入。", missing=["active_vasodilator_or_digoxin_order", *([] if lvef is not None else ["lvef_percent"])])
        if order is True:
            return _resp("HIT", f"【高危处方拦截】患者存在流出道梗阻(峰值 LVOTG {max_g} mmHg ≥30 mmHg)，检测到扩血管药(二氢吡啶CCB/硝酸酯/ACEI/ARB)、地高辛或大剂量利尿剂医嘱！", triggered=[f"LVOTG = {max_g} mmHg (梗阻性)", "检测到扩血管药/地高辛/大剂量利尿剂处方"])
        return _resp("NO_MATCH", f"梗阻性 HCM (LVOTG {max_g} mmHg) 当前无扩血管药或地高辛禁忌医嘱。")

    # ── HCM-G12: Severe Obstruction (LVOTG > 100 mmHg + Hypotension/Resting Dyspnea) Verapamil Block ──
    if rule_id == "HCM-G12":
        rest = patient.get("resting_lvotg_mmhg")
        if rest is None:
            return _resp("INSUFFICIENT_DATA", "缺少静息 LVOTG 数据。", missing=["resting_lvotg_mmhg"])
        if float(rest) <= 100.0:
            return _resp("NOT_APPLICABLE", f"静息 LVOTG {rest} mmHg，未达到本规则的压差条件。")
        miss = _missing("hypotension_or_resting_severe_dyspnea", "active_verapamil_order")
        if float(rest) > 100.0 and patient.get("active_verapamil_order") is True and patient.get("hypotension_or_resting_severe_dyspnea") is True:
            return _resp("HIT", f"【危急处方拦截】静息 LVOTG 高达 {rest} mmHg (>100 mmHg) 且伴低血压/静息严重呼吸困难，维拉帕米可能有害，请专科复核。", triggered=[f"静息 LVOTG {rest} mmHg (>100)", "伴低血压或静息严重呼吸困难", "拟用/在用维拉帕米"])
        if miss:
            return _resp("INSUFFICIENT_DATA", "极重度梗阻维拉帕米安全核查缺少血流动力学症状或处方状态。", missing=miss)
        return _resp("NO_MATCH", "当前无极重度梗阻合并维拉帕米高危处方冲突。")

    # ── HCM-G13: HCM + Clinical AF Mandatory Anticoagulation (CHA2DS2-VASc Exempt) ──
    if rule_id == "HCM-G13":
        if patient.get("clinical_atrial_fibrillation") is False:
            return _resp("NOT_APPLICABLE", "患者未合并临床心房颤动。")
        miss = _missing("confirmed_hcm", "clinical_atrial_fibrillation", "active_anticoagulation_order", "anticoagulation_contraindicated")
        if miss:
            return _resp("INSUFFICIENT_DATA", "房颤抗凝闭环核查缺少房颤诊断、当前抗凝医嘱或出血禁忌信息。", missing=miss)
        if not patient["confirmed_hcm"]:
            return _resp("NOT_APPLICABLE", "非确诊 HCM 患者。")
        if patient["anticoagulation_contraindicated"] is True:
            return _resp("NO_MATCH", "合并临床房颤但已记录明确抗凝禁忌证（可评估左心耳封堵/外科切除）。")
        if patient["active_anticoagulation_order"] is False:
            return _resp("HIT", "【Ⅰ类强提醒】HCM 合并临床房颤且无出血禁忌，当前未开具口服抗凝药！HCM 房颤抗凝不受 CHA₂DS₂-VASc 评分限制，建议立即启动 DOAC（一线）或华法林。", triggered=["确诊 HCM", "合并临床房颤", "未开具抗凝药且无禁忌"])
        return _resp("NO_MATCH", "HCM 合并临床房颤已规范启动抗凝治疗。")

    # ── HCM-G14: HCM + AF Propafenone (Class IC) Contraindication Block ──
    if rule_id == "HCM-G14":
        if patient.get("confirmed_hcm") is False:
            return _resp("NOT_APPLICABLE", "非确诊 HCM 患者。")
        if patient.get("clinical_atrial_fibrillation") is False:
            return _resp("NOT_APPLICABLE", "不属于临床房颤治疗情境")
        miss = _missing("confirmed_hcm", "clinical_atrial_fibrillation", "active_propafenone_order")
        if miss:
            return _resp("INSUFFICIENT_DATA", "缺少确诊状态、临床房颤或普罗帕酮处方核查输入。", missing=miss)
        if patient["active_propafenone_order"] is True:
            return _resp("HIT", "HCM 合并房颤，发现普罗帕酮医嘱，请复核房扑伴 1∶1 下传风险。", triggered=["确诊 HCM", "检测到普罗帕酮(IC类)医嘱"])
        return _resp("NO_MATCH", "当前无普罗帕酮等 IC 类抗心律失常药禁忌医嘱。")

    # ── HCM-G15: Mavacamten (CMI) LVEF <50% Stop & CYP / Echo Closed-Loop ──
    if rule_id == "HCM-G15":
        status = patient.get("mavacamten_status")
        if status is None:
            return _resp("INSUFFICIENT_DATA", "缺少玛伐凯泰用药状态。", missing=["mavacamten_status"])
        if status == "initiating":
            if patient.get("symptomatic_obstructive_hcm") is None:
                return _resp("INSUFFICIENT_DATA", "请核实有症状梗阻性HCM", missing=["symptomatic_obstructive_hcm"])
            if not patient["symptomatic_obstructive_hcm"]:
                return _resp("NOT_APPLICABLE", "不符合启动阶段人群")
        if status == "none":
            return _resp("NOT_APPLICABLE", "患者未拟用且未使用玛伐凯泰。")

        lvef = patient.get("lvef_percent")
        cyp = patient.get("cyp2c19_strong_or_cyp3a4_mod_strong_inhibitor")
        weeks = patient.get("weeks_since_last_echo")

        alerts: list[str] = []
        if status == "initiating":
            if lvef is None:
                return _resp("INSUFFICIENT_DATA", "拟启动玛伐凯泰前必须核查基线 LVEF（要求 ≥55%）。", missing=["lvef_percent"])
            if float(lvef) < 55.0:
                alerts.append(f"基线 LVEF = {lvef}% (<55%)：严禁启动玛伐凯泰治疗！")
        else:
            if lvef is not None and float(lvef) < 50.0:
                alerts.append(f"【危急停药红线】随访超声 LVEF = {lvef}% (<50%)：必须立即暂停玛伐凯泰给药，每 4 周复查超声直至 LVEF ≥50%！")

        if cyp is True:
            alerts.append("检测到联用强效 CYP2C19 抑制剂或中/强效 CYP3A4 抑制剂：血药浓度显著升高可致收缩力过度抑制与心衰，必须拦截或调整方案！")

        if status == "initiation_phase_12w" and weeks is not None and float(weeks) >= 4.0:
            alerts.append(f"处于玛伐凯泰初始治疗期（前 12 周），距上次超声已达 {weeks} 周（需每 4 周复查 LVEF 与 Valsalva LVOTG）！")
        elif status == "maintenance" and weeks is not None and float(weeks) >= 12.0:
            alerts.append(f"处于玛伐凯泰维持治疗期，距上次超声已达 {weeks} 周（需每 12 周复查 LVEF 与 LVOTG）！")

        if alerts:
            return _resp("HIT", " ".join(alerts), triggered=alerts)

        miss = _missing("lvef_percent", "cyp2c19_strong_or_cyp3a4_mod_strong_inhibitor", *( [] if status == "initiating" else ["weeks_since_last_echo"]))
        if miss:
            return _resp("INSUFFICIENT_DATA", "玛伐凯泰安全核查暂未见红线冲突，但部分 LVEF/CYP 相互作用/超声间隔数据缺失。", missing=miss)
        return _resp("NO_MATCH", f"玛伐凯泰（{status}）LVEF={lvef}% 处于安全窗内，无 CYP 禁忌联用且超声监测按期完成。")

    return _resp("NO_MATCH", "未触发")


def evaluate_hcm_patient_pathway(patient: dict[str, Any], *, enabled=None) -> dict[str, Any]:
    """Run all 15 HCM Golden Rules + ESC HCM Risk-SCD calculator on a patient snapshot."""
    results = [evaluate_single_golden_rule(spec["id"], patient) for spec in HCM_GOLDEN_RULE_SPECS if enabled is None or spec["id"] in enabled]
    scd_calc = calculate_esc_hcm_risk_scd(patient) if enabled is None or "HCM-G10" in enabled else None
    counts = {
        "HIT": sum(r["status"] == "HIT" for r in results),
        "CRITICAL_ALERTS": sum(r["status"] == "HIT" and r["severity"] == "CRITICAL" for r in results),
        "NO_MATCH": sum(r["status"] == "NO_MATCH" for r in results),
        "INSUFFICIENT_DATA": sum(r["status"] == "INSUFFICIENT_DATA" for r in results),
        "NOT_APPLICABLE": sum(r["status"] == "NOT_APPLICABLE" for r in results),
    }
    return {
        "disease_code": "I42.200",
        "disease_name": "肥厚型心肌病",
        "counts": counts,
        "scd_calculator": scd_calc,
        "results": results,
    }


# Built-in clinical validation presets for one-click physician & QA testing
CLINICAL_PRESET_CASES: list[dict[str, Any]] = [
    {
        "id": "case_ohcm_vasodilator_alert",
        "name": "典型梗阻性HCM误开扩血管药 + SCD高危病例",
        "description": "42岁男性，确诊oHCM，最大壁厚24mm，左房46mm，静息LVOTG 62mmHg，LVEF 66%，Holter检出NSVT，近期疑似心律失常性晕厥，外院误开氨氯地平。",
        "inputs": {
            "age_years": 42,
            "sex": "male",
            "confirmed_hcm": True,
            "hcm_family_history": False,
            "scd_family_history": False,
            "sarcomere_pathogenic_variant": True,
            "recent_arrhythmic_syncope": True,
            "unexplained_syncope": True, "unexplained_syncope_6m": True,
            "exertional_dyspnea_or_chest_pain": True,
            "left_sternal_ejection_murmur": True,
            "ecg_giant_inverted_t_or_q_upright_t": False,
            "max_lv_wall_thickness_mm": 24,
            "secondary_hypertrophy_excluded": True,
            "resting_lvotg_mmhg": 62,
            "provoked_lvotg_mmhg": 85,
            "refractory_symptoms_on_medical_therapy": True,
            "lvef_percent": 66,
            "left_atrial_diameter_mm": 46,
            "lv_apical_aneurysm": False,
            "cmr_lge_percent": 18,
            "holter_nsvt": True,
            "prior_arrest_vf_unstable_sustained_vt": False,
            "prior_septal_reduction_therapy": False,
            "clinical_atrial_fibrillation": True,
            "active_anticoagulation_order": False,
            "anticoagulation_contraindicated": False,
            "active_vasodilator_or_digoxin_order": True,
            "active_verapamil_order": False,
            "hypotension_or_resting_severe_dyspnea": False,
            "active_propafenone_order": False,
            "mavacamten_status": "none",
        },
    },
    {
        "id": "case_mavacamten_lvef_drop",
        "name": "玛伐凯泰治疗期 LVEF<50% 危急停药闭环病例",
        "description": "55岁女性，oHCM使用玛伐凯泰初始期第8周复查，LVOTG降至18mmHg，但LVEF降至47% (<50%红线)。",
        "inputs": {
            "age_years": 55,
            "sex": "female",
            "confirmed_hcm": True,
            "max_lv_wall_thickness_mm": 19,
            "secondary_hypertrophy_excluded": True,
            "resting_lvotg_mmhg": 18,
            "provoked_lvotg_mmhg": 26,
            "lvef_percent": 47,
            "left_atrial_diameter_mm": 41,
            "hcm_family_history": False,
            "scd_family_history": False,
            "holter_nsvt": False,
            "unexplained_syncope": False, "unexplained_syncope_6m": False,
            "prior_arrest_vf_unstable_sustained_vt": False,
            "prior_septal_reduction_therapy": False,
            "mavacamten_status": "initiation_phase_12w",
            "cyp2c19_strong_or_cyp3a4_mod_strong_inhibitor": False,
            "weeks_since_last_echo": 4,
            "active_propafenone_order": False,
            "clinical_atrial_fibrillation": False,
        },
    },
    {
        "id": "case_amyloid_fabry_screening",
        "name": "未确诊左室肥厚伴淀粉样变/法布雷红旗征初诊病例",
        "description": "58岁女性，体检超声左室对称肥厚16mm，心电图肢体导联低电压、短PR间期，伴双侧腕管综合征及蛋白尿。",
        "inputs": {
            "age_years": 58,
            "sex": "female",
            "confirmed_hcm": False,
            "hcm_family_history": False,
            "scd_family_history": False,
            "unexplained_syncope": False, "unexplained_syncope_6m": False,
            "exertional_dyspnea_or_chest_pain": True,
            "left_sternal_ejection_murmur": False,
            "ecg_giant_inverted_t_or_q_upright_t": False,
            "max_lv_wall_thickness_mm": 16,
            "resting_lvotg_mmhg": 12,
            "provoked_lvotg_mmhg": 18,
            "lvef_percent": 58,
            "ecg_limb_low_voltage_or_mismatch": True,
            "biatrial_enlargement_pericardial_effusion": True,
            "carpal_tunnel_or_neuropathy": True,
            "persistent_mild_troponin_elevation": True,
            "echo_apical_sparing": True,
            "short_pr_without_preexcitation": True,
            "fabry_extracardiac_red_flags": True,
            "mavacamten_status": "none",
        },
    },
]


def fingerprint(data):
    return hashlib.sha256(json.dumps(data, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


from app.services.clinical_drools import artifact_version

ENGINE_VERSION = "drools-1." + artifact_version()
# Include scope checks as well as condition fields in the shared chart dictionary.
for _i, _spec in enumerate(HCM_GOLDEN_RULE_SPECS, 1):
    _scope = []
    if _i in (4, 7):
        _scope.append("age_years")
    if _i == 6:
        _scope.append("young_population_confirmed")
    if _i == 3 or _i >= 8:
        _scope.extend(["confirmed_hcm", "age_years"])
    if _i == 10:
        _scope.extend(["prior_arrest_vf_unstable_sustained_vt", "prior_septal_reduction_therapy"])
    _scope.extend({10:["provoked_lvotg_mmhg"], 11:["provoked_lvotg_mmhg"],
                   14:["clinical_atrial_fibrillation"], 15:["symptomatic_obstructive_hcm"]}.get(_i, []))
    _spec["required_inputs"] = list(dict.fromkeys(_scope + _spec["required_inputs"]))



def ensure_pathway_table(db: Database) -> None:
    def _init() -> None:
        with db.connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS clinical_pathway_rules (
                    id TEXT PRIMARY KEY,
                    disease_code TEXT NOT NULL,
                    disease_name TEXT NOT NULL,
                    module TEXT NOT NULL,
                    module_label TEXT NOT NULL,
                    category TEXT NOT NULL,
                    target_disease_code TEXT NOT NULL DEFAULT '',
                    target_disease_name TEXT NOT NULL DEFAULT '',
                    title TEXT NOT NULL,
                    severity TEXT NOT NULL,
                    grade TEXT NOT NULL DEFAULT '',
                    hemodynamic_subtype TEXT NOT NULL DEFAULT 'all',
                    heart_function_stage TEXT NOT NULL DEFAULT 'all',
                    care_setting TEXT NOT NULL DEFAULT 'routine_management',
                    polarity TEXT NOT NULL DEFAULT 'RECOMMEND',
                    population TEXT NOT NULL DEFAULT '',
                    required_inputs_json TEXT NOT NULL DEFAULT '[]',
                    logic_summary TEXT NOT NULL DEFAULT '',
                    action_text TEXT NOT NULL DEFAULT '',
                    bound_edges_json TEXT NOT NULL DEFAULT '[]',
                    bound_quotes_json TEXT NOT NULL DEFAULT '[]',
                    bound_codes_json TEXT NOT NULL DEFAULT '[]',
                    status TEXT NOT NULL DEFAULT 'pending',
                    updated_at TEXT NOT NULL
                );
                """
            )

            if "version" not in {r[1] for r in conn.execute("PRAGMA table_info(clinical_pathway_rules)")}:
                conn.execute("ALTER TABLE clinical_pathway_rules ADD COLUMN version TEXT NOT NULL DEFAULT ''")
                conn.execute("UPDATE clinical_pathway_rules SET status='pending' WHERE status='active'")
                if conn.execute("SELECT 1 FROM sqlite_master WHERE name='generated_rules'").fetchone():
                    conn.execute("""UPDATE generated_rules SET status='pending',human_locked=0,reviewed_by='',reviewed_at=NULL
                                    WHERE id='kgrule_hcm_g01_entry' AND status='active' AND reviewed_by='human'
                                    AND reviewed_at=created_at""")
            conn.execute("""CREATE TABLE IF NOT EXISTS pathway_reviews
                (revision INTEGER PRIMARY KEY AUTOINCREMENT, rule_id TEXT, version TEXT, decision TEXT, reviewer TEXT, reviewed_at TEXT, snapshot TEXT)""")

    ensure_once(db.path, "clinical-pathway-rules-v2", _init)


def bind_and_persist_hcm_golden_rules(db: Database) -> list[dict[str, Any]]:
    """Bind the 15 clinician-authored HCM Golden Rule skeletons to live KG edges,
    guideline chunk quotes, and hospital dictionary codes in `db`, persisting them
    into `clinical_pathway_rules`.
    """
    ensure_pathway_table(db)
    now = utc_now()
    enriched_rules: list[dict[str, Any]] = []

    with db.connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
        has_kg = "kg_relationships" in tables and "kg_nodes" in tables


        from app.services.hcm_evidence import audit, source_index
        sources = source_index(conn) if "chunks" in tables else []
        hcm_rels: list[dict[str, Any]] = []
        if has_kg:
            hcm_rels = [
                dict(r)
                for r in conn.execute(
                    """
                    SELECT r.id, r.doc_id, r.relation_type, r.end_node_name, r.status,
                           r.properties_json, r.evidence_json, r.reviewed_by, r.quality_flags, n2.dict_term_code, n2.label AS dst_label,
                           (r.status='active' AND n1.status='active' AND n2.status='active') AS live,
                           kg_supported(r.evidence_json,r.relation_type,r.doc_id,r.start_node_name,r.end_node_name,r.properties_json) AS supported
                    FROM kg_relationships r
                    JOIN kg_nodes n1 ON r.start_node_id = n1.id
                    JOIN kg_nodes n2 ON r.end_node_id = n2.id
                    WHERE n1.name IN ('肥厚型心肌病', '肥厚性心肌病') AND n1.label='Disease'
                      AND r.status IN ('active','pending') AND r.relation_type!='DISEASE_HAS_CLINICAL_GUIDELINES'
                    ORDER BY r.id
                    """
                ).fetchall()
            ]

        for row in hcm_rels:
            ev = db.json_loads(row["evidence_json"], {})
            row["ev"] = ev if isinstance(ev, dict) else {}
        for spec in HCM_GOLDEN_RULE_SPECS:
            number = int(spec["id"][-2:])
            claims, matched = audit(number, hcm_rels, sources)
            blockers = [c["name"] for c in claims if not c["passed"]]
            bound_edges, bound_quotes, bound_codes = [], [], []
            seen_codes = set()
            for rel in matched:
                ev = rel["ev"]
                bound_edges.append(dict(edge_id=rel["id"], relation_type=rel["relation_type"],
                                        target=rel["end_node_name"], status=rel["status"], fingerprint=fingerprint(rel)))
                bound_quotes.append(dict(doc_id=rel["doc_id"],page_no=ev.get("page_no"),quote=ev["quote"]))
                code = rel["dict_term_code"]
                if code and code not in seen_codes:
                    seen_codes.add(code)
                    bound_codes.append(dict(term=rel["end_node_name"],code=code,label=rel["dst_label"]))
            if spec.get("target_disease_code") and spec["target_disease_code"] not in seen_codes:
                bound_codes.append(
                    {
                        "term": spec.get("target_disease_name", ""),
                        "code": spec["target_disease_code"],
                        "label": "Disease",
                    }
                )

            version = fingerprint([spec, bound_edges, bound_codes, blockers, CLINICAL_INPUT_FIELDS, ENGINE_VERSION])
            old = conn.execute("SELECT status,version FROM clinical_pathway_rules WHERE id=?", (spec["id"],)).fetchone()
            status = old["status"] if old and (old["version"] == version or old["status"] != "active") else "pending"
            conn.execute(
                """
                INSERT INTO clinical_pathway_rules(
                    id, disease_code, disease_name, module, module_label, category,
                    target_disease_code, target_disease_name, title, severity, grade,
                    hemodynamic_subtype, heart_function_stage, care_setting, polarity,
                    population, required_inputs_json, logic_summary, action_text,
                    bound_edges_json, bound_quotes_json, bound_codes_json, status, version, updated_at
                ) VALUES (?, 'I42.200', '肥厚型心肌病', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    status=excluded.status, version=excluded.version, module=excluded.module,
                    module_label=excluded.module_label,
                    category=excluded.category,
                    target_disease_code=excluded.target_disease_code,
                    target_disease_name=excluded.target_disease_name,
                    title=excluded.title,
                    severity=excluded.severity,
                    grade=excluded.grade,
                    hemodynamic_subtype=excluded.hemodynamic_subtype,
                    heart_function_stage=excluded.heart_function_stage,
                    care_setting=excluded.care_setting,
                    polarity=excluded.polarity,
                    population=excluded.population,
                    required_inputs_json=excluded.required_inputs_json,
                    logic_summary=excluded.logic_summary,
                    action_text=excluded.action_text,
                    bound_edges_json=excluded.bound_edges_json,
                    bound_quotes_json=excluded.bound_quotes_json,
                    bound_codes_json=excluded.bound_codes_json,
                    updated_at=excluded.updated_at
                WHERE clinical_pathway_rules.version != excluded.version
                """,
                (
                    spec["id"],
                    spec["module"],
                    spec["module_label"],
                    spec["category"],
                    spec.get("target_disease_code", ""),
                    spec.get("target_disease_name", ""),
                    spec["title"],
                    spec["severity"],
                    spec.get("grade", ""),
                    spec["hemodynamic_subtype"],
                    spec["heart_function_stage"],
                    spec["care_setting"],
                    spec["polarity"],
                    spec["population"],
                    json.dumps(spec["required_inputs"], ensure_ascii=False),
                    spec["logic_summary"],
                    spec["action"],
                    json.dumps(bound_edges, ensure_ascii=False),
                    json.dumps(bound_quotes, ensure_ascii=False),
                    json.dumps(bound_codes[:8], ensure_ascii=False), status, version,
                    now,
                ),
            )
            enriched_rules.append(
                {
                    **spec,
                    "disease_code": "I42.200",
                    "disease_name": "肥厚型心肌病",
                    "bound_edges": bound_edges,
                    "bound_quotes": bound_quotes,
                    "bound_codes": bound_codes[:8],
                    "status": status, "version": version, "claims": claims, "blockers": blockers,
                }
            )
    return enriched_rules


def sync_specialist_pack_rules(
    db: Database,
    *,
    disease_code: str = "I42.200",
    rule_category: str | None = None,
    include_generated_entry: bool = True,
) -> dict[str, int]:
    """Synchronize the HCM specialist golden pack into `clinical_pathway_rules`
    and revoke any ungrounded/inverted legacy `generated_rules` for HCM.
    """
    if not has_specialist_golden_pack(disease_code):
        return {"candidates": 0, "created": 0, "skipped": 0, "revoked": 0}

    ensure_pathway_table(db)
    with db.connect() as conn:
        existing = {r["id"]: r["version"] for r in conn.execute("SELECT id,version FROM clinical_pathway_rules")}
    rules = bind_and_persist_hcm_golden_rules(db)
    now = utc_now()
    revoked = 0
    with db.connect() as conn:
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
        if include_generated_entry and "generated_rules" in tables:
            from app.services.rule_evidence import execution_flags

            rows = conn.execute(
                "SELECT * FROM generated_rules WHERE disease_code IN ('I42.200', 'I42.200x002') AND status = 'active'"
            ).fetchall()
            for r in rows:
                cond = json.loads(r["condition_json"] or "{}")
                flags = execution_flags(dict(r), cond)
                # Revoke inverted diagnostic-threshold-narrowed suspected rules or inverted GH acromegaly rule
                is_inverted_acro = (
                    str(r["target_disease_name"] or "") == "肢端肥大症"
                    and any("生长激素" in str(lf.get("lab_name") or "") for lf in cond.get("leaves", []))
                    and any("收缩功能障碍" in str(lf.get("lab_name") or "") for lf in cond.get("leaves", []))
                )
                if "rule_diagnostic_threshold_narrowed" in flags or cond.get("basis") == "inferred" or is_inverted_acro:
                    reason = (
                        "专科审核退回：生长激素升高属确诊后检验且收缩功能障碍为晚期表现，已由两阶段红旗征规则替代"
                        if is_inverted_acro
                        else "专科审核退回：禁止将确诊级室壁厚度阈值(≥15mm)与非必需伴随表现拼接为早期疑似条件，已由 HCM-G01/G02 黄金规则替代"
                    )
                    conn.execute(
                        "UPDATE generated_rules SET status = 'rejected', reject_reason = ?, "
                        "quality_flags = ?, updated_at = ? WHERE id = ?",
                        (reason, json.dumps(flags or ["specialist_replaced"], ensure_ascii=False), now, r["id"]),
                    )
                    revoked += 1

            # Also seed a clean, audit-compliant early screening suspected rule into generated_rules
            # when matching active screening edges exist in kg_relationships!
            if rule_category in (None, "suspected") and "kg_relationships" in tables and "basis_standards" in tables:
                _ensure_clean_hcm_suspected_rule(conn, now)

    filtered = [r for r in rules if not rule_category or r["category"] == rule_category]
    created = sum(r["id"] not in existing for r in filtered)
    skipped = sum(existing.get(r["id"]) == r["version"] for r in filtered)
    return {"candidates": len(filtered), "created": created, "skipped": skipped,
            "updated": len(filtered) - created - skipped, "revoked": revoked}


def _ensure_clean_hcm_suspected_rule(conn: Any, now: str) -> None:
    """Seed an evidence-grounded, audit-clean early suspected HCM screening rule
    into `generated_rules` (using the guideline's explicit entry clues: abnormal ECG
    / ejection systolic murmur / unexplained syncope) if those active edges exist.
    """
    hcm_node = conn.execute(
        "SELECT id FROM kg_nodes WHERE label='Disease' AND name='肥厚型心肌病' AND status='active' LIMIT 1"
    ).fetchone()
    if not hcm_node:
        return
    hcm_id = hcm_node["id"]

    ecg_std = conn.execute(
        "SELECT b.*, r.doc_id AS edge_doc_id FROM basis_standards b "
        "JOIN kg_relationships r ON r.id = b.edge_id "
        "WHERE b.disease_code = 'I42.200' AND b.item_name = '心电图异常' "
        "AND b.population_scope = 'adult' AND b.status = 'active' AND r.status = 'active' LIMIT 1"
    ).fetchone()
    murmur_rel = conn.execute(
        "SELECT id, doc_id, evidence_json FROM kg_relationships "
        "WHERE start_node_id = ? AND relation_type = 'HAS_SYMPTOM' "
        "AND end_node_name = '收缩期喷射性杂音' AND status = 'active' LIMIT 1",
        (hcm_id,),
    ).fetchone()
    if not ecg_std or not murmur_rel or ecg_std["doc_id"] != murmur_rel["doc_id"]:
        return

    try:
        murmur_ev = json.loads(murmur_rel["evidence_json"] or "{}")
    except ValueError:
        murmur_ev = {}
    shared_quote = str(ecg_std["evidence_text"] or "").strip()
    murmur_quote = str((murmur_ev.get("quote") if isinstance(murmur_ev, dict) else "") or "").strip()
    norm = lambda s: re.sub(r"\s+", "", s)
    if not shared_quote or not murmur_quote or norm(murmur_quote) not in norm(shared_quote):
        return
    murmur_quote = shared_quote

    leaves = [
        {
            "item_kind": "exam",
            "lab_code": ecg_std["item_code"],
            "lab_name": ecg_std["item_name"],
            "edge_id": ecg_std["edge_id"],
            "standard_id": ecg_std["id"],
            "population_scope": "adult",
            "source_doc_id": ecg_std["doc_id"],
            "group_no": 1,
            "leaf_role": "MATCH",
            "judgment": json.loads(ecg_std["judgment_json"]),
            "evidence_text": shared_quote,
            "source_name": ecg_std["source_name"] or "正文",
        },
        {
            "item_kind": "symptom",
            "lab_code": "收缩期喷射性杂音",
            "lab_name": "收缩期喷射性杂音",
            "edge_id": murmur_rel["id"],
            "standard_id": None,
            "population_scope": "adult",
            "source_doc_id": murmur_rel["doc_id"],
            "group_no": 2,
            "leaf_role": "MATCH",
            "judgment": {"kind": "direction", "direction": "POS"},
            "evidence_text": murmur_quote,
            "source_name": "正文",
        },
    ]
    condition = {
        "type": "or",
        "logic_mode": "k_of_n",
        "tier": "early",
        "boost_score": 25,
        "min_hit": 1,
        "population_scope": "adult",
        "leaves": leaves,
    }
    dedup_key = "hcm_golden_s01_entry_adult"
    content_hash = hashlib.sha256(json.dumps(condition, sort_keys=True, ensure_ascii=False).encode()).hexdigest()[:16]
    reason = "【专科黄金初筛 S01】成人疑诊入口：指南第4.5节明确收缩期喷射性杂音、心电图异常等任一临床发现时，应进一步行超声心动图和(或)CMR检查明确诊断。"
    conn.execute(
        """
        INSERT INTO generated_rules(
            id, doc_id, disease_code, disease_name, rule_type, condition_json, min_hit,
            dedup_key, source_edge_ids, evidence_texts, llm_reason, test_case_json,
            status, content_hash, human_locked, quality_flags, reviewed_by, reviewed_at,
            rule_category, target_disease_code, target_disease_name, priority, diff_summary,
            population_scope, created_at, updated_at
        ) VALUES (
            'kgrule_hcm_g01_entry', ?, 'I42.200', '肥厚型心肌病', 'combination', ?, 1,
            ?, ?, ?, ?, '{}',
            'pending', ?, 0, '[]', '', NULL,
            'suspected', '', '', '', '', 'adult', ?, ?
        )
        ON CONFLICT(id) DO UPDATE SET
            condition_json=excluded.condition_json,
            source_edge_ids=excluded.source_edge_ids,
            evidence_texts=excluded.evidence_texts,
            llm_reason=excluded.llm_reason,
            status='pending',
            content_hash=excluded.content_hash,
            quality_flags='[]',
            updated_at=excluded.updated_at
        WHERE generated_rules.status='pending' AND generated_rules.human_locked=0
        """,
        (
            ecg_std["doc_id"],
            json.dumps(condition, ensure_ascii=False),
            dedup_key,
            json.dumps([ecg_std["edge_id"], murmur_rel["id"]], ensure_ascii=False),
            json.dumps([shared_quote], ensure_ascii=False),
            reason,
            content_hash,
            now,
            now,
        ),
    )


def review_pathway(db, rule_id, version, decision, reviewer):
    rules = bind_and_persist_hcm_golden_rules(db)
    rule = next((r for r in rules if r["id"] == rule_id), None)
    if not rule or rule["version"] != version or not reviewer.strip():
        raise ValueError("规则版本已变化或缺少审核人")
    if decision == "active" and (not rule["bound_edges"] or rule["blockers"]):
        raise ValueError("存在尚未核实的规则条件或图谱证据")
    if decision not in ("active", "rejected", "pending"):
        raise ValueError("无效的审核状态")
    with db.connect() as conn:
        if not conn.execute("UPDATE clinical_pathway_rules SET status=?,updated_at=? WHERE id=? AND version=? AND status=?",
                            (decision, utc_now(), rule_id, version, rule["status"])).rowcount:
            raise ValueError("审核状态已变化")
        conn.execute("INSERT INTO pathway_reviews(rule_id,version,decision,reviewer,reviewed_at,snapshot) VALUES(?,?,?,?,?,?)",
                     (rule_id, version, decision, reviewer.strip(), utc_now(), json.dumps(rule, ensure_ascii=False)))
    return {"status": decision}


def pathway_releases(conn, published=True):
    """Require the latest review revision, so reapproval never revives an old batch."""
    tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if "pathway_reviews" not in tables or (published and "publish_batch_items" not in tables):
        return {}
    rows = conn.execute("""SELECT p.*, a.rowid revision FROM clinical_pathway_rules p JOIN pathway_reviews a
        ON a.rowid=(SELECT max(rowid) FROM pathway_reviews WHERE rule_id=p.id)
        WHERE p.status='active' AND a.decision='active' AND a.version=p.version""")
    result = {}
    for r in rows:
        token = f"{r['version']}.{r['revision']}"
        if published:
            batch = conn.execute("""SELECT b.status,i.status FROM publish_batch_items i
                JOIN publish_batches b ON b.id=i.batch_id WHERE i.entity_type='clinical_pathway_rule'
                AND i.local_id=? AND i.std_code=? AND b.status != 'prechecked'
                ORDER BY b.rowid DESC LIMIT 1""", (r["id"], token)).fetchone()
            if not batch or tuple(batch) != ("verified", "synced"):
                continue
        result[r["id"]] = token
    return result
