"""图谱输出归一化：LLM 混用的中文名/编码统一到模板编码。"""

import json
import logging
import re
import unicodedata
from typing import Any

logger = logging.getLogger("zoe-cdss")

# ── graph output normalization ──────────────────────────────────────────────
# The LLM frequently mixes className ("疾病") with classCode ("Disease") and
# free-form Chinese relation names ("检查") with codes ("RECOMMEND_CHECK").
# These maps canonicalize such output to the codes used by graph templates so
# one entity type never splits into multiple labels (疾病/Disease duplicates)
# and relations stay addressable by their template codes.

GRAPH_LABEL_ALIASES: dict[str, str] = {
    # ── V3.0 目录与疾病 ──
    "专科": "Specialty",
    "Specialty": "Specialty",
    "疾病大类": "DiseaseCategory",
    "DiseaseCategory": "DiseaseCategory",
    "疾病亚类": "DiseaseSubcategory",
    "DiseaseSubcategory": "DiseaseSubcategory",
    "疾病": "Disease",
    "Disease": "Disease",
    "标准诊断": "StandardDiagnosis",
    "StandardDiagnosis": "StandardDiagnosis",
    "诊断ICD-10": "StandardDiagnosis",
    "ICD10": "StandardDiagnosis",
    "ICD10诊断项": "StandardDiagnosis",
    "手术ICD-9": "Procedure",
    "ICD9": "Procedure",

    # ── V3.0 医学事实 ──
    "疾病定义": "Definition",
    "Definition": "Definition",
    "定义明细": "DefinitionComponent",
    "DefinitionComponent": "DefinitionComponent",
    "病因": "Etiology",
    "Etiology": "Etiology",
    "病理生理": "Pathophysiology",
    "Pathophysiology": "Pathophysiology",
    "流行病学": "Epidemiology",
    "Epidemiology": "Epidemiology",
    "症状": "Symptom",
    "Symptom": "Symptom",
    "体征": "Sign",
    "Sign": "Sign",
    "生命体征": "VitalSignItem",
    "VitalSignItem": "VitalSignItem",
    "VITAL_SIGNS": "VitalSignItem",
    "危险因素": "RiskFactor",
    "RiskFactor": "RiskFactor",
    "致病因素": "RiskFactor",
    "并发症": "Complication",
    "Complication": "Complication",
    "鉴别诊断": "DifferentialDiagnosis",
    "DifferentialDiagnosis": "DifferentialDiagnosis",
    "风险分层": "RiskStratification",
    "RiskStratification": "RiskStratification",
    "预后": "Prognosis",
    "Prognosis": "Prognosis",
    "预防": "Prevention",
    "Prevention": "Prevention",
    "随访": "FollowUp",
    "FollowUp": "FollowUp",
    "禁忌": "Contraindication",
    "禁忌症": "Contraindication",
    "Contraindication": "Contraindication",

    # ── V3.0 检查、检验、治疗和动作 ──
    "检查方案": "ExamPlan",
    "EXAM_PLAN": "ExamPlan",
    "ExamPlan": "ExamPlan",
    "检查项目": "ExamItem",
    "检查": "ExamItem",
    "ExamItem": "ExamItem",
    "Check": "ExamItem",
    "Exam": "ExamItem",
    # 2026-11 图谱单源：检查发现/ExamObservation（旧概念节点）→ ExamBasis（依据节点）
    "检查发现": "ExamBasis",
    "检查依据": "ExamBasis",
    "ExamBasis": "ExamBasis",
    "ExamObservation": "ExamBasis",
    "ExamIndicator": "ExamBasis",
    "检验项目": "LabItem",
    "检验": "LabItem",
    "LabItem": "LabItem",
    "LabCheck": "LabItem",
    "LabTest": "LabItem",
    # 2026-11 图谱单源：检验细项/LabSubitem（旧概念节点）→ LabBasis（依据节点）
    "检验细项": "LabBasis",
    "检验依据": "LabBasis",
    "LabBasis": "LabBasis",
    "LabSubitem": "LabBasis",
    "检验标本": "LabSample",
    "LabSample": "LabSample",
    "治疗方案": "TreatmentPlan",
    "TreatmentPlan": "TreatmentPlan",
    "TREATMENT_PALN": "TreatmentPlan",
    "药品": "Medication",
    "药物": "Medication",
    "Medication": "Medication",
    "Drug": "Medication",
    "药品项目": "Medication",
    "药品分类": "DrugClass",
    "手术": "Procedure",
    "操作": "Procedure",
    "手术/操作": "Procedure",
    "手术项目": "Procedure",
    "Procedure": "Procedure",
    "Operation": "Procedure",
    "StandardProcedure": "Procedure",
    "治疗项目": "TreatmentItem",
    "治疗方法": "TreatmentItem",
    "治疗手段": "TreatmentItem",
    "生活方式干预": "TreatmentItem",
    "TreatmentItem": "TreatmentItem",
    "Treatment": "TreatmentItem",

    # ── V3.0 来源、证据、推荐与别名 ──
    "指南": "Guideline",
    "临床指南": "Guideline",
    "教材": "Guideline",
    "共识": "Guideline",
    "说明书": "Guideline",
    "Guideline": "Guideline",
    "CLINICAL_GUIDELINES": "Guideline",
    "来源章节": "SourceSection",
    "SourceSection": "SourceSection",
    "证据": "Evidence",
    "证据片段": "Evidence",
    "Evidence": "Evidence",
    "临床规则": "ClinicalRule",
    "ClinicalRule": "ClinicalRule",
    "诊断入组规则": "ClinicalRule",
    "DIAGNOSIS_RULES": "ClinicalRule",
    "质控任务规则": "ClinicalRule",
    "QUALITY_CONTROL_RULES": "ClinicalRule",
    "推荐陈述": "RecommendationStatement",
    "RecommendationStatement": "RecommendationStatement",
    "术语别名": "MedicalTermAlias",
    "MedicalTermAlias": "MedicalTermAlias",
    "别名": "MedicalTermAlias",
    "Alias": "MedicalTermAlias",

    # ── V3.0 专病差异扩展 ──
    "基因": "Gene",
    "Gene": "Gene",
    "基因变异": "GeneticVariant",
    "GeneticVariant": "GeneticVariant",
    "遗传模式": "InheritancePattern",
    "InheritancePattern": "InheritancePattern",
    "家族史": "FamilyHistory",
    "FamilyHistory": "FamilyHistory",
    "影像学表现": "ImagingPattern",
    "ImagingPattern": "ImagingPattern",
    "Imageology": "ImagingPattern",
    "器械/装置": "Device",
    "器械": "Device",
    "Device": "Device",
    "阈值规则": "ThresholdRule",
    "ThresholdRule": "ThresholdRule",

    # ── 历史与辅助兼容 ──
    "评估": "AssessmentScale",
    "评估表单": "AssessmentScale",
    "量表": "AssessmentScale",
    "疗程管理": "TREATMENT_MANAGEMENT",
    "填报指标": "FILL_INDICATORS",
    "中药处方": "TcmPrescription",
    "中医证型": "TcmSyndrome",
    "人群": "Crowd",
    "发病部位": "Part",
    "科室": "Department",
    "相关疾病": "RelatedDisease",
    "图谱节点标签": "NODE",
}

