"""Cardiomyopathy & specialty four-dimensional clinical scope normalization.

Addresses the flat `Disease -> Intervention` bottleneck in complex cardiovascular
diseases (such as HCM) by structuring relationship context into four orthogonal,
clinically interpretable dimensions:

1. ``hemodynamic_subtype`` (血流动力学/解剖亚型):
   - ``severe_obstruction_crisis``: 极重度流出道梗阻（如 LVOTG > 100 mmHg 伴低血压/静息严重呼吸困难）
   - ``resting_obstruction``: 静息梗阻性 (oHCM, 静息 LVOTG >= 30 mmHg)
   - ``latent_obstruction``: 隐匿/激发梗阻性 (静息 < 30 mmHg，激发后 >= 30 mmHg)
   - ``midventricular_obstruction``: 左心室中部梗阻
   - ``apical``: 心尖肥厚型 (ApHCM)
   - ``restrictive_phenotype``: 限制型表现亚型
   - ``non_obstructive``: 非梗阻性 (nHCM / 无流出道梗阻)
   - ``all``: 未限定特定血流动力学亚型

2. ``heart_function_stage`` (心功能与疾病分期):
   - ``genotype_pos_phenotype_neg``: 基因型阳性、表型阴性携带者
   - ``cmi_initiation_ef55``: 心肌肌球蛋白抑制剂要求期 (LVEF >= 55%)
   - ``preserved_ef``: 射血分数保留期 / 经典表型期 / HFpEF (LVEF >= 50%)
   - ``end_stage_hfref``: 终末期收缩功能障碍 / HFrEF (LVEF < 50% 或 <= 50%)
   - ``all``: 未限定特定心功能分期

3. ``care_setting`` (临床诊疗场景):
   - ``provocation_test_emergency``: 激发/负荷试验操作中不良反应与急救复苏
   - ``provocation_test_protocol``: 激发/负荷试验检查执行规范
   - ``perioperative``: 减容/消融/移植围术期评估与术后随访
   - ``pregnancy``: 妊娠期及围产期管理
   - ``family_genetics``: 家系筛查与生殖遗传咨询
   - ``outpatient_screening``: 初诊筛查与鉴别评估
   - ``routine_management``: 常规长期专科管理

4. ``polarity`` (推荐极性):
   - ``CONTRAINDICATED``: 禁忌 / 不推荐 / 有害 (指南 III 类推荐或明确否定)
   - ``CAUTION``: 慎用 / 严格受限条件下考虑 (如小剂量利尿剂防前负荷骤降)
   - ``RECOMMEND``: 正向推荐 (指南 I / IIa / IIb 类或明确建议)
"""

from __future__ import annotations

import re
import unicodedata
from typing import Any

HEMODYNAMIC_SUBTYPE_LABELS: dict[str, str] = {
    "severe_obstruction_crisis": "极重度梗阻危象(LVOTG>100mmHg/低血压)",
    "resting_obstruction": "梗阻性(oHCM)",
    "latent_obstruction": "隐匿梗阻性",
    "midventricular_obstruction": "左室中部梗阻",
    "apical": "心尖肥厚型(ApHCM)",
    "restrictive_phenotype": "限制型表型",
    "non_obstructive": "非梗阻性(nHCM)",
    "all": "全亚型通用",
}

HEART_FUNCTION_STAGE_LABELS: dict[str, str] = {
    "genotype_pos_phenotype_neg": "基因阳性表型阴性",
    "cmi_initiation_ef55": "LVEF≥55%(靶向药安全窗)",
    "preserved_ef": "经典期/HFpEF(LVEF≥50%)",
    "end_stage_hfref": "终末期/HFrEF(LVEF<50%)",
    "all": "全分期通用",
}

CARE_SETTING_LABELS: dict[str, str] = {
    "provocation_test_emergency": "负荷试验应急抢救",
    "provocation_test_protocol": "负荷试验操作规范",
    "perioperative": "围术期与术后随访",
    "pregnancy": "妊娠与围产期管理",
    "family_genetics": "家系筛查与遗传咨询",
    "outpatient_screening": "初诊筛查与鉴别",
    "routine_management": "常规长期管理",
}