GRAPH_RELATION_ALIASES: dict[str, str] = {
    # ── V3.0 目录与诊断关系 ──
    "has_category": "has_category",
    "专科包含疾病大类": "has_category",
    "has_subcategory": "has_subcategory",
    "大类包含疾病亚类": "has_subcategory",
    "has_disease": "has_disease",
    "大类包含疾病诊断": "has_disease",
    "亚类包含疾病诊断": "has_disease",
    "has_clinical_subtype": "has_clinical_subtype",
    "待分型诊断包含具体分型": "has_clinical_subtype",
    "has_standard_diagnosis": "has_standard_diagnosis",
    "疾病绑定标准诊断": "has_standard_diagnosis",
    "has_alias": "has_alias",
    "疾病别名": "has_alias",
    "症状别名": "has_alias",
    "体征别名": "has_alias",
    "检查项目别名": "has_alias",
    "检查发现别名": "has_alias",
    "检验项目别名": "has_alias",
    "检验细项别名": "has_alias",
    "药品别名": "has_alias",
    "手术/操作别名": "has_alias",
    "治疗项目别名": "has_alias",

    # ── V3.0 医学事实关系 ──
    "has_definition": "has_definition",
    "有疾病定义": "has_definition",
    "has_definition_component": "has_definition_component",
    "定义拆解明细": "has_definition_component",
    "has_etiology": "has_etiology",
    "有病因": "has_etiology",
    "has_pathophysiology": "has_pathophysiology",
    "有病理生理": "has_pathophysiology",
    "has_epidemiology": "has_epidemiology",
    "有流行病学": "has_epidemiology",
    "has_symptom": "has_symptom",
    "有症状": "has_symptom",
    "HAS_SYMPTOM": "has_symptom",
    "has_sign": "has_sign",
    "有体征": "has_sign",
    "has_risk_factor": "has_risk_factor",
    "有危险因素": "has_risk_factor",
    "相关危险因素": "has_risk_factor",
    "致病因素": "has_risk_factor",
    "DISEASE_HAS_RISK_FACTOR": "has_risk_factor",
    "has_complication": "has_complication",
    "有并发症": "has_complication",
    "DISEASE_HAS_COMPLICATION": "has_complication",
    "has_differential_diagnosis": "has_differential_diagnosis",
    "有鉴别诊断对象": "has_differential_diagnosis",
    "has_differential_rule": "has_differential_rule",
    "有鉴别规则": "has_differential_rule",
    "has_risk_stratification": "has_risk_stratification",
    "有风险分层": "has_risk_stratification",
    "has_followup": "has_followup",
    "有随访": "has_followup",
    "has_prognosis": "has_prognosis",
    "有预后": "has_prognosis",
    "has_prevention": "has_prevention",
    "有预防": "has_prevention",

    # ── V3.0 检查与检验关系 ──
    "has_exam_plan": "has_exam_plan",
    "疾病有检查方案": "has_exam_plan",
    "DISEASE_HAS_EXAM_PLAN": "has_exam_plan",
    "includes_exam_item": "includes_exam_item",
    "检查方案包含检查项目": "includes_exam_item",
    "exam_item_has_observation": "exam_item_has_observation",
    "has_exam_item": "has_exam_item",
    "疾病有检查项目": "has_exam_item",
    "has_lab_item": "has_lab_item",
    "疾病有检验项目": "has_lab_item",
    # 2026-11 图谱单源：旧概念关系 → 依据边（大写终态码，与 CDSS Cypher 同名）
    "DISEASE_HAS_EXAM_BASIS": "DISEASE_HAS_EXAM_BASIS",
    "疾病有检查依据": "DISEASE_HAS_EXAM_BASIS",
    "has_exam_basis": "DISEASE_HAS_EXAM_BASIS",
    "has_exam_observation": "DISEASE_HAS_EXAM_BASIS",
    "疾病有检查发现": "DISEASE_HAS_EXAM_BASIS",
    "DISEASE_HAS_LAB_BASIS": "DISEASE_HAS_LAB_BASIS",
    "疾病有检验依据": "DISEASE_HAS_LAB_BASIS",
    "has_lab_basis": "DISEASE_HAS_LAB_BASIS",
    "has_lab_subitem": "DISEASE_HAS_LAB_BASIS",
    "疾病有检验细项": "DISEASE_HAS_LAB_BASIS",
    "has_medication": "has_medication",
    "疾病有推荐药物": "has_medication",
    "has_procedure": "has_procedure",
    "疾病有推荐手术": "has_procedure",
    "has_treatment_item": "has_treatment_item",
    "疾病有治疗项目": "has_treatment_item",
    "has_diagnostic_criteria": "has_diagnostic_criteria",
    "有诊断标准": "has_diagnostic_criteria",
    "疾病有诊断标准": "has_diagnostic_criteria",
    "has_diagnostic_component": "has_diagnostic_component",
    "诊断标准明细": "has_diagnostic_component",
    "has_clinical_rule": "has_clinical_rule",
    "疾病有临床规则": "has_clinical_rule",
    "has_threshold_rule": "has_threshold_rule",
    "疾病有阈值规则": "has_threshold_rule",
    "has_clinical_pathway": "has_clinical_pathway",
    "疾病有专病路径": "has_clinical_pathway",
    "based_on_guideline": "based_on_guideline",
    "疾病基于指南": "based_on_guideline",
    "检查项目产生检查发现": "exam_item_has_observation",
    "has_lab_plan": "has_lab_plan",
    "疾病有检验方案": "has_lab_plan",
    "includes_lab_item": "includes_lab_item",
    "检验方案包含检验项目": "includes_lab_item",
    "lab_item_has_subitem": "lab_item_has_subitem",
    "检验项目包含检验细项": "lab_item_has_subitem",
    "uses_lab_sample": "uses_lab_sample",
    "检验细项使用标本": "uses_lab_sample",

    # ── V3.0 治疗和正式推荐关系 ──
    "has_treatment_plan": "has_treatment_plan",
    "疾病有治疗方案": "has_treatment_plan",
    "DISEASE_HAS_TREATMENT_PALN": "has_treatment_plan",
    "includes_medication": "includes_medication",
    "方案包含药品": "includes_medication",
    "includes_procedure": "includes_procedure",
    "方案包含手术/操作": "includes_procedure",
    "includes_treatment_item": "includes_treatment_item",
    "方案包含其他治疗项目": "includes_treatment_item",
    "recommends_action": "recommends_action",
    "规则触发正式推荐": "recommends_action",
    "recommends_medication": "recommends_medication",
    "推荐药品": "recommends_medication",
    "recommends_procedure": "recommends_procedure",
    "推荐手术/操作": "recommends_procedure",
    "recommends_treatment_item": "recommends_treatment_item",
    "推荐治疗项目": "recommends_treatment_item",
    "has_contraindication": "has_contraindication",
    "推荐有禁忌或排除条件": "has_contraindication",

    # ── V3.0 来源与证据关系 ──
    "has_source_section": "has_source_section",
    "文献包含章节": "has_source_section",
    "has_evidence": "has_evidence",
    "章节包含证据片段": "has_evidence",
    "supported_by_evidence": "supported_by_evidence",
    "知识有证据支撑": "supported_by_evidence",
    "uses_primary_evidence": "uses_primary_evidence",
    "推荐使用主证据": "uses_primary_evidence",
    "uses_supporting_evidence": "uses_supporting_evidence",
    "推荐使用支持证据": "uses_supporting_evidence",
    "uses_primary_guideline": "uses_primary_guideline",
    "推荐主依据文献": "uses_primary_guideline",

    # ── 历史兼容映射 ──
    "ALIAS_IS": "ALIAS_IS",
    "HAS_ICD10": "HAS_ICD10",
    "DISEASE_HAS_VITAL_SIGNS": "DISEASE_HAS_VITAL_SIGNS",
    "RECOMMEND_CHECK": "RECOMMEND_CHECK",
    "RECOMMEND_LAB_CHECK": "RECOMMEND_LAB_CHECK",
    "HAS_DRUG": "HAS_DRUG",
    "HAS_SYMPTOM": "HAS_SYMPTOM",
    "DISEASE_HAS_COMPLICATION": "DISEASE_HAS_COMPLICATION",
    "RECOMMEND_TREATMENT": "RECOMMEND_TREATMENT",
    "RECOMMEND_OPERATION": "RECOMMEND_OPERATION",
    "DISEASE_HAS_TREATMENT_MANAGEMENT": "DISEASE_HAS_TREATMENT_MANAGEMENT",
    "DISEASE_HAS_QUALITY_CONTROL_RULES": "DISEASE_HAS_QUALITY_CONTROL_RULES",
    "DISEASE_HAS_FILL_INDICATORS": "DISEASE_HAS_FILL_INDICATORS",
    "DISEASE_HAS_DIAGNOSIS_RULES": "DISEASE_HAS_DIAGNOSIS_RULES",
    "DISEASE_HAS_CLINICAL_GUIDELINES": "DISEASE_HAS_CLINICAL_GUIDELINES",
    "DISEASE_HAS_IMAGEOLOGY": "DISEASE_HAS_IMAGEOLOGY",
    "检查": "RECOMMEND_CHECK",
}

RELATION_TYPE_CN_MAP: dict[str, str] = {
    # 临床疾病与诊断
    "has_symptom": "症状",
    "has_sign": "体征",
    "has_vital_sign_item": "生命体征",
    "has_clinical_subtype": "临床亚型",
    "has_standard_diagnosis": "标准诊断",
    "has_alias": "别名",
    "has_definition": "疾病定义",
    "has_definition_component": "定义拆解明细",
    "has_etiology": "病因",
    "has_pathophysiology": "病理生理",
    "has_epidemiology": "流行病学",
    "has_risk_factor": "危险因素",
    "has_complication": "并发症",
    "has_differential_diagnosis": "鉴别诊断",
    "has_differential_rule": "鉴别规则",
    "has_diagnostic_criteria": "诊断标准",
    "has_diagnostic_component": "诊断标准明细",
    "has_risk_stratification": "风险分层",
    "has_prognosis": "预后",
    "has_prevention": "预防",
    "has_followup": "随访",
    "has_contraindication": "禁忌",
    # 检查与检验
    "has_exam_plan": "检查方案",
    "has_exam_item": "检查项目",
    "DISEASE_HAS_EXAM_BASIS": "疾病有检查依据",
    "has_exam_observation": "疾病有检查依据",
    "exam_item_has_observation": "检查发现",
    "includes_exam_item": "包含检查项目",
    "has_lab_plan": "检验方案",
    "has_lab_item": "检验项目",
    "DISEASE_HAS_LAB_BASIS": "疾病有检验依据",
    "has_lab_subitem": "疾病有检验依据",
    "lab_item_has_subitem": "包含检验细项",
    "includes_lab_item": "包含检验项目",
    "uses_lab_sample": "使用标本",
    # 治疗与药物
    "has_treatment_plan": "治疗方案",
    "has_treatment_item": "治疗项目",
    "has_medication": "推荐药物",
    "has_procedure": "推荐手术",
    "recommends_medication": "推荐药品",
    "recommends_procedure": "推荐手术",
    "recommends_treatment_item": "推荐治疗项目",
    "recommends_action": "推荐措施",
    "includes_medication": "包含药品",
    "includes_procedure": "包含手术/操作",
    "includes_treatment_item": "包含治疗项目",
    # 规则与指南
    "has_clinical_rule": "临床规则",
    "has_threshold_rule": "阈值规则",
    "has_clinical_pathway": "专病路径",
    "based_on_guideline": "依据指南",
    "supported_by_evidence": "证据支撑",
    "uses_primary_guideline": "主依据指南",
    "uses_primary_evidence": "主依据证据",
    "uses_supporting_evidence": "支持证据",
    "has_source_section": "文献章节",
    "has_evidence": "证据片段",
    # 分类层级
    "has_category": "专科大类",
    "has_subcategory": "疾病亚类",
    "has_disease": "包含疾病",
    # 通用概念与扩展
    "has_department": "所属科室",
    "has_body_part": "发病部位",
    "has_cause": "病因",
    "has_target_population": "易发人群",
    "has_side_effect": "不良反应",
    "related_to": "关联",
}