POLARITY_LABELS: dict[str, str] = {
    "CONTRAINDICATED": "禁忌/不推荐(Ⅲ类)",
    "CAUTION": "慎用/受限使用",
    "RECOMMEND": "推荐",
}

CLINICAL_SCOPE_REL_PROPERTIES: list[dict[str, Any]] = [
    {
        "id": "hemodynamic_subtype",
        "code": "hemodynamic_subtype",
        "name": "血流动力学亚型",
        "label": "血流动力学亚型",
        "type": "select",
        "field_type": "select",
        "display": "展示",
        "options": list(HEMODYNAMIC_SUBTYPE_LABELS.keys()),
    },
    {
        "id": "heart_function_stage",
        "code": "heart_function_stage",
        "name": "心功能分期",
        "label": "心功能分期",
        "type": "select",
        "field_type": "select",
        "display": "展示",
        "options": list(HEART_FUNCTION_STAGE_LABELS.keys()),
    },
    {
        "id": "care_setting",
        "code": "care_setting",
        "name": "临床场景",
        "label": "临床场景",
        "type": "select",
        "field_type": "select",
        "display": "展示",
        "options": list(CARE_SETTING_LABELS.keys()),
    },
    {
        "id": "polarity",
        "code": "polarity",
        "name": "推荐极性",
        "label": "推荐极性",
        "type": "select",
        "field_type": "select",
        "display": "展示",
        "options": list(POLARITY_LABELS.keys()),
    },
]


def _norm(text: Any) -> str:
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", str(text or "")))


_EMERGENCY_KEYWORDS = re.compile(
    r"心跳[、和或]?呼吸骤停|胸外按压|开放气道|面罩通气|电复律或电除颤|"
    r"负荷(?:超声(?:心动图)?)?试验中(?:出现|发生)|激发试验中(?:出现|发生)|"
    r"试验前准备抢救设备|立即终止试验"
)
_PROVOCATION_PROTOCOL_KEYWORDS = re.compile(
    r"激发/?负荷(?:超声|试验)|运动负荷(?:超声|试验)|Valsalva(?:动作|激发)|"
    r"蹲起激发|亚硝酸异戊[酯脂]|多巴酚丁胺负荷"
)
_PREGNANCY_KEYWORDS = re.compile(r"(?<![非未])妊娠|孕前|产前|孕产|分娩|胎儿")
_PERIOPERATIVE_KEYWORDS = re.compile(
    r"围术期|术前评估|术后\d|减容术后|消融术后|接受室间隔(?:心肌)?(?:切除|消融)术|"
    r"拟消融的间隔支|心脏移植(?:术前|前过渡)"
)
_FAMILY_KEYWORDS = re.compile(
    r"一级亲属|直系亲属|家系(?:初筛|筛查|高风险|成员)|先证者|基因型阳性[但而]?表型阴性|遗传[/、]?家系咨询|生殖[和与]?遗传"
)
_SCREENING_KEYWORDS = re.compile(
    r"初筛|首次评估|初始评估|初诊常规|疑似HCM|疑诊(?:和|或)?确诊|鉴别(?:诊断|心脏淀粉样变|淀粉样变)"
)

_CONTRAINDICATED_RE = re.compile(
    r"不推荐|不建议|不应(?:使用|应用|给予|行)|禁止|禁用|避免使用|可能有害|有害|也不作为推荐"
)
_CLASS_III_RE = re.compile(r"^(?:III|Ⅲ)(?:类)?$", re.IGNORECASE)
_CAUTION_RE = re.compile(
    r"慎用|谨慎|小剂量口服利尿剂.{0,30}过量利尿会|潜在的选择|尚有争议|可考虑.{0,18}但"
)