def resolve_relation_cn_name(relation_name: str | None, relation_type: str | None) -> str:
    """Resolve Chinese name for a relationship."""
    if relation_name and re.search(r"[\u4e00-\u9fa5]", relation_name):
        return relation_name.strip()
    if relation_name:
        key = relation_name.strip().lower()
        if key in RELATION_TYPE_CN_MAP:
            return RELATION_TYPE_CN_MAP[key]
    if relation_type:
        key = relation_type.strip().lower()
        if key in RELATION_TYPE_CN_MAP:
            return RELATION_TYPE_CN_MAP[key]
    if relation_name and relation_name.strip():
        return relation_name.strip()
    if relation_type and relation_type.strip():
        return relation_type.strip()
    return "关联"


def _code_of(item: dict[str, Any], *keys: str) -> str:
    """First non-empty value among keys, stripped."""
    for key in keys:
        value = item.get(key)
        if value:
            return str(value).strip()
    return ""


def build_graph_normalization_maps(
    node_classes: list[dict[str, Any]],
    relation_templates: list[dict[str, Any]],
) -> tuple[dict[str, str], dict[str, str]]:
    """Build className→classCode / relationName→relationCode maps.

    Template definitions win over the built-in aliases; the aliases fill the
    gaps for classes/relations the current template does not declare.
    """
    label_map: dict[str, str] = {}
    for nc in node_classes:
        code = _code_of(nc, "classCode", "class_code", "code", "label")
        name = _code_of(nc, "className", "class_name", "name")
        if code:
            label_map[code] = code
            if name:
                label_map.setdefault(name, code)
    for name, code in GRAPH_LABEL_ALIASES.items():
        label_map.setdefault(name, code)

    rel_map: dict[str, str] = {}
    for rt in relation_templates:
        code = _code_of(rt, "relationCode", "relation_code", "code", "type")
        name = _code_of(rt, "relationName", "relation_name", "name")
        if code:
            rel_map[code] = code
            if name:
                rel_map.setdefault(name, code)
    for name, code in GRAPH_RELATION_ALIASES.items():
        rel_map.setdefault(name, code)
    return label_map, rel_map


def normalize_graph_output(
    node_classes: list[dict[str, Any]],
    relation_templates: list[dict[str, Any]],
    data: dict[str, Any],
) -> dict[str, Any]:
    """Canonicalize node labels / relation types in an LLM graph response.

    Runs before merge/persist so the (label, name) dedup treats "疾病/高血压"
    and "Disease/高血压" as the same node instead of creating duplicates.
    """
    label_map, rel_map = build_graph_normalization_maps(node_classes, relation_templates)

    def normalize_label(value: Any) -> str:
        label = str(value or "").strip()
        return label_map.get(label, label)

    def normalize_type(value: Any) -> str:
        rel_type = str(value or "").strip()
        if not rel_type:
            return rel_type
        if rel_type in rel_map:
            return rel_map[rel_type]
        # Hybrid forms the model sometimes emits: 并发症(DISEASE_HAS_COMPLICATION)
        match = re.search(r"\(([A-Z][A-Z0-9_]*)\)\s*$", rel_type)
        if match:
            return match.group(1)
        return rel_type

    nodes: list[dict[str, Any]] = []
    for node in data.get("nodes") or []:
        if not isinstance(node, dict):
            nodes.append(node)
            continue
        normalized = dict(node)
        raw_label = str(normalized.get("label") or "").strip()
        normalized["label"] = normalize_label(raw_label)
        if normalized["label"] != raw_label:
            logger.info("graph label normalized %r -> %r", raw_label, normalized["label"])
        elif raw_label and raw_label not in label_map and node_classes:
            # Only warn when the template defines the type system; the
            # persist-time safety net has no template context and would
            # otherwise flag every canonical code as unknown.
            logger.warning("graph node label not in template/aliases, kept as-is: %r", raw_label)
        nodes.append(normalized)

    relationships: list[dict[str, Any]] = []
    for rel in data.get("relationships") or []:
        if not isinstance(rel, dict):
            relationships.append(rel)
            continue
        normalized = dict(rel)
        raw_type = str(normalized.get("type") or "").strip()
        normalized["type"] = normalize_type(raw_type)
        if normalized["type"] != raw_type:
            logger.info("graph relation type normalized %r -> %r", raw_type, normalized["type"])
        relationships.append(normalized)

    return {"nodes": nodes, "relationships": relationships}