def infer_hemodynamic_subtype(
    relation_type: str,
    target_name: str,
    props: dict[str, Any] | None = None,
    quote: str = "",
) -> str:
    """Deterministically infer hemodynamic/anatomical subtype from edge context."""
    props = props or {}
    existing = str(props.get("hemodynamic_subtype") or "").strip()
    if existing in HEMODYNAMIC_SUBTYPE_LABELS and existing != "all":
        return existing

    cond = _norm(props.get("condition"))
    pop = _norm(props.get("population"))
    note = _norm(props.get("usage_note"))
    end = _norm(target_name)
    primary = ";".join(x for x in (pop, cond, note, end) if x)
    full = primary + ";" + _norm(quote)

    # 1. Severe obstruction crisis (e.g. resting LVOTG > 100 mmHg + hypotension / severe resting dyspnea)
    if re.search(r"LVOTG>100|压力阶差>100|严重梗阻性HCM.{0,24}(?:低血压|静息状态严重的呼吸困难)", full, re.I):
        return "severe_obstruction_crisis"

    # 2. Mid-ventricular / Apical / Restrictive phenotypes
    if "中部梗阻" in primary or "心室腔中部" in primary:
        return "midventricular_obstruction"
    if re.search(r"心尖(?:肥厚|室壁瘤|心腔黑桃A)", primary, re.I):
        return "apical"
    if "限制型表现" in primary or ("双心房明显扩大" in full and "心室腔缩小或正常" in full):
        return "restrictive_phenotype"

    # 3. Non-obstructive (explicit absence of LVOT obstruction)
    has_non_obs = bool(
        re.search(r"非梗阻性|无(?:严重)?(?:左心室)?流出道梗阻|不伴(?:左心室)?流出道梗阻", full)
    )
    cleaned_for_obs = re.sub(r"无(?:严重)?(?:左心室)?流出道梗阻|不伴(?:左心室)?流出道梗阻|非梗阻性", "", full)
    has_obs = bool(
        re.search(r"梗阻性|流出道梗阻|LVOTG[≥>=]+(?:30|50)", cleaned_for_obs, re.I)
    )
    if has_non_obs and not has_obs:
        return "non_obstructive"

    # 4. Latent obstruction
    if re.search(r"隐匿(?:性)?梗阻|静息(?:状态(?:下|时)?)?(?:LVOTG)?(?:峰值)?<(?:30|50)mmHg.{0,25}(?:激发|负荷)", full, re.I):
        return "latent_obstruction"

    # 5. Obstructive (oHCM)
    if has_obs:
        return "resting_obstruction"

    return "all"


def infer_heart_function_stage(
    relation_type: str,
    target_name: str,
    props: dict[str, Any] | None = None,
    quote: str = "",
) -> str:
    """Deterministically infer cardiac function / disease stage."""
    props = props or {}
    existing = str(props.get("heart_function_stage") or "").strip()
    if existing in HEART_FUNCTION_STAGE_LABELS and existing != "all":
        return existing

    cond = _norm(props.get("condition"))
    pop = _norm(props.get("population"))
    note = _norm(props.get("usage_note"))
    end = _norm(target_name)
    primary = ";".join(x for x in (pop, cond, note, end) if x)
    full = primary + ";" + _norm(quote)

    if re.search(r"基因型阳性[但而]?表型阴性|携带致病变异(?:而临床)?(?:尚未|未)发病|无症状致病基因携带者", primary):
        return "genotype_pos_phenotype_neg"
    if re.search(r"HFrEF|射血分数降低的心衰|终末期|LVEF[≤<]=?50%", primary, re.I):
        return "end_stage_hfref"
    if re.search(r"玛伐凯泰|心肌肌球蛋白抑制剂|\bCMI\b", primary, re.I) and "LVEF<50%" not in primary:
        return "cmi_initiation_ef55"
    if re.search(r"HFpEF|射血分数保留的心衰", primary, re.I):
        return "preserved_ef"
    if re.search(r"LVEF[≤<]=?50%|终末期", full, re.I) and any(
        k in end for k in ("恩格列净", "达格列净", "醛固酮", "ARNI", "心脏移植", "左心室辅助装置")
    ):
        return "end_stage_hfref"
    return "all"