# ── focus disease normalization & matching ──────────────────────────────────

_FOCUS_SPLIT_RE = re.compile(r"[,，;；、\n\r]+")
_FOCUS_NOISE_RE = re.compile(r"[\s\-_·'\"“”‘’()（）\[\]【】]")
_FOCUS_ASCII_RE = re.compile(r"^[a-z0-9.]+$")
_FOCUS_CODE_HINT_RE = re.compile(r"^[a-z]\d{2}(?:\.[a-z0-9]+)?$", re.I)


def _norm_focus_token(text: Any) -> str:
    s = unicodedata.normalize("NFKC", str(text or "")).strip().lower()
    return _FOCUS_NOISE_RE.sub("", s)


def normalize_focus_diseases(values: list[str] | str | None) -> list[str]:
    """清洗并去重可选目标病种列表（保留输入展示顺序，空输入返回 []）。"""
    if not values:
        return []
    raw_items = [values] if isinstance(values, str) else list(values)
    out: list[str] = []
    seen: set[str] = set()
    for item in raw_items:
        for piece in _FOCUS_SPLIT_RE.split(str(item or "")):
            cleaned = piece.strip()
            key = _norm_focus_token(cleaned)
            if not cleaned or not key or key in seen:
                continue
            seen.add(key)
            out.append(cleaned)
    return out


def expand_focus_disease_context(
    db: Any | None,
    focus_diseases: list[str] | None,
    *,
    strict: bool = False,
) -> dict[str, set[str]]:
    """将用户输入的目标病种名/编码扩展为归一化匹配上下文（含字典标准名、编码与同义词）。"""
    cleaned = normalize_focus_diseases(focus_diseases)
    names: set[str] = set()
    codes: set[str] = set()
    raw_lower: set[str] = set()
    uncoded_names: set[str] = set()
    for item in cleaned:
        norm = _norm_focus_token(item)
        if norm:
            names.add(norm)
        low = unicodedata.normalize("NFKC", item).strip().lower()
        if low:
            raw_lower.add(low)
            if _FOCUS_CODE_HINT_RE.match(low):
                codes.add(low)
        # 兼容前端展示格式 "急性心肌梗死 (I21.900)" 或 "急性心肌梗死（I21.900）"
        m = re.match(r"^(.+?)\s*[（(]([A-Za-z0-9._-]+)[)）]\s*$", item)
        if m:
            part_name = _norm_focus_token(m.group(1))
            part_code = m.group(2).strip().lower()
            if part_name:
                names.add(part_name)
            if part_code:
                codes.add(part_code)
                names.add(_norm_focus_token(part_code))
        elif norm and low not in codes:
            uncoded_names.add(norm)

    if not cleaned or db is None:
        return {"names": names, "codes": codes, "raw": raw_lower}

    try:
        with db.connect() as conn:
            term_codes: dict[str, set[str]] = {}
            tables = {
                r[0]
                for r in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                ).fetchall()
            }
            if "nlp_lexicon_terms" in tables:
                rows = conn.execute(
                    "SELECT code, term, synonyms_json FROM nlp_lexicon_terms "
                    "WHERE category = 'disease'"
                ).fetchall()
                parsed_rows: list[tuple[str, set[str]]] = []
                parent_prefixes: set[str] = set()
                strict_rows: list[tuple[str, str, set[str]]] = []
                for row in rows:
                    code = str(row["code"] or "").strip().lower()
                    term = str(row["term"] or "").strip()
                    try:
                        syns = json.loads(row["synonyms_json"] or "[]")
                    except (TypeError, ValueError):
                        syns = []
                    term_norm = _norm_focus_token(term)
                    cand_norms = {term_norm}
                    for s in syns if isinstance(syns, list) else []:
                        sn = _norm_focus_token(s)
                        if sn:
                            cand_norms.add(sn)
                    cand_norms.discard("")
                    if strict:
                        term_codes.setdefault(term_norm, set()).add(code)
                        strict_rows.append((code, term_norm, cand_norms))
                        continue
                    parsed_rows.append((code, cand_norms))
                    if (code and code in codes) or (cand_norms & names):
                        if code:
                            codes.add(code)
                            # ICD-10 `.9` 未特指主类码（如 I21.900 急性心肌梗死）自动覆盖同三位类目下亚型
                            # （如 I21.300x004 STEMI / I21.400 NSTEMI），而具体亚型不反向扩张。
                            m_parent = re.match(r"^([a-z]\d{2})\.9", code)
                            if m_parent:
                                parent_prefixes.add(m_parent.group(1) + ".")
                        names.update(cand_norms)

                if strict:
                    unspecified = uncoded_names - term_codes.keys()
                    for code, term, aliases in strict_rows:
                        if code in codes or term in uncoded_names or aliases & unspecified:
                            codes.add(code)
                            if re.fullmatch(r"[a-z]\d{2}\.9(?:00)?", code):
                                parent_prefixes.add(code[:4])
                    codes.update(code for code, _, _ in strict_rows if any(code.startswith(p) for p in parent_prefixes))
                    for code, term, aliases in strict_rows:
                        if code in codes:
                            names.add(term)
                            names.update(alias for alias in aliases if not (term_codes.get(alias, set()) - codes))

                if parent_prefixes:
                    for code, cand_norms in parsed_rows:
                        if code and any(code.startswith(pref) for pref in parent_prefixes):
                            codes.add(code)
                            names.update(cand_norms)

            if "dict_synonyms" in tables:
                syn_rows = conn.execute(
                    "SELECT target_code, target_term, synonym, norm_synonym "
                    "FROM dict_synonyms WHERE category = 'disease' AND enabled = 1"
                ).fetchall()
                for row in syn_rows:
                    tcode = str(row["target_code"] or "").strip().lower()
                    tterm_norm = _norm_focus_token(row["target_term"])
                    snorm = _norm_focus_token(row["synonym"]) or str(row["norm_synonym"] or "").strip().lower()
                    if strict and (term_codes.get(snorm, set()) - codes or (
                        tcode not in codes and tterm_norm not in uncoded_names and snorm not in uncoded_names - term_codes.keys()
                    )):
                        continue
                    if (
                        (tcode and tcode in codes)
                        or (tterm_norm and tterm_norm in names)
                        or (snorm and snorm in names)
                    ):
                        if tcode:
                            codes.add(tcode)
                        if tterm_norm:
                            names.add(tterm_norm)
                        if snorm:
                            names.add(snorm)
    except Exception as exc:
        logger.debug("focus disease dict expansion skipped: %s", exc)

    return {"names": names, "codes": codes, "raw": raw_lower}