def infer_care_setting(
    relation_type: str,
    target_name: str,
    props: dict[str, Any] | None = None,
    quote: str = "",
    doc_title: str = "",
) -> str:
    """Deterministically infer care setting, isolating provocation-test emergencies."""
    props = props or {}
    existing = str(props.get("care_setting") or "").strip()
    if existing in CARE_SETTING_LABELS:
        return existing

    cond = _norm(props.get("condition"))
    pop = _norm(props.get("population"))
    note = _norm(props.get("usage_note"))
    end = _norm(target_name)
    primary = ";".join(x for x in (pop, cond, note, end) if x)
    full = primary + ";" + _norm(quote)

    if _EMERGENCY_KEYWORDS.search(full) or (
        "负荷" in _norm(doc_title)
        and any(k in end for k in ("肾上腺素", "利多卡因", "胸外按压", "开放气道", "面罩通气", "电复律", "速效β受体阻滞剂"))
    ):
        return "provocation_test_emergency"
    if _PREGNANCY_KEYWORDS.search(primary):
        return "pregnancy"
    if _FAMILY_KEYWORDS.search(primary):
        return "family_genetics"
    if _PERIOPERATIVE_KEYWORDS.search(primary):
        return "perioperative"
    if _PROVOCATION_PROTOCOL_KEYWORDS.search(primary) and relation_type in (
        "RECOMMEND_CHECK",
        "DISEASE_HAS_CONTRAINDICATED_DRUG",
        "DISEASE_HAS_TREATMENT_MANAGEMENT",
    ):
        return "provocation_test_protocol"
    if _SCREENING_KEYWORDS.search(primary) or relation_type in (
        "DISEASE_HAS_DIFFERENTIAL",
        "DISEASE_HAS_EXAM_BASIS",
        "DISEASE_HAS_LAB_BASIS",
    ):
        return "outpatient_screening"
    return "routine_management"


def infer_polarity(
    relation_type: str,
    target_name: str,
    props: dict[str, Any] | None = None,
    quote: str = "",
) -> str:
    """Deterministically infer recommendation polarity (RECOMMEND / CAUTION / CONTRAINDICATED)."""
    props = props or {}
    existing = str(props.get("polarity") or "").strip().upper()
    if existing in POLARITY_LABELS:
        return existing
    # Do not overwrite ExamBasis diagnostic polarity ("POS"/"NEG")
    if relation_type == "DISEASE_HAS_EXAM_BASIS":
        return existing or "POS"

    rec_class = _norm(props.get("recommendation_class"))
    cond = _norm(props.get("condition"))
    note = _norm(props.get("usage_note"))
    end = _norm(target_name)
    text = ";".join(x for x in (end, cond, note, _norm(quote)) if x)

    if "CONTRAINDICATED" in relation_type or _CLASS_III_RE.match(rec_class):
        return "CONTRAINDICATED"
    if end.startswith(("不建议", "不推荐", "禁止", "避免")) or _CONTRAINDICATED_RE.search(end):
        return "CONTRAINDICATED"
    # Check if target clause itself is negated (e.g. 不推荐利用多巴酚丁胺进行HCM患者的激发试验)
    if _CONTRAINDICATED_RE.search(cond) and not re.search(r"禁忌证|不能耐受|不耐受", cond):
        return "CONTRAINDICATED"
    if rec_class in ("IIb", "Ⅱb") and "高强度运动" in end:
        return "CAUTION"
    if _CAUTION_RE.search(text):
        return "CAUTION"
    return "RECOMMEND"


def enrich_clinical_scope(
    relation_type: str,
    target_name: str,
    props: dict[str, Any] | None = None,
    quote: str = "",
    doc_title: str = "",
) -> dict[str, Any]:
    """Return updated properties dict enriched with the 4 clinical scope dimensions."""
    out = dict(props or {})
    out["hemodynamic_subtype"] = infer_hemodynamic_subtype(relation_type, target_name, out, quote)
    out["heart_function_stage"] = infer_heart_function_stage(relation_type, target_name, out, quote)
    out["care_setting"] = infer_care_setting(relation_type, target_name, out, quote, doc_title)
    if relation_type != "DISEASE_HAS_EXAM_BASIS":
        out["clinical_polarity"] = infer_polarity(relation_type, target_name, out, quote)
        if "polarity" not in out:
            out["polarity"] = out["clinical_polarity"]
    return out


def scopes_are_disjoint(
    left_props: dict[str, Any],
    right_props: dict[str, Any],
    target_name: str = "",
    left_quote: str = "",
    right_quote: str = "",
) -> bool:
    """Determine if a positive edge and a negative/contraindicated edge apply to
    clinically mutually exclusive patient strata, resolving false `polarity_conflict`.

    Covers key cardiology strata:
    1. Obstructive (oHCM) vs Non-obstructive (nHCM / absence of severe LVOTO)
       e.g., ACEI/ARB/Digoxin contraindicated in oHCM vs indicated in nHCM + AF or HFrEF without severe LVOTO.
    2. Routine second-line oHCM vs Severe obstruction crisis (LVOTG > 100 mmHg + hypotension/resting dyspnea)
       e.g., Verapamil Class I in beta-blocker-intolerant oHCM vs Class III when LVOTG > 100 mmHg with hypotension.
    3. End-stage HFrEF (LVEF < 50% without severe obstruction) vs Classic oHCM.
    4. Symptomatic refractory oHCM (NYHA III/IV) vs Asymptomatic oHCM with normal exercise tolerance
       e.g., Septal myectomy Class I vs Class III.
    5. Cautious low-dose diuretic for volume overload vs High-dose / aggressive diuresis causing preload drop.
    6. Different care settings (e.g., provocation test emergency vs routine outpatient management).
    """
    lp = enrich_clinical_scope("", target_name, left_props, left_quote)
    rp = enrich_clinical_scope("", target_name, right_props, right_quote)

    lh, rh = lp["hemodynamic_subtype"], rp["hemodynamic_subtype"]
    ls, rs = lp["heart_function_stage"], rp["heart_function_stage"]
    lc, rc = lp["care_setting"], rp["care_setting"]

    # Disjoint hemodynamic subtypes
    disjoint_hemo_pairs = {
        frozenset({"resting_obstruction", "non_obstructive"}),
        frozenset({"latent_obstruction", "non_obstructive"}),
        frozenset({"resting_obstruction", "severe_obstruction_crisis"}),
        frozenset({"non_obstructive", "severe_obstruction_crisis"}),
    }
    if frozenset({lh, rh}) in disjoint_hemo_pairs:
        return True

    # End-stage HFrEF without severe obstruction vs Obstructive HCM
    l_text = _norm(f"{lp.get('population', '')};{lp.get('condition', '')};{lp.get('usage_note', '')}")
    r_text = _norm(f"{rp.get('population', '')};{rp.get('condition', '')};{rp.get('usage_note', '')}")
    if (
        (ls == "end_stage_hfref" and "无严重流出道梗阻" in l_text and rh == "resting_obstruction")
        or (rs == "end_stage_hfref" and "无严重流出道梗阻" in r_text and lh == "resting_obstruction")
    ):
        return True

    # Symptomatic refractory (NYHA III/IV or severe symptoms) vs Asymptomatic normal tolerance
    def _symptom_side(txt: str) -> int:
        if re.search(r"无症状", txt) and not re.search(r"有症状|NYHA.{0,6}(?:III|IV|Ⅲ|Ⅳ)", txt, re.I):
            return -1
        if re.search(r"有症状|严重胸痛|NYHA.{0,8}(?:III|IV|Ⅲ|Ⅳ)|药物治疗(?:无效|后仍)", txt, re.I) and "无症状" not in txt:
            return 1
        return 0

    if _symptom_side(l_text) * _symptom_side(r_text) == -1:
        return True

    # Low-dose cautious diuretic in volume-overloaded patients vs high-dose/aggressive diuretic harm
    if (
        ("小剂量" in l_text and ("容量过载" in l_text or "充盈压高" in l_text) and "大剂量利尿剂" in r_text)
        or ("小剂量" in r_text and ("容量过载" in r_text or "充盈压高" in r_text) and "大剂量利尿剂" in l_text)
    ):
        return True

    # Provocation test emergency vs routine management
    if (lc == "provocation_test_emergency") != (rc == "provocation_test_emergency"):
        return True

    return False