def matches_focus_disease(
    name: str,
    focus_ctx: dict[str, set[str]],
    *,
    code: str = "",
    aliases: list[str] | None = None,
    strict: bool = False,
) -> bool:
    """判断疾病节点/编码是否命中目标聚焦病种（兼容编码、别名、中文子串与 ASCII 词边界）。"""
    focus_names = focus_ctx.get("names") or set()
    focus_codes = focus_ctx.get("codes") or set()
    if not focus_names and not focus_codes:
        return True

    norm_code = str(code or "").strip().lower()
    if norm_code and norm_code in focus_codes:
        return True

    candidates_raw = [str(name or "").strip(), *(str(a or "").strip() for a in (aliases or []))]
    for raw in candidates_raw:
        if not raw:
            continue
        low_raw = unicodedata.normalize("NFKC", raw).lower()
        norm = _norm_focus_token(raw)
        if not norm:
            continue
        if norm in focus_names or norm in focus_codes:
            return True
        for target in focus_names:
            if not target:
                continue
            if strict:
                if _FOCUS_ASCII_RE.fullmatch(target) and norm == f"急性{target}":
                    return True
                continue
            if _FOCUS_ASCII_RE.match(target):
                if len(target) >= 2 and re.search(
                    rf"(?<![a-z0-9]){re.escape(target)}(?![a-z0-9])", low_raw
                ):
                    return True
            else:
                if len(target) >= 2 and len(norm) >= 2 and (target in norm or norm in target):
                    return True
    return False


