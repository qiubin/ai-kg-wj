import asyncio
import functools
import hashlib
import json
import logging
import re
import threading
import time
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

from app.clients.llm_client import (  # noqa: E501
    LLMClient,
    LLMOutputError,
    LLMProviderError,
    LLMTransientError,
    LLMTruncationError,
)
from app.core.config import Settings
from app.db.database import Database, utc_now
from app.db.schema import ensure_once
from app.services.evidence_aligner import EvidenceAligner
from app.services.evidence_retrieval_service_v2 import (
    EvidenceRetriever,
    FieldQuery,
    build_evidence_text,
    _terms,
)
from app.services.prompt_service import PromptService
from app.services.sys_config_service import SysConfigService, resolve_config
from app.templating import (
    SchemaValidator,
    build_v3_graph_templates,
    compile_document_meta_schema,
    compile_graph_schema,
    compile_knowledge_schema,
)
from app.templating.graph_relation_properties import (
    add_default_relation_properties,
    relation_fields_for_edge,
    relation_property_schema,
    relation_template_key,
    valid_relation_property,
)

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


class AdaptiveGate:
    """Dynamic concurrency gate.

    Shrinks after consecutive transient LLM failures (circuit-breaker-lite to
    avoid retry storms) and recovers after a stable run of successes.
    Usable with `async with gate:` like asyncio.Semaphore.
    """

    def __init__(self, max_concurrency: int, min_concurrency: int = 1):
        self._max = max(1, max_concurrency)
        self._min = max(1, min_concurrency)
        self._current = self._max
        self._active = 0
        self._condition = asyncio.Condition()
        self._fail_streak = 0
        self._success_streak = 0

    async def __aenter__(self) -> "AdaptiveGate":
        await self.acquire()
        return self

    async def __aexit__(self, *exc_info: Any) -> None:
        await self.release()

    async def acquire(self) -> None:
        async with self._condition:
            while self._active >= self._current:
                await self._condition.wait()
            self._active += 1

    async def release(self) -> None:
        async with self._condition:
            self._active -= 1
            self._condition.notify_all()

    def set_max(self, max_concurrency: int) -> None:
        """Apply a new page-configured ceiling to a long-lived gate.

        后台任务持有的是进程级单例 service,门是在构造时按当时的并发值建的;
        在设置页改并发后必须重新同步,否则要重启进程才生效。
        """
        new_max = max(1, max_concurrency)
        if new_max == self._max:
            return
        self._max = new_max
        self._current = min(max(self._current, self._min), new_max)
        logger.info("adaptive gate max concurrency set to %s (current %s)", new_max, self._current)

    def on_failure(self) -> None:
        """Record a transient failure; shrink concurrency after 3 in a row."""
        self._fail_streak += 1
        self._success_streak = 0
        if self._fail_streak >= 3 and self._current > self._min:
            self._current -= 1
            self._fail_streak = 0
            logger.warning("adaptive gate shrank concurrency to %s", self._current)

    def on_success(self) -> None:
        """Record a success; grow back after a stable run."""
        self._success_streak += 1
        self._fail_streak = 0
        if self._success_streak >= 10 and self._current < self._max:
            self._current += 1
            self._success_streak = 0
            logger.info("adaptive gate grew concurrency to %s", self._current)


class KnowledgeCenterService:
    """Knowledge extraction and graph construction (LLM-only, no regex fallback).

    Extraction always requires an LLM API. Regex fallback was removed because
    degraded data is unreliable for CDSS knowledge production.
    """

    # Merges of partially overlapping doc sets may finish in any order; the
    # per-group lock serializes read-merge-rebuild so every rebuild is one
    # whole group snapshot and the last job to finish wins deterministically.
    _merge_locks: dict[str, "threading.Lock"] = {}
    _merge_locks_guard = threading.Lock()

    @classmethod
    def _merge_group_lock(cls, merge_group: str) -> threading.Lock:
        with cls._merge_locks_guard:
            return cls._merge_locks.setdefault(merge_group, threading.Lock())

    def _serialized_merge(method: Callable[..., Any]) -> Callable[..., Any]:
        """Serialize `merge_documents` per merge group (decorator)."""

        @functools.wraps(method)
        def wrapper(
            self: "KnowledgeCenterService", *args: Any, **kwargs: Any
        ) -> Any:
            template_id = kwargs.get("knowledge_template_id") or (
                args[1] if len(args) > 1 else ""
            )
            knowledge_type = (
                kwargs.get("knowledge_type") or (args[2] if len(args) > 2 else "9999")
                or "9999"
            )
            with self._merge_group_lock(f"{template_id}:{knowledge_type}"):
                return method(self, *args, **kwargs)

        return wrapper

    def __init__(
        self,
        db: Database,
        settings: Settings,
        vector_service: Any = None,
        *,
        run_schema: bool = True,
    ):
        self.db = db
        self.settings = settings
        self.vector_service = vector_service
        self.sys_config = SysConfigService(db)
        self.llm = LLMClient(settings, self.sys_config)
        self.prompt_service = PromptService(db)
        self.extract_cache: dict[str, dict[str, Any]] = {}
        # Per-template synonym expansions for evidence retrieval queries
        # (light-model enhancement; empty when disabled/failed).
        self._expansion_cache: dict[str, dict[str, str]] = {}
        # Shared by knowledge + graph calls in this service, preventing their
        # combined concurrency from exceeding the provider limit. Adaptive:
        # shrinks on transient failures, recovers on a stable run.
        self._llm_gate = AdaptiveGate(
            max(1, self._get_config("llm_extract_max_concurrency", 8))
        )
        # 运维脚本只要读库时传 run_schema=False：建表/迁移/清理都会写库，
        # 一个"只打印将要发生什么"的 dry-run 不应该顺带改数据。
        if run_schema:
            self.ensure_tables()

    def _get_config(self, key: str, default: Any = None) -> Any:
        """页面配置优先,其次 env。所有设置页暴露的键都必须经此读取。"""
        return resolve_config(self.settings, getattr(self, "sys_config", None), key, default)

    async def _gather_or_raise(self, coros: list[Any]) -> list[Any]:
        """Gather every coroutine, waiting for all, then raise the first error.

        Plain asyncio.gather raises immediately while the remaining tasks keep
        running in the background; with return_exceptions=True nothing is
        orphaned after this method returns.
        """
        results = await asyncio.gather(*coros, return_exceptions=True)
        for result in results:
            if isinstance(result, BaseException):
                raise result
        return results

    async def _gather_bounded(self, coros: list[Any], limit: int) -> list[Any]:
        """Run coroutines bounded by an asyncio.Semaphore sliding window.

        Avoids static batching barriers where slow calls block independent tasks.
        """
        limit = max(1, int(limit))
        if not coros:
            return []
        semaphore = asyncio.Semaphore(limit)

        async def _run_with_sem(coro: Any) -> Any:
            async with semaphore:
                return await coro

        tasks = [asyncio.create_task(_run_with_sem(coro)) for coro in coros]
        return await asyncio.gather(*tasks, return_exceptions=True)

    def ensure_tables(self) -> None:
        # Services are constructed per request; run the idempotent DDL once per
        # database instead of on every API call.  A versioned migration runner
        # is still the intended long-term replacement.
        ensure_once(self.db.path, "knowledge-center", self._ensure_tables)

    def _ensure_tables(self) -> None:
        with self.db.connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS knowledge_templates (
                    id TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    template_type TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS knowledge_items (
                    id TEXT PRIMARY KEY,
                    doc_id TEXT NOT NULL,
                    title TEXT NOT NULL,
                    knowledge_type TEXT NOT NULL,
                    template_id TEXT,
                    content_json TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'active',
                    quality_score REAL NOT NULL DEFAULT 1.0,
                    quality_flags TEXT NOT NULL DEFAULT '[]',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS knowledge_sections (
                    id TEXT PRIMARY KEY,
                    knowledge_id TEXT NOT NULL,
                    section_id TEXT NOT NULL,
                    label TEXT NOT NULL,
                    content TEXT NOT NULL,
                    sort_no INTEGER NOT NULL,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS kg_node_classes (
                    id TEXT PRIMARY KEY,
                    template_id TEXT,
                    class_code TEXT NOT NULL,
                    class_name TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS kg_relation_templates (
                    id TEXT PRIMARY KEY,
                    template_id TEXT,
                    source_class_code TEXT,
                    target_class_code TEXT,
                    relation_code TEXT NOT NULL,
                    relation_name TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS kg_nodes (
                    id TEXT PRIMARY KEY,
                    doc_id TEXT,
                    label TEXT NOT NULL,
                    name TEXT NOT NULL,
                    code TEXT,
                    properties_json TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'active',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS kg_relationships (
                    id TEXT PRIMARY KEY,
                    doc_id TEXT,
                    start_node_id TEXT NOT NULL,
                    start_node_name TEXT NOT NULL,
                    end_node_id TEXT NOT NULL,
                    end_node_name TEXT NOT NULL,
                    relation_type TEXT NOT NULL,
                    relation_name TEXT NOT NULL,
                    properties_json TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'active',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS knowledge_extraction_jobs (
                    id TEXT PRIMARY KEY,
                    doc_id TEXT NOT NULL,
                    knowledge_template_id TEXT,
                    graph_template_id TEXT,
                    knowledge_type TEXT DEFAULT '9999',
                    status TEXT NOT NULL,
                    message TEXT,
                    progress INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS knowledge_merged_items (
                    id TEXT PRIMARY KEY,
                    merge_group TEXT NOT NULL,
                    merge_key TEXT NOT NULL,
                    title TEXT NOT NULL,
                    content_json TEXT NOT NULL,
                    source_doc_ids_json TEXT NOT NULL,
                    source_count INTEGER NOT NULL DEFAULT 0,
                    conflict_fields_json TEXT NOT NULL DEFAULT '{}',
                    status TEXT NOT NULL DEFAULT 'pending',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    UNIQUE(merge_group, merge_key)
                );

                CREATE TABLE IF NOT EXISTS extraction_cache (
                    cache_key TEXT PRIMARY KEY,
                    result_json TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );

                CREATE INDEX IF NOT EXISTS idx_merged_items_group ON knowledge_merged_items(merge_group, status);
                CREATE INDEX IF NOT EXISTS idx_extraction_cache_created ON extraction_cache(created_at);
                """
            )
            # Ponytail migration: existing kg_nodes / kg_relationships predate the
            # status column. Add it idempotently and backfill legacy rows.
            for table in ("kg_nodes", "kg_relationships"):
                cols = {row["name"] for row in conn.execute(f"PRAGMA table_info({table})").fetchall()}
                if "status" not in cols:
                    conn.execute(f"ALTER TABLE {table} ADD COLUMN status TEXT NOT NULL DEFAULT 'active'")
            for table in ("kg_nodes", "kg_relationships"):
                conn.execute(f"UPDATE {table} SET status='active' WHERE status IS NULL OR status=''")

            # 字典身份列：抽取期 AC 字典匹配写入标准编码，同步期直接消费
            #（不再回查业务库）。dict_code = TableNameEnum 枚举名。
            kg_cols = {row["name"] for row in conn.execute("PRAGMA table_info(kg_nodes)").fetchall()}
            if "dict_code" not in kg_cols:
                conn.execute("ALTER TABLE kg_nodes ADD COLUMN dict_code TEXT NOT NULL DEFAULT ''")
            if "dict_name" not in kg_cols:
                conn.execute("ALTER TABLE kg_nodes ADD COLUMN dict_name TEXT NOT NULL DEFAULT ''")
            if "dict_term_code" not in kg_cols:
                conn.execute("ALTER TABLE kg_nodes ADD COLUMN dict_term_code TEXT NOT NULL DEFAULT ''")
            # 人工合并标记：被并入的节点指向保留节点（不物理删，保溯源）
            if "merged_into" not in kg_cols:
                conn.execute("ALTER TABLE kg_nodes ADD COLUMN merged_into TEXT NOT NULL DEFAULT ''")

            # Review-gate migration: knowledge items and graph nodes gain a
            # review status + quality scoring. Legacy rows stay 'active' so
            # previously approved data keeps working; new extractions land as
            # 'pending' and must pass review before business sync.
            ki_cols = {row["name"] for row in conn.execute("PRAGMA table_info(knowledge_items)").fetchall()}
            if "status" not in ki_cols:
                conn.execute("ALTER TABLE knowledge_items ADD COLUMN status TEXT NOT NULL DEFAULT 'active'")
            if "quality_score" not in ki_cols:
                conn.execute("ALTER TABLE knowledge_items ADD COLUMN quality_score REAL NOT NULL DEFAULT 1.0")
            if "quality_flags" not in ki_cols:
                conn.execute("ALTER TABLE knowledge_items ADD COLUMN quality_flags TEXT NOT NULL DEFAULT '[]'")
            for table in ("kg_nodes", "kg_relationships"):
                cols = {row["name"] for row in conn.execute(f"PRAGMA table_info({table})").fetchall()}
                if "quality_score" not in cols:
                    conn.execute(f"ALTER TABLE {table} ADD COLUMN quality_score REAL NOT NULL DEFAULT 1.0")
                if "quality_flags" not in cols:
                    conn.execute(f"ALTER TABLE {table} ADD COLUMN quality_flags TEXT NOT NULL DEFAULT '[]'")

            # 质量分分项：身份/内容/证据。总分只是这三项的可解释汇总，
            # 前端 Tooltip 与重算脚本都读这里，不再猜公式。
            node_cols = {row["name"] for row in conn.execute("PRAGMA table_info(kg_nodes)").fetchall()}
            if "score_detail_json" not in node_cols:
                conn.execute("ALTER TABLE kg_nodes ADD COLUMN score_detail_json TEXT NOT NULL DEFAULT '{}'")

            # Do NOT auto-activate legacy `pending` knowledge items here.
            # `pending` is the human review queue; the review API flips it to
            # active explicitly.  This used to run on every service
            # construction and silently bypassed the review gate.

            # Graph evidence/provenance migration: nodes & relationships gain
            # evidence + confidence + source section columns (idempotent).
            for table in ("kg_nodes", "kg_relationships"):
                cols = {row["name"] for row in conn.execute(f"PRAGMA table_info({table})").fetchall()}
                if "evidence_json" not in cols:
                    conn.execute(f"ALTER TABLE {table} ADD COLUMN evidence_json TEXT NOT NULL DEFAULT ''")
                if "confidence" not in cols:
                    conn.execute(f"ALTER TABLE {table} ADD COLUMN confidence REAL NOT NULL DEFAULT 0")
                if "source_section" not in cols:
                    conn.execute(f"ALTER TABLE {table} ADD COLUMN source_section TEXT NOT NULL DEFAULT ''")

            # Extraction job stats (per-status node/relation counts).
            job_cols_stats = {row["name"] for row in conn.execute("PRAGMA table_info(knowledge_extraction_jobs)").fetchall()}
            if "stats_json" not in job_cols_stats:
                conn.execute("ALTER TABLE knowledge_extraction_jobs ADD COLUMN stats_json TEXT NOT NULL DEFAULT ''")

            # knowledge_extraction_jobs may predate knowledge_type (background
            # task orchestration); add it idempotently.
            job_cols = {row["name"] for row in conn.execute("PRAGMA table_info(knowledge_extraction_jobs)").fetchall()}
            if "knowledge_type" not in job_cols:
                conn.execute("ALTER TABLE knowledge_extraction_jobs ADD COLUMN knowledge_type TEXT DEFAULT '9999'")
            self._seed_default_templates(conn)
            self._migrate_graph_template_scoring(conn)
            # Hot lookup paths for document-scoped queries and the merge layer.
            conn.execute("CREATE INDEX IF NOT EXISTS idx_knowledge_items_doc ON knowledge_items(doc_id)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_knowledge_items_template ON knowledge_items(template_id, knowledge_type)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_knowledge_sections_kid ON knowledge_sections(knowledge_id)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_kg_nodes_doc_status ON kg_nodes(doc_id, status)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_kg_relationships_doc_status ON kg_relationships(doc_id, status)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_extraction_jobs_status ON knowledge_extraction_jobs(status, updated_at)")
            # 不随文档删除的残留：无主章节 + 过期抽取缓存（删除链路已就地清理，
            # 这里兜住历史数据和异常中断留下的记录，幂等）。
            self._purge_orphan_rows(conn)

    # 抽取缓存保留天数：键是 `<kind>:<doc_id>:<模板>:<模型>:<内容哈希>`，
    # 删文档后永不命中，只增不删会无限膨胀。
    EXTRACTION_CACHE_TTL_DAYS = 30

    def _purge_orphan_rows(self, conn: Any) -> dict[str, int]:
        """清理无主章节、无主任务记录与过期抽取缓存（启动时跑一次，幂等）。

        删除链路已经就地清理一遍，这里兜住历史版本留下的残留和异常中断。
        """
        orphan_sections = conn.execute(
            "DELETE FROM knowledge_sections WHERE knowledge_id NOT IN "
            "(SELECT id FROM knowledge_items)"
        ).rowcount or 0

        # 无主任务记录：它引用的文档全都已不存在。客户环境可关掉（只打日志），
        # 避免升级后突然发现历史任务记录被清空。
        job_cols = {r["name"] for r in conn.execute(
            "PRAGMA table_info(knowledge_extraction_jobs)").fetchall()}
        doc_ref = (
            "NOT EXISTS (SELECT 1 FROM documents d "
            "WHERE instr(COALESCE(j.doc_ids_json, ''), '\"' || d.id || '\"') > 0)"
            if "doc_ids_json" in job_cols
            else "1"
        )
        orphan_job_sql = (
            "FROM knowledge_extraction_jobs j"
            "  WHERE NOT EXISTS (SELECT 1 FROM documents d WHERE d.id = j.doc_id)"
            f"  AND {doc_ref}"
        )
        orphan_jobs = 0
        if bool(self._get_config("graph_purge_orphan_jobs", True)):
            orphan_jobs = conn.execute(
                "DELETE FROM knowledge_extraction_jobs WHERE id IN ("
                f"  SELECT j.id {orphan_job_sql}"
                ")"
            ).rowcount or 0
        else:
            orphan_jobs = conn.execute(
                f"SELECT COUNT(*) {orphan_job_sql}"
            ).fetchone()[0]
            if orphan_jobs:
                logger.warning(
                    "orphan extraction jobs found but purge disabled "
                    "(graph_purge_orphan_jobs=false): %d", orphan_jobs,
                )
                orphan_jobs = 0

        cutoff = (
            datetime.now(timezone.utc) - timedelta(days=int(self.EXTRACTION_CACHE_TTL_DAYS))
        ).strftime("%Y-%m-%dT%H:%M:%SZ")
        expired_cache = conn.execute(
            "DELETE FROM extraction_cache WHERE created_at < ?", (cutoff,)
        ).rowcount or 0
        if orphan_sections or orphan_jobs or expired_cache:
            logger.info(
                "purged orphan rows: sections=%d jobs=%d expired_cache=%d (cache cutoff %s)",
                orphan_sections, orphan_jobs, expired_cache, cutoff,
            )
        return {
            "orphan_sections": orphan_sections,
            "orphan_jobs": orphan_jobs,
            "expired_cache": expired_cache,
        }

    def _seed_default_templates(self, conn: Any) -> None:
        count = conn.execute("SELECT COUNT(*) FROM knowledge_templates").fetchone()[0]
        if count > 0:
            return

        now = utc_now()
        preset_knowledge = {
            "tpl_disease": {
                "name": "疾病知识模板",
                "template_type": "knowledge",
                "payload": {
                    "comment": "疾病知识",
                    "properties": [
                        {"id": "alias", "label": "别名"},
                        {"id": "engName", "label": "英文名"},
                        {"id": "commonPathogeny", "label": "常见病因"},
                        {"id": "commonSymptom", "label": "常见症状"},
                        {"id": "frequentCrowd", "label": "多发群体"},
                        {"id": "diseasePosition", "label": "常见发病部位"},
                        {"id": "heredity", "label": "是否遗传"},
                        {"id": "contagion", "label": "是否传染"},
                        {"id": "spreadChannel", "label": "传播途径"},
                    ],
                    "catalog": [
                        {"id": "summary", "label": "概述"},
                        {"id": "pathogeny", "label": "病因"},
                        {"id": "clinicalFeatures", "label": "临床表现"},
                        {"id": "symptom", "label": "症状"},
                        {"id": "examine", "label": "检查"},
                        {"id": "diagnostic", "label": "诊断"},
                        {"id": "diagnosticIdentify", "label": "鉴别诊断"},
                        {"id": "treatment", "label": "治疗"},
                        {"id": "concurrentDisease", "label": "并发疾病"},
                        {"id": "prevention", "label": "预防"},
                        {"id": "prognosis", "label": "预后"},
                    ],
                },
            },
            "tpl_drug": {
                "name": "药品说明书模板",
                "template_type": "knowledge",
                "payload": {
                    "comment": "药品说明书",
                    "properties": [
                        {"id": "genericName", "label": "通用名"},
                        {"id": "productName", "label": "商品名"},
                        {"id": "engName", "label": "英文名"},
                        {"id": "otcFlag", "label": "是否OTC"},
                        {"id": "bestBeforeDate", "label": "有效期"},
                    ],
                    "catalog": [
                        {"id": "summary", "label": "概述", "required": True},
                        {"id": "mainIngredients", "label": "成份"},
                        {"id": "indications", "label": "适应症", "required": True},
                        {"id": "usageDosage", "label": "用法用量"},
                        {"id": "contraindication", "label": "禁忌", "required": True},
                        {"id": "untowardEffect", "label": "不良反应"},
                        {"id": "mattersNeedAttention", "label": "注意事项", "required": True},
                        {"id": "drugInteraction", "label": "药物相互作用"},
                        {"id": "pregnantUseDrug", "label": "孕妇及哺乳期妇女用药"},
                        {"id": "childrenUseDrug", "label": "儿童用药"},
                        {"id": "oldManUseDrug", "label": "老人用药"},
                        {"id": "drugPharmacology", "label": "药理作用"},
                        {"id": "storage", "label": "贮藏"},
                        {"id": "manufacturer", "label": "生产企业"},
                    ],
                },
            },
            "tpl_symptom": {
                "name": "症状知识模板",
                "template_type": "knowledge",
                "payload": {
                    "comment": "症状知识",
                    "properties": [],
                    "catalog": [
                        {"id": "summary", "label": "概述"},
                        {"id": "pathogeny", "label": "病因"},
                        {"id": "clinicalFeatures", "label": "临床表现"},
                        {"id": "examine", "label": "检查"},
                        {"id": "diagnosticIdentify", "label": "鉴别诊断"},
                        {"id": "mitigationMethods", "label": "缓解方法"},
                        {"id": "commonDisease", "label": "常见疾病"},
                        {"id": "symptomaticDrugs", "label": "对症药品"},
                    ],
                },
            },
            "tpl_treatment": {
                "name": "治疗/处置知识模板",
                "template_type": "knowledge",
                "payload": {
                    "comment": "治疗知识",
                    "properties": [],
                    "catalog": [
                        {"id": "objective", "label": "目的"},
                        {"id": "preparationOfMaterials", "label": "用物准备"},
                        {"id": "operatingProcedures", "label": "操作程序"},
                        {"id": "mattersNeedAttention", "label": "注意事项"},
                    ],
                },
            },
            "tpl_surgery": {
                "name": "手术知识模板",
                "template_type": "knowledge",
                "payload": {
                    "comment": "手术知识",
                    "properties": [],
                    "catalog": [
                        {"id": "summary", "label": "概述"},
                        {"id": "indications", "label": "适应症"},
                        {"id": "contraindication", "label": "禁忌症"},
                        {"id": "preoperativePre", "label": "术前准备"},
                        {"id": "anaesthesiaWay", "label": "麻醉方式"},
                        {"id": "operativeSteps", "label": "手术步骤"},
                        {"id": "afterOpeCare", "label": "术后护理"},
                        {"id": "complication", "label": "并发症"},
                    ],
                },
            },
            "tpl_lab_test": {
                "name": "检验说明书模板",
                "template_type": "knowledge",
                "payload": {
                    "comment": "检验说明书",
                    "properties": [
                        {"id": "engName", "label": "英文缩写"},
                        {"id": "sexLimit", "label": "性别限制"},
                        {"id": "resultClass", "label": "结果类型"},
                    ],
                    "catalog": [
                        {"id": "summary", "label": "概述", "required": True},
                        {"id": "sampleGather", "label": "标本采集", "required": True},
                        {"id": "referenceScope", "label": "参考范围"},
                        {"id": "clinicalMean", "label": "临床意义"},
                        {"id": "mattersNeedAttention", "label": "注意事项"},
                    ],
                },
            },
            "tpl_general": {
                "name": "通用知识模板",
                "template_type": "knowledge",
                "payload": {
                    "comment": "通用知识模板",
                    "properties": [
                        {"id": "guideType", "label": "分类"},
                        {"id": "guideAuthor", "label": "作者"},
                        {"id": "publishTime", "label": "发布时间"},
                    ],
                    "catalog": [
                        {"id": "abstract", "label": "摘要"},
                        {"id": "summary", "label": "概述"},
                        {"id": "mainBody", "label": "正文"},
                        {"id": "references", "label": "参考文献"},
                    ],
                },
            },
        }

        for tpl_id, item in preset_knowledge.items():
            conn.execute(
                "INSERT INTO knowledge_templates(id, name, template_type, payload_json, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (tpl_id, item["name"], item["template_type"], json.dumps(item["payload"], ensure_ascii=False), now, now),
            )

        v3_graph_templates = build_v3_graph_templates()
        for item in v3_graph_templates:
            tpl_id = item["id"]
            name = item["name"]
            payload = {
                "node_classes": item["node_classes"],
                "relation_templates": item["relation_templates"],
            }
            conn.execute(
                "INSERT INTO knowledge_templates(id, name, template_type, payload_json, created_at, updated_at) "
                "VALUES (?, ?, 'graph', ?, ?, ?)",
                (tpl_id, name, json.dumps(payload, ensure_ascii=False), now, now),
            )
            node_classes = item["node_classes"]
            relation_templates = item["relation_templates"]
            for nc in node_classes:
                conn.execute(
                    "INSERT INTO kg_node_classes(id, template_id, class_code, class_name, payload_json, created_at) "
                    "VALUES (?, ?, ?, ?, ?, ?)",
                    (f"nc_{uuid.uuid4().hex[:12]}", tpl_id, nc["classCode"], nc["className"], json.dumps(nc, ensure_ascii=False), now),
                )
            for rt in relation_templates:
                conn.execute(
                    "INSERT INTO kg_relation_templates(id, template_id, source_class_code, target_class_code, relation_code, relation_name, payload_json, created_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (f"rt_{uuid.uuid4().hex[:12]}", tpl_id, rt["sourceClassCode"], rt["targetClassCode"], rt["relationCode"], rt["relationName"], json.dumps(rt, ensure_ascii=False), now),
                )

    def _migrate_graph_template_scoring(self, conn: Any) -> None:
        """历史图谱模板治理（幂等，只在内容变化时写库）。

        1. 把真实指南里可选、抽取几乎不产出的属性标 `required=False`，
           避免内容维度整类统一扣分；
        2. 清掉 `ddd` 占位类及引用它的关系。根类现在按模板关系推导
           （`_graph_root_classes`），历史 `Drug -> ddd` 这类脏关系会把
           Drug 误推导成根类，所以脏关系必须先清掉。模板清空后直接删模板。
        """
        for row in conn.execute(
            "SELECT id, payload_json FROM knowledge_templates WHERE template_type = 'graph'"
        ).fetchall():
            payload = json.loads(row["payload_json"] or "{}")
            if not isinstance(payload, dict):
                continue
            node_classes = payload.get("node_classes") or payload.get("nodeClasses") or []
            relation_templates = (
                payload.get("relation_templates") or payload.get("relationTemplates") or []
            )
            changed = False

            kept_classes = []
            for nc in node_classes:
                code = str(nc.get("classCode") or nc.get("code") or "")
                if code == "ddd":
                    changed = True
                    continue
                for prop in nc.get("properties") or []:
                    pcode = str(prop.get("code") or prop.get("id") or "")
                    if (
                        pcode in self.GRAPH_OPTIONAL_PROP_CODES
                        and prop.get("required") is not False
                    ):
                        prop["required"] = False
                        changed = True
                kept_classes.append(nc)

            kept_relations = []
            for rt in relation_templates:
                source = str(rt.get("sourceClassCode") or rt.get("source_class_code") or "")
                target = str(rt.get("targetClassCode") or rt.get("target_class_code") or "")
                if "ddd" in (source, target):
                    changed = True
                    continue
                if add_default_relation_properties(rt):
                    changed = True
                    conn.execute(
                        "UPDATE kg_relation_templates SET payload_json = ? WHERE template_id = ? "
                        "AND relation_code = ? AND source_class_code = ? AND target_class_code = ?",
                        (self.db.json_dumps(rt), row["id"], *relation_template_key(rt)),
                    )
                kept_relations.append(rt)

            if not kept_classes:
                conn.execute("DELETE FROM knowledge_templates WHERE id = ?", (row["id"],))
                conn.execute("DELETE FROM kg_node_classes WHERE template_id = ?", (row["id"],))
                conn.execute("DELETE FROM kg_relation_templates WHERE template_id = ?", (row["id"],))
                continue

            if changed:
                payload["node_classes"] = kept_classes
                payload["relation_templates"] = kept_relations
                # 归一化后丢掉驼峰旧键，避免读取方看到两份不一致的定义
                payload.pop("nodeClasses", None)
                payload.pop("relationTemplates", None)
                conn.execute(
                    "UPDATE knowledge_templates SET payload_json = ?, updated_at = ? WHERE id = ?",
                    (self.db.json_dumps(payload), utc_now(), row["id"]),
                )
                # 冗余模板表同步清理 ddd 行（只写不读，留着会误导排查）
                conn.execute(
                    "DELETE FROM kg_node_classes WHERE template_id = ? AND class_code = 'ddd'",
                    (row["id"],),
                )
                conn.execute(
                    "DELETE FROM kg_relation_templates WHERE template_id = ? "
                    "AND (source_class_code = 'ddd' OR target_class_code = 'ddd')",
                    (row["id"],),
                )

    # ── template CRUD ──

    def save_template(self, name: str, template_type: str, payload: dict[str, Any]) -> dict[str, Any]:
        if template_type not in {"knowledge", "graph"}:
            raise ValueError("template_type must be knowledge or graph")
        if template_type == "graph":
            self._validate_graph_template_closure(payload)
        template_id = f"tpl_{uuid.uuid4().hex[:12]}"
        now = utc_now()
        with self.db.connect() as conn:
            conn.execute(
                "INSERT INTO knowledge_templates(id, name, template_type, payload_json, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (template_id, name, template_type, self.db.json_dumps(payload), now, now),
            )
        if template_type == "graph":
            self._store_graph_template(template_id, payload)
        return self.get_template(template_id)

    def list_templates(self, template_type: str | None = None) -> list[dict[str, Any]]:
        sql = "SELECT * FROM knowledge_templates"
        args: tuple[Any, ...] = ()
        if template_type:
            sql += " WHERE template_type = ?"
            args = (template_type,)
        sql += " ORDER BY created_at DESC"
        with self.db.connect() as conn:
            rows = conn.execute(sql, args).fetchall()
        return [self._map_template(dict(row)) for row in rows]

    def get_template(self, template_id: str) -> dict[str, Any]:
        with self.db.connect() as conn:
            row = conn.execute("SELECT * FROM knowledge_templates WHERE id = ?", (template_id,)).fetchone()
        if not row:
            raise KeyError(f"Template not found: {template_id}")
        return self._map_template(dict(row))

    def update_template(self, template_id: str, name: str, payload: dict[str, Any]) -> dict[str, Any]:
        existing = self.get_template(template_id)
        if existing["template_type"] == "graph":
            self._validate_graph_template_closure(payload)
        now = utc_now()
        with self.db.connect() as conn:
            conn.execute(
                "UPDATE knowledge_templates SET name = ?, payload_json = ?, updated_at = ? WHERE id = ?",
                (name, self.db.json_dumps(payload), now, template_id),
            )
        template = self.get_template(template_id)
        if template["template_type"] == "graph":
            self._store_graph_template(template_id, payload)
        return template

    def delete_template(self, template_id: str) -> None:
        with self.db.connect() as conn:
            conn.execute("DELETE FROM knowledge_templates WHERE id = ?", (template_id,))
            conn.execute("DELETE FROM kg_node_classes WHERE template_id = ?", (template_id,))
            conn.execute("DELETE FROM kg_relation_templates WHERE template_id = ?", (template_id,))

    def _validate_graph_template_closure(self, payload: dict[str, Any]) -> None:
        """Reject graph templates whose relations reference unknown classes.

        模板族是"一类一模板"（Disease 模板只声明 Disease，关系指向
        Symptom/Drug 等兄弟模板里的类）——合法引用的宇宙是**全库模板声明过
        的类**，不是本模板内部。本模板声明的类天然合法；跨模板引用必须能在
        其他模板里找到定义（防手滑写错类名导致关系结构上永远无法填充）。
        """
        node_classes = payload.get("node_classes") or payload.get("nodeClasses") or []
        relation_templates = payload.get("relation_templates") or payload.get("relationTemplates") or []
        declared = set()
        for nc in node_classes:
            code = str(nc.get("classCode") or nc.get("code") or nc.get("label") or "").strip()
            if code:
                declared.add(code)
        if relation_templates:
            declared |= set(self._graph_class_catalog().keys())
        violations: list[str] = []
        for rt in relation_templates:
            relation_property_schema(rt)
            rel_code = str(rt.get("relationCode") or rt.get("code") or "").strip()
            source = str(rt.get("sourceClassCode") or rt.get("source_class_code") or "").strip()
            target = str(rt.get("targetClassCode") or rt.get("target_class_code") or "").strip()
            if source and source not in declared:
                violations.append(f"关系 {rel_code} 的源类型 {source} 未在任何图谱模板中声明")
            if target and target not in declared:
                violations.append(f"关系 {rel_code} 的目标类型 {target} 未在任何图谱模板中声明")
        if violations:
            raise ValueError(
                "图谱模板类型闭包校验失败（关系引用了未声明的节点类型）：\n- "
                + "\n- ".join(violations[:10])
                + (f"\n…共 {len(violations)} 处" if len(violations) > 10 else "")
            )

    # ── extraction ──

    async def extract_document(
        self,
        doc_id: str,
        knowledge_template_id: str | None,
        graph_template_id: str | None,
        knowledge_type: str,
        job_id: str | None = None,
        pack_categories: list[str] | None = None,
    ) -> dict[str, Any]:
        if not knowledge_template_id and not graph_template_id:
            raise ValueError("至少需要选择一种模板（知识结构或图谱节点）")
        # Both API URL and model may be overridden in sys_configs at runtime.
        self.llm.api_url()
        # 长驻单例 service 的并发门建于启动时,这里按当前页面配置同步一次,
        # 让「设置页改并发」无需重启即可生效。
        self._llm_gate.set_max(int(self._get_config("llm_extract_max_concurrency", 8)))

        text, title = self._document_text(doc_id)
        knowledge_template = self.get_template(knowledge_template_id) if knowledge_template_id else None
        graph_template = self.get_template(graph_template_id) if graph_template_id else None

        # Auto-infer knowledge_type from template name if default 9999
        if knowledge_type == "9999" and knowledge_template:
            tpl_name = str(knowledge_template.get("name") or "")
            if tpl_name.endswith("-检查") or tpl_name.endswith("检查") or "检查" in tpl_name:
                knowledge_type = "8-2"
            elif tpl_name.endswith("-检验") or tpl_name.endswith("检验") or "检验" in tpl_name:
                knowledge_type = "8-1"
            elif "药品" in tpl_name:
                knowledge_type = "6"
            elif "症状" in tpl_name:
                knowledge_type = "9"
            elif "手术" in tpl_name:
                knowledge_type = "11"
            elif "治疗" in tpl_name:
                knowledge_type = "3"
            elif "疾病" in tpl_name:
                knowledge_type = "1"

        knowledge_spec = self._pick_knowledge_spec(knowledge_template["payload"], knowledge_type) if knowledge_template else {}

        # Cache key: doc content + template + requested model. In-memory cache,
        # so changing the model in the ARK console invalidates on restart.
        content_hash = hashlib.md5(text.encode("utf-8")).hexdigest()[:16]
        model = self.llm.model_for()

        now = utc_now()
        job_id = job_id or f"job_{uuid.uuid4().hex[:12]}"
        with self.db.connect() as conn:
            exists = conn.execute(
                "SELECT 1 FROM knowledge_extraction_jobs WHERE id = ?", (job_id,)
            ).fetchone()
            if exists:
                conn.execute(
                    "UPDATE knowledge_extraction_jobs SET status = ?, message = ?, updated_at = ? WHERE id = ?",
                    ("running", "", now, job_id),
                )
            else:
                conn.execute(
                    "INSERT INTO knowledge_extraction_jobs(id, doc_id, knowledge_template_id, graph_template_id, knowledge_type, status, message, progress, created_at, updated_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (job_id, doc_id, knowledge_template_id, graph_template_id, knowledge_type, "running", "", 0, now, now),
                )

        _last_progress_time = 0.0
        _last_progress_pct = -1

        def progress(message: str, percent: int | None = None) -> None:
            """Throttled progress update: persist job message + broadcast
            via WebSocket. Avoids high-frequency DB UPDATE and WebSocket churn."""
            nonlocal _last_progress_time, _last_progress_pct
            now_ts = time.perf_counter()
            is_terminal = percent in (0, 100) or message.endswith("completed") or message.startswith("items=")
            pct_changed = percent is not None and (percent - _last_progress_pct >= 5 or percent < _last_progress_pct)
            time_elapsed = (now_ts - _last_progress_time) >= 1.5

            if not (is_terminal or pct_changed or time_elapsed):
                return

            _last_progress_time = now_ts
            if percent is not None:
                _last_progress_pct = percent

            try:
                with self.db.connect() as conn:
                    conn.execute(
                        "UPDATE knowledge_extraction_jobs SET message = ?, updated_at = ?, progress = COALESCE(?, progress) WHERE id = ?",
                        (message, utc_now(), percent, job_id),
                    )
                from app.core.notifier import notifier
                loop = asyncio.get_running_loop()
                payload = {
                    "type": "extract_status",
                    "job_id": job_id,
                    "doc_id": doc_id,
                    "status": "extracting",
                    "message": message,
                }
                if percent is not None:
                    payload["progress"] = percent
                loop.create_task(notifier.broadcast(payload))
            except RuntimeError:
                pass

        try:
            # B1: knowledge + graph extraction are independent LLM calls — run in parallel.
            tasks = []
            idx_knowledge: int | None = None
            idx_graph: int | None = None
            if knowledge_template_id and knowledge_template:
                idx_knowledge = len(tasks)
                tasks.append(self._extract_with_llm(
                    doc_id, title, knowledge_type, knowledge_template_id, knowledge_spec, text, content_hash, model,
                    progress=progress,
                ))
            if graph_template_id and graph_template:
                idx_graph = len(tasks)
                tasks.append(self._extract_graph_with_llm(
                    doc_id, title, text, graph_template["payload"], graph_template_id, content_hash, model,
                    progress=progress, pack_categories=pack_categories,
                ))

            results = await self._gather_or_raise(tasks) if tasks else []

            knowledge_id = section_records = prop_records = None
            nodes, relationships = [], []
            knowledge_count = 0
            if idx_knowledge is not None:
                knowledge_id, section_records, prop_records = results[idx_knowledge]
                if isinstance(knowledge_id, list):
                    knowledge_count = len(knowledge_id)
                elif knowledge_id is not None:
                    knowledge_count = 1
                else:
                    knowledge_count = 0
            if idx_graph is not None:
                nodes, relationships = results[idx_graph]

            sec_count = len(section_records or [])
            if idx_knowledge is not None and knowledge_count == 0 and not nodes:
                job_msg = "items=0 sections=0 (无合格条目，已按质量门禁过滤)"
            else:
                job_msg = f"items={knowledge_count} sections={sec_count}"

            # Graph per-status stats: 'success' must tell apart "extracted
            # good data" from "extracted lots of low-quality data".
            stats: dict[str, Any] = {}
            if idx_graph is not None:
                node_statuses = [str(n.get("status") or "") for n in nodes]
                rel_statuses = [str(r.get("status") or "") for r in relationships]
                stats = {
                    "node_total": len(nodes),
                    "node_active": node_statuses.count("active"),
                    "node_rejected": node_statuses.count("rejected"),
                    "relationship_total": len(relationships),
                    "relationship_active": rel_statuses.count("active"),
                    "relationship_rejected": rel_statuses.count("rejected"),
                }
                job_msg += (
                    f" nodes={stats['node_total']}(active={stats['node_active']} "
                    f"rejected={stats['node_rejected']}) "
                    f"rels={stats['relationship_total']}(active={stats['relationship_active']})"
                )

            with self.db.connect() as conn:
                conn.execute(
                    "UPDATE knowledge_extraction_jobs SET status = ?, message = ?, stats_json = ?, updated_at = ? WHERE id = ?",
                    (
                        "success",
                        job_msg,
                        self.db.json_dumps(stats) if stats else "",
                        utc_now(), job_id,
                    ),
                )
            return {
                "job_id": job_id, "status": "success", "knowledge_count": knowledge_count,
                "section_count": len(section_records or []), "node_count": len(nodes),
                "relationship_count": len(relationships), "indexed_count": 0,
                # 计数消息随返回值上抛，避免上层用「完成」覆盖掉它。
                "message": job_msg, "stats": stats,
            }
        except Exception as exc:
            with self.db.connect() as conn:
                conn.execute(
                    "UPDATE knowledge_extraction_jobs SET status = ?, message = ?, updated_at = ? WHERE id = ?",
                    ("failed", str(exc), utc_now(), job_id),
                )
            raise

    @staticmethod
    def _payload_fingerprint(payload: dict[str, Any]) -> str:
        """Stable 16-hex fingerprint of a JSON payload (sort_keys)."""
        return hashlib.md5(
            json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf-8")
        ).hexdigest()[:16]

    def _knowledge_cache_strategy(self, spec: dict[str, Any]) -> str:
        """Knowledge-side cache strategy, incl. template-spec fingerprint.

        模板改动必须击穿缓存：strategy 只含检索/门限参数时，改模板后重抽
        会命中旧结果（图谱侧同型事故：方案模板关系被清空后重抽仍为空，
        旧缓存把修复完全掩盖）。k 侧用 spec 指纹，v2 起并入。
        """
        return (
            f"retrieval-v2:tpl={self._payload_fingerprint(spec)}:"
            f"{min(3, max(1, self._get_config('llm_retrieval_top_k', 3)))}:"
            f"{max(1, self._get_config('llm_retrieval_group_fields', 6))}:"
            f"{self._get_config('llm_retrieval_max_context_chars', 10000)}:"
            f"{self._get_config('llm_extract_max_tokens', 4096)}:"
            f"evf={1 if self._get_config('llm_entity_evidence_filter', True) else 0}:"
            f"cov={self._get_config('llm_min_evidence_coverage', 0.6)}:"
            f"minq={self._get_config('llm_min_quality_score', 0.6)}"
        )

    def _graph_cache_strategy(self, payload: dict[str, Any]) -> str:
        """Graph-side cache strategy, incl. post-closure template fingerprint.

        指纹取**闭包后** payload：模板本体或闭包引用的类/关系（其他模板的
        出边定义）任一变化都会改变闭包结果，进而击穿缓存。
        g-v6: 关系属性参与抽取与校验。
        """
        return (
            f"g-v6:tpl={self._payload_fingerprint(payload)}:"
            f"merge={1 if self._get_config('graph_auto_merge_enabled', True) else 0}:"
            f"minq={self._get_config('graph_min_node_quality', 0.6)}:"
            f"rej={self._get_config('graph_reject_node_quality', 0.3)}:"
            f"relq={self._get_config('graph_min_relation_quality', 0.5)}:"
            f"cov={self._get_config('graph_min_evidence_coverage', 0.2)}:"
            f"budget={self._get_config('graph_candidate_budget', 0)}:"
            f"seg={self._get_config('graph_section_candidate_limit', 0)}:"
            f"batch={self._get_config('llm_graph_batch_size', 4)}:"
            f"mode={self._get_config('llm_entity_identify_mode', 'auto')}:"
            f"relcand={self._get_config('graph_relation_candidates_enabled', True)}:"
            f"relmax={self._get_config('graph_relation_candidate_max', 80)}"
        )

    async def _extract_with_llm(
        self, doc_id: str, title: str, knowledge_type: str,
        template_id: str, spec: dict[str, Any], text: str,
        content_hash: str, model: str,
        progress: Callable[..., None] | None = None,
    ) -> tuple[str, list[dict[str, Any]], list[tuple[str, str, str]]]:
        """LLM knowledge extraction with cache + optional long-doc map-reduce.

        Returns (knowledge_id, section_records, property_records) where
        property_records is a list of (prop_id, label, value) tuples suitable
        for vector indexing.
        """
        strategy = self._knowledge_cache_strategy(spec)
        cache_key = self._cache_key(
            "k", doc_id, template_id, model, f"{content_hash}:{strategy}"
        )
        parsed = self._cache_get(cache_key)
        if parsed is None:
            parsed = await self._llm_extract_knowledge(
                doc_id, text, spec, model, template_id,
                progress=progress, checkpoint_key=cache_key,
            )
            self._cache_put(cache_key, parsed)
        if isinstance(parsed.get("items"), list):
            return self._persist_knowledge_multi(
                doc_id, title, knowledge_type, template_id, spec, parsed
            )
        return self._persist_knowledge(doc_id, title, knowledge_type, template_id, spec, parsed)

    async def _extract_graph_with_llm(
        self, doc_id: str, title: str, text: str, payload: dict[str, Any],
        graph_template_id: str, content_hash: str, model: str,
        progress: Callable[..., None] | None = None,
        pack_categories: list[str] | None = None,
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        """LLM graph extraction with cache + optional long-doc map-reduce."""
        # 图类型闭包：单类模板的关系模板引用了大量未声明的类，端点不存在时
        # 关系恒产出 0 个候选，节点也拿不到关系分。抽之前按关系定义补类。
        payload = self._expand_graph_template_closure(payload)
        # Strategy in the cache key: tuning gates, budgets, and the template
        # fingerprint all invalidate cached results (see _graph_cache_strategy).
        strategy = self._graph_cache_strategy(payload)
        cache_key = self._cache_key("g", doc_id, graph_template_id, model, f"{content_hash}:{strategy}")
        parsed = self._cache_get(cache_key)
        if parsed is None:
            parsed = await self._llm_extract_graph(
                doc_id, text, payload, model, progress=progress
            )
            self._cache_put(cache_key, parsed)
        # Attach identification evidence/section/confidence to merged nodes so
        # persistence can record provenance. 缓存命中时从 parsed 内恢复（类级
        # _graph_entity_info 会被后续文档覆盖），未命中走实时识别结果。
        cached_info = parsed.pop("_entity_info_cache", None)
        entity_info: dict[tuple[str, str], dict[str, Any]] = {}
        if isinstance(cached_info, dict) and cached_info:
            for key, value in cached_info.items():
                # 键格式 "label\u0000name"（_llm_extract_graph 快照）
                label, sep, name = str(key).partition("\u0000")
                if sep and isinstance(value, dict):
                    entity_info[(label, name)] = value
        else:
            for node in parsed.get("nodes") or []:
                label = str(node.get("label", "")).strip()
                name = str(node.get("name", "")).strip()
                info = self._graph_entity_info.get((label, name)) or self._graph_entity_info.get(
                    (label, re.sub(r"\s+", "", name))
                )
                if info:
                    entity_info[(label, name)] = info
        # 文档全文供 AC 字典匹配（正文出现频次 = 匹配置信证据）。
        try:
            parsed["_document_text"], _doc_title = self._document_text(doc_id)
        except Exception:
            parsed["_document_text"] = ""
        return self._persist_graph(
            doc_id,
            parsed,
            payload.get("node_classes", []),
            payload.get("relation_templates", []),
            entity_info=entity_info,
            pack_categories=pack_categories,
        )

    # ── extraction internals (cache, chunking, json_schema) ──

    CLINICAL_FACET_KEYWORDS = {
        "概述", "定义", "病因", "发病机制", "机制", "流行病学", "临床表现", "表现", "症状", "体征",
        "诊断", "鉴别诊断", "诊断标准", "辅助检查", "实验室检查", "影像学检查", "检查", "检验",
        "治疗", "治疗原则", "药物治疗", "非药物治疗", "手术治疗", "用药", "急诊处理",
        "预防", "预后", "随访", "监测", "并发症", "危险因素", "风险分层", "分型", "分期",
        "注意事项", "禁忌证", "总结", "参考文献", "指南", "共识", "编写专家组", "说明",
    }

    def _detect_document_layout(
        self, chunks: list[dict[str, Any]], text: str
    ) -> dict[str, Any]:
        """Classify document into 'single_entity_focus' or 'multi_entity_catalog'
        based on chunk headings and chapter structures."""
        headings: list[str] = []
        for c in chunks:
            st = str(c.get("section_title") or "").strip()
            if st and st not in headings:
                headings.append(st)

        if not headings and text:
            found = re.findall(
                r"^(?:#{1,3}|\d+\.|\([一二三四五六七八九十0-9]+\)|[一二三四五六七八九十]+[、.])\s*(.+)$",
                text,
                flags=re.MULTILINE,
            )
            headings = list(dict.fromkeys(h.strip() for h in found if h.strip()))

        if not headings:
            return {"layout": "single_entity_focus", "facet_ratio": 1.0, "section_entities": []}

        facet_count = 0
        non_facet_headings: list[str] = []
        for h in headings:
            h_clean = re.sub(r"^[\d\.\、\s\(\)一二三四五六七八九十]+", "", h).strip()
            if any(k in h_clean for k in self.CLINICAL_FACET_KEYWORDS):
                facet_count += 1
            else:
                if len(h_clean) >= 2:
                    non_facet_headings.append(h_clean)

        facet_ratio = facet_count / max(1, len(headings))

        if len(non_facet_headings) >= 3 and facet_ratio < 0.45:
            return {
                "layout": "multi_entity_catalog",
                "facet_ratio": round(facet_ratio, 2),
                "section_entities": non_facet_headings,
            }

        return {
            "layout": "single_entity_focus",
            "facet_ratio": round(facet_ratio, 2),
            "section_entities": non_facet_headings,
        }

    async def _llm_extract_knowledge(
        self, doc_id: str, text: str, spec: dict[str, Any], model: str,
        template_id: str | None = None,
        progress: Callable[..., None] | None = None,
        checkpoint_key: str | None = None,
    ) -> dict[str, Any]:
        """Retrieve 2-3 focused chunks per field, then extract in small groups.

        The old implementation sent every chapter to the model with the entire
        template.  A 22-field/400k-character document therefore produced more
        than 30 large calls.  Retrieval-first extraction scans chunks locally,
        while the LLM sees only evidence relevant to four fields at a time.
        """
        catalog = spec.get("catalog") or [{"id": "summary", "label": "summary"}]
        properties = spec.get("properties") or []
        section_ids = [str(item.get("id") or f"section_{i}") for i, item in enumerate(catalog)]
        section_labels = [str(item.get("label") or sid) for sid, item in zip(section_ids, catalog)]
        prop_ids = [str(p.get("id") or f"prop_{i}") for i, p in enumerate(properties)]
        prop_labels = [str(p.get("label") or pid) for pid, p in zip(prop_ids, properties)]
        template_payload = spec
        chunks = self._retrieval_chunks(doc_id, text)
        retriever = EvidenceRetriever(chunks)
        top_k = max(1, min(3, self.settings.llm_retrieval_top_k))

        # Entity-level extraction: the template declares an item_key field
        # (e.g. examName for a lab-test template); the document is split into
        # one knowledge item per distinct entity value.
        item_key = str(spec.get("item_key") or "").strip()
        if item_key:
            return await self._llm_extract_entities(
                doc_id, text, spec, item_key, model, template_id, progress=progress
            )

        expansions = await self._expanded_queries(template_id, [*prop_labels, *section_labels])
        prop_queries = [
            self._field_query(item, prop_ids[index], prop_labels[index], "property",
                              expansions.get(prop_labels[index], ""))
            for index, item in enumerate(properties)
        ]
        section_queries = [
            self._field_query(item, section_ids[index], section_labels[index], "content",
                              expansions.get(section_labels[index], ""))
            for index, item in enumerate(catalog)
        ]
        fields = [*prop_queries, *section_queries]
        content_top_k = min(6, max(3, self.settings.llm_retrieval_top_k + 2))
        evidence = {}
        for field in fields:
            field_top_k = content_top_k if field.kind == "content" else top_k
            evidence[field.field_id] = retriever.retrieve(field, field_top_k)

        # Document metadata is also retrieval-based instead of receiving the
        # whole document or an arbitrary prefix.
        document_meta: dict[str, Any] = {}
        doc_schema = compile_document_meta_schema(template_payload)
        if doc_schema:
            meta_items = template_payload.get("document_fields") or []
            meta_queries = [
                self._field_query(
                    item,
                    str(item.get("id") or f"document_field_{index}"),
                    str(item.get("label") or item.get("id") or f"document_field_{index}"),
                    "document_meta",
                )
                for index, item in enumerate(meta_items)
            ]
            meta_evidence = {
                field.field_id: retriever.retrieve(field, top_k) for field in meta_queries
            }
            meta_input = build_evidence_text(
                meta_queries,
                meta_evidence,
                self.settings.llm_retrieval_max_context_chars,
            )
            async with self._llm_gate:
                document_meta = await self._llm_document_meta(
                    meta_input, template_payload, doc_schema, model
                )

        group_size = max(1, int(self._get_config("llm_retrieval_group_fields", 4)))
        field_groups = [fields[index : index + group_size] for index in range(0, len(fields), group_size)]

        # P5 per-group checkpoint: every completed group is persisted under
        # "<checkpoint_key>:grp:<i>", so retrying a failed job re-extracts
        # only the groups that never finished instead of the whole document.
        checkpoint_on = bool(self.settings.llm_group_checkpoint_enabled and checkpoint_key)
        results: list[Any] = [None] * len(field_groups)
        pending: list[tuple[int, list]] = []
        resumed = 0
        for gi, group in enumerate(field_groups):
            cached = (
                self._cache_get(f"{checkpoint_key}:grp:{gi}") if checkpoint_on else None
            )
            if isinstance(cached, dict):
                results[gi] = cached
                resumed += 1
            else:
                pending.append((gi, group))

        async def _run_group(gi: int, group: list) -> dict[str, Any]:
            group_result = await self._extract_field_group(
                group, evidence, template_payload, properties, catalog,
                prop_ids, section_ids, model,
            )
            if checkpoint_on:
                self._cache_put(f"{checkpoint_key}:grp:{gi}", group_result)
            return group_result

        if pending and progress:
            progress(
                f"knowledge field extraction starting "
                f"({len(pending)}/{len(field_groups)} groups"
                + (f", resumed {resumed}" if resumed else "") + ")",
                20,
            )
        logger.info(
            "retrieval extraction doc=%s chunks=%s fields=%s groups=%d "
            "resumed=%d pending=%d top_k=%s model=%s",
            doc_id, len(chunks), len(fields), len(field_groups),
            resumed, len(pending), top_k, model,
        )
        if pending:
            done = await self._gather_or_raise([
                _run_group(gi, group) for gi, group in pending
            ])
            for (gi, _group), group_result in zip(pending, done):
                results[gi] = group_result
        if progress:
            progress(f"knowledge field extraction completed ({len(field_groups)} groups)", 60)
        results = [item for item in results if item is not None]
        parsed = self._merge_knowledge(results, section_ids, prop_ids)

        # P2 targeted recall pass: fields still empty whose best evidence
        # score is below the gate get one wider retrieval sweep and one more
        # LLM call before being given up on.
        if self.settings.llm_second_pass_enabled:
            parsed = await self._second_pass_weak_fields(
                doc_id=doc_id,
                fields=fields,
                evidence=evidence,
                retriever=retriever,
                parsed=parsed,
                template_payload=template_payload,
                properties=properties,
                catalog=catalog,
                prop_ids=prop_ids,
                section_ids=section_ids,
                model=model,
                progress=progress,
            )

        parsed["document_meta"] = document_meta
        return parsed

    @staticmethod
    def _max_evidence_score(matches: list[Any]) -> float:
        return max((match.score for match in matches or []), default=0.0)

    async def _second_pass_weak_fields(
        self, *, doc_id: str, fields: list, evidence: dict[str, list],
        retriever: Any, parsed: dict[str, Any], template_payload: dict[str, Any],
        properties: list[dict[str, Any]], catalog: list[dict[str, Any]],
        prop_ids: list[str], section_ids: list[str], model: str,
        progress: Callable[..., None] | None = None,
    ) -> dict[str, Any]:
        """One bounded recall sweep over empty fields with weak evidence."""
        merged_props = parsed.get("properties") or {}
        merged_content = parsed.get("content") or {}
        min_score = float(self.settings.llm_second_pass_min_score)
        weak: list = []
        for field in fields:
            filled = (
                str(merged_props.get(field.field_id) or "").strip()
                if field.kind == "property"
                else str(merged_content.get(field.field_id) or "").strip()
            )
            if filled:
                continue
            if self._max_evidence_score(evidence.get(field.field_id)) >= min_score:
                continue
            weak.append(field)
        if not weak:
            return parsed

        boost_top_k = max(1, int(self.settings.llm_second_pass_top_k))
        boosted = {
            field.field_id: retriever.retrieve(field, boost_top_k) for field in weak
        }
        sweep_size = max(1, int(self._get_config("llm_retrieval_group_fields", 4)))
        sweeps = [weak[i : i + sweep_size] for i in range(0, len(weak), sweep_size)]
        if progress:
            progress(f"knowledge second pass on {len(weak)} weak fields", 55)
        logger.info(
            "knowledge second pass doc=%s weak_fields=%d sweeps=%d boost_top_k=%d",
            doc_id, len(weak), len(sweeps), boost_top_k,
        )

        async def _run_sweep(sweep: list) -> dict[str, Any]:
            return await self._extract_field_group(
                sweep, boosted, template_payload, properties, catalog,
                prop_ids, section_ids, model,
            )

        extra_results = await self._gather_or_raise([_run_sweep(sweep) for sweep in sweeps])
        before = len(merged_props) + len([v for v in merged_content.values() if str(v).strip()])
        merged = self._merge_knowledge([parsed, *extra_results], section_ids, prop_ids)
        after_props = merged.get("properties") or {}
        after_content = merged.get("content") or {}
        after = len(after_props) + len([v for v in after_content.values() if str(v).strip()])
        if after > before:
            logger.info(
                "knowledge second pass doc=%s recovered %d previously-empty fields",
                doc_id, after - before,
            )
        return merged

    async def _extract_field_group(
        self,
        group: list[FieldQuery],
        evidence: dict[str, list[Any]],
        template_payload: dict[str, Any],
        properties: list[dict[str, Any]],
        catalog: list[dict[str, Any]],
        prop_ids: list[str],
        section_ids: list[str],
        model: str,
    ) -> dict[str, Any]:
        """Run one LLM call for a group of template fields (shared by the
        document-level and entity-level extraction paths)."""
        group_prop_ids = [field.field_id for field in group if field.kind == "property"]
        group_section_ids = [field.field_id for field in group if field.kind == "content"]
        group_prop_set = set(group_prop_ids)
        group_section_set = set(group_section_ids)
        group_payload = {
            "comment": template_payload.get("comment", ""),
            "prompt_config": template_payload.get("prompt_config") or {},
            "properties": [
                item for index, item in enumerate(properties) if prop_ids[index] in group_prop_set
            ],
            "catalog": [
                item for index, item in enumerate(catalog) if section_ids[index] in group_section_set
            ],
        }
        compiled = (
            compile_knowledge_schema(group_payload, include_document_meta=False)
            if self._get_config("llm_json_schema", False) else None
        )
        source_text = build_evidence_text(
            group,
            evidence,
            self.settings.llm_retrieval_max_context_chars,
        )
        try:
            async with self._llm_gate:
                return await self._llm_knowledge_segment(
                    source_text,
                    group_payload,
                    {field.field_id: field.label for field in group if field.kind == "property"},
                    {field.field_id: field.label for field in group if field.kind == "content"},
                    group_prop_ids,
                    group_section_ids,
                    model,
                    compiled,
                )
        except LLMTruncationError:
            # Output budget exceeded. Splitting the scope is the only reliable
            # fix (the repair model shares the same budget), so halve the
            # field group and retry each half; a lone field that still does
            # not fit gets one call with a doubled output budget.
            pass
        if len(group) >= 2:
            mid = len(group) // 2
            halves = [group[:mid], group[mid:]]
            logger.info(
                "field group truncated (%d fields); splitting into %d + %d",
                len(group), len(halves[0]), len(halves[1]),
            )
            sub_results = await self._gather_or_raise([
                self._extract_field_group(
                    half, evidence, template_payload, properties, catalog,
                    prop_ids, section_ids, model,
                )
                for half in halves
            ])
            merged: dict[str, Any] = {"properties": {}, "content": {}}
            for sub in sub_results:
                merged["properties"].update(sub.get("properties") or {})
                merged["content"].update(sub.get("content") or {})
            return merged
        boosted = min(max(self._get_config("llm_extract_max_tokens", 4096) * 4, 8192), 16384)
        logger.info(
            "single field truncated; retrying with doubled output budget (%d tokens)",
            boosted,
        )
        async with self._llm_gate:
            return await self._llm_knowledge_segment(
                source_text,
                group_payload,
                {field.field_id: field.label for field in group if field.kind == "property"},
                {field.field_id: field.label for field in group if field.kind == "content"},
                group_prop_ids,
                group_section_ids,
                model,
                compiled,
                max_tokens_override=boosted,
            )

    # ── entity-level extraction (template item_key) ──

    async def _llm_extract_entities(
        self, doc_id: str, text: str, spec: dict[str, Any], item_key: str, model: str,
        template_id: str | None = None,
        progress: Callable[..., None] | None = None,
    ) -> dict[str, Any]:
        """Split the document into one knowledge item per entity.

        Pipeline: identify every distinct entity value of `item_key` (one LLM
        call over retrieval evidence), then extract one full record per entity
        (field-group calls scoped by the entity name).
        """
        catalog = spec.get("catalog") or [{"id": "summary", "label": "summary"}]
        properties = spec.get("properties") or []
        section_ids = [str(item.get("id") or f"section_{i}") for i, item in enumerate(catalog)]
        section_labels = [str(item.get("label") or sid) for sid, item in zip(section_ids, catalog)]
        prop_ids = [str(p.get("id") or f"prop_{i}") for i, p in enumerate(properties)]
        prop_labels = [str(p.get("label") or pid) for pid, p in zip(prop_ids, properties)]

        chunks = self._retrieval_chunks(doc_id, text)
        layout_info = self._detect_document_layout(chunks, text)
        doc_layout = layout_info.get("layout", "single_entity_focus")
        logger.info(
            "detected document layout doc=%s layout=%s facet_ratio=%.2f headings=%d",
            doc_id, doc_layout, layout_info.get("facet_ratio", 0.0), len(layout_info.get("section_entities", []))
        )
        retriever = EvidenceRetriever(chunks)
        top_k = max(1, min(3, self.settings.llm_retrieval_top_k))

        # Document metadata, entity identification, and expanded queries run in parallel
        async def _run_doc_meta() -> dict[str, Any]:
            doc_schema = compile_document_meta_schema(spec)
            if not doc_schema:
                return {}
            meta_items = spec.get("document_fields") or []
            meta_queries = [
                self._field_query(
                    item,
                    str(item.get("id") or f"document_field_{index}"),
                    str(item.get("label") or item.get("id") or f"document_field_{index}"),
                    "document_meta",
                )
                for index, item in enumerate(meta_items)
            ]
            meta_evidence = {
                field.field_id: retriever.retrieve(field, top_k) for field in meta_queries
            }
            meta_input = build_evidence_text(
                meta_queries,
                meta_evidence,
                self.settings.llm_retrieval_max_context_chars,
            )
            async with self._llm_gate:
                return await self._llm_document_meta(
                    meta_input, spec, doc_schema, model
                )

        async def _run_identify() -> list[dict[str, str]]:
            return await self._identify_entities(
                retriever, spec, item_key, model,
                doc_layout=doc_layout,
                section_entities=layout_info.get("section_entities", []),
            )

        async def _run_expansions() -> dict[str, str]:
            return await self._expanded_queries(template_id, [*prop_labels, *section_labels])

        meta_res, entities, expansions = await self._gather_or_raise([
            _run_doc_meta(),
            _run_identify(),
            _run_expansions(),
        ])
        document_meta: dict[str, Any] = meta_res if isinstance(meta_res, dict) else {}
        expansions = expansions if isinstance(expansions, dict) else {}
        entities = entities if isinstance(entities, list) else []
        logger.info(
            "entity extraction doc=%s item_key=%s entities=%d",
            doc_id, item_key, len(entities),
        )
        if progress:
            progress(f"entity identification completed ({len(entities)} items)", 20)

        total = len(entities)
        done = 0
        failed_count = 0
        pre_skipped_count = 0

        async def extract_one(entity: dict[str, str]) -> dict[str, Any] | None:
            """Extract one entity; a single failure must not sink the whole
            document (isolation): the entity is skipped with a log entry and
            the remaining entities still persist."""
            nonlocal done, failed_count, pre_skipped_count
            try:
                result = await self._extract_entity(
                    retriever, spec, item_key, entity, model,
                    prop_ids, prop_labels, section_ids, section_labels, top_k,
                    expansions,
                    doc_layout=doc_layout,
                )
                if result is None:
                    pre_skipped_count += 1
            except Exception as exc:
                failed_count += 1
                logger.warning(
                    "entity extraction failed name=%s: %s", entity.get("name"), exc,
                )
                result = None
            done += 1
            if progress:
                percent = 20 + int(50 * done / max(1, total))
                progress(f"knowledge item {done}/{total}: {entity.get('name', '')}", percent)
            return result

        item_results = await self._gather_bounded(
            [extract_one(entity) for entity in entities],
            self._get_config("llm_extract_max_concurrency", 8),
        )
        item_results = [result for result in item_results if result is not None]
        skipped = len(entities) - len(item_results)
        if skipped:
            logger.info(
                "entity extraction skipped %d/%d entities (pre_skipped=%d, failed=%d)",
                skipped, len(entities), pre_skipped_count, failed_count,
            )
        if not item_results:
            if failed_count > 0 and pre_skipped_count == 0:
                raise RuntimeError("所有实体抽取均异常失败（不降级）")
            logger.info("所有实体均因证据覆盖率低于阈值被跳过（共 %d 个）", pre_skipped_count)
            return {"items": [], "document_meta": document_meta, "pre_skipped_count": pre_skipped_count}
        return {"items": item_results, "document_meta": document_meta, "pre_skipped_count": pre_skipped_count}

    async def _identify_entities(
        self,
        retriever: EvidenceRetriever,
        spec: dict[str, Any],
        item_key: str,
        model: str,
        doc_layout: str = "single_entity_focus",
        section_entities: list[str] | None = None,
    ) -> list[dict[str, str]]:
        """List all distinct entity values of the item_key field.

        Entity recall is recall-first: the query is broadened with synonyms
        (e.g. 检验/检查/实验室) and more candidates are retrieved than for
        field extraction, because missing an entity loses an entire item.
        """
        properties = spec.get("properties") or []
        item_def = next(
            (p for p in properties if str(p.get("id")) == item_key), {}
        )
        label = str(item_def.get("label") or item_key)
        base = self._field_query(item_def, item_key, label, "property")
        broad = FieldQuery(
            item_key, label, "property",
            f"{base.query} 检查 检验 项目 实验室 指标 名称 检测",
        )
        evidence = retriever.retrieve(broad, top_k=50)
        source = build_evidence_text(
            [broad], {item_key: evidence}, self.settings.llm_retrieval_max_context_chars
        )
        mode = str(self._get_config("llm_entity_identify_mode", "auto")).strip().lower()
        # 知识抽取按实体逐条产出条目（一篇指南 = 多条疾病知识，各自带章节
        # 与证据），auto 默认列全量实体：宁多勿漏，由证据覆盖门禁 +
        # 人工审核过滤噪音。需要旧行为（只抽文档核心 1~3 个实体）时在
        # 配置里显式设 core_only；doc_layout 仅作参考信息保留。
        effective_mode = "all" if mode == "auto" else mode

        if effective_mode in ("core_only", "single_entity_focus"):
            system = (
                "你是一个精确的中文医学知识提取助手。你的任务是只提取文档作为主要对象进行详细阐述的核心实体名称。\n"
                "规则：\n"
                "1. 只提取文档主体深入阐述的核心主要实体（通常 1~3 个），不要提取仅在鉴别诊断、并发症、伴随疾病中顺带提及的次要实体\n"
                "2. 只从原文中提取，名称与原文表述一致，不要改写\n"
                "3. 只返回 JSON 对象，不要使用 markdown 代码块，不要包含额外文字"
            )
            prompt = (
                f"从下方文档证据中，提取本篇文档重点阐述的核心「{label}」主体名称。"
                f"不要提取仅在鉴别诊断或并发症中顺带提及的次要实体。\n\n"
                f'返回格式：{{"items": [{{"name": "实体名称"}}]}}\n\n'
                f"文档证据：\n{source}"
            )
        else:
            hint_str = ""
            if section_entities:
                hint_sample = "、".join(section_entities[:15])
                hint_str = f"\n参考章节实体提示：{hint_sample}\n"
            system = (
                "你是一个精确的中文医学知识提取助手。你的任务是列出文档中出现的全部实体名称。\n"
                "规则：\n"
                "1. 只从原文中提取，名称与原文表述一致，不要改写\n"
                "2. 去重，宁全勿漏\n"
                "3. 只返回 JSON 对象，不要使用 markdown 代码块，不要包含额外文字"
            )
            prompt = (
                f"从下方文档证据中，列出所有「{label}」实体的名称。"
                f"如果文档包含多个{label}，必须全部列出。{hint_str}\n\n"
                f'返回格式：{{"items": [{{"name": "实体名称"}}]}}\n\n'
                f"文档证据：\n{source}"
            )
        max_tokens = int(self._get_config("llm_graph_identify_max_tokens", 4096))
        async with self._llm_gate:
            try:
                # allow_partial: a truncated entity list is still a usable
                # candidate set (names parsed from the salvageable prefix);
                # failing the whole job over the tail of a long list is worse
                # than extracting the entities it did produce.
                result_text = await self.llm._chat(
                    prompt, system=system, model=model, temperature=0.0,
                    max_tokens=max_tokens, json_mode=True,
                    allow_partial=True,
                )
            except LLMTransientError:
                self._llm_gate.on_failure()
                raise
        data: dict[str, Any] = {}
        candidates: list[Any] = []
        try:
            data = SchemaValidator.parse_llm_json(result_text)
            candidates = data.get("items") or data.get("entities") or data.get("names") or []
        except ValueError:
            pass
        if not candidates and result_text:
            # Truncated output can (a) raise, or (b) parse into a stray inner
            # object while the items array itself was cut off. Either way,
            # name strings survive truncation — salvage them by pattern.
            # The trailing name may lack its closing quote (cut mid-value),
            # so the closing quote is optional; a clipped last name is still
            # worth extracting and downstream gates filter junk anyway.
            salvaged = re.findall(r'"name"\s*:\s*"([^"]+)"?', result_text)
            if salvaged:
                logger.warning(
                    "entity identification output truncated/unparseable; "
                    "salvaged %d names by pattern",
                    len(salvaged),
                )
                candidates = [{"name": name} for name in salvaged]
        names: list[str] = []
        for candidate in candidates if isinstance(candidates, list) else []:
            if isinstance(candidate, dict):
                name = str(candidate.get("name") or candidate.get("value") or "").strip()
            else:
                name = str(candidate).strip()
            if name:
                names.append(name)
        dedup = list(dict.fromkeys(names))
        if not dedup:
            raise RuntimeError("LLM 实体识别结果为空（不降级，请检查文档与提示词）")
        return [{"name": name} for name in dedup]

    async def _extract_entity(
        self,
        retriever: EvidenceRetriever,
        spec: dict[str, Any],
        item_key: str,
        entity: dict[str, str],
        model: str,
        prop_ids: list[str],
        prop_labels: list[str],
        section_ids: list[str],
        section_labels: list[str],
        top_k: int,
        expansions: dict[str, str] | None = None,
        doc_layout: str = "single_entity_focus",
    ) -> dict[str, Any]:
        """Extract one full record for a single entity value."""
        name = entity["name"]
        name_key = re.sub(r"\s+", "", name)
        expansions = expansions or {}
        properties = spec.get("properties") or []
        catalog = spec.get("catalog") or []

        # Check for section-scoped chunks (e.g. heading containing entity name)
        scoped_chunks = [
            c for c in getattr(retriever, "_chunks", [])
            if name_key in re.sub(r"\s+", "", str(c.get("section_title") or ""))
        ]
        has_dedicated_section = len(scoped_chunks) >= 1
        active_retriever = EvidenceRetriever(scoped_chunks) if has_dedicated_section else retriever

        fields: list[FieldQuery] = []
        for index, item in enumerate(properties):
            # The item_key field is the entity identity, already known from
            # identification; do not spend an LLM slot (or its tokens) on it.
            if str(item.get("id") or prop_ids[index]) == item_key:
                continue
            base = self._field_query(item, prop_ids[index], prop_labels[index], "property",
                                     expansions.get(prop_labels[index], ""))
            fields.append(
                FieldQuery(prop_ids[index], prop_labels[index], "property", f"{name} {base.query}")
            )
        for index, item in enumerate(catalog):
            base = self._field_query(item, section_ids[index], section_labels[index], "content",
                                     expansions.get(section_labels[index], ""))
            fields.append(
                FieldQuery(section_ids[index], section_labels[index], "content", f"{name} {base.query}")
            )
        content_top_k = min(6, max(3, self.settings.llm_retrieval_top_k + 2))
        evidence = {}
        for field in fields:
            field_top_k = content_top_k if field.kind == "content" else top_k
            evidence[field.field_id] = active_retriever.retrieve(field, field_top_k)

        # Entity-scoped evidence filter: keep only fields whose evidence
        # mentions the entity (whitespace-insensitive). Everything else would
        # be answered with an empty string anyway, so skipping them cuts the
        # per-entity call count from ceil(fields/group) to ceil(relevant/group).
        if self.settings.llm_entity_evidence_filter:
            kept: list[FieldQuery] = []
            for field in fields:
                field_terms = [t for t in _terms(field.query) if t != name and t not in name]
                label_key = re.sub(r"\s+", "", field.label)
                matches = []
                for chunk in (evidence.get(field.field_id) or []):
                    c_text = re.sub(r"\s+", "", f"{chunk.section_title or ''}{chunk.content or ''}")
                    if name_key in c_text or (has_dedicated_section and (not field_terms or any(t in c_text for t in field_terms))):
                        if not field_terms or (label_key and label_key in c_text) or any(t in c_text for t in field_terms) or has_dedicated_section:
                            matches.append(chunk)
                if matches:
                    kept.append(field)
            evidence = {field.field_id: evidence[field.field_id] for field in kept}

            # Pre-gate: compute evidence coverage against template-declared items
            has_item_key_prop = any(str(p.get("id")) == item_key for p in properties)
            kept_props = sum(1 for f in kept if f.kind == "property") + (1 if has_item_key_prop else 0)
            kept_sections = sum(1 for f in kept if f.kind == "content")
            rates: list[float] = []
            if prop_ids:
                rates.append(kept_props / len(prop_ids))
            if section_ids:
                rates.append(kept_sections / len(section_ids))
            evidence_coverage = round(sum(rates) / len(rates), 3) if rates else (len(kept) / max(1, len(fields)))

            group_fields_cfg = max(1, int(self._get_config("llm_retrieval_group_fields", 4)))
            logger.debug(
                "entity evidence fields name=%s kept=%d/%d coverage=%.2f groups=%d",
                name, len(kept), len(fields), evidence_coverage,
                -(-len(kept) // group_fields_cfg),
            )

            configured_min_cov = float(self._get_config("llm_min_evidence_coverage", 0.6))
            # If entity has its own dedicated section in catalog, adaptively relax coverage threshold
            min_evidence_coverage = max(0.25, configured_min_cov * 0.5) if has_dedicated_section else configured_min_cov
            if min_evidence_coverage > 0 and evidence_coverage < min_evidence_coverage:
                logger.info(
                    "entity evidence coverage below threshold name=%s coverage=%.2f < %.2f (kept=%d/%d), skipping LLM extraction",
                    name, evidence_coverage, min_evidence_coverage, len(kept), len(fields),
                )
                return None

            fields = kept

        group_size = max(1, int(self._get_config("llm_retrieval_group_fields", 4)))
        field_groups = [
            fields[index : index + group_size] for index in range(0, len(fields), group_size)
        ]
        results = await self._gather_or_raise([
            self._extract_field_group(
                group, evidence, spec, properties, catalog,
                prop_ids, section_ids, model,
            )
            for group in field_groups
        ])
        parsed = self._merge_knowledge(results, section_ids, prop_ids)
        # The identity property is known without an LLM call; backfill it so
        # the persisted record stays exactly as complete as before.
        if any(str(p.get("id")) == item_key for p in properties):
            parsed.setdefault("properties", {})[item_key] = name
        parsed["item_key_value"] = name
        return parsed

    def _retrieval_chunks(self, doc_id: str, fallback_text: str) -> list[dict[str, Any]]:
        with self.db.connect() as conn:
            rows = conn.execute(
                "SELECT content, page_no, section_title, chunk_index FROM chunks "
                "WHERE doc_id = ? ORDER BY chunk_index",
                (doc_id,),
            ).fetchall()
        if rows:
            return [dict(row) for row in rows]
        # Direct service calls normally have chunks, but retain a safe fallback
        # that is still retrieval-based rather than sending the whole text.
        return [
            {
                "content": segment,
                "page_no": 0,
                "section_title": "",
                "chunk_index": index,
            }
            for index, segment in enumerate(self._split_text(fallback_text))
        ]

    @staticmethod
    def _field_query(
        item: dict[str, Any], field_id: str, label: str, kind: str, extra: str = ""
    ) -> FieldQuery:
        query_parts = [
            label,
            field_id,
            str(item.get("description") or ""),
            str(item.get("constraint") or ""),
            str(item.get("example_value") or ""),
            extra,
        ]
        return FieldQuery(
            field_id=field_id,
            label=label,
            kind=kind,
            query=" ".join(part for part in query_parts if part),
        )

    async def _expanded_queries(
        self, template_id: str | None, labels: list[str]
    ) -> dict[str, str]:
        """One batched light-model call expanding every field label into
        synonym retrieval terms (检查 ↔ 检验 ↔ 实验室). Cached per template;
        any failure returns {} and retrieval keeps label-only queries."""
        if not template_id or not labels:
            return {}
        cached = self._expansion_cache.get(template_id)
        if cached is not None:
            return cached
        model = self.llm.light_model()
        if not model:
            return {}
        listing = "\n".join(f"{index}. {label}" for index, label in enumerate(labels, start=1))
        prompt = (
            "字段标签列表：\n"
            f"{listing}\n\n"
            "为每个标签生成 2-3 个中文医学同义/近义检索词（空格分隔），"
            "用于在文档中检索对应内容。\n"
            '返回格式：{"expansions": {"标签": "同义词1 同义词2"}}\n'
            "只返回 JSON 对象，键必须与标签原文完全一致。"
        )
        try:
            result_text = await asyncio.wait_for(
                self.llm._chat(
                    prompt,
                    system="你是医学检索词扩展助手。只输出 JSON。",
                    model=model, temperature=0.0, max_tokens=1024, json_mode=True,
                ),
                timeout=30,
            )
            data = json.loads(self.llm._extract_json(result_text))
            items = data.get("expansions") if isinstance(data, dict) else None
            if not isinstance(items, dict):
                return {}
            expansions: dict[str, str] = {}
            for label in labels:
                value = items.get(label)
                if isinstance(value, list):
                    value = " ".join(str(v) for v in value)
                value = str(value or "").strip()
                if value:
                    expansions[label] = value
            self._expansion_cache[template_id] = expansions
            logger.info(
                "query expansion template=%s labels=%d expanded=%d model=%s",
                template_id, len(labels), len(expansions), model,
            )
            return expansions
        except Exception as exc:
            logger.warning("query expansion skipped (keeping label-only queries): %s", exc)
            return {}

    async def _llm_document_meta(
        self,
        text: str,
        template_payload: dict[str, Any],
        doc_schema: dict[str, Any],
        model: str,
    ) -> dict[str, Any]:
        """Extract document-level metadata in one call over the whole text."""
        system, prompt = self.prompt_service.build_document_meta_prompt(template_payload, text)
        validator = SchemaValidator(doc_schema)
        parsed: dict[str, Any] | None = None
        errors: list[dict[str, str]] = []
        for attempt in range(2):
            try:
                result_text = await self.llm._chat(
                    prompt, system=system, model=model, temperature=0.0,
                    max_tokens=self._get_config("llm_extract_max_tokens", 4096), json_mode=True, json_schema=doc_schema,
                )
                parsed = SchemaValidator.parse_llm_json(result_text)
            except LLMTransientError as exc:
                # Network/rate-limit failures: transport retries are
                # exhausted; shrink concurrency and fail fast (no repair).
                self._llm_gate.on_failure()
                raise RuntimeError(f"LLM 文档元信息抽取失败（不降级）: {exc}") from exc
            except LLMProviderError as exc:
                raise RuntimeError(f"LLM 文档元信息抽取失败（不降级）: {exc}") from exc
            except ValueError as exc:
                if attempt == 0:
                    logger.warning("document_meta JSON parse failed; retrying with a self-healing prompt (model=%s)", model)
                    prompt += "\n\n上一次响应不是合法 JSON 对象。请重新执行原任务，只输出完整、合法的 JSON 对象，不要输出解释、Markdown 或思考过程。"
                    continue
                raise RuntimeError(f"LLM 文档元信息抽取失败（不降级）: {exc}") from exc
            except Exception as exc:
                raise RuntimeError(f"LLM 文档元信息抽取失败（不降级）: {exc}") from exc
            parsed = self._filter_document_meta(parsed)
            errors = validator.validate(parsed)
            if not errors:
                self._llm_gate.on_success()
                break
            logger.warning("document_meta validation failed (attempt %s/2): %s", attempt + 1, errors[:5])
            prompt += "\n\n" + validator.repair_prompt(errors)
        if parsed is None:
            raise RuntimeError("LLM 文档元信息抽取返回空结果（不降级）")
        meta = parsed.get("document_meta") or {}
        return meta if isinstance(meta, dict) else {}

    @staticmethod
    def _filter_document_meta(parsed: dict[str, Any]) -> dict[str, Any]:
        """Keep only the document_meta key (providers may ignore strict
        schema constraints and emit extra keys)."""
        if not isinstance(parsed, dict):
            return parsed
        return {k: v for k, v in parsed.items() if k == "document_meta"}

    async def _llm_knowledge_segment(
        self, text: str, template_payload: dict[str, Any],
        prop_fields: dict[str, str], section_fields: dict[str, str],
        prop_ids: list[str], section_ids: list[str], model: str,
        compiled: dict[str, Any] | None = None,
        max_tokens_override: int | None = None,
    ) -> dict[str, Any]:
        system, prompt = self.prompt_service.build_knowledge_prompt(
            template_payload=template_payload,
            prop_fields=prop_fields,
            section_fields=section_fields,
            document_text=text,  # full text, no truncation (A1)
        )
        validator = SchemaValidator(compiled)
        budget = max_tokens_override or self._get_config("llm_extract_max_tokens", 4096)
        parsed: dict[str, Any] | None = None
        errors: list[dict[str, str]] = []
        for attempt in range(2):  # one self-healing retry on parse/schema errors
            try:
                result_text = await self.llm._chat(
                    prompt, system=system, model=model, temperature=0.0,
                    max_tokens=budget,
                    json_mode=True, json_schema=compiled,
                )
                parsed = SchemaValidator.parse_llm_json(result_text)
            except LLMTransientError as exc:
                # Network/rate-limit failures: transport retries are
                # exhausted; shrink concurrency and fail fast (no repair).
                self._llm_gate.on_failure()
                raise RuntimeError(f"LLM 知识抽取失败（不降级）: {exc}") from exc
            except LLMProviderError as exc:
                raise RuntimeError(f"LLM 知识抽取失败（不降级）: {exc}") from exc
            except LLMTruncationError as exc:
                # A bigger output budget cannot be fixed by the repair model
                # (same prompt, same budget) — let the caller split the scope.
                raise
            except ValueError as exc:
                if attempt == 0:
                    logger.warning("knowledge extract JSON parse failed; retrying with a self-healing prompt (model=%s)", model)
                    prompt += "\n\n上一次响应不是合法 JSON 对象。请重新执行原任务，只输出完整、合法的 JSON 对象，不要输出解释、Markdown 或思考过程。"
                    continue
                raise RuntimeError(f"LLM 知识抽取失败（不降级）: {exc}") from exc
            except Exception as exc:
                raise RuntimeError(f"LLM 知识抽取失败（不降级）: {exc}") from exc
            # Providers may ignore strict-schema constraints; keep only the
            # keys the template declares BEFORE validation, so extra model
            # output cannot fail the template.
            parsed = self._filter_to_declared(parsed, prop_ids, section_ids)
            errors = validator.validate(parsed)
            if not errors:
                self._llm_gate.on_success()
                break
            logger.warning(
                "knowledge extract validation failed (attempt %s/2): %s",
                attempt + 1, errors[:5],
            )
            prompt = prompt + "\n\n" + validator.repair_prompt(errors)

        if parsed is None:
            raise RuntimeError("LLM 知识抽取返回空结果（不降级，请检查提示词与模型输出）")
        if errors:
            # Validation still fails after the self-healing retry: fail the
            # task rather than persist data that does not match the template.
            detail = "; ".join(f"{e['path']}: {e['message']}" for e in errors[:5])
            raise RuntimeError(f"LLM 知识抽取结果校验失败（不降级）: {detail}")

        prop_values = parsed.get("properties") or {}
        content_values = parsed.get("content") or {}
        if not isinstance(prop_values, dict):
            prop_values = {}
        if not isinstance(content_values, dict):
            content_values = {}

        # Keep only declared keys; coerce to string; drop empty.
        clean_props = {pid: str(prop_values.get(pid, "")).strip() for pid in prop_ids}
        clean_props = {k: v for k, v in clean_props.items() if v}
        clean_content = {sid: str(content_values.get(sid, "")).strip() for sid in section_ids}
        clean_content = {k: v for k, v in clean_content.items() if v}
        return {"properties": clean_props, "content": clean_content}

    @staticmethod
    def _filter_to_declared(
        parsed: dict[str, Any], prop_ids: list[str], section_ids: list[str]
    ) -> dict[str, Any]:
        """Reduce model output to the keys declared by the template.

        Providers that ignore `additionalProperties: false` emit extra fields;
        stripping them before validation makes strict schemas and plain
        json_mode behave identically.
        """
        if not isinstance(parsed, dict):
            return parsed
        clean: dict[str, Any] = {}
        props = parsed.get("properties")
        content = parsed.get("content")
        if isinstance(props, dict):
            clean["properties"] = {pid: props[pid] for pid in prop_ids if pid in props}
        if isinstance(content, dict):
            clean["content"] = {sid: content[sid] for sid in section_ids if sid in content}
        return clean

    @staticmethod
    def _merge_knowledge(results: list[dict[str, Any]], section_ids: list[str], prop_ids: list[str]) -> dict[str, Any]:
        """Merge per-segment knowledge results (map-reduce combine step)."""
        merged_props: dict[str, str] = {}
        merged_content: dict[str, str] = {}
        for r in results:
            for k, v in r.get("properties", {}).items():
                merged_props.setdefault(k, v)
            for k, v in r.get("content", {}).items():
                if k in merged_content:
                    merged_content[k] += "\n" + v
                else:
                    merged_content[k] = v
        return {"properties": merged_props, "content": merged_content}

    # ── L1 quality gate (review filtering) ──

    # Node-class property codes managed by the platform itself (identity /
    # lifecycle fields); the LLM never fills them, so they are excluded from
    # completeness scoring and from the extraction schema.
    GRAPH_NODE_SYSTEM_PROPS = {
        "id", "code", "name", "entityType", "status", "schema_version",
        "source", "valid_from", "valid_to", "display_name",
        # 字典链接系统属性：不属于模板属性，不进属性视图/期望列表
        "dictCode", "dictTermCode", "dictMatchExact", "standardTerm",
    }

    # 列表排序：可疑项排前面。信号全部来自已有字段，零额外 LLM 成本。
    # 未挂接标签 > 缺依据 > 缺标准码 > 其余；同级按质量分升序、时间倒序。
    NODE_RISK_ORDER = (
        "CASE "
        "WHEN COALESCE(quality_flags, '') LIKE '%unknown_type%' THEN 0 "
        "WHEN COALESCE(quality_flags, '') LIKE '%orphan_alias%' THEN 1 "
        "WHEN COALESCE(quality_flags, '') LIKE '%props_empty%' THEN 2 "
        "WHEN COALESCE(quality_flags, '') LIKE '%no_evidence%' THEN 3 "
        "WHEN COALESCE(quality_flags, '') LIKE '%no_code%' THEN 4 "
        "ELSE 5 END ASC, COALESCE(quality_score, 1.0) ASC, created_at DESC"
    )
    ITEM_RISK_ORDER = (
        "CASE "
        "WHEN COALESCE(quality_flags, '') LIKE '%low_fill%' THEN 0 "
        "WHEN COALESCE(quality_flags, '') LIKE '%doc_level_fallback%' THEN 1 "
        "WHEN COALESCE(quality_flags, '') LIKE '%select_out_of_dict%' THEN 2 "
        "ELSE 3 END ASC, COALESCE(quality_score, 1.0) ASC, created_at DESC"
    )
    REL_RISK_ORDER = "COALESCE(quality_score, 1.0) ASC, created_at DESC"

    def _graph_class_catalog(self) -> dict[str, dict[str, Any]]:
        """classCode -> 类定义（含 properties），取自全部图谱模板声明过的类。

        模板族是"一类一模板"，把每个模板声明的那一个类汇总起来就是完整的类目录
        （Disease/Symptom/ExamItem/…），属性定义与抽取时使用的完全同源。
        2026-11-04 起 v3 内置模板精简为仅检验/检查依据两个，DB 为空时兜底也只
        带出这两个类——完整类目录随模板表（tpl_biz_* 等）存在，不在代码里。
        """
        catalog: dict[str, dict[str, Any]] = {}

        def _add(node_class: Any) -> None:
            if not isinstance(node_class, dict):
                return
            code = str(
                node_class.get("classCode") or node_class.get("code") or node_class.get("label") or ""
            ).strip()
            if code and code not in catalog:
                catalog[code] = node_class

        with self.db.connect() as conn:
            rows = conn.execute(
                "SELECT payload_json FROM knowledge_templates WHERE template_type = 'graph'"
            ).fetchall()
        for row in rows:
            try:
                payload = json.loads(row["payload_json"] or "{}")
            except (json.JSONDecodeError, TypeError):
                continue
            for node_class in payload.get("node_classes") or payload.get("nodeClasses") or []:
                _add(node_class)
        if not catalog:
            for template in build_v3_graph_templates():
                for node_class in template.get("node_classes") or []:
                    _add(node_class)
        return catalog

    def _expand_graph_template_closure(self, payload: dict[str, Any]) -> dict[str, Any]:
        """把关系模板引用到、但未声明的节点类补进 node_classes（迭代闭包）。

        单类模板（如 `疾病 图谱模型` 只声明 Disease）的 32 条关系里有 31 条指向
        Symptom/Sign/ExamItem/… —— 这些不是抽取范围声明，只是关系类型约束。端点
        类不在 node_classes 里时：模型拿不到它们的属性定义、`_generate_relation_candidates`
        也找不到目标节点，于是关系恒为 0，疾病节点拿不到关系分（上限 0.30 < 0.55）。

        补类的同时把新增类的出边关系也并入关系集合（迭代到不动点）：
        Disease -> TREATMENT_PALN 补进方案类后，方案 -> 药品/治疗项目/手术
        （TREATMENT_PALN_HAS_*）必须一并可用，否则方案节点仍是孤立叶子，
        二层结构（疾病-方案-药品）抽不出来。

        用户侧不需要改选择：选「疾病」即自动带出它关系里的症状/体征/检查/检验/
        药物/并发症等类。元数据/规则类由 graph_closure_exclude_classes 排除。
        """
        if not bool(self._get_config("graph_closure_enabled", True)):
            return payload
        node_classes = list(payload.get("node_classes") or payload.get("nodeClasses") or [])
        relation_templates = list(
            payload.get("relation_templates") or payload.get("relationTemplates") or []
        )
        if not node_classes or not relation_templates:
            return payload

        def _code_of(node_class: dict[str, Any]) -> str:
            return str(
                node_class.get("classCode") or node_class.get("code") or node_class.get("label") or ""
            ).strip()

        def _rel_codes(relations: list[dict[str, Any]]) -> set[tuple[str, str, str]]:
            codes: set[tuple[str, str, str]] = set()
            for relation in relations or []:
                code = str(relation.get("relationCode") or relation.get("code") or "").strip()
                src = str(relation.get("sourceClassCode") or relation.get("source_class_code") or "").strip()
                tgt = str(relation.get("targetClassCode") or relation.get("target_class_code") or "").strip()
                if code and src and tgt:
                    codes.add((code, src, tgt))
            return codes

        excluded = {
            item.strip()
            for item in str(self._get_config("graph_closure_exclude_classes", "") or "").split(",")
            if item.strip()
        }
        catalog = self._graph_class_catalog()

        declared = {code for code in (_code_of(nc) for nc in node_classes) if code}
        existing_rels = _rel_codes(relation_templates)
        added: list[str] = []
        added_rels: list[dict[str, Any]] = []

        # 迭代闭包：新补的类可能还有出边（治疗方案 -> 药品），继续并入
        # 直到不再出现缺失类。每轮先补类，再并入新类的出边关系。
        while True:
            needed: set[str] = set()
            for relation in relation_templates + added_rels:
                for key in ("sourceClassCode", "source_class_code", "targetClassCode", "target_class_code"):
                    code = str(relation.get(key) or "").strip()
                    if code:
                        needed.add(code)
            missing = sorted(needed - declared - excluded)
            if not missing and not added_rels:
                break
            if not missing:
                break
            round_added = False
            for code in missing:
                node_class = catalog.get(code)
                if node_class is None:
                    logger.warning(
                        "graph closure: class %s 无定义可补（跳过其关系）", code
                    )
                    continue
                node_classes.append(node_class)
                declared.add(code)
                added.append(code)
                round_added = True
                # 并入该类的出边关系（类目录模板里声明的关系）
                for rel in self._graph_class_relations(code):
                    key = (
                        str(rel.get("relationCode") or rel.get("code") or "").strip(),
                        str(rel.get("sourceClassCode") or rel.get("source_class_code") or "").strip(),
                        str(rel.get("targetClassCode") or rel.get("target_class_code") or "").strip(),
                    )
                    if key in existing_rels:
                        continue
                    existing_rels.add(key)
                    added_rels.append(rel)
            if not round_added:
                break

        if not added and not added_rels:
            return payload

        logger.info(
            "graph closure: declared=%d added=%d classes=%s rels_added=%d excluded=%s",
            len(declared) - len(added), len(added), added, len(added_rels),
            sorted(excluded & needed),
        )
        merged = dict(payload)
        merged["node_classes"] = node_classes
        merged["relation_templates"] = relation_templates + added_rels
        return merged

    def _graph_class_relations(self, class_code: str) -> list[dict[str, Any]]:
        """classCode -> 该类模板声明的关系模板（出边），供闭包扩展并入。

        模板族一类一模板（tpl_biz_*），模板声明的唯一 node_class 的
        relation_templates 就是该类的全部出边定义。
        """
        with self.db.connect() as conn:
            rows = conn.execute(
                "SELECT payload_json FROM knowledge_templates WHERE template_type = 'graph'"
            ).fetchall()
        relations: list[dict[str, Any]] = []
        for row in rows:
            try:
                tpl = json.loads(row["payload_json"] or "{}")
            except (json.JSONDecodeError, TypeError):
                continue
            classes = tpl.get("node_classes") or tpl.get("nodeClasses") or []
            codes = {
                str(nc.get("classCode") or nc.get("code") or nc.get("label") or "").strip()
                for nc in classes
            }
            if class_code in codes:
                relations.extend(tpl.get("relation_templates") or tpl.get("relationTemplates") or [])
        return relations

    @staticmethod
    def _class_expected_props(
        node_classes: list[dict[str, Any]],
    ) -> dict[str, list[str]]:
        """label -> 必填属性 codes。

        只统计模板声明为必填（required 不是 False）的属性；历史模板没有
        required 字段，按必填处理。可选属性（年龄/性别限制、方案描述等）
        在真实指南里几乎不产出，计入分母只会让整类节点统一扣分。
        """
        expected: dict[str, list[str]] = {}
        for nc in node_classes or []:
            label = str(nc.get("classCode") or nc.get("code") or nc.get("label") or "")
            if not label:
                continue
            codes: list[str] = []
            for p in nc.get("properties") or []:
                code = str(p.get("code") or p.get("id") or "")
                if (
                    code
                    and code not in KnowledgeCenterService.GRAPH_NODE_SYSTEM_PROPS
                    and p.get("required") is not False
                ):
                    codes.append(code)
            expected[label] = codes
        return expected

    @staticmethod
    def _graph_root_classes(
        relation_templates: list[dict[str, Any]] | None,
    ) -> set[str]:
        """按模板数据推导"根类"：只当关系起点、从不被别的类指向的类。

        单类模板经 `_expand_graph_template_closure` 补全后，根类自然就是
        Disease / EXAM_PLAN / TREATMENT_PALN；以后新增三层模板
        （检验方案 → 检验项目 → 检验细项）时，检验方案会自动成为根，不用
        回来改代码。关系成环（A→B、B→A）时退化为"所有起点类"。
        """
        sources: set[str] = set()
        targets: set[str] = set()
        for rel in relation_templates or []:
            src = str(rel.get("sourceClassCode") or rel.get("source_class_code") or "").strip()
            tgt = str(rel.get("targetClassCode") or rel.get("target_class_code") or "").strip()
            if src:
                sources.add(src)
            if tgt:
                targets.add(tgt)
        return (sources - targets) or sources

    def _graph_root_classes_from_store(self, conn: Any) -> set[str]:
        """库里全部图谱模板的根类并集（人工改/删后重算状态时用）。

        逐模板推导再取并集：同一个类（如 EXAM_PLAN）在"检查方案"模板里是
        根、在"疾病"模板里是别的关系的终点，并集后两种模板都能正确结算。
        """
        roots: set[str] = set()
        for row in conn.execute(
            "SELECT payload_json FROM knowledge_templates WHERE template_type = 'graph'"
        ).fetchall():
            payload = self.db.json_loads(row["payload_json"], {}) or {}
            if not isinstance(payload, dict):
                continue
            roots |= self._graph_root_classes(
                payload.get("relation_templates") or payload.get("relationTemplates") or []
            )
        return roots

    # 历史模板没有 required 字段；下列属性属于“可选限制”，抽取几乎不产出
    #（实测 Check 41/41、LabCheck 25/25、Operation 4/4 全空），迁移时标
    # required=False，不再计入内容分母。
    GRAPH_OPTIONAL_PROP_CODES = {
        "sexLimit", "ageLimitH", "ageLimitL", "examPlanCode", "examPlanDesc",
    }

    def _dict_codable_label(self, label: str) -> bool:
        """该节点类别有没有字典绑定（决定缺码算缺陷还是常态）。

        ``dict_bindings`` 表是唯一权威口径：表里的类（疾病/症状/药品/检验/
        检查/治疗/手术…）应该有标准码；依据、别名、检查方案、治疗方案、
        影像表现这些类没有对应字典，缺码是设计如此。
        """
        code = str(label or "").strip()
        try:
            from app.services import dict_bindings

            return dict_bindings.binding_for(self.db, code) is not None
        except Exception:  # 表不可用时退回内置默认，不误标
            from app.services.dict_bindings import BUILTIN_CATEGORIES

            return code in BUILTIN_CATEGORIES

    def _graph_node_quality(
        self,
        label: str,
        props: dict[str, Any],
        expected_map: dict[str, list[str]],
        *,
        has_code: bool = False,
        has_evidence: bool = False,
        codable: bool = True,
        min_score: float = 0.6,
        reject_score: float = 0.3,
    ) -> tuple[float, list[str], dict[str, Any]]:
        """节点质量 = 抽取可信度，不含拓扑/边数。

        - 身份 25：名称 15 + 标准编码 10
        - 内容 15：模板必填属性填充率；类没有必填属性时 N/A
        - 证据 25：原文出处

        边数是入库后才产生的结果，不能回头给节点打分；“有没有挂上”
        由入图资格单独判断。总分只用于打标和排序。

        ``codable=False`` 用于本来就没有字典身份的类（依据 / 别名 /
        检查方案 / 治疗方案 / 影像表现）：这类节点缺码不是缺陷，
        标记 ``non_codable`` 而不是 ``no_code``，避免审核队列和覆盖率
        统计被永久污染。
        """
        flags: list[str] = []
        identity = 0.25 if has_code else 0.15
        if not has_code:
            flags.append("no_code" if codable else "non_codable")

        evidence = 0.25 if has_evidence else 0.0
        if not has_evidence:
            flags.append("no_evidence")

        expected = expected_map.get(label)
        content_ratio: float | None
        filled = 0
        if expected is None:
            # 类不在本次抽取模板内；状态层会直接拒绝，这里只保证分数可算。
            content_ratio = None
            flags.append("unknown_type")
        elif not expected:
            # 名称型类：模板只声明了 name/code，内容维度不适用。
            content_ratio = None
            flags.append("name_only_class")
        else:
            filled = sum(
                1 for code in expected if str((props or {}).get(code) or "").strip()
            )
            content_ratio = filled / len(expected)
            if filled == 0:
                flags.append("props_empty")
            elif content_ratio < 0.3:
                flags.append("low_fill")

        if content_ratio is None:
            score = (identity + evidence) / 0.50
            detail: dict[str, Any] = {
                "identity": round(identity, 3),
                "content": None,
                "evidence": round(evidence, 3),
                "content_expected": 0,
                "content_filled": 0,
            }
        else:
            score = (identity + content_ratio * 0.15 + evidence) / 0.65
            detail = {
                "identity": round(identity, 3),
                "content": round(content_ratio, 3),
                "evidence": round(evidence, 3),
                "content_expected": len(expected),
                "content_filled": filled,
            }

        score = round(min(1.0, score), 3)
        if score < reject_score:
            flags.append("weak_quality")
        elif score < min_score:
            flags.append("low_quality")

        detail["score"] = score
        detail["version"] = 2
        return score, flags, detail

    # ── 入图资格（status）──────────────────────────────────────────────
    # 状态只回答“能不能进知识图谱”，与质量分解耦：分数说“抽得可不可信”，
    # 状态说“挂没挂上”。根类由模板关系推导（`_graph_root_classes`），必须有
    # ≥1 条 active 出边；叶子经 active 关系连到根（允许跨叶子中转）即入图。
    # 孤立节点留在 pending（前端叫“未挂接”），等人工补一条关系。

    def _graph_attached_ids(
        self, conn, doc_id: str, roots: set[str] | None = None
    ) -> set[str]:
        """纯计算：该文档内已挂靠根类的节点 id 集合（不写库）。

        `roots` 缺省时取库里全部图谱模板的根类并集（人工编辑/删除后重算）；
        抽取落库时由调用方传入本次模板推导出的根类，保证"选哪个模板就按
        哪个模板的树来挂"。
        """
        node_rows = conn.execute(
            "SELECT id, label, name FROM kg_nodes WHERE doc_id = ? "
            "AND status IN ('active', 'pending')",
            (doc_id,),
        ).fetchall()
        if not node_rows:
            return set()
        ids = {row["id"] for row in node_rows}
        name_to_id: dict[str, str] = {}
        for row in node_rows:
            name_to_id.setdefault(str(row["name"] or ""), row["id"])
        edges: list[tuple[str, str]] = []
        for rel in conn.execute(
            "SELECT start_node_id, start_node_name, end_node_id, end_node_name "
            "FROM kg_relationships WHERE doc_id = ? AND status = 'active'",
            (doc_id,),
        ).fetchall():
            start = rel["start_node_id"] or name_to_id.get(str(rel["start_node_name"] or ""))
            end = rel["end_node_id"] or name_to_id.get(str(rel["end_node_name"] or ""))
            if start in ids and end in ids:
                edges.append((start, end))

        adjacency: dict[str, set[str]] = {}
        out_degree: dict[str, int] = {}
        for start, end in edges:
            adjacency.setdefault(start, set()).add(end)
            adjacency.setdefault(end, set()).add(start)
            out_degree[start] = out_degree.get(start, 0) + 1

        root_classes = (
            roots if roots is not None else self._graph_root_classes_from_store(conn)
        )
        backbone = {
            row["id"] for row in node_rows
            if str(row["label"] or "").strip() in root_classes
        }
        seeds = {nid for nid in backbone if out_degree.get(nid, 0) > 0}
        if not backbone:
            # 整篇没有根类节点（例如只抽检验依据的模板）：退化为“有边即有
            # 挂靠”，否则这类文档永远停在未挂接，知识进不了同步队列。
            seeds = set(out_degree)
        attached = set(seeds)
        queue = list(seeds)
        head = 0
        while head < len(queue):
            cur = queue[head]
            head += 1
            for nxt in adjacency.get(cur, ()):
                if nxt not in attached:
                    attached.add(nxt)
                    queue.append(nxt)
        return attached

    def _refresh_graph_attachment(self, doc_id: str, conn=None, keep_ids: set[str] | None = None) -> int:
        """按挂靠规则重算节点 status，返回状态变化数。

        **2026-11 决策：未挂接即删除。** 人工删掉一条关系后，失去唯一挂靠的节点
        不再退回 pending 等待（没有人会去补），而是连带删除 —— 否则"挂不上"的
        数据会永远留在库里，任何 CDSS 查询都到不了它。
        """
        if conn is None:
            with self.db.connect() as own:
                return self._refresh_graph_attachment(doc_id, own, keep_ids)
        attached = self._graph_attached_ids(conn, doc_id)
        rows = conn.execute(
            "SELECT id, status FROM kg_nodes WHERE doc_id = ? AND status IN ('active', 'pending')",
            (doc_id,),
        ).fetchall()
        changed = 0
        now = utc_now()
        demoted: list[str] = []
        for row in rows:
            if row["id"] in attached:
                if row["status"] != "active":
                    conn.execute(
                        "UPDATE kg_nodes SET status = 'active', updated_at = ? WHERE id = ?",
                        (now, row["id"]),
                    )
                    changed += 1
            elif row["id"] not in (keep_ids or set()):
                demoted.append(row["id"])
        if demoted:
            placeholders = ",".join("?" * len(demoted))
            conn.execute(
                f"DELETE FROM kg_relationships WHERE doc_id = ? AND "
                f"(start_node_id IN ({placeholders}) OR end_node_id IN ({placeholders}))",
                (doc_id, *demoted, *demoted),
            )
            conn.execute(
                f"DELETE FROM kg_nodes WHERE id IN ({placeholders})", tuple(demoted)
            )
            changed += len(demoted)
            logger.info(
                "attachment refresh: deleted %d detached node(s) for doc=%s",
                len(demoted), doc_id,
            )
        return changed

    def _knowledge_quality(
        self,
        spec: dict[str, Any],
        title: str,
        doc_title: str,
        props: dict[str, Any],
        content: dict[str, Any],
    ) -> tuple[float, list[str]]:
        """Score one knowledge item: average fill rate of template-declared
        properties and catalog sections, plus suspicion flags."""
        flags: list[str] = []
        properties = spec.get("properties") or []
        catalog = spec.get("catalog") or []
        prop_ids = [str(p.get("id") or "") for p in properties if p.get("id")]
        section_ids = [str(c.get("id") or "") for c in catalog if c.get("id")]
        rates: list[float] = []
        if prop_ids:
            rates.append(sum(1 for pid in prop_ids if str((props or {}).get(pid) or "").strip()) / len(prop_ids))
        if section_ids:
            rates.append(sum(1 for sid in section_ids if str((content or {}).get(sid) or "").strip()) / len(section_ids))
        score = round(sum(rates) / len(rates), 3) if rates else 1.0
        if score < 0.3:
            flags.append("low_fill")
        # A document-level record titled exactly like the source document is
        # usually a template without item_key falling back to whole-doc fill.
        item_key = str(spec.get("item_key") or "").strip()
        if not item_key and doc_title and str(title or "").strip() == str(doc_title).strip():
            flags.append("doc_level_fallback")
        for p in properties:
            if str(p.get("type") or "") != "select":
                continue
            if str(p.get("dictName") or "") == "YES_NOT_DICT":
                val = str((props or {}).get(str(p.get("id") or "")) or "").strip()
                if val and val not in ("是", "否"):
                    flags.append("select_out_of_dict")
                    break
        return score, flags

    def _build_evidence_aligner(self, doc_id: str) -> EvidenceAligner | None:
        """One aligner per document; None when grounding disabled or no chunks."""
        if not self.settings.llm_evidence_spans_enabled:
            return None
        try:
            chunks = self._retrieval_chunks(doc_id, "")
            if not chunks:
                return None
            return EvidenceAligner(
                chunks, threshold=float(self.settings.llm_evidence_span_threshold)
            )
        except Exception as exc:
            logger.warning("evidence span alignment skipped doc=%s: %s", doc_id, exc)
            return None

    def _build_evidence_spans(
        self,
        doc_id: str,
        props: dict[str, str],
        aligner: EvidenceAligner | None = None,
    ) -> dict[str, Any]:
        """Ground each extracted property value into a source chunk char span.

        Stored as content_json.evidence_spans[pid] = {chunk_index, page_no,
        section_title, start, end, quote, score, status}; values that cannot
        be aligned (paraphrased by the model) are simply omitted — grounding
        is additive metadata and must never fail persistence.
        """
        if not self.settings.llm_evidence_spans_enabled or not props:
            return {}
        if aligner is None:
            aligner = self._build_evidence_aligner(doc_id)
        if aligner is None:
            return {}
        spans: dict[str, Any] = {}
        for pid, value in props.items():
            match = aligner.locate(value)
            if match is None:
                continue
            spans[pid] = {
                "chunk_index": match.chunk_index,
                "page_no": match.page_no,
                "section_title": match.section_title,
                "start": match.start,
                "end": match.end,
                "quote": match.quote,
                "score": match.score,
                "status": match.status,
            }
        grounded = len(spans)
        total = len([p for p in props.values() if str(p or "").strip()])
        if total:
            logger.info(
                "evidence grounding doc=%s %d/%d properties aligned",
                doc_id, grounded, total,
            )
        return spans

    def _persist_knowledge(
        self, doc_id: str, title: str, knowledge_type: str, template_id: str,
        spec: dict[str, Any], parsed: dict[str, Any],
    ) -> tuple[str, list[dict[str, Any]], list[tuple[str, str, str]]]:
        catalog = spec.get("catalog") or [{"id": "summary", "label": "summary"}]
        properties = spec.get("properties") or []
        section_ids = [str(item.get("id") or f"section_{i}") for i, item in enumerate(catalog)]
        section_labels = [str(item.get("label") or sid) for sid, item in zip(section_ids, catalog)]
        prop_ids = [str(p.get("id") or f"prop_{i}") for i, p in enumerate(properties)]
        prop_labels = [str(p.get("label") or pid) for pid, p in zip(prop_ids, properties)]

        clean_props = parsed.get("properties") or {}
        clean_content = parsed.get("content") or {}

        knowledge_id = f"knowledge_{uuid.uuid4().hex[:12]}"
        sections = []
        for i, sid in enumerate(section_ids):
            section_text = clean_content.get(sid, "")
            if section_text:
                sections.append({
                    "id": f"section_{uuid.uuid4().hex[:12]}",
                    "knowledge_id": knowledge_id,
                    "section_id": sid,
                    "label": section_labels[i],
                    "content": section_text[: self.settings.chunk_size],
                    "sort_no": i,
                })

        now = utc_now()
        quality_score, quality_flags = self._knowledge_quality(
            spec, title, title, clean_props, clean_content
        )
        min_quality_score = float(self._get_config("llm_min_quality_score", 0.6))
        if min_quality_score > 0 and quality_score < min_quality_score:
            logger.info(
                "knowledge item quality score below threshold doc_id=%s title=%s score=%.2f < %.2f, skipping persistence",
                doc_id, title, quality_score, min_quality_score,
            )
            return None, [], []

        with self.db.connect() as conn:
            conn.execute("DELETE FROM knowledge_items WHERE doc_id = ?", (doc_id,))
            content_json = {"properties": clean_props, "catalog": catalog, "content": clean_content}
            if parsed.get("document_meta"):
                content_json["document_meta"] = parsed["document_meta"]
            evidence_spans = self._build_evidence_spans(doc_id, clean_props)
            if evidence_spans:
                content_json["evidence_spans"] = evidence_spans
            conn.execute(
                "INSERT INTO knowledge_items(id, doc_id, title, knowledge_type, template_id, content_json, "
                "status, quality_score, quality_flags, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (knowledge_id, doc_id, title, knowledge_type, template_id,
                 self.db.json_dumps(content_json),
                 "pending", quality_score, self.db.json_dumps(quality_flags),
                 now, now),
            )
            for section in sections:
                conn.execute(
                    "INSERT INTO knowledge_sections(id, knowledge_id, section_id, label, content, sort_no, created_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (section["id"], knowledge_id, section["section_id"], section["label"],
                     section["content"], section["sort_no"], now),
                )
        prop_records = [
            (pid, prop_labels[i], clean_props[pid])
            for i, pid in enumerate(prop_ids)
            if pid in clean_props
        ]
        return knowledge_id, sections, prop_records

    def _persist_knowledge_multi(
        self, doc_id: str, title: str, knowledge_type: str, template_id: str,
        spec: dict[str, Any], parsed: dict[str, Any],
    ) -> tuple[list[str], list[dict[str, Any]], list[tuple[str, str, str]]]:
        """Persist one knowledge item per entity, merging incrementally.

        Existing items with the same (doc_id, item_key value) are updated in
        place; new entities are inserted. Re-extraction never deletes items
        that are still present in the document.
        """
        catalog = spec.get("catalog") or [{"id": "summary", "label": "summary"}]
        properties = spec.get("properties") or []
        section_ids = [str(item.get("id") or f"section_{i}") for i, item in enumerate(catalog)]
        section_labels = [str(item.get("label") or sid) for sid, item in zip(section_ids, catalog)]
        prop_ids = [str(p.get("id") or f"prop_{i}") for i, p in enumerate(properties)]
        prop_labels = [str(p.get("label") or pid) for pid, p in zip(prop_ids, properties)]
        item_key = str(spec.get("item_key") or "").strip()
        document_meta = parsed.get("document_meta") or {}
        items = parsed.get("items") or []

        now = utc_now()
        item_ids: list[str] = []
        sections_out: list[dict[str, Any]] = []
        prop_records: list[tuple[str, str, str]] = []

        min_quality_score = float(self._get_config("llm_min_quality_score", 0.6))
        span_aligner = self._build_evidence_aligner(doc_id)
        with self.db.connect() as conn:
            for item in items:
                clean_props = item.get("properties") or {}
                clean_content = item.get("content") or {}
                item_key_value = str(item.get("item_key_value") or "").strip()
                item_title = item_key_value or title
                quality_score, quality_flags = self._knowledge_quality(
                    spec, item_title, title, clean_props, clean_content
                )

                if min_quality_score > 0 and quality_score < min_quality_score:
                    logger.info(
                        "entity knowledge item quality score below threshold title=%s score=%.2f < %.2f, skipping persistence",
                        item_title, quality_score, min_quality_score,
                    )
                    continue

                content_json: dict[str, Any] = {
                    "properties": clean_props,
                    "catalog": catalog,
                    "content": clean_content,
                }
                if item_key_value:
                    content_json["item_key"] = item_key_value
                if document_meta:
                    content_json["document_meta"] = document_meta
                item_spans = self._build_evidence_spans(doc_id, clean_props, span_aligner)
                if item_spans:
                    content_json["evidence_spans"] = item_spans

                existing = None
                if item_key_value:
                    existing = conn.execute(
                        "SELECT id FROM knowledge_items WHERE doc_id = ? "
                        "AND json_extract(content_json, '$.item_key') = ?",
                        (doc_id, item_key_value),
                    ).fetchone()
                if existing:
                    knowledge_id = existing["id"]
                    # Re-extracted content must be re-reviewed before it can be
                    # synced to the business DB again.
                    conn.execute(
                        "UPDATE knowledge_items SET title = ?, content_json = ?, status = 'pending', "
                        "quality_score = ?, quality_flags = ?, updated_at = ? "
                        "WHERE id = ?",
                        (item_title, self.db.json_dumps(content_json),
                         quality_score, self.db.json_dumps(quality_flags), now, knowledge_id),
                    )
                    conn.execute(
                        "DELETE FROM knowledge_sections WHERE knowledge_id = ?", (knowledge_id,)
                    )
                else:
                    knowledge_id = f"knowledge_{uuid.uuid4().hex[:12]}"
                    conn.execute(
                        "INSERT INTO knowledge_items(id, doc_id, title, knowledge_type, template_id, content_json, "
                        "status, quality_score, quality_flags, created_at, updated_at) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                        (knowledge_id, doc_id, item_title, knowledge_type,
                         template_id, self.db.json_dumps(content_json),
                         "pending", quality_score, self.db.json_dumps(quality_flags), now, now),
                    )

                for i, sid in enumerate(section_ids):
                    section_text = clean_content.get(sid, "")
                    if not section_text:
                        continue
                    section_id = f"section_{uuid.uuid4().hex[:12]}"
                    conn.execute(
                        "INSERT INTO knowledge_sections(id, knowledge_id, section_id, label, content, sort_no, created_at) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?)",
                        (section_id, knowledge_id, sid, section_labels[i],
                         section_text[: self.settings.chunk_size], i, now),
                    )
                    sections_out.append({
                        "id": section_id, "knowledge_id": knowledge_id, "section_id": sid,
                        "label": section_labels[i], "content": section_text[: self.settings.chunk_size],
                        "sort_no": i,
                    })

                prop_records.extend([
                    (pid, prop_labels[i], clean_props[pid])
                    for i, pid in enumerate(prop_ids)
                    if pid in clean_props
                ])
                item_ids.append(knowledge_id)

        return item_ids, sections_out, prop_records

    async def _llm_extract_graph(
        self, doc_id: str, text: str, payload: dict[str, Any], model: str,
        progress: Callable[..., None] | None = None,
    ) -> dict[str, Any]:
        """Retrieval-first graph extraction with batching and relation pruning.

        Identifies candidate entities across node classes in parallel segments,
        filters candidates against evidence presence, and extracts entities in
        small batches (3-5 entities per LLM call) with pruned relation templates.
        """
        node_classes = payload.get("node_classes") or payload.get("nodeClasses") or []
        relation_templates = payload.get("relation_templates") or payload.get("relationTemplates") or []
        chunks = self._retrieval_chunks(doc_id, text)
        layout_info = self._detect_document_layout(chunks, text)
        doc_layout = layout_info.get("layout", "single_entity_focus")
        retriever = EvidenceRetriever(chunks)

        entities = await self._identify_graph_entities(text, node_classes, model, doc_layout=doc_layout)
        # Resume support: entities already persisted for this doc (pending or
        # reviewed) are skipped, so a retry only re-runs failed segments.
        existing = self._existing_graph_entities(doc_id)
        todo = [e for e in entities if (e["label"], e["name"]) not in existing]
        skipped_existing = len(entities) - len(todo)
        if skipped_existing:
            logger.info(
                "graph resume doc=%s skipped %d already-persisted entities",
                doc_id, skipped_existing,
            )
        entities = todo

        # Evidence-scored candidate selection: dedup + mention scoring replace
        # the old order-based head truncation, then the pre-gates drop
        # candidates with no evidence presence / insufficient coverage.
        entities = self._score_graph_candidates(entities, chunks)
        # 同义 surface form 归并（STEMI↔急性ST段抬高型心肌梗死 这类缩写/全称
        # 混用）：合并在批量抽取**之前**，重复节点与重复边从根上不会产生。
        entities = await self._merge_synonym_entities(doc_id, entities, model)
        # Evidence-coverage pre-gate: the entity's own evidence must back the
        # class's expected properties (mirrors the knowledge-side rule, which
        # counts fields whose evidence mentions the entity).
        #
        # 曾经的实现拿**属性中文名**去正文里找字面匹配（hits = 属性名出现在证据里的个数），
        # 那是词面巧合而不是证据强度：疾病类的属性名是「诊断依据 / ICD10诊断编码 /
        # 年龄低限制」，正文永远不会这么写 → 疾病候选覆盖率恒为 0 被误杀；而药品/并发症
        # 的属性名含泛化词「名称」，正文凡出现"名称"二字就算命中 → 无关节点反而放行。
        prop_names_map = self._class_expected_prop_names(node_classes)
        for entity in entities:
            label = str(entity.get("label", ""))
            expected_names = prop_names_map.get(label) or []
            if not expected_names:
                continue
            info = self._graph_entity_info.get(
                (label, re.sub(r"\s+", "", str(entity.get("name", ""))))
            )
            if not info or "coverage" in info:
                continue
            info["coverage"] = self._entity_evidence_coverage(
                retriever, label, str(entity.get("name", "")), expected_names
            )
        kept_entities = []
        for entity in entities:
            name = entity["name"]
            info = self._graph_entity_info.get(
                (str(entity.get("label", "")), re.sub(r"\s+", "", name)), entity
            )
            if int(info.get("mentions", 0)) <= 0 and not info.get("evidence"):
                logger.debug("graph candidate skipped (no evidence presence): %s", name)
                continue
            coverage = info.get("coverage")
            if coverage is not None and coverage < float(self._get_config("graph_min_evidence_coverage", 0.2)):
                logger.info(
                    "graph candidate skipped (evidence coverage %.2f below gate): %s",
                    coverage, name,
                )
                continue
            kept_entities.append(entity)
        if kept_entities:
            entities = kept_entities

        logger.info(
            "graph entity identification doc=%s classes=%s entities=%d",
            doc_id, len(node_classes), len(entities),
        )
        if progress:
            progress(f"graph entity identification completed ({len(entities)} items)", 20)

        total = len(entities)
        done = 0
        failed_entities = 0
        batch_size = max(1, int(self._get_config("llm_graph_batch_size", 4)))
        # Token-budget packing (LightRAG-style): fixed-N batches put 4
        # long-evidence entities into one prompt and blow the output budget
        # (finish=length → whole batch lost, measured 267/356 failures).
        # Pack by estimated evidence length instead: each entity's evidence
        # contributes ~retrieval chars; cap keeps prompts under budget while
        # still merging short entities up to batch_size.
        batch_char_budget = max(
            2000,
            int(self.settings.llm_retrieval_max_context_chars)  # per-call input budget
            // 2,  # evidence ≈ half the prompt; the rest is template+focus
        )
        batches: list[list[dict[str, str]]] = []
        current: list[dict[str, str]] = []
        current_chars = 0

        def entity_weight(e: dict[str, str]) -> int:
            # Rough proxy: name + label + query; real evidence is retrieved
            # per-entity inside the call, top_k=6 × ~700 chars ≈ name×N.
            # Using the query length keeps packing deterministic without
            # pre-retrieval cost.
            return 1600 + 60 * max(1, len(str(e.get("name", ""))))

        for entity in entities:
            w = entity_weight(entity)
            if current and (
                len(current) >= batch_size or current_chars + w > batch_char_budget
            ):
                batches.append(current)
                current, current_chars = [], 0
            current.append(entity)
            current_chars += w
        if current:
            batches.append(current)

        async def extract_batch(
            batch: list[dict[str, str]], depth: int = 0
        ) -> dict[str, Any] | None:
            """One batch; on failure halve and retry each half (LightRAG-style).

            A 4-entity batch failing wholesale wastes 4 entities' worth of
            latency; halving localises the failure to the offending entity
            (truncation-prone long evidence) and rescues the rest. Single
            entities that still fail are genuinely bad and stay skipped.
            """
            nonlocal done, failed_entities
            try:
                result = await self._extract_graph_entities_batch(
                    retriever, payload, node_classes, relation_templates, batch, model
                )
            except Exception as exc:
                if len(batch) > 1 and depth < 2:
                    mid = len(batch) // 2
                    logger.warning(
                        "graph batch failed (%d entities), halving and retrying: %s",
                        len(batch), str(exc)[:120],
                    )
                    left = await extract_batch(batch[:mid], depth + 1)
                    right = await extract_batch(batch[mid:], depth + 1)
                    done += len(batch)
                    if progress:
                        percent = 20 + int(50 * done / max(1, total))
                        progress(f"graph entities {min(done, total)}/{total}", percent)
                    if left is None and right is None:
                        return None
                    merged: dict[str, Any] = {"nodes": [], "relationships": []}
                    for part in (left, right):
                        if part:
                            merged["nodes"].extend(part.get("nodes") or [])
                            merged["relationships"].extend(
                                part.get("relationships") or []
                            )
                    return merged
                names = ", ".join(e.get("name", "") for e in batch)
                logger.warning(
                    "graph entity batch extraction failed names=[%s]: %s",
                    names, exc,
                )
                result = None
                failed_entities += len(batch)
            done += len(batch)
            if progress:
                percent = 20 + int(50 * done / max(1, total))
                first_name = batch[0].get("name", "") if batch else ""
                progress(f"graph entities {min(done, total)}/{total}: {first_name}等", percent)
            return result

        results = await self._gather_bounded(
            [extract_batch(batch) for batch in batches],
            self._get_config("llm_extract_max_concurrency", 8),
        )
        results = [result for result in results if result is not None]
        # 之前用 len(entities) - len(results) 统计，把"批次数"当成"实体数"，
        # 2 实体/批时会误报成一半失败。这里按真正失败的实体数计。
        if failed_entities:
            logger.warning(
                "graph entity extraction skipped %d/%d entities (%d/%d batches failed)",
                failed_entities, total, len(batches) - len(results), len(batches),
            )
        if not results:
            raise RuntimeError("图谱实体抽取全部失败（不降级）")
        merged = self._merge_graph(results)
        # Phase 2 relation candidate pipeline: locally propose type-closured,
        # co-occurring pairs, then let the LLM only confirm/deny them. This
        # recovers relations the entity-batch pass misses and keeps endpoint
        # types valid by construction (no free-form endpoints).
        if bool(self._get_config("graph_relation_candidates_enabled", True)) and relation_templates:
            norm_chunk_texts = [
                re.sub(r"\s+", "", f"{c.get('section_title') or ''}{c.get('content') or ''}")
                for c in chunks
            ]

            def occurrence_backed(node: dict[str, Any]) -> bool:
                """名称在至少一个检索 chunk 里出现（零属性但证据支撑）。"""
                key = re.sub(r"\s+", "", str(node.get("name") or ""))
                return bool(key) and any(key in t for t in norm_chunk_texts)

            try:
                # Candidates only from nodes that will plausibly survive the
                # quality gate — relations anchored to junk nodes would dangle.
                # 属性为空但已识别成节点（label 合法、有证据出现）的端点保留：
                # 治疗方案类模板只有 name/examPlanCode/examPlanDesc 三个属性，
                # LLM 常只回名字不填属性——把这类节点挡在候选外会死锁
                # （属性空 -> 无关系候选 -> 拿不到关系分 -> 永远 pending），
                # 关系验证阶段（LLM confirm/deny）本身就是防垃圾的兜底。
                gate_nodes = [
                    n for n in merged["nodes"]
                    if any(
                        str(v or "").strip()
                        for v in (n.get("properties") or {}).values()
                    ) or occurrence_backed(n)
                ]
                candidates = self._generate_relation_candidates(
                    gate_nodes or merged["nodes"], relation_templates, chunks
                )
                existing_rels = {
                    (str(r.get("start", "")), str(r.get("type", "")), str(r.get("end", ""))): r
                    for r in merged["relationships"]
                }
                property_schemas = {relation_template_key(rt): relation_property_schema(rt) for rt in relation_templates}
                to_verify = []
                missing_properties = {}
                for candidate in candidates:
                    key = (candidate["start"], candidate["type"], candidate["end"])
                    existing = existing_rels.get(key)
                    fields = relation_fields_for_edge(
                        property_schemas, candidate["type"], candidate["src_label"], candidate["tgt_label"],
                    ) or {}
                    values = (existing or {}).get("properties")
                    values = values if isinstance(values, dict) else {}
                    missing = {code for code, schema in fields.items()
                               if not valid_relation_property(values.get(code), schema)}
                    if existing is None or missing:
                        to_verify.append(candidate)
                        missing_properties[key] = missing
                candidates = to_verify
                if candidates:
                    verified = await self._verify_relation_candidates(
                        candidates, relation_templates, model
                    )
                    for rel in verified:
                        key = (str(rel["start"]), str(rel["type"]), str(rel["end"]))
                        existing = existing_rels.get(key)
                        if existing is None:
                            existing_rels[key] = rel
                            merged["relationships"].append(rel)
                        elif rel.get("properties") and missing_properties.get(key):
                            values = existing.get("properties")
                            existing["properties"] = {
                                **(values if isinstance(values, dict) else {}),
                                **{code: value for code, value in rel["properties"].items()
                                   if code in missing_properties[key]},
                            }
                    logger.info(
                        "graph relation candidates doc=%s generated=%d verified=%d",
                        doc_id, len(candidates), len(verified),
                    )
            except Exception as exc:
                logger.warning("graph relation candidate step failed (non-fatal): %s", exc)
        # 依据归属兜底（2026-11）：依据节点多出现在"检查/检验"章节，与病名不同片，
        # 而同片共现才产候选 —— 于是依据节点抽得出来、边却产不出来（实测边召回
        # 只有节点召回的 1/2）。这里改用**依据节点自己的原文引句**判归属：
        # 引句里只出现一个疾病名，就把该依据挂到那个疾病上。
        try:
            attributed = self._attribute_basis_nodes(merged, chunks)
            if attributed:
                logger.info("basis attribution doc=%s added %d relation(s)", doc_id, attributed)
        except Exception as exc:
            logger.warning("basis attribution skipped (non-fatal): %s", exc)
        # 孤立疾病定向补抽：批量抽取按 4 实体/批打包，疾病常和它的关系不在同一批，
        # 抽完一条边都没有。这类疾病在落库阶段会被"根未挂接"直接拒绝 —— 但拒绝
        # 之前先补抽一次。补不到的才拒（数据不将就），补到的就是白捡的。
        try:
            rescued = await self._rescue_orphan_diseases(
                merged, retriever, payload, node_classes, relation_templates, model
            )
            if rescued:
                logger.info("orphan disease rescue doc=%s recovered %d disease(s)", doc_id, rescued)
        except Exception as exc:
            logger.warning("orphan disease rescue skipped (non-fatal): %s", exc)
        # 识别证据快照进 parsed：外层抽取缓存命中后 _graph_entity_info 已被
        # 后续文档覆盖，mention 只能从这里恢复（键拼成字符串以进 JSON）。
        merged["_entity_info_cache"] = {
            f"{label}\u0000{name}": info
            for (label, name), info in self._graph_entity_info.items()
        }
        return merged

    # 依据类 → 依据边类型
    BASIS_EDGE_TYPES = {
        "LabBasis": "DISEASE_HAS_LAB_BASIS",
        "ExamBasis": "DISEASE_HAS_EXAM_BASIS",
    }

    # 依据名称的形态判据：检查所见 vs 检验指标。只在该名字已被模型判进
    # "检查/检验"家族（Basis/Check/LabCheck/Imageology）时用来纠偏，
    # 绝不改 Disease/Operation 等其它类，避免把"ST段抬高型心肌梗死"误判成依据。
    _EXAM_BASIS_NAME_RE = re.compile(
        r"(ST\s*[-－]?\s*T|ST\s*段|PR\s*段|T\s*波|Q\s*波|R\s*波|QRS|导联)", re.IGNORECASE
    )
    _LAB_BASIS_NAME_RE = re.compile(
        r"(肌钙蛋白|cTn|CK|肌酸激酶|肌红蛋白|肌酐|eGFR|LDL|低密度脂蛋白|HbA1c|糖化血红蛋白|"
        r"血糖|血压|血小板|ACT|SaO2|PaO2|心指数|楔压|LVEF|BNP|钠尿肽|D-二聚体)",
        re.IGNORECASE,
    )

    # 依据名称归并：**只合并纯书写变体**，不做语义合并。
    # 明确不合并（会丢临床鉴别信息）：ST段抬高 ↔ ST段抬高(弓背向上)、
    # 广泛ST段抬高 ↔ 弓背向上、ST段斜直型升高 ↔ 弓背向上。
    BASIS_NAME_ALIASES: dict[str, str] = {
        "急性期PR段压低": "PR段压低",
        "异常Q波": "病理性Q波",
        "Q波": "病理性Q波",
        "镜像性ST段压低": "ST段压低",
        "ST段弓背向下抬高": "ST段呈弓背向下型抬高",
        "抬高的ST段回落": "ST段回落",
        "T波改变": "T波倒置",
    }

    # 依据边 role：区分诊断依据 / 支持性依据 / 治疗监测指标。
    # 业务侧 recommendBasis 按 role 区分用法，演示批已有 DIAGNOSTIC/SUPPORT 两档。
    _BASIS_MONITOR_RE = re.compile(
        r"(回落|峰值提前|目标值|监测|eGFR|糖化血红蛋白|HbA1c|LVEF|射血分数|血糖|血压|"
        r"血小板|ACT|SaO2|PaO2|心指数|楔压|肌酐)",
        re.IGNORECASE,
    )
    _BASIS_DIAGNOSTIC_RE = re.compile(
        r"(ST\s*段.{0,6}抬高|病理性Q波|异常Q波|肌钙蛋白|cTn|CK-?MB|肌酸激酶同工酶|"
        r"肌红蛋白|R\s*波减低)",
        re.IGNORECASE,
    )

    # 实体名合法性：把阈值/单位写进名字的不是实体，是一条判断条件
    # （实测出现 LabBasis「血肌酐水平>265 μmol/L」「血钾≤5.0 mmol/L」）。
    _MEASUREMENT_NAME_RE = re.compile(
        r"[>≥<≤]\s*\d.*(mmol/L|μmol/L|umol/L|mg/dl|mg/dL|mmHg|ml·min|ml/min|g/L|%)"
        r"|(mmol/L|μmol/L|umol/L|mg/dl|mg/dL|ml·min|ml/min|g/L)\s*[>≥<≤]",
        re.IGNORECASE,
    )
    # 依据边成立性：句子在讲"干扰/鉴别/禁忌/排除"时，不能当诊断依据。
    # 实测：LBBB 与 RBBB 的原文都是"会让心梗诊断变困难"，却被抽成 DIAGNOSTIC 依据。
    _BASIS_NEGATION_RE = re.compile(
        r"(困难|难以|影响.{0,16}(诊断|判断|识别|改变)|鉴别|排除|禁忌|不推荐|不宜|慎用|"
        r"鉴别诊断|干扰|无法确定|不能确定)"
    )

    def _looks_like_measurement(self, name: str) -> bool:
        """节点名是否其实是"数值阈值"或"带方向符号"的记录，而不是术语。

        实测两种形态：
        - `血肌酐水平>265 μmol/L`（比较符+单位）
        - `PRA↓` / `PAC↑`（把升降方向写进名字 —— 方向属于边的 direction，不属于实体名）
        """
        text = str(name or "")
        if "↑" in text or "↓" in text:
            return True
        return bool(self._MEASUREMENT_NAME_RE.search(text))

    def _classify_basis_role(self, end_name: str) -> str:
        """按依据名判定 role：MONITOR > DIAGNOSTIC > SUPPORT。

        顺序有意义：「肌酸激酶同工酶**峰值提前**」是溶栓再通的监测指标，
        不能因为含"肌酸激酶"就算诊断依据，所以 MONITOR 先判。
        """
        name = str(end_name or "")
        if self._BASIS_MONITOR_RE.search(name):
            return "MONITOR"
        if self._BASIS_DIAGNOSTIC_RE.search(name):
            return "DIAGNOSTIC"
        return "SUPPORT"

    # "中文全称（英文全称，缩写）" 里提取缩写；只用于**已存在于本次抽取节点**的名称，
    # 所以正则抓到长句也不会误合并（长句永远不是节点名）。
    _ABBREV_DEF_RE = re.compile(r"([\u4e00-\u9fa5A-Za-z0-9\-]{2,40})[（(]([^）)]{2,90})[）)]")
    _ACRONYM_RE = re.compile(r"\b([A-Z][A-Z0-9\-]{1,9})\b")
    # 全称前面被正则"多吃"的必须是虚词/连接符（"是急性ST段抬高型心肌梗死"）；
    # 否则说明左边界吃掉了限定词（"段抬高型心肌梗死" ← "急性ST段抬高型心肌梗死"），
    # 后缀会误命中泛称（心肌梗死），把父类并进亚型。
    _ABBREV_FILLER = "是为即如和与或在对称又名及：:，,、（）()"
    _ASCII_ONLY_RE = re.compile(r"^[A-Za-z0-9\s\.\-]+$")

    def _merge_abbreviation_aliases(self, data: dict[str, Any], text: str) -> int:
        """按原文自带的「全称（缩写）」定义合并同义节点。

        实测问题：同一份指南里 `STEMI`、`急性ST段抬高型心肌梗死`、`心肌梗死`
        同时作为 Disease 存在，各挂一份 cTn / ST段抬高，同步到 Neo4j 就是
        三个 Disease 节点、三份重复依据。

        做法只用**文档自己的定义**（如"急性ST段抬高型心肌梗死（ST-segment
        elevation myocardial infarction，STEMI）"），不引入外部常识：
        上下位关系（心肌梗死 ⊃ 急性ST段抬高型心肌梗死）**不合并** —— 那是
        亚型与泛称的关系，合并会把亚型知识挂到泛称上，在 CDSS 里是医疗错误。
        """
        if not text:
            return 0
        nodes = data.get("nodes") or []
        label_of: dict[str, str] = {}
        for node in nodes:
            name = str(node.get("name") or "").strip()
            if name and name not in label_of:
                label_of[name] = str(node.get("label") or "")

        parent: dict[str, str] = {}

        def find(x: str) -> str:
            parent.setdefault(x, x)
            while parent[x] != x:
                parent[x] = parent[parent[x]]
                x = parent[x]
            return x

        def union(a: str, b: str) -> None:
            ra, rb = find(a), find(b)
            if ra != rb:
                parent[rb] = ra

        linked = 0
        # PDF 解析在汉字之间插空格（"急性 ST 段抬高型心肌梗死 （ STEMI ）"），
        # 带空格的正文会让字符类正则在中途断开，只截到 "段抬高型心肌梗死"，
        # 后缀匹配于是命中父类"心肌梗死"，把泛称并进了亚型。匹配前压掉空白。
        flat = re.sub(r"\s+", "", text)
        for match in self._ABBREV_DEF_RE.finditer(flat):
            cn = match.group(1).strip()
            inside = match.group(2)
            # 正则左边界是贪婪的，常把前几个字一起吃掉（"是急性ST段抬高型心肌梗死"）。
            # 用**后缀匹配**把真实节点名捞出来，取最长命中。
            candidates = [n for n in label_of if cn == n or cn.endswith(n)]
            if not candidates:
                continue
            term = max(candidates, key=len)
            prefix = cn[: len(cn) - len(term)]
            if prefix and prefix[-1] not in self._ABBREV_FILLER:
                # 被吃掉的部分不是虚词结尾：说明全称被截断（如"段抬高型心肌梗死"），
                # 命中的只是泛称，合并会把父类并进亚型 —— 放弃这一组。
                continue
            for acronym in self._ACRONYM_RE.findall(inside):
                if acronym in label_of and acronym != term and label_of[acronym] == label_of[term]:
                    union(term, acronym)
                    linked += 1
        if not linked:
            return 0

        groups: dict[str, list[str]] = {}
        for name in list(parent):
            groups.setdefault(find(name), []).append(name)
        renamed: dict[str, str] = {}
        for members in groups.values():
            if len(members) < 2:
                continue
            # 主名 = 中文名优先，其次最长；纯 ASCII 缩写永远让位
            # （旧实现只按长度 + Unicode 排序，'S'(83) < '心'，STEMI 反而胜出）。
            canonical = sorted(
                members,
                key=lambda m: (1 if self._ASCII_ONLY_RE.match(m) else 0, -len(m), m),
            )[0]
            for member in members:
                if member != canonical:
                    renamed[member] = canonical
        if not renamed:
            return 0

        for node in nodes:
            name = str(node.get("name") or "").strip()
            if name in renamed:
                node["name"] = renamed[name]
                props = node.get("properties")
                if isinstance(props, dict):
                    aliases = [str(a) for a in (props.get("aliases") or []) if str(a).strip()]
                    props["aliases"] = list(dict.fromkeys([*aliases, name]))
        for rel in data.get("relationships") or []:
            start = str(rel.get("start") or "").strip()
            end = str(rel.get("end") or "").strip()
            if start in renamed:
                rel["start"] = renamed[start]
            if end in renamed:
                rel["end"] = renamed[end]
        return len(renamed)

    # 同名折叠时的类别优先级（值越小越"本体"）
    # LabBasis/ExamBasis（0）高于项目类（Check/LabCheck）：同一名字同时被
    # 识别成 LabCheck+LabBasis 时（实测"肌钙蛋白"常态双标），项目标签吃掉
    # 依据标签会让依据边端点消失（endpoint_missing→purge）。依据是边属性
    # 载体，必须存活；项目语义由 LabCheck 自己的节点承载，不受影响。
    _FOLD_LABEL_RANK = {
        "LabBasis": 0, "ExamBasis": 0,
        "Disease": 0, "Complication": 1, "Symptom": 2, "Drug": 3,
        "Medication": 3, "Treatment": 4, "TreatmentItem": 4,
        "Check": 5, "ExamItem": 5, "LabCheck": 6, "LabItem": 6,
        "Operation": 7, "Procedure": 7, "Alias": 9, "VITAL_SIGNS": 8,
        "VitalSignItem": 8, "TREATMENT_PALN": 4, "TreatmentPlan": 4,
    }

    def _fold_same_name_nodes(self, parsed_nodes: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """同名节点折叠：同一实体被分片判成多类别时按类别优先级留一个。

        医学本体强的类别优先（Disease > Complication > Symptom > …），其余
        节点的非空属性并入幸存者；关系端点名不变，自然指向幸存者。
        归名前跑一次消除模型分片产生的重复；归名后再跑一次，收拾
        "AMI(Disease) 与 急性心肌梗死(Complication) 改名后同名"这种局面。
        """
        by_name: dict[str, list[dict[str, Any]]] = {}
        for node in parsed_nodes:
            name = str(node.get("name", "")).strip()
            if name:
                by_name.setdefault(name, []).append(node)
        if not any(len(group) > 1 for group in by_name.values()):
            return parsed_nodes

        folded: list[dict[str, Any]] = []
        merged = 0
        for name, group in by_name.items():
            group.sort(key=lambda n: self._FOLD_LABEL_RANK.get(str(n.get("label", "")), 9))
            survivor = group[0]
            for other in group[1:]:
                survivor_props = survivor.setdefault("properties", {})
                for key, value in (other.get("properties") or {}).items():
                    if str(value or "").strip() and not str(survivor_props.get(key) or "").strip():
                        survivor_props[key] = value
                merged += 1
            folded.append(survivor)
        kept = {id(n) for n in folded}
        if merged:
            logger.info("graph cross-label fold: %d duplicate node(s) merged into survivors", merged)
        return [n for n in parsed_nodes if id(n) in kept]

    def _canonicalize_dict_names(
        self,
        nodes: list[dict[str, Any]],
        dict_matches: dict[str, Any],
        entity_info: dict[tuple[str, str], dict[str, Any]],
        name_redirect: dict[str, str],
        name_label: dict[str, str],
    ) -> list[tuple[str, str]]:
        """把节点名收敛到字典标准名（surface form → standard term）。

        同义词/别名只解决"能不能挂上码"，节点名仍是原文写法（STEMI、
        替格瑞洛、溶栓治疗……），图谱展示和业务按名字查都对不上。这里在
        挂码之后、关系评分之前统一改名：

        - 只对「当前名 ≠ 字典标准名」的节点改名，原名写进 merged_aliases；
        - 同步 dict_matches / entity_info / name_label 的键，否则后续挂码、
          证据查找、关系方向判定会全部落空（它们都以 "label|name" 为键）；
        - 改名后如果与既有节点同名，交由调用方的同名折叠处理；
        - **不同码的上下位不动**（心肌梗死 I21.900x011 ≠ 急性心肌梗死
          I21.900），它们的标准名本来就不同，改名后自然保持独立。

        返回 [(旧名, 新名)]，调用方负责重定向关系端点。
        """
        taken: dict[str, str] = {}
        for node in nodes:
            name = str(node.get("name") or "").strip()
            if name:
                taken.setdefault(name, str(node.get("label") or ""))

        renamed: list[tuple[str, str]] = []
        for node in nodes:
            name = str(node.get("name") or "").strip()
            label = str(node.get("label") or "")
            if not name or name in name_redirect:
                continue
            match = dict_matches.get(f"{label}|{name}")
            if match is None or not getattr(match, "matched", False):
                continue
            # 只改「字典里有身份的类 + 精确同义命中」：
            # - 依据/别名这类标签没有字典类别，跨字典撞上的码（"ST段抬高" 命中
            #   急性非ST段抬高型心肌梗死）是语义错配，改名会直接变成医疗错误；
            # - tier2 子串命中的标准词只用来挂码，不足以证明"同一个实体"，
            #   改名风险大于收益（如 尿激酶原 → 重组人尿激酶原 是对的，
            #   但 ST段抬高 → NSTEMI 是错的，规则无法区分）。
            if not self._dict_codable_label(label):
                continue
            if not getattr(match, "exact", False):
                continue
            canonical = str(getattr(match, "standard_term", "") or "").strip()
            if not canonical or canonical == name:
                continue
            # 新名字已被**同标签**的另一个节点占用（不同码）：不抢名字，保留原名挂码。
            # 跨标签同名不拦——归名后统一走同名折叠（Disease 优先），
            # 否则 "AMI(Disease)" 会被一个 "急性心肌梗死(Complication)" 挡在门外。
            holder_label = taken.get(canonical)
            if holder_label is not None and holder_label == label:
                logger.info(
                    "dict canonical naming skipped: %r -> %r 已被同标签节点占用",
                    name, canonical,
                )
                continue

            node["name"] = canonical
            name_redirect[name] = canonical
            renamed.append((name, canonical))

            # 原名同时写进模板 aliases 字段：依据边专项闸会拿
            # properties.aliases 去比对原文引句，只记在 evidence_json 里
            # 会让"STEMI 的特征性心电图…"这类引句对不上病名，依据边被判
            # basis_evidence_mismatch 全部降级。
            node_props = node.get("properties")
            if isinstance(node_props, dict):
                aliases = [str(a) for a in (node_props.get("aliases") or []) if str(a).strip()]
                node_props["aliases"] = list(dict.fromkeys([*aliases, name]))

            # 键迁移：后续 pass1 用 "label|name" 找 match、用 (label,name) 找证据。
            dict_matches[f"{label}|{canonical}"] = match
            for key in ((label, name), (label, re.sub(r"\s+", "", name))):
                # 没有识别信息也要建条目：原名必须能落进 aliases 供审核追溯
                info = entity_info.pop(key, None) or {}
                existing = [str(x) for x in (info.get("merged_aliases") or [])]
                info["merged_aliases"] = list(dict.fromkeys([*existing, name]))
                entity_info[(label, canonical)] = info
                entity_info.setdefault((label, re.sub(r"\s+", "", canonical)), info)
            name_label[canonical] = label
            taken[canonical] = label

        return renamed

    @staticmethod
    def _resolve_name_redirect(name: str, name_redirect: dict[str, str]) -> str:
        """沿重定向链解析到最终名。

        同码归并（A→B）与字典归名（B→C）会叠成两级；只解析一跳会让关系
        端点停在中间名（STEMI），入库时端点查不到，整批依据边被判
        endpoint_missing —— 实测一次丢光 5 条检验/检查依据边。
        """
        current, seen = str(name or ""), set()
        while current in name_redirect and current not in seen:
            seen.add(current)
            current = str(name_redirect[current])
        return current

    def _reconcile_renamed_graph(self, doc_id: str, name_redirect: dict[str, str]) -> tuple[int, int]:
        """把本次归并/归名产生的旧名字就地同步到已落库的图谱行。

        重抽取是"按 (label, name) upsert"：节点一旦改名，新名字查不到旧行，
        就会插一条新节点、旧行留在库里 —— 同一疾病在图上变成两个。
        这里在落库前先处理：
        - 目标名还没有行：**原地改名**（保留 id，业务同步映射不断）；
        - 目标名已有行：旧行是重复，连同它的关系一起清掉。
        返回 (改名声数, 清理行数)。
        """
        if not name_redirect:
            return 0, 0

        def _final(target: str) -> str:
            return self._resolve_name_redirect(target, name_redirect)

        renamed = removed = 0
        now = utc_now()
        with self.db.connect() as conn:
            rows = list(conn.execute(
                "SELECT id, name FROM kg_nodes WHERE doc_id = ?", (doc_id,)))
            by_name = {str(r["name"] or ""): r["id"] for r in rows}
            for old, target in name_redirect.items():
                old_id = by_name.get(str(old))
                if not old_id:
                    continue
                new = _final(str(target))
                if not new or new == old:
                    continue
                holder = by_name.get(new)
                if holder is not None and holder != old_id:
                    conn.execute(
                        "DELETE FROM kg_relationships WHERE start_node_id = ? OR end_node_id = ?",
                        (old_id, old_id),
                    )
                    conn.execute("DELETE FROM kg_nodes WHERE id = ?", (old_id,))
                    by_name.pop(str(old), None)
                    removed += 1
                    continue
                conn.execute(
                    "UPDATE kg_nodes SET name = ?, updated_at = ? WHERE id = ?",
                    (new, now, old_id),
                )
                conn.execute(
                    "UPDATE kg_relationships SET start_node_name = ? WHERE start_node_id = ?",
                    (new, old_id),
                )
                conn.execute(
                    "UPDATE kg_relationships SET end_node_name = ? WHERE end_node_id = ?",
                    (new, old_id),
                )
                by_name.pop(str(old), None)
                by_name[new] = old_id
                renamed += 1
        return renamed, removed

    def _canonicalize_basis_names(self, data: dict[str, Any]) -> int:
        """把依据节点的书写变体收敛到同一名称（只做纯书写归并）。"""
        renamed: dict[str, str] = {}
        for node in data.get("nodes") or []:
            if str(node.get("label") or "") not in self.BASIS_EDGE_TYPES:
                continue
            name = str(node.get("name") or "").strip()
            canonical = self.BASIS_NAME_ALIASES.get(name)
            if canonical and canonical != name:
                node["name"] = canonical
                renamed[name] = canonical
        if not renamed:
            return 0
        for rel in data.get("relationships") or []:
            end = str(rel.get("end") or "").strip()
            if end in renamed:
                rel["end"] = renamed[end]
        return len(renamed)

    def _canonicalize_exam_basis_names(self, data: dict[str, Any], doc_id: str = "") -> int:
        """检查依据名 → 所见字典 canonical 名（受控抽取，2026-11）。

        与 ``_canonicalize_basis_names``（7 条硬编码书写别名）互补：这里
        按 ExamBasisDict（CSV 种子 + 人工新增，别名含全半角/长短写法）
        把写法归到 canonical。归一发生在同名折叠之前，多个写法直接并
        成一个节点，code（=canonical_code）天然唯一。

        锚不上的名字不动：由码域闸（basis_no_dict_code）落 pending 等
        人工，不在这里猜。
        """
        try:
            from app.services.exam_basis_dict import ExamBasisDict
        except Exception:
            return 0
        renamed: dict[str, str] = {}
        for node in data.get("nodes") or []:
            if str(node.get("label") or "") != "ExamBasis":
                continue
            name = str(node.get("name") or "").strip()
            if not name:
                continue
            canonical = ExamBasisDict.lookup(self.db, name)
            if canonical and canonical[1] != name:
                node["name"] = canonical[1]
                renamed[name] = canonical[1]
        if not renamed:
            return 0
        # 已落库的旧名字行就地处理（复用 _reconcile_renamed_graph 的原地改名/
        # 重复清理），避免重抽时"canonical 新行 + 旧写法旧行"并存。
        try:
            self._reconcile_renamed_graph(doc_id, renamed)
        except Exception as exc:
            logger.warning("exam basis rename reconcile failed (non-fatal): %s", exc)
        for rel in data.get("relationships") or []:
            for endpoint in ("start", "end"):
                target = str(rel.get(endpoint) or "").strip()
                if target in renamed:
                    rel[endpoint] = renamed[target]
        return len(renamed)

    def _normalize_basis_labels(self, data: dict[str, Any]) -> int:
        """按名称形态把依据节点归到 LabBasis / ExamBasis，并对齐关系类型。

        触发场景（实测）：`cTn` 同时被标成 LabCheck+LabBasis、`ST段抬高` 同时被
        标成 LabBasis+ExamBasis。`_persist_graph` 的跨类折叠只留一个标签，
        LabCheck 的类别优先级高于 Basis —— 依据标签被吃掉后，依据边变成
        `endpoint_missing` 直接拒掉，依据节点永久 pending。
        """
        nodes = data.get("nodes") or []
        family = {"LabBasis", "ExamBasis", "LabCheck", "Check", "Imageology"}
        relabeled: dict[str, str] = {}
        for node in nodes:
            label = str(node.get("label") or "").strip()
            name = str(node.get("name") or "").strip()
            if not name or label not in family:
                continue
            if "心肌梗死" in name:  # 疾病名里的 ST 段字样，不是所见
                continue
            if self._EXAM_BASIS_NAME_RE.search(name):
                target = "ExamBasis"
            elif self._LAB_BASIS_NAME_RE.search(name):
                target = "LabBasis"
            else:
                continue
            if label != target:
                relabeled[name] = target
                node["label"] = target
        if not relabeled:
            return 0
        for rel in data.get("relationships") or []:
            rel_type = str(rel.get("type") or "")
            if rel_type not in self.BASIS_EDGE_TYPES.values():
                continue
            target = relabeled.get(str(rel.get("end") or "").strip())
            if target:
                rel["type"] = self.BASIS_EDGE_TYPES[target]
        return len(relabeled)

    def _repoint_basis_start(self, data: dict[str, Any]) -> int:
        """依据边的起点不是 Disease 时，改挂到本文档的主疾病上。

        触发场景（实测）：指南写"临床评估**溶栓成功的指标**包括…抬高的 ST 段
        回落≥50%"，模型如实产出 `溶栓治疗 -[DISEASE_HAS_LAB_BASIS]-> ST段回落≥50%`。
        语义没错，但模板只允许 `Disease -> Basis`，于是方向判定失败被拒 ——
        7 条依据边连同 7 个依据节点一起消失。这类指标本质是**治疗监测指标**，
        改挂主疾病并标 role=MONITOR，业务侧按 role 区分诊断依据与监测指标。
        """
        nodes = data.get("nodes") or []
        relationships = data.get("relationships") or []
        label_of: dict[str, str] = {}
        for node in nodes:
            name = str(node.get("name") or "").strip()
            if name:
                label_of.setdefault(name, str(node.get("label") or ""))
        diseases = [n for n, l in label_of.items() if l == "Disease"]
        if not diseases:
            return 0
        # 主疾病 = 作为关系起点次数最多的 Disease；并列时取更长的名字（更具体）
        out_degree: dict[str, int] = {}
        for rel in relationships:
            start = str(rel.get("start") or "").strip()
            if label_of.get(start) == "Disease":
                out_degree[start] = out_degree.get(start, 0) + 1
        main_disease = max(
            diseases,
            key=lambda d: (out_degree.get(d, 0), len(d)),
        )
        repointed = 0
        for rel in relationships:
            rel_type = str(rel.get("type") or "")
            if rel_type not in self.BASIS_EDGE_TYPES.values():
                continue
            start = str(rel.get("start") or "").strip()
            if label_of.get(start) == "Disease":
                continue
            props = rel.get("properties")
            if not isinstance(props, dict):
                props = {}
            props.setdefault("role", "MONITOR")
            rel["properties"] = props
            rel["start"] = main_disease
            rel["repointed_from"] = start
            repointed += 1
        return repointed

    async def _rescue_orphan_diseases(
        self,
        merged: dict[str, Any],
        retriever: Any,
        payload: dict[str, Any],
        node_classes: list[dict[str, Any]],
        relation_templates: list[dict[str, Any]],
        model: str,
    ) -> int:
        """对"一条关系都没有"的疾病单独补抽一次，补到的就留下，补不到才拒。

        为什么需要：批量抽取按 4 个实体一批打包，疾病往往和它的症状/用药/检查
        不在同一批里；批内又没有对方实体，模型就不会产出边。落库阶段这类疾病会
        被判定"根未挂接"直接拒绝 —— 但那等于替模型的打包策略背锅。
        这里单独为它检索证据、单独要一次"该疾病与哪些实体有关"，能把一部分救回来。

        只保留**与该疾病真正相连**的关系；模型返回的无关节点一律丢弃，避免为了
        凑数把垃圾灌进图谱（不将就）。
        """
        cap = int(self._get_config("graph_orphan_rescue_max", 15))
        if cap <= 0:
            return 0
        nodes = merged.get("nodes") or []
        relationships = merged.get("relationships") or []
        connected: set[str] = set()
        for rel in relationships:
            connected.add(str(rel.get("start") or ""))
            connected.add(str(rel.get("end") or ""))
        orphans = [
            n for n in nodes
            if str(n.get("label") or "") == "Disease"
            and str(n.get("name") or "").strip()
            and str(n.get("name")) not in connected
        ][:cap]
        if not orphans:
            return 0

        async def rescue(node: dict[str, Any]) -> dict[str, Any] | None:
            try:
                return await self._extract_graph_entity(
                    retriever, payload, node_classes, relation_templates,
                    {"label": str(node.get("label") or "Disease"), "name": str(node.get("name") or "")},
                    model,
                )
            except Exception as exc:
                logger.warning("orphan rescue failed for %s: %s", node.get("name"), str(exc)[:120])
                return None

        results = await self._gather_bounded(
            [rescue(node) for node in orphans],
            self._get_config("llm_extract_max_concurrency", 8),
        )

        existing_nodes = {
            (str(n.get("label") or ""), str(n.get("name") or "")) for n in nodes
        }
        existing_rels = {
            (str(r.get("start") or ""), str(r.get("type") or ""), str(r.get("end") or ""))
            for r in relationships
        }
        recovered = 0
        for node, result in zip(orphans, results):
            if not isinstance(result, dict):
                continue
            name = str(node.get("name") or "")
            fresh_rels = [
                rel for rel in (result.get("relationships") or [])
                if name in (str(rel.get("start") or ""), str(rel.get("end") or ""))
            ]
            if not fresh_rels:
                continue  # 补不到就放弃，不拿无关关系凑数
            # 只并入与该疾病相连的关系，以及这些关系的端点节点
            endpoint_names = set()
            for rel in fresh_rels:
                endpoint_names.add(str(rel.get("start") or ""))
                endpoint_names.add(str(rel.get("end") or ""))
            for new_node in result.get("nodes") or []:
                key = (str(new_node.get("label") or ""), str(new_node.get("name") or ""))
                if key in existing_nodes or key[1] not in endpoint_names:
                    continue
                existing_nodes.add(key)
                nodes.append(new_node)
            accepted = 0
            for rel in fresh_rels:
                key = (str(rel.get("start") or ""), str(rel.get("type") or ""), str(rel.get("end") or ""))
                if key in existing_rels:
                    continue
                existing_rels.add(key)
                relationships.append(rel)
                accepted += 1
            if accepted:
                recovered += 1
        return recovered

    def _attribute_basis_nodes(
        self, merged: dict[str, Any], chunks: list[dict[str, Any]] | None = None
    ) -> int:
        """把没连上疾病的依据节点，按"引句 → 章节窗口"两级判据归属到疾病。

        为什么需要：候选生成器要求两端节点**同片共现**，而依据（ST 段抬高、
        肌钙蛋白…）通常写在"检查/检验"章节或**表格**里，疾病名出现在别处 ——
        实测节点召回 61%、边召回只有 33%，缺口全在这里。

        两级判据（从紧到松）：
        1. **引句归属**：依据节点自己的原文引句里只出现一个病名，且病名在依据名
           之前（防止"某病也可出现 X"这类鉴别句被误挂）。
        2. **章节窗口**：引句里没病名（表格碎片很常见）时，取该依据出现的切片，
           并**继承同章节前两片**的病名（表格片通常紧跟一句带病名的正文）。
           窗口内只命中一个病名才建边。

        只在**恰好命中一个疾病名**时建边，宁可少建也不串病。
        """
        nodes = merged.get("nodes") or []
        relationships = merged.get("relationships") or []
        diseases = [
            str(n.get("name") or "").strip()
            for n in nodes
            if str(n.get("label") or "") == "Disease" and str(n.get("name") or "").strip()
        ]
        if not diseases:
            return 0
        # 长名优先匹配，避免"心肌梗死"抢先吃掉"急性心肌梗死"
        diseases.sort(key=len, reverse=True)

        linked = {
            str(r.get("end", "")).strip()
            for r in relationships
            if str(r.get("type", "")) in self.BASIS_EDGE_TYPES.values()
        }
        existing = {
            (str(r.get("start", "")), str(r.get("type", "")), str(r.get("end", "")))
            for r in relationships
        }

        # 章节窗口：切片 i 的病名集合 = 自己出现的病名 ∪ 同章节前两片出现的病名。
        norm_disease = {d: re.sub(r"\s+", "", d) for d in diseases}
        chunk_texts: list[str] = []
        chunk_sections: list[str] = []
        for chunk in chunks or []:
            chunk_sections.append(str(chunk.get("section_title") or ""))
            chunk_texts.append(
                re.sub(
                    r"\s+", "",
                    f"{chunk.get('section_title') or ''}{chunk.get('content') or ''}",
                )
            )
        window: list[set[str]] = []
        for index, text in enumerate(chunk_texts):
            hits = {d for d, nd in norm_disease.items() if nd and nd in text}
            for back in range(max(0, index - 2), index):
                if chunk_sections[back] == chunk_sections[index]:
                    hits |= {d for d in window[back] if d not in hits}
            window.append(hits)

        added_ref = [0]

        def add_edge(disease: str, rel_type: str, name: str, quote: str, confidence: float, via: str) -> None:
            key = (disease, rel_type, name)
            if key in existing:
                return
            relationships.append({
                "start": disease,
                "type": rel_type,
                "end": name,
                "evidence": quote[:200],
                "confidence": confidence,
                "attributed_by": via,
            })
            existing.add(key)
            linked.add(name)
            added_ref[0] += 1

        for node in nodes:
            label = str(node.get("label") or "")
            rel_type = self.BASIS_EDGE_TYPES.get(label)
            if not rel_type:
                continue
            name = str(node.get("name") or "").strip()
            if not name or name in linked:
                continue
            props = node.get("properties") or {}
            quote = str(props.get("evidence_text") or "").strip()
            if not quote:
                info = self._graph_entity_info.get((label, name)) or {}
                quote = str(info.get("evidence") or "").strip()

            # 判据 1：引句归属
            if quote:
                hits = [d for d in diseases if d in quote]
                if len(hits) == 1:
                    disease = hits[0]
                    basis_pos = quote.find(name)
                    disease_pos = quote.find(disease)
                    if not (basis_pos >= 0 and disease_pos > basis_pos) and not (
                        basis_pos < 0 and disease_pos > 40
                    ):
                        add_edge(disease, rel_type, name, quote, 0.6, "basis_quote")
                        continue
                elif len(hits) > 1:
                    continue  # 归属不唯一，留给人工

            # 判据 2：章节窗口（表格碎片没有病名时）
            if not window:
                continue
            key = re.sub(r"\s+", "", name)
            if not key:
                continue
            candidates: set[str] = set()
            for index, text in enumerate(chunk_texts):
                if key in text:
                    candidates |= window[index]
            if len(candidates) == 1:
                disease = next(iter(candidates))
                anchor = quote or f"{disease} 相关章节中出现「{name}」"
                add_edge(disease, rel_type, name, anchor, 0.45, "section_context")
                continue

            # 判据 3（带码检验依据兜底）：LabBasis 锚上了 K_LAB_SUBITEM_DICT
            # 标准码（如 肌钙蛋白=S100423）却仍无边——检验指标多出现在
            # "监测/目标值"语境（窗口命中的是泛称或并发症），但**该指标
            # 在诊断语境确实是主疾病的判据**（cTn 对 STEMI 是定义级依据）。
            # 主疾病（出度最多的 Disease）在此文档语境下就是知识载体：
            # 挂上并标 role 待定档，逐字闸仍会把引句对不上的拦成 pending，
            # 不会带病发布。
            if label == "LabBasis":
                try:
                    from app.services.dict_matcher import DictMatcher

                    matcher = DictMatcher(self.db)
                    dm = matcher.match_nodes(
                        [{"id": name, "label": "LabBasis", "name": name}], ""
                    ).get(name)
                    if dm is not None and getattr(dm, "matched", False) and dm.term_code:
                        main = self._main_disease_name(nodes, relationships)
                        if main:
                            anchor = quote or f"{main} 文档中出现指标「{name}」"
                            add_edge(main, rel_type, name, anchor, 0.4, "coded_lab_fallback")
                except Exception as exc:
                    logger.warning("coded lab basis fallback failed: %s", exc)
        return added_ref[0]

    @staticmethod
    def _main_disease_name(
        nodes: list[dict[str, Any]], relationships: list[dict[str, Any]]
    ) -> str:
        """主疾病 = 作为关系起点次数最多的 Disease（并列取名字更长者）。"""
        label_of = {
            str(n.get("name") or "").strip(): str(n.get("label") or "")
            for n in nodes
            if str(n.get("name") or "").strip()
        }
        out_degree: dict[str, int] = {}
        for rel in relationships:
            start = str(rel.get("start") or "").strip()
            if label_of.get(start) == "Disease":
                out_degree[start] = out_degree.get(start, 0) + 1
        diseases = [n for n, lab in label_of.items() if lab == "Disease"]
        if not diseases:
            return ""
        return max(diseases, key=lambda d: (out_degree.get(d, 0), len(d)))

    def _existing_graph_entities(self, doc_id: str) -> set[tuple[str, str]]:
        """(label, name) pairs already persisted as 'active' for this doc.

        Only active nodes are skipped on retry: pending/rejected rows are
        re-extracted so improved gates or templates can upgrade them.
        """
        with self.db.connect() as conn:
            rows = conn.execute(
                "SELECT label, name FROM kg_nodes WHERE doc_id = ? "
                "AND status = 'active'",
                (doc_id,),
            ).fetchall()
        return {(str(r["label"]), str(r["name"])) for r in rows}

    async def _identify_graph_entities(
        self,
        text: str,
        node_classes: list[dict[str, Any]],
        model: str,
        doc_layout: str = "single_entity_focus",
    ) -> list[dict[str, str]]:
        """List distinct entity names per node class across segments in parallel.

        Extracts all node classes in a single batched prompt per segment
        using the light model when available, reducing LLM calls by
        len(node_classes)x.
        """
        segments = [
            segment
            for segment in self._split_by_sections(
                text, limit=self.settings.llm_graph_identify_segment_chars
            )
            if segment and segment.strip()
        ]
        if not segments:
            segments = [text] if text and text.strip() else []

        identify_model = self.llm.light_model() or model
        mode = str(self._get_config("llm_entity_identify_mode", "auto")).strip().lower()
        effective_mode = doc_layout if mode == "auto" else mode
        # Per-section candidate cap: a cost fuse applied before scoring, so one
        # runaway segment cannot blow up the batched extraction calls. The old
        # global head-truncation on llm_graph_max_entities is gone — candidate
        # selection is now evidence-scored in _score_graph_candidates.
        section_limit = int(self._get_config("graph_section_candidate_limit", 40))

        declared_codes = set()
        for nc in node_classes:
            code = str(nc.get("classCode") or nc.get("code") or nc.get("label") or "").strip()
            if code:
                declared_codes.add(code)
                cn = str(nc.get("className") or nc.get("name") or "").strip()
                if cn:
                    declared_codes.add(cn)

        # Many-class merged templates (46 classes) blow the identification
        # output budget if every segment asks for all classes at once. Above
        # the threshold we run a tiny class-presence call first and scope the
        # structured identification to the classes actually present.
        scope_threshold = int(self._get_config("graph_identify_scope_threshold", 8))
        many_classes = len(node_classes) > scope_threshold

        async def scope_segment_classes(segment: str) -> list[dict[str, Any]]:
            system, prompt = self.prompt_service.build_graph_class_presence_prompt(
                node_classes, segment,
            )
            try:
                async with self._llm_gate:
                    try:
                        presence_text = await self.llm._chat(
                            prompt, system=system, model=identify_model, temperature=0.0,
                            max_tokens=512, json_mode=True,
                        )
                    except LLMTransientError:
                        self._llm_gate.on_failure()
                        raise
                presence = SchemaValidator.parse_llm_json(presence_text)
            except Exception as exc:
                logger.warning(
                    "graph class presence slice failed len=%s: %s (falling back to all classes)",
                    len(segment), exc,
                )
                return node_classes
            items: list[Any] = []
            if isinstance(presence, dict):
                items = presence.get("items") or presence.get("classes") or presence.get("labels") or []
            elif isinstance(presence, list):
                items = presence
            codes: set[str] = set()
            for item in items:
                raw = str(item.get("name") or item.get("label") or item.get("value") or item) if isinstance(item, dict) else str(item)
                raw = raw.strip()
                if raw:
                    codes.add(raw)
                    codes.add(GRAPH_LABEL_ALIASES.get(raw, raw))
            if not codes:
                return []
            scoped = [
                nc for nc in node_classes
                if str(nc.get("classCode") or nc.get("code") or "").strip() in codes
                or str(nc.get("className") or nc.get("name") or "").strip() in codes
            ]
            return scoped

        async def identify_segment(segment: str) -> list[dict[str, str]]:
            scoped_classes = node_classes
            if many_classes:
                scoped_classes = await scope_segment_classes(segment)
                if not scoped_classes:
                    logger.debug("graph identify segment has no matching classes, skipped")
                    return []
            system, prompt = self.prompt_service.build_graph_multi_class_identify_prompt(
                node_classes=scoped_classes,
                segment=segment,
                mode=effective_mode,
            )
            max_tokens = int(self._get_config("llm_graph_identify_max_tokens", 6144))
            try:
                async with self._llm_gate:
                    try:
                        result_text = await self.llm._chat(
                            prompt, system=system, model=identify_model, temperature=0.0,
                            max_tokens=max_tokens,
                            json_mode=True,
                            allow_partial=True,
                        )
                    except LLMTransientError:
                        self._llm_gate.on_failure()
                        raise
                try:
                    data = SchemaValidator.parse_llm_json(result_text)
                except ValueError:
                    # Truncated output: salvage the complete item objects we got.
                    data = self._salvage_truncated_identify_json(result_text)
                    if data is None:
                        raise
                    logger.info("graph identify slice salvaged from truncated output")
            except Exception as exc:
                logger.warning(
                    "graph entity identification slice failed len=%s: %s",
                    len(segment), exc,
                )
                return []

            def make_candidate(name: str, label: str, evidence: str = "", section: str = "") -> dict[str, str] | None:
                """Validate one candidate: the label must resolve to a class
                declared by the template (or a known alias). Unlabelled names
                only survive when the template has exactly one class — the old
                'dump everything into the first class' fallback is gone."""
                name = name.strip()
                if not name:
                    return None
                label = label.strip()
                if not label:
                    if len(node_classes) == 1:
                        label = str(node_classes[0].get("classCode") or node_classes[0].get("code") or "NODE")
                    else:
                        logger.debug("graph candidate dropped (no label): %s", name)
                        return None
                canonical = GRAPH_LABEL_ALIASES.get(label, label)
                if declared_codes and canonical not in declared_codes and label not in declared_codes:
                    logger.warning("graph candidate dropped (label %r not in template): %s", label, name)
                    return None
                return {
                    "label": canonical if canonical in declared_codes else label,
                    "name": name,
                    "evidence": str(evidence or "").strip()[:200],
                    "section": str(section or "").strip()[:100],
                }

            candidates: list[dict[str, str]] = []
            if isinstance(data, dict):
                items = data.get("items") or data.get("entities") or data.get("names")
                if isinstance(items, list):
                    for item in items:
                        if isinstance(item, dict):
                            cand = make_candidate(
                                str(item.get("name") or item.get("value") or ""),
                                str(item.get("label") or item.get("type") or ""),
                                str(item.get("evidence") or item.get("quote") or ""),
                                str(item.get("section") or item.get("chapter") or ""),
                            )
                        else:
                            cand = make_candidate(str(item), "")
                        if cand:
                            candidates.append(cand)
                else:
                    # Legacy shape: {classCode: [names]} — kept for back-compat.
                    for class_code, candidate_list in data.items():
                        if not isinstance(candidate_list, list):
                            continue
                        for item in candidate_list:
                            n = str(item.get("name") or item.get("value") or "") if isinstance(item, dict) else str(item)
                            cand = make_candidate(n, str(class_code))
                            if cand:
                                candidates.append(cand)
            if section_limit > 0 and len(candidates) > section_limit:
                logger.info(
                    "graph identify section cap: %d -> %d candidates", len(candidates), section_limit,
                )
                candidates = candidates[:section_limit]
            return candidates

        # 识别遍数 > 1 时重复跑并取并集：实测同一文档两次独立抽取，实体召回
        # 差异明显（心指数/SaO2/PaO2 时有时无）。识别只占整条链路约 1/10 的调用，
        # 加倍换召回稳定性是划算的。
        passes = max(1, int(self._get_config("graph_identify_passes", 1)))
        results: list[Any] = []
        for pass_index in range(passes):
            part = await self._gather_bounded(
                [identify_segment(segment) for segment in segments],
                self._get_config("llm_extract_max_concurrency", 8),
            )
            results.extend(part)
            if pass_index + 1 < passes:
                logger.info(
                    "graph identify pass %d/%d done, rerunning for recall union",
                    pass_index + 1, passes,
                )

        # Global dedup by (label, name); first evidence/section wins.
        merged: dict[tuple[str, str], dict[str, str]] = {}
        for res in results:
            if not isinstance(res, list):
                continue
            for cand in res:
                key = (str(cand.get("label", "")), str(cand.get("name", "")))
                if key not in merged:
                    merged[key] = cand

        entities: list[dict[str, str]] = list(merged.values())

        if not entities:
            raise RuntimeError("LLM 图谱实体识别结果为空（不降级，请检查文档与提示词）")
        return entities

    _graph_entity_info: dict[tuple[str, str], dict[str, Any]] = {}

    @staticmethod
    def _salvage_truncated_identify_json(text: str) -> dict[str, Any] | None:
        """Recover the complete item objects from a truncated identify response.

        Entity-dense segments can still hit the output budget even with
        two-pass scoping; the prefix up to the last complete object is usually
        valid data worth keeping instead of losing the whole slice.
        """
        stripped = (text or "").strip()
        for i in range(len(stripped) - 1, -1, -1):
            if stripped[i] != "}":
                continue
            prefix = stripped[: i + 1]
            for suffix in ("", "]}", "]}}", "}"):
                try:
                    data = json.loads(prefix + suffix)
                except ValueError:
                    continue
                if isinstance(data, dict) and (
                    data.get("items") or data.get("entities") or data.get("names") or data
                ):
                    return data
        return None

    @staticmethod
    def _class_expected_prop_names(
        node_classes: list[dict[str, Any]],
    ) -> dict[str, list[str]]:
        """label -> extractable property display names declared by the template
        (used for the local evidence-coverage pre-gate)."""
        expected: dict[str, list[str]] = {}
        for nc in node_classes or []:
            label = str(nc.get("classCode") or nc.get("code") or nc.get("label") or "")
            if not label:
                continue
            names: list[str] = []
            for p in nc.get("properties") or []:
                pn = str(p.get("name") or p.get("label") or "").strip()
                if pn and len(pn) >= 2 and pn not in names:
                    names.append(pn)
            expected[label] = names
        return expected

    async def _merge_synonym_entities(
        self, doc_id: str, entities: list[dict[str, str]], model: str,
    ) -> list[dict[str, str]]:
        """同义 surface form 归并（识别后、批量抽取前，每文档一次 LLM 调用）。

        指南里同一实体缩写/全称混用（STEMI 134 次 vs 急性ST段抬高型心肌梗死
        4 次），识别按原文抽会各自成节点、知识重复挂。这里按类型分组让
        模型判定"严格同义"组合并到主名称（词频最高者）；上下位/包含关系
        （心肌梗死⊃急性心肌梗死⊃STEMI）不合并——亚型知识挂到泛称上在
        CDSS 层面是医疗错误。被合并的别名记录进 entity['merged_aliases']，
        落库时写入 evidence_json.aliases 供审核页展示与追溯。
        """
        if not bool(self._get_config("graph_auto_merge_enabled", True)):
            return entities
        groups: dict[str, dict[str, dict[str, str]]] = {}
        for e in entities:
            label = str(e.get("label", "")).strip()
            name = str(e.get("name", "")).strip()
            if label and name:
                groups.setdefault(label, {}).setdefault(name, e)
        prompt_groups = [
            (label, list(named.values()))
            for label, named in groups.items()
            if len(named) >= 2
        ]
        if not prompt_groups:
            return entities

        allowed: dict[tuple[str, str], dict[str, str]] = {
            (label, str(it.get("name", ""))): it
            for label, items in prompt_groups
            for it in items
        }
        system, prompt = self.prompt_service.build_entity_merge_prompt(prompt_groups)
        try:
            result_text = await self.llm._chat(
                prompt, system=system,
                model=self.llm.light_model() or model,
                temperature=0.0, max_tokens=2048, json_mode=True,
            )
            data = SchemaValidator.parse_llm_json(result_text)
        except Exception as exc:
            logger.warning("graph synonym merge skipped (non-fatal): %s", exc)
            return entities

        removed: set[int] = set()
        merged_groups = 0
        for g in (data.get("groups") or []) if isinstance(data, dict) else []:
            if not isinstance(g, dict):
                continue
            label = str(g.get("label", "")).strip()
            canonical_name = str(g.get("canonical", "")).strip()
            aliases = [str(a).strip() for a in (g.get("aliases") or []) if str(a).strip()]
            canonical = allowed.get((label, canonical_name))
            alias_ents = [allowed[(label, a)] for a in aliases if (label, a) in allowed]
            if not canonical or not aliases or len(alias_ents) != len(aliases):
                continue  # 主名称或别名不在本组候选里：模型幻觉，丢弃
            if any(ae is canonical for ae in alias_ents):
                continue
            # 模型把缩写选成主名时纠正：组里有中文全称就让中文名当主名。
            # 字典归名只覆盖"字典里有标准词"的实体（STEMI→急性ST段抬高型
            # 心肌梗死），没有字典条目的概念（AD↔主动脉夹层）只能靠这条
            # 保住可读的中文名，否则图里永远显示缩写。
            if self._ASCII_ONLY_RE.match(canonical_name):
                cjk_aliases = [
                    ae for ae in alias_ents
                    if not self._ASCII_ONLY_RE.match(str(ae.get("name") or ""))
                ]
                if cjk_aliases:
                    promoted = max(cjk_aliases, key=lambda e: len(str(e.get("name") or "")))
                    alias_ents = [canonical, *[ae for ae in alias_ents if ae is not promoted]]
                    canonical = promoted
                    canonical_name = str(promoted.get("name") or "")
            merged_aliases = [str(x) for x in (canonical.get("merged_aliases") or [])]
            for ae in alias_ents:
                merged_aliases.append(ae["name"])
                merged_aliases.extend(str(x) for x in (ae.get("merged_aliases") or []))
                removed.add(id(ae))
                # 主名称无证据时借用别名证据，覆盖率预门要检查原文出现
                if not str(canonical.get("evidence") or "").strip() and ae.get("evidence"):
                    canonical["evidence"] = ae["evidence"]
                    canonical["section"] = ae.get("section", "")
            canonical["merged_aliases"] = merged_aliases
            info = self._graph_entity_info.get(
                (label, re.sub(r"\s+", "", canonical_name))
            )
            if info is not None:
                info["merged_aliases"] = merged_aliases
            merged_groups += 1
        if merged_groups:
            logger.info(
                "graph synonym merge doc=%s merged=%d groups, removed %d aliases",
                doc_id, merged_groups, len(removed),
            )
        return [e for e in entities if id(e) not in removed]

    def _score_graph_candidates(
        self,
        entities: list[dict[str, str]],
        chunks: list[dict[str, Any]],
    ) -> list[dict[str, str]]:
        """Dedup and evidence-score identified candidates.

        Replaces the old `entities[:max_entities]` head-truncation: selection
        is now driven by how strongly the corpus supports each candidate
        (mention count, section spread, identification evidence). The global
        graph_candidate_budget (0 = unlimited) is applied after sorting.
        """
        texts = [
            re.sub(r"\s+", "", f"{c.get('section_title') or ''}{c.get('content') or ''}")
            for c in chunks
        ]
        sections = [str(c.get("section_title") or "") for c in chunks]

        merged: dict[tuple[str, str], dict[str, Any]] = {}
        for cand in entities:
            label = str(cand.get("label", "")).strip()
            name = str(cand.get("name", "")).strip()
            if not name:
                continue
            key = (label, re.sub(r"\s+", "", name))
            if key not in merged:
                merged[key] = {"label": label, "name": name,
                               "evidence": str(cand.get("evidence") or ""),
                               "section": str(cand.get("section") or "")}

        for key, cand in merged.items():
            name_key = key[1]
            hit_sections = {
                sections[i] for i, t in enumerate(texts) if name_key and name_key in t
            }
            cand["mentions"] = sum(1 for t in texts if name_key and name_key in t)
            cand["section_count"] = len({s for s in hit_sections if s})
            coverage = cand.pop("_coverage", None)
            if coverage is not None:
                cand["coverage"] = coverage
            mentions = int(cand["mentions"])
            secs = int(cand["section_count"])
            cand["candidate_score"] = round(min(1.0,
                0.30 * (min(mentions, 5) / 5)
                + 0.20 * (min(secs, 3) / 3)
                + (0.50 if cand["evidence"] else 0.0)), 3)

        scored = sorted(
            merged.values(),
            key=lambda c: (c["candidate_score"], c["mentions"], len(c["name"])),
            reverse=True,
        )
        budget = int(self._get_config("graph_candidate_budget", 0))
        if budget > 0 and len(scored) > budget:
            logger.info("graph candidate budget applied: %d -> %d", len(scored), budget)
            scored = scored[:budget]
        self._graph_entity_info = {
            (c["label"], re.sub(r"\s+", "", c["name"])): c for c in scored
        }
        # 识别证据随 parsed 一起外层缓存：抽取缓存命中时 _llm_extract_graph
        # 被跳过、类级 _graph_entity_info 已被后续文档覆盖，mention 会静默
        # 丢失（线上现象：重抽节点 evidence_json 只剩 dict 条目）。
        return scored

    def _entity_evidence_coverage(
        self,
        retriever: EvidenceRetriever,
        label: str,
        name: str,
        expected_prop_names: list[str],
        max_props: int = 8,
    ) -> float:
        """实例级证据覆盖率:该实体在"按属性检索到的证据"里被提到的属性占比。

        与知识链路 `_extract_entity` 的前置门禁同一判定口径 —— 比的是**实体名是否出现在
        该属性的证据里**,而不是"属性名是否出现在正文里"(那是词面巧合,会把疾病类全滤掉)。
        命中数一旦够不到阈值就提前退出,避免为注定被丢弃的候选跑完全部检索。
        """
        if not expected_prop_names:
            return 1.0
        props = expected_prop_names[:max_props]
        name_key = re.sub(r"\s+", "", name)
        if not name_key:
            return 0.0
        threshold = float(self._get_config("graph_min_evidence_coverage", 0.2)) * len(props)
        kept = 0
        for index, prop_name in enumerate(props):
            query = FieldQuery(
                f"{label}:{name}:{prop_name}", prop_name, "property", f"{name} {prop_name}"
            )
            for chunk in retriever.retrieve(query, top_k=2):
                text = re.sub(r"\s+", "", f"{chunk.section_title or ''}{chunk.content or ''}")
                if name_key in text:
                    kept += 1
                    break
            if kept + (len(props) - index - 1) < threshold:
                break  # 剩余属性全命中也不达标
        return round(kept / len(props), 3)

    def _generate_relation_candidates(
        self,
        nodes: list[dict[str, Any]],
        relation_templates: list[dict[str, Any]],
        chunks: list[dict[str, Any]],
    ) -> list[dict[str, Any]]:
        """Local relation candidate generation (zero LLM cost).

        A pair becomes a candidate only when: both endpoints exist as
        extracted nodes, their labels match a template relation's
        source/target class (type closure), and they co-occur in at least
        one chunk. Candidates with the relation's trigger word (relationName)
        in the shared chunk rank first.
        """
        if not nodes or not relation_templates or not chunks:
            return []
        norm_texts = [
            re.sub(r"\s+", "", f"{c.get('section_title') or ''}{c.get('content') or ''}")
            for c in chunks
        ]
        raw_texts = [f"{c.get('section_title') or ''} {c.get('content') or ''}" for c in chunks]
        occurrence: dict[str, list[int]] = {}
        by_label: dict[str, list[dict[str, Any]]] = {}
        for node in nodes:
            name = str(node.get("name", "")).strip()
            label = str(node.get("label", "")).strip()
            if not name or not label:
                continue
            if name not in occurrence:
                key = re.sub(r"\s+", "", name)
                occurrence[name] = [i for i, t in enumerate(norm_texts) if key and key in t]
            by_label.setdefault(label, []).append(node)

        candidates: list[dict[str, Any]] = []
        seen: set[tuple[str, str, str]] = set()
        for rt in relation_templates:
            code = str(rt.get("relationCode") or rt.get("code") or "").strip()
            src = str(rt.get("sourceClassCode") or rt.get("source_class_code") or "").strip()
            tgt = str(rt.get("targetClassCode") or rt.get("target_class_code") or "").strip()
            rel_name = str(rt.get("relationName") or rt.get("relation_name") or "").strip()
            if not (code and src and tgt):
                continue
            for s in by_label.get(src, []):
                s_idx = occurrence.get(s["name"], [])
                if not s_idx:
                    continue
                for t in by_label.get(tgt, []):
                    if s["name"] == t["name"]:
                        continue
                    t_idx = occurrence.get(t["name"], [])
                    if not t_idx:
                        continue
                    shared = [i for i in s_idx if i in t_idx]
                    if not shared:
                        continue
                    triple = (s["name"], code, t["name"])
                    if triple in seen:
                        continue
                    seen.add(triple)
                    chunk_text = raw_texts[shared[0]]
                    # 证据窗口围绕两端实体：chunk 头 150 字常被章节标题占满，
                    # 真正支撑关系的句子（"尤其适合院前溶栓时使用"）不在其中，
                    # 验证模型只见共现不见语义只能否认。以先出现实体为中心截窗。
                    norm_chunk = re.sub(r"\s+", "", chunk_text)
                    center = norm_chunk.find(re.sub(r"\s+", "", s["name"]))
                    if center > 60:
                        start_pos = center - 60
                        chunk_text = "…" + norm_chunk[start_pos:start_pos + 210]
                    candidates.append({
                        "start": s["name"], "end": t["name"], "type": code,
                        "src_label": src, "tgt_label": tgt,
                        "evidence": chunk_text[:220],
                        "trigger": bool(rel_name) and rel_name in chunk_text,
                        "shared": len(shared),
                    })
        candidates.sort(key=lambda c: (c["trigger"], c["shared"]), reverse=True)
        cap = int(self._get_config("graph_relation_candidate_max", 80))
        if cap > 0 and len(candidates) > cap:
            # 按关系类型均衡截断：全局 top-N 会被高频关系（疾病->症状 110 条）
            # 挤占，低频关系（疾病->治疗方案、方案->药品）整类出局，产出结构性
            # 缺失。每个关系类型先保底配额，再按原排序补满总配额。
            by_type: dict[str, list[dict[str, Any]]] = {}
            for cand in candidates:
                by_type.setdefault(cand["type"], []).append(cand)
            per_type_quota = max(1, cap // max(1, len(by_type)))
            kept: list[dict[str, Any]] = []
            rest: list[dict[str, Any]] = []
            for group in by_type.values():
                kept.extend(group[:per_type_quota])
                rest.extend(group[per_type_quota:])
            rest.sort(key=lambda c: (c["trigger"], c["shared"]), reverse=True)
            kept.extend(rest[: max(0, cap - len(kept))])
            kept.sort(key=lambda c: (c["trigger"], c["shared"]), reverse=True)
            logger.info(
                "relation candidates capped: %d -> %d (types=%d, per-type floor=%d)",
                len(candidates), len(kept), len(by_type), per_type_quota,
            )
            candidates = kept
        return candidates

    async def _verify_relation_candidates(
        self,
        candidates: list[dict[str, Any]],
        relation_templates: list[dict[str, Any]],
        model: str,
    ) -> list[dict[str, Any]]:
        """LLM confirmation of local candidates. The model may only confirm/deny
        and retype within the pair's allowed relation codes — it can never
        invent endpoints, so direction/type mismatches are ruled out."""
        if not candidates:
            return []
        relation_desc = self.prompt_service._build_relation_descriptions(relation_templates)
        pair_allowed: dict[tuple[str, str], set[str]] = {}
        property_schemas = {}
        for rt in relation_templates:
            code, source, target = relation_template_key(rt)
            if code:
                pair_allowed.setdefault((source, target), set()).add(code)
                property_schemas[(code, source, target)] = relation_property_schema(rt)
        batch_size = max(1, int(self._get_config("graph_relation_verify_batch", 12)))
        batches = [candidates[i : i + batch_size] for i in range(0, len(candidates), batch_size)]

        async def verify_batch(cands: list[dict[str, Any]]) -> list[dict[str, Any]]:
            system, prompt = self.prompt_service.build_graph_relation_verify_prompt(
                cands, relation_desc,
            )
            try:
                async with self._llm_gate:
                    try:
                        result_text = await self.llm._chat(
                            prompt, system=system, model=model, temperature=0.0,
                            max_tokens=2560, json_mode=True, allow_partial=True,
                        )
                    except LLMTransientError:
                        self._llm_gate.on_failure()
                        raise
                try:
                    data = SchemaValidator.parse_llm_json(result_text)
                except ValueError:
                    data = self._salvage_truncated_identify_json(result_text)
                    if data is None:
                        raise
            except Exception as exc:
                logger.warning("relation verify batch failed (%d candidates): %s", len(cands), exc)
                return []
            items = data.get("items") if isinstance(data, dict) else None
            if not isinstance(items, list):
                return []
            confirmed: list[dict[str, Any]] = []
            for item in items:
                if not isinstance(item, dict) or not item.get("confirmed"):
                    continue
                try:
                    idx = int(item.get("index")) - 1
                except (TypeError, ValueError):
                    continue
                if not (0 <= idx < len(cands)):
                    continue
                cand = cands[idx]
                allowed = pair_allowed.get((cand["src_label"], cand["tgt_label"]), set())
                rel_type = str(item.get("type") or cand["type"]).strip()
                if allowed and rel_type not in allowed:
                    rel_type = cand["type"]
                
                properties = item.get("properties") or {}
                if not isinstance(properties, dict):
                    properties = {}
                fields = relation_fields_for_edge(
                    property_schemas, rel_type, cand["src_label"], cand["tgt_label"],
                ) or {}
                clean_props = {
                    code: properties[code] for code, schema in fields.items()
                    if code in properties and valid_relation_property(properties[code], schema)
                }
                if rel_type in {"DISEASE_HAS_LAB_BASIS", "DISEASE_HAS_EXAM_BASIS"}:
                    if "direction" in properties:  # LAB
                        clean_props["direction"] = str(properties["direction"]).upper()
                    if "polarity" in properties:  # EXAM
                        clean_props["polarity"] = str(properties["polarity"]).upper()
                    if "role" in properties:
                        clean_props["role"] = str(properties["role"]).upper()
                    if "strength" in properties:
                        try:
                            clean_props["strength"] = float(properties["strength"])
                        except (TypeError, ValueError):
                            clean_props["strength"] = 0.5  # 默认中等强度
                    if "evidence_text" in properties:
                        clean_props["evidence_text"] = str(properties["evidence_text"])

                confirmed.append({
                    "start": cand["start"], "type": rel_type, "end": cand["end"],
                    # 模型逐字摘录的原文优先；没给就退回候选生成的共现片段。
                    # 两者都不算"编造"，但只有原文原句能当依据展示。
                    "evidence": str(item.get("evidence") or cand.get("evidence") or ""),
                    "confidence": 0.9,
                    "verified_candidate": True,
                    "properties": clean_props or None,
                })
            return confirmed

        results = await self._gather_bounded(
            [verify_batch(b) for b in batches],
            self._get_config("llm_extract_max_concurrency", 8),
        )
        verified: list[dict[str, Any]] = []
        for r in results:
            if isinstance(r, list):
                verified.extend(r)
        return verified

    async def _extract_graph_entities_batch(
        self,
        retriever: EvidenceRetriever,
        payload: dict[str, Any],
        node_classes: list[dict[str, Any]],
        relation_templates: list[dict[str, Any]],
        entities: list[dict[str, str]],
        model: str,
    ) -> dict[str, Any]:
        """Extract a batch of entities and their direct relationships in one focused LLM call."""
        if len(entities) == 1:
            return await self._extract_graph_entity(
                retriever, payload, node_classes, relation_templates, entities[0], model
            )

        fields = []
        evidence_dict = {}
        focus_lines = []
        batch_labels = {e["label"] for e in entities}
        for entity in entities:
            name = entity["name"]
            label = entity["label"]
            field = FieldQuery(
                f"{label}:{name}", name, "property",
                f"{name} {label} 治疗 诊断 用药 检查 症状 并发症 关系 定义",
            )
            fields.append(field)
            evidence_dict[field.field_id] = retriever.retrieve(field, top_k=6)
            focus_lines.append(f"- 实体「{name}」（类型 {label}）")

        source = build_evidence_text(
            fields, evidence_dict,
            self.settings.llm_retrieval_max_context_chars,
        )
        focus = "本次抽取聚焦以下实体及其直接关联的节点和关系：\n" + "\n".join(focus_lines)

        # Prune relation templates: keep templates where source or target matches any batch label
        pruned_relations = [
            rt for rt in relation_templates
            if (rt.get("sourceClassCode") or rt.get("source_class_code")) in batch_labels
            or (rt.get("targetClassCode") or rt.get("target_class_code")) in batch_labels
        ] or relation_templates

        return await self._llm_graph_segment(
            f"{focus}\n\n{source}", payload, node_classes, pruned_relations, model
        )

    async def _extract_graph_entity(
        self,
        retriever: EvidenceRetriever,
        payload: dict[str, Any],
        node_classes: list[dict[str, Any]],
        relation_templates: list[dict[str, Any]],
        entity: dict[str, str],
        model: str,
    ) -> dict[str, Any]:
        """Extract one entity and its direct relationships from focused evidence."""
        name = entity["name"]
        label = entity["label"]
        field = FieldQuery(
            f"{label}:{name}", name, "property",
            f"{name} {label} 治疗 诊断 用药 检查 症状 并发症 关系 定义",
        )
        evidence = retriever.retrieve(field, top_k=10)
        source = build_evidence_text(
            [field], {field.field_id: evidence},
            self.settings.llm_retrieval_max_context_chars,
        )
        focus = f"本次抽取聚焦实体「{name}」（类型 {label}）：只提取与该实体直接相关的节点和关系。"

        # Prune relation templates for single entity
        pruned_relations = [
            rt for rt in relation_templates
            if (rt.get("sourceClassCode") or rt.get("source_class_code")) == label
            or (rt.get("targetClassCode") or rt.get("target_class_code")) == label
        ] or relation_templates

        return await self._llm_graph_segment(
            f"{focus}\n\n{source}", payload, node_classes, pruned_relations, model
        )

    async def _llm_graph_segment(
        self, text: str, payload: dict[str, Any], node_classes: list[dict[str, Any]], relation_templates: list[dict[str, Any]], model: str,
    ) -> dict[str, Any]:
        system, prompt = self.prompt_service.build_graph_prompt(
            template_payload=payload,
            node_classes=node_classes,
            relation_templates=relation_templates,
            document_text=text,
        )
        compiled = compile_graph_schema(node_classes, relation_templates) if self._get_config("llm_json_schema", False) else None
        validator = SchemaValidator(compiled)
        data: dict[str, Any] | None = None
        errors: list[dict[str, str]] = []
        for attempt in range(2):  # one self-healing retry on parse/schema errors
            try:
                result_text = await self.llm._chat(
                    prompt, system=system, model=model, temperature=0.0,
                    max_tokens=self._get_config("llm_extract_max_tokens", 4096),
                    json_mode=True, json_schema=compiled,
                )
                data = SchemaValidator.parse_llm_json(result_text)
                # The model mixes className ("疾病") with classCode ("Disease")
                # and Chinese relation names with codes; canonicalize before
                # validation/merge so one type never splits into labels.
                data = normalize_graph_output(node_classes, relation_templates, data)
            except LLMTransientError as exc:
                # Network/rate-limit failures: transport retries are
                # exhausted; shrink concurrency and fail fast (no repair).
                self._llm_gate.on_failure()
                raise RuntimeError(f"LLM 图谱抽取失败（不降级）: {exc}") from exc
            except LLMProviderError as exc:
                raise RuntimeError(f"LLM 图谱抽取失败（不降级）: {exc}") from exc
            except ValueError as exc:
                if attempt == 0:
                    logger.warning("graph extract JSON parse failed; retrying with a self-healing prompt (model=%s)", model)
                    prompt += "\n\n上一次响应不是合法 JSON 对象。请重新执行原任务，只输出完整、合法的 JSON 对象，不要输出解释、Markdown 或思考过程。"
                    continue
                raise RuntimeError(f"LLM 图谱抽取失败（不降级）: {exc}") from exc
            except Exception as exc:
                raise RuntimeError(f"LLM 图谱抽取失败（不降级）: {exc}") from exc
            errors = validator.validate(data)
            if not errors:
                self._llm_gate.on_success()
                break
            logger.warning(
                "graph extract validation failed (attempt %s/2): %s",
                attempt + 1, errors[:5],
            )
            prompt = prompt + "\n\n" + validator.repair_prompt(errors)

        if data is None:
            raise RuntimeError("LLM 图谱抽取返回空结果（不降级，请检查提示词与模型输出）")
        if errors:
            detail = "; ".join(f"{e['path']}: {e['message']}" for e in errors[:5])
            raise RuntimeError(f"LLM 图谱抽取结果校验失败（不降级）: {detail}")
        return {"nodes": data.get("nodes") or [], "relationships": data.get("relationships") or []}

    @staticmethod
    def _merge_graph(results: list[dict[str, Any]]) -> dict[str, Any]:
        """Merge per-entity graph results.

        Nodes dedup by (label, name); properties from later results are merged
        in without overwriting existing values. Relationships dedup by
        (start, type, end).
        """
        node_map: dict[tuple[str, str], dict[str, Any]] = {}
        rels: list[dict[str, Any]] = []
        rel_index: dict[tuple[str, str, str], int] = {}
        seen: set[tuple[str, str, str]] = set()
        for r in results:
            for n in r.get("nodes", []):
                label = str(n.get("label", ""))
                name = str(n.get("name", ""))
                if not name:
                    continue
                key = (label, name)
                if key in node_map:
                    props = node_map[key].setdefault("properties", {})
                    for k, v in (n.get("properties") or {}).items():
                        if v and k not in props:
                            props[k] = v
                else:
                    node_map[key] = {
                        "label": label, "name": name,
                        "properties": dict(n.get("properties") or {}),
                    }
            for rel in r.get("relationships", []):
                key = (
                    str(rel.get("start", "")),
                    str(rel.get("type", "")),
                    str(rel.get("end", "")),
                )
                if key not in seen:
                    seen.add(key)
                    rel_index[key] = len(rels)
                    rels.append(rel)
                    continue
                # 同一条关系重复出现：保留带原文引句的那条（证据优先于顺序）
                existing = rels[rel_index[key]]
                preferred, other = existing, rel
                if not str(existing.get("evidence") or "").strip() and str(
                    rel.get("evidence") or ""
                ).strip():
                    preferred, other = rel, existing
                properties = {}
                for edge in (other, preferred):
                    values = edge.get("properties")
                    if isinstance(values, dict):
                        properties.update({code: value for code, value in values.items()
                                           if value is not None and value != ""})
                rels[rel_index[key]] = {**preferred, "properties": properties} if properties else preferred
        return {"nodes": list(node_map.values()), "relationships": rels}

    def _graph_relation_quality(
        self,
        rel: dict[str, Any],
        start_id: str,
        end_id: str,
        name_label: dict[str, str],
        rel_codes: set[str],
        rel_pairs: dict[str, set[tuple[str, str]]],
    ) -> tuple[float, list[str]]:
        """Score one relationship: 结构合规 0.6（端点 0.25 / 类型 0.2 / 方向 0.15）
        + 原文引句 0.4（由 pass 2 决定，这里只算结构分）。

        改口径的原因：早前结构项给满 0.35/0.25/0.4、pass 2 又加 0.4 补偿，
        结果所有合规关系一律 1.0，分数完全没有区分度。现在结构分封顶 0.6，
        是否 1.0 只取决于这条关系有没有 LLM 给出的原文引句——关系的价值本来
        就是"合规 + 有依据"两件事，不造假的连续分。
        """
        flags: list[str] = []
        score = 0.0
        s_name = str(rel.get("start", "")).strip()
        e_name = str(rel.get("end", "")).strip()
        rel_type = str(rel.get("type", "")).strip()
        if start_id and end_id:
            score += 0.25
        else:
            flags.append("endpoint_missing")
        if rel_codes and rel_type:
            if rel_type in rel_codes:
                score += 0.20
                s_label = name_label.get(s_name, "")
                e_label = name_label.get(e_name, "")
                pairs = rel_pairs.get(rel_type, set())
                if s_label and e_label and (s_label, e_label) in pairs:
                    score += 0.15
                elif s_label and e_label:
                    flags.append("direction_mismatch")
                else:
                    score += 0.08
            else:
                flags.append("unknown_relation_type")
        elif rel_type:
            # No template type system available: accept the relation type as-is.
            score += 0.30
        return round(score, 3), flags

    def _persist_graph(
        self,
        doc_id: str,
        parsed: dict[str, Any],
        node_classes: list[dict[str, Any]] | None = None,
        relation_templates: list[dict[str, Any]] | None = None,
        entity_info: dict[tuple[str, str], dict[str, Any]] | None = None,
        pack_categories: list[str] | None = None,
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        # Final safety net: canonicalize labels/types for any path that did
        # not go through _llm_graph_segment (prioritizing current template definitions).
        # ⚠️ normalize_graph_output 只返回 {nodes, relationships}，会把 _document_text 丢掉；
        # 而下面字典锚定（dict_text）和缩写别名合并都依赖它 —— 不在这里保回来，
        # 字典锚定等于拿空正文跑，has_code 恒 false、同码节点也不会合并。
        _doc_text = str((parsed or {}).get("_document_text") or "")
        parsed = normalize_graph_output(node_classes or [], relation_templates or [], parsed)
        if _doc_text:
            parsed["_document_text"] = _doc_text

        # 依据类先归位，再进下面的同名折叠：同一个名字被模型标成 LabCheck+LabBasis
        # （cTn、肌酸激酶同工酶）或 LabBasis+ExamBasis（ST段抬高）时，折叠会把
        # 依据标签吃掉，依据边随即 endpoint_missing 被拒。
        try:
            merged_alias = self._merge_abbreviation_aliases(parsed, str(parsed.get("_document_text") or ""))
            if merged_alias:
                logger.info("abbreviation alias merge: %d node(s) folded", merged_alias)
            canonicalized = self._canonicalize_basis_names(parsed)
            if canonicalized:
                logger.info("basis name canonicalized: %d node(s)", canonicalized)
            exam_canonicalized = self._canonicalize_exam_basis_names(parsed, doc_id)
            if exam_canonicalized:
                logger.info("exam basis names -> canonical: %d node(s)", exam_canonicalized)
            relabeled = self._normalize_basis_labels(parsed)
            if relabeled:
                logger.info("basis label guard: relabeled %d node(s)", relabeled)
            repointed = self._repoint_basis_start(parsed)
            if repointed:
                logger.info("basis start repoint: %d relation(s) -> 主疾病", repointed)
        except Exception as exc:
            logger.warning("basis normalization skipped (non-fatal): %s", exc)
        nodes = []
        relationships = []
        now = utc_now()
        node_map: dict[str, str] = {}
        expected_map = self._class_expected_props(node_classes or [])
        # 根类按本次模板的关系推导：选哪个模板，就按哪个模板的树来挂。
        root_classes = self._graph_root_classes(relation_templates or [])
        entity_info = entity_info or {}
        # 依据边（2026-11 图谱单源）在业务侧读的是**边属性**：direction/polarity
        # 等由模型写在依据节点属性上，落边时提升到边，避免同步出去的依据边只有
        # 端点没有方向（CDSS recommendBasis 的 WHERE 会因此永远匹配不上）。
        basis_edge_prop = {
            "DISEASE_HAS_LAB_BASIS": "direction",
            "DISEASE_HAS_EXAM_BASIS": "polarity",
        }

        # 字典实体链接：抽取节点 → 本地字典镜像（AC 自动机，零 LLM）。
        # 命中结果写入 dict_code/dict_term_code 列和 properties，同步期
        # 直接消费标准编码，不再回查业务库。
        dict_matches: dict[str, Any] = {}
        dict_text = ""
        try:
            from app.services.dict_matcher import DictMatcher

            matcher = DictMatcher(self.db)
            link_targets = [
                {
                    "id": f"{str(n.get('label',''))}|{str(n.get('name',''))}",
                    "label": str(n.get("label", "")),
                    "name": str(n.get("name", "")),
                }
                for n in (parsed.get("nodes") or [])
                if str(n.get("name", "")).strip()
            ]
            sections = parsed.get("_document_text") or ""
            dict_text = str(sections)[:400_000]
            dict_matches = matcher.match_nodes(
                link_targets, dict_text,
                category_whitelist=set(pack_categories) if pack_categories else None,
            )
        except Exception as exc:  # 字典链接是增强，绝不让它失败抽取
            logger.warning("dict matching skipped: %s", exc)
        # ── graph quality gates (graph-only config; knowledge uses llm_*) ──
        min_node_q = float(self._get_config("graph_min_node_quality", 0.6))
        reject_node_q = float(self._get_config("graph_reject_node_quality", 0.3))
        # graph_min_relation_quality 不再作为入图门槛：关系状态只看结构合法性
        # （类型在模板内 + 方向正确 + 端点存在），分数只反映有没有原文引句。

        rel_codes: set[str] = set()
        rel_pairs: dict[str, set[tuple[str, str]]] = {}
        property_schemas = {}
        for rt in relation_templates or []:
            code, source, target = relation_template_key(rt)
            if code:
                rel_codes.add(code)
                rel_pairs.setdefault(code, set()).add((source, target))
                property_schemas[(code, source, target)] = relation_property_schema(rt)
        declared_edge_keys = {code for fields in property_schemas.values() for code in fields}

        parsed_nodes = parsed.get("nodes") or []
        # 跨类同名归一：同一实体被分片判成多类别（"蛋白尿"=Disease+Symptom+
        # Complication 三节点）时按类别优先级折叠为一个——医学本体强的类别
        # 优先，其余节点的非空属性并入幸存者，关系端点名不变自然指向它。
        parsed_nodes = self._fold_same_name_nodes(parsed_nodes)
        name_label: dict[str, str] = {
            str(n.get("name", "")): str(n.get("label", "")) for n in parsed_nodes if n.get("name")
        }

        # ── 同码归并（必须在关系评分前：端点名字要先归一）─────────────
        # 同一个字典码 = 业务字典认定了是同一个实体（AMI 与 急性心肌梗死 都
        # 命中 I21.900）。识别按字面会各建一个节点，这里按码并成一个：保留
        # 证据/属性更全、名称更规范的那个，其余名字记为别名，关系端点重定向。
        # 明确不做：不同码的上下位（心肌梗死 I21.900x011 ≠ 急性心肌梗死
        # I21.900）——码不同就不合并，亚型知识不会挂到泛称上。
        code_members: dict[tuple[str, str, str], list[dict[str, Any]]] = {}
        for node in parsed_nodes:
            node_name = str(node.get("name", "")).strip()
            if not node_name:
                continue
            match = dict_matches.get(f"{str(node.get('label', ''))}|{node_name}")
            if match is None or not match.term_code:
                continue
            # 同码合并必须限定**同标签**：否则 Disease 与 ExamBasis 命中同一字典码时
            # 会被合并成一个节点（实测 `ST段抬高` 被并进 `急性ST段抬高型心肌梗死`，
            # 依据节点的 polarity/evidence_text 被搬进疾病节点，依据边全部消失）。
            code_members.setdefault(
                (match.dict_code, match.term_code, str(node.get("label", "")).strip()), []
            ).append(node)

        _MERGE_LABEL_RANK = {
            "Disease": 0, "StandardDiagnosis": 0, "Complication": 1, "Symptom": 2,
            "Drug": 3, "Treatment": 4, "TREATMENT_PALN": 4, "Check": 5,
            "LabCheck": 6, "Operation": 7, "VITAL_SIGNS": 8, "Alias": 9,
        }

        def _survivor_key(node: dict[str, Any]) -> tuple[int, int, int, int]:
            name = str(node.get("name", ""))
            props = node.get("properties") or {}
            info = entity_info.get((str(node.get("label", "")), name)) or {}
            return (
                _MERGE_LABEL_RANK.get(str(node.get("label", "")), 9),
                -sum(1 for v in props.values() if str(v or "").strip()),
                -len(str(info.get("evidence") or "")),
                -len(name),
            )

        name_redirect: dict[str, str] = {}
        merge_aliases: dict[tuple[str, str], list[str]] = {}
        for members in code_members.values():
            if len(members) < 2:
                continue
            survivor = sorted(members, key=_survivor_key)[0]
            survivor_name = str(survivor.get("name", "")).strip()
            survivor_label = str(survivor.get("label", ""))
            survivor_props = survivor.get("properties")
            if not isinstance(survivor_props, dict):
                survivor_props = {}
                survivor["properties"] = survivor_props
            for member in members:
                member_name = str(member.get("name", "")).strip()
                if not member_name or member_name == survivor_name:
                    continue
                name_redirect[member_name] = survivor_name
                # 被并节点独有的属性并入存活节点（不覆盖已有值），避免"合并丢属性"
                for key, value in (member.get("properties") or {}).items():
                    if str(value or "").strip() and not str(survivor_props.get(key) or "").strip():
                        survivor_props[key] = value
                # 被并的名字记为别名，evidence_json.aliases 会落到资产库，
                # 审核页显示"已合并：AMI"可追溯
                merge_aliases.setdefault((survivor_label, survivor_name), []).extend(
                    [member_name, *[str(x) for x in (member.get("merged_aliases") or [])]]
                )
        for info_key, aliases in merge_aliases.items():
            info = entity_info.setdefault(info_key, {})
            existing = [str(x) for x in (info.get("merged_aliases") or [])]
            info["merged_aliases"] = list(dict.fromkeys(existing + aliases))
        if name_redirect:
            logger.info(
                "graph same-code merge: %d node(s) folded -> %s",
                len(name_redirect), name_redirect,
            )
            for rel in parsed.get("relationships") or []:
                start = str(rel.get("start", "")).strip()
                end = str(rel.get("end", "")).strip()
                rel["start"] = self._resolve_name_redirect(start, name_redirect)
                rel["end"] = self._resolve_name_redirect(end, name_redirect)

        # ── 字典归名：节点名收敛到标准词典名（挂码之后、关系评分之前）──
        # 同码归并只保证"同一个码一个节点"，存活节点用的仍是字面名
        # （STEMI / 溶栓治疗 / 替格瑞洛）。这里统一改成字典标准名，让图谱
        # 展示、按名查询、业务同步都落到标准词上；原名进 merged_aliases。
        try:
            canonical_renames = self._canonicalize_dict_names(
                parsed_nodes, dict_matches, entity_info, name_redirect, name_label,
            )
            if canonical_renames:
                logger.info(
                    "dict canonical names: %d node(s) -> %s",
                    len(canonical_renames), dict(canonical_renames),
                )
                for rel in parsed.get("relationships") or []:
                    start = str(rel.get("start", "")).strip()
                    end = str(rel.get("end", "")).strip()
                    rel["start"] = self._resolve_name_redirect(start, name_redirect)
                    rel["end"] = self._resolve_name_redirect(end, name_redirect)
        except Exception as exc:  # 归名是增强，失败不应该丢掉整份抽取
            logger.warning("dict canonical naming skipped (non-fatal): %s", exc)

        # 归名会造成新的跨标签同名（AMI(Disease) → 急性心肌梗死，撞上
        # Complication 里同名的节点）：再折一次，保证同名唯一，并刷新
        # name_label —— 关系方向判定按名字取类别，不刷新会拿旧类别。
        parsed_nodes = self._fold_same_name_nodes(parsed_nodes)
        for node in parsed_nodes:
            node_name = str(node.get("name", "")).strip()
            if node_name:
                name_label[node_name] = str(node.get("label", ""))

        # Pass 1: score relations first so node topology counts only include
        # relations that actually survive the relation gate. Endpoint ids are
        # resolved in pass 2 after node rows exist; every other component
        # (type legality, direction) is evaluated here.
        rel_counts: dict[str, int] = {}
        rel_evaluated: list[dict[str, Any]] = []
        for r in parsed.get("relationships") or []:
            start_name = str(r.get("start", "")).strip()
            end_name = str(r.get("end", "")).strip()
            rel_type = str(r.get("type", "")).strip()
            rel_q, rel_flags = self._graph_relation_quality(
                r, "", "", name_label, rel_codes, rel_pairs,
            )
            # 方向错配（端点类型与模板对不上）的关系不得 active：
            # 它们是“降压药被误归 Disease”这类结构错误的直接产物
            direction_ok = "direction_mismatch" not in rel_flags
            type_ok = (not rel_codes) or rel_type in rel_codes
            # 状态只由结构是否合法决定（类型在模板内 + 方向对）；分数
            # 里那 0.4 的原文引句只用于排序/打标。之前用分数当门槛，
            # 会把"合规但没写引句"的关系误杀，而引句缺失并不改变关系成不成立。
            provisional_active = bool(rel_type) and direction_ok and type_ok
            if provisional_active:
                if start_name:
                    rel_counts[start_name] = rel_counts.get(start_name, 0) + 1
                if end_name:
                    rel_counts[end_name] = rel_counts.get(end_name, 0) + 1
            rel_evaluated.append({
                "rel": r, "start_name": start_name, "end_name": end_name,
                "rel_type": rel_type, "rel_q": rel_q, "rel_flags": rel_flags,
                "provisional_active": provisional_active,
            })

        # ── 溯源对齐：节点属性值 + 关系证据引句定位回原文 chunks ──
        # 结构化 evidence_json（mention + properties / quote spans），本地审核
        # 反查用；同步期由 BusinessSyncService 脱水为自包含 source/evidence。
        span_aligner = self._build_evidence_aligner(doc_id)

        def _evidence_entry(value: Any) -> dict[str, Any] | None:
            """One aligned property/evidence record, or None (no source basis)."""
            if span_aligner is None:
                return None
            try:
                match = span_aligner.locate(str(value or "").strip())
            except Exception:  # 溯源是增强，绝不让它失败抽取
                return None
            if match is None:
                return None
            return {
                "chunk_index": match.chunk_index,
                "page_no": match.page_no,
                "section_title": match.section_title,
                "start": match.start,
                "end": match.end,
                "quote": match.quote[:200],
                "score": match.score,
                "status": match.status,
            }

        def _expand_to_sentence(entry: dict[str, Any] | None) -> dict[str, Any] | None:
            """Extend a short span to its surrounding sentence(s) in the chunk.

            识别期 evidence 常是表格碎片或残句（"单纯夜间高血压 夜间血压"），
            展示没有可读上下文。按中文句读符（。；：！？\n）向两侧扩到完整
            句，保持 start/end 与 quote 一致，Modal 高亮与脱水同步受益。
            """
            if entry is None or span_aligner is None:
                return entry
            try:
                chunk = span_aligner.chunk_at(entry["chunk_index"])
            except Exception:
                return entry
            if not chunk:
                return entry
            text = str(chunk.get("content") or "")
            start, end = int(entry["start"]), int(entry["end"])
            if start >= len(text) or end > len(text) or start >= end:
                return entry
            breaks = "。；;！!？?\n"
            s = start
            while s > 0 and text[s - 1] not in breaks:
                s -= 1
            e = end
            while e < len(text) and text[e] not in breaks:
                e += 1
            if e < len(text) and text[e] in "。；;！!？?":
                e += 1  # 句读符并入引文
            if e - s <= (end - start):
                return entry
            expanded = text[s:e].strip()
            if not expanded or len(expanded) > 300:
                return entry
            return {**entry, "start": s, "end": e, "quote": expanded[:200]}

        # 改名/归并先同步到已落库的行，避免重抽时"新名字插一行、旧名字留一行"
        try:
            moved, dropped = self._reconcile_renamed_graph(doc_id, name_redirect)
            if moved or dropped:
                logger.info(
                    "graph rename reconcile: renamed=%d duplicate_dropped=%d", moved, dropped)
        except Exception as exc:  # 历史数据异常不应该阻断本次抽取
            logger.warning("graph rename reconcile skipped (non-fatal): %s", exc)

        with self.db.connect() as conn:
            node_status_map: dict[str, str] = {}
            # 依据边属性提升用：依据节点上已经抽到 direction/polarity/依据原文/出处，
            # 落边时复制到边属性，供同步侧输出 CDSS recommendBasis 读取的平铺键。
            node_props_by_name: dict[str, dict[str, Any]] = {}
            node_section_by_name: dict[str, str] = {}
            # name -> dict_term_code（依据边码域闸用：终点无码 → 边 pending）
            node_code_map: dict[str, str] = {}
            for n in parsed_nodes:
                label = str(n.get("label", ""))
                name = str(n.get("name", ""))
                if not name:
                    continue
                if name in name_redirect:
                    # 已被同码归并到另一个节点：不建行，关系端点已重定向
                    continue
                props = n.get("properties", {}) or {}
                info = entity_info.get((label, name)) or entity_info.get(
                    (label, re.sub(r"\s+", "", name)) or {}
                ) or {}
                node_rel_count = rel_counts.get(name, 0)

                # 字典链接结果只落专用列（dict_code/dict_term_code）——
                # properties_json 严格保持模板属性，系统元数据同步时由
                # BusinessSyncService._node_properties 从列生成。
                dm = dict_matches.get(f"{label}|{name}")
                dict_filled_props: set[str] = set()
                if dm is not None and getattr(dm, "matched", False):
                    dict_code = dm.dict_code
                    dict_term_code = dm.term_code
                    props = dict(props)
                    # ICD10 命中回填模板的 icd10 属性（为空时）：标准编码
                    # 归位到模板属性，不再让 icd10 空置。
                    if (
                        dm.dict_code == "ICD10_DICT"
                        and "icd10" in (expected_map.get(label) or [])
                        and not str(props.get("icd10") or "").strip()
                        and dm.term_code
                    ):
                        props["icd10"] = dm.term_code
                        dict_filled_props.add("icd10")
                else:
                    dict_code = ""
                    dict_term_code = ""

                # 检查依据（2026-11 受控抽取）：canonical 码域来自本地所见
                # 字典（exam_basis_dict，CSV 种子 + 人工新增）。锚得上 →
                # dict_term_code=canonical_code；锚不上 → 不再兜底"归一
                # 所见名"（那种 code 只有本节点自己认识，NLP 词表和患者
                # 报告永远写不出，等于死数据），改由下方闸门降 pending。
                if str(label).strip() == "ExamBasis":
                    try:
                        from app.services.exam_basis_dict import ExamBasisDict

                        canonical = ExamBasisDict.lookup(self.db, name)
                        if canonical and not dict_term_code:
                            dict_term_code = canonical[0]
                    except Exception as exc:
                        logger.warning("exam basis dict lookup failed (pass-through): %s", exc)

                mention_quote = str(info.get("evidence") or "").strip()[:200]

                # 质量分只回答“抽得可不可信”：身份/内容/证据。边数不参与
                # 打分——它是入库后、过完关系门槛才产生的结果，用它倒推
                # 节点分会让“有没有挂上”污染“抽得准不准”。
                quality_score, quality_flags, score_detail = self._graph_node_quality(
                    label, props, expected_map,
                    has_code=bool(dict_term_code or str(props.get("code") or "").strip()),
                    has_evidence=bool(mention_quote),
                    codable=self._dict_codable_label(label),
                    min_score=min_node_q,
                    reject_score=reject_node_q,
                )
                if dm is not None and getattr(dm, "conflict", False):
                    # 同一写法命中多个标准码：没有自动挂码，显式标记待人工确认
                    quality_flags.append("dict_conflict")

                # 入图状态：未知类/空壳/孤立别名直接拒；其余先 pending，
                # 关系落库后按“主干有出边、叶子挂主干”统一激活。
                props_filled = any(str(v or "").strip() for v in props.values())
                is_empty_shell = (
                    not dict_term_code
                    and not mention_quote
                    and not props_filled
                    and node_rel_count == 0
                )
                if self._looks_like_measurement(name):
                    # 名字里带阈值+单位（"血肌酐水平>265 μmol/L"）不是实体，是一条判断条件。
                    # 这类节点进图谱只会变成谁也查不到的怪节点。
                    status = "rejected"
                    if "invalid_entity_name" not in quality_flags:
                        quality_flags.append("invalid_entity_name")
                elif bool(expected_map) and label not in expected_map:
                    status = "rejected"
                    if "unknown_type" not in quality_flags:
                        quality_flags.append("unknown_type")
                elif is_empty_shell:
                    status = "rejected"
                    if "empty_shell" not in quality_flags:
                        quality_flags.append("empty_shell")
                elif (
                    label.strip().lower() in ("alias", "别名")
                    and node_rel_count == 0
                ):
                    # 别名的语义完全依赖挂靠（某疾病的别称）：零关系的 Alias
                    # 一定是识别误标（实测：中医句式把症状当别名、括号缩写、
                    # 检查项目都被标过 Alias），没有独立存在的价值。
                    status = "rejected"
                    if "orphan_alias" not in quality_flags:
                        quality_flags.append("orphan_alias")
                elif label in ("LabBasis", "ExamBasis") and not dict_term_code:
                    # 依据节点码域闸（2026-11 受控抽取）：LabBasis 必须锚上
                    # K_LAB_SUBITEM_DICT，ExamBasis 必须在所见字典 canonical
                    # 名单内。无码依据节点同步出去，recommendBasis 按
                    # b.code = f.code 永远查不到——死数据。落 pending 等
                    # 人工补字典/补 canonical，而不是 active 带病发布。
                    # 例外：所见字典为空（未播种/载入失败）时不打标，避免
                    # 闸门把整类依据标红——但仍落 pending 等字典。
                    exam_gate_ready = True
                    if label == "ExamBasis":
                        try:
                            from app.services.exam_basis_dict import ExamBasisDict

                            exam_gate_ready = bool(ExamBasisDict.all_codes(self.db))
                        except Exception:
                            exam_gate_ready = False
                    if exam_gate_ready and "basis_no_dict_code" not in quality_flags:
                        quality_flags.append("basis_no_dict_code")
                else:
                    status = "pending"

                # ── 溯源对齐结果 ──
                # 字典回填的属性（icd10 等标准编码）不参与原文对齐也不进
                # 分母：编码来自标准字典而非原文，对不齐是必然且正确，
                # 算进"证据 x/y"会把对的数据标红（噪音）。标记来源即可。
                evidence_payload: dict[str, Any] = {}
                merged_aliases = [str(a) for a in (info.get("merged_aliases") or []) if str(a).strip()]
                if merged_aliases:
                    # 同义归并的别名记录（抽取期自动归并 / 人工合并都会写这里），
                    # 审核页展示"已合并：xxx"用，同步侧不消费。
                    evidence_payload["aliases"] = merged_aliases
                if mention_quote:
                    evidence_payload["mention"] = {
                        "quote": mention_quote,
                        "section": str(info.get("section") or "").strip()[:100],
                    }
                    mention_span = _expand_to_sentence(_evidence_entry(mention_quote))
                    if mention_span is not None:
                        evidence_payload["mention"]["page_no"] = mention_span["page_no"]
                        evidence_payload["mention"]["chunk_index"] = mention_span["chunk_index"]
                        # 扩句后的完整句覆盖残句（展示与高亮同步受益）
                        evidence_payload["mention"]["quote"] = mention_span["quote"]
                        if mention_span["section_title"]:
                            evidence_payload["mention"]["section_title"] = mention_span["section_title"]
                prop_spans: dict[str, Any] = {}
                for pid in dict_filled_props:
                    # 字典来源的属性：注明出处是字典，不跑对齐
                    prop_spans[pid] = {
                        "chunk_index": -1, "page_no": 0, "section_title": "",
                        "start": 0, "end": 0, "quote": "", "score": 1.0,
                        "status": "dict",
                        "source": f"标准字典 {dict_code}",
                    }
                for pid, value in (props or {}).items():
                    if pid in dict_filled_props or not str(value or "").strip():
                        continue
                    entry = _evidence_entry(value)
                    if entry is not None:
                        prop_spans[pid] = entry
                if prop_spans:
                    evidence_payload["properties"] = prop_spans
                evidence_json = self.db.json_dumps(evidence_payload) if evidence_payload else ""
                confidence = float(info.get("candidate_score") or 0)
                source_section = str(info.get("section") or "")

                existing = conn.execute(
                    "SELECT id FROM kg_nodes WHERE doc_id = ? AND label = ? AND name = ?",
                    (doc_id, label, name),
                ).fetchone()
                if existing:
                    nid = existing["id"]
                    conn.execute(
                        "UPDATE kg_nodes SET properties_json = ?, status = ?, quality_score = ?, quality_flags = ?, "
                        "score_detail_json = ?, evidence_json = ?, confidence = ?, source_section = ?, "
                        "dict_code = ?, dict_term_code = ?, updated_at = ? WHERE id = ?",
                        (self.db.json_dumps(props), status, quality_score, self.db.json_dumps(quality_flags),
                         self.db.json_dumps(score_detail),
                         evidence_json, confidence, source_section, dict_code, dict_term_code, now, nid),
                    )
                else:
                    nid = f"kg_node_{uuid.uuid4().hex[:12]}"
                    conn.execute(
                        "INSERT INTO kg_nodes(id, doc_id, label, name, code, properties_json, status, "
                        "quality_score, quality_flags, score_detail_json, evidence_json, confidence, source_section, "
                        "dict_code, dict_term_code, created_at, updated_at) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                        (nid, doc_id, label, name, "", self.db.json_dumps(props), status,
                         quality_score, self.db.json_dumps(quality_flags), self.db.json_dumps(score_detail),
                         evidence_json, confidence, source_section, dict_code, dict_term_code, now, now),
                    )
                node_map[name] = nid
                node_status_map[name] = status
                node_props_by_name[name] = dict(props)
                node_section_by_name[name] = source_section
                node_code_map[name] = str(dict_term_code or "").strip()
                nodes.append({"id": nid, "doc_id": doc_id, "label": label, "name": name, "code": dict_term_code,
                              "properties": props, "status": status,
                              "quality_score": quality_score, "quality_flags": quality_flags,
                              "score_detail": score_detail})

            # Pass 2: relations with real quality scoring (previously these
            # rows silently kept the column default quality_score=1.0).
            for item in rel_evaluated:
                r = item["rel"]
                start_name, end_name, rel_type = item["start_name"], item["end_name"], item["rel_type"]
                start_id = node_map.get(start_name, "")
                end_id = node_map.get(end_name, "")
                rel_cn_name = resolve_relation_cn_name(r.get("relation_name"), rel_type)
                rel_q = item["rel_q"]
                rel_flags = list(item["rel_flags"])
                # 端点门槛只要求“行存在且没被拒”：pending 端点靠这条边
                # 获得挂靠（挂靠判定在关系全部落库后统一做），不能因为
                # 它此刻还没激活就否掉关系。关系分不掺端点状态——那是
                # 拓扑信息，拿它加分等于让“有没有挂上”倒灌证据分。
                endpoints_ok = (
                    bool(start_id) and bool(end_id)
                    and node_status_map.get(start_name) != "rejected"
                    and node_status_map.get(end_name) != "rejected"
                )
                rel_evidence = str(r.get("evidence") or "").strip()
                # 依据边属性提升：模型把方向/极性写在**依据节点**上，而同步侧
                # `_rel_properties` 读的是**边属性**。不提升就会出现"节点有
                # polarity=POS、边上什么都没有"，CDSS 按 direction 过滤时全丢。
                raw_properties = r.get("properties")
                rel_props = dict(raw_properties) if isinstance(raw_properties, dict) else {}
                fields = relation_fields_for_edge(
                    property_schemas, str(rel_type), name_label.get(start_name, ""), name_label.get(end_name, ""),
                ) or {}
                basis_key = basis_edge_prop.get(rel_type)
                if declared_edge_keys:
                    basis_fields = {basis_key, "evidence_text", "source_name", "reference_range", "role", "strength"}
                    rel_props = {
                        code: value for code, value in rel_props.items()
                        if (code in fields and valid_relation_property(value, fields[code]))
                        or (basis_key and code in basis_fields and code not in fields)
                        or (not fields and code not in declared_edge_keys)
                    }
                if basis_key:
                    target_props = node_props_by_name.get(end_name) or {}
                    for key in (basis_key, "evidence_text", "source_name", "reference_range"):
                        value = str(target_props.get(key) or "").strip()
                        if value and not str(rel_props.get(key) or "").strip():
                            rel_props[key] = value
                    if rel_evidence and not str(rel_props.get("evidence_text") or "").strip():
                        rel_props["evidence_text"] = rel_evidence
                    if not str(rel_props.get("source_name") or "").strip():
                        rel_props["source_name"] = node_section_by_name.get(end_name) or ""
                    # role/strength：业务侧按 role 区分诊断依据与监测指标（演示批
                    # 已有 DIAGNOSTIC/SUPPORT 两档、strength 0.75~0.95）。重定向
                    # 产生的 MONITOR 已在 _repoint_basis_start 里写好，不覆盖。
                    role = str(rel_props.get("role") or "").strip().upper() or self._classify_basis_role(end_name)
                    rel_props["role"] = role
                    if not str(rel_props.get("strength") or "").strip():
                        rel_props["strength"] = {"DIAGNOSTIC": 0.9, "MONITOR": 0.75}.get(role, 0.8)
                if endpoints_ok:
                    # 结构分（≤0.35）在 pass 1 已算；这里补端点存在 0.25
                    # 与原文引句 0.4。没有引句就停在 0.6 并打标。
                    rel_q = round(
                        min(1.0, rel_q + 0.25 + (0.4 if rel_evidence else 0.0)), 3
                    )
                    if not rel_evidence and "no_relation_evidence" not in rel_flags:
                        rel_flags.append("no_relation_evidence")
                    if "endpoint_missing" in rel_flags:
                        rel_flags.remove("endpoint_missing")
                    rel_status = "active" if item["provisional_active"] else "rejected"
                    # 依据专项闸（2026-11）：业务侧按 direction/polarity 过滤依据边
                    # （recommendBasis 的 WHERE），没有方向的依据边同步出去只会被
                    # 当成"无方向依据"误用。医疗数据宁可少一条，不能错一条 ——
                    # 缺方向/极性、或出处未逐字命中原文的，落 pending 等人工，
                    # 而不是 active 直接进业务库。
                    if rel_status == "active" and str(rel_type) in basis_edge_prop:
                        gate_flags: list[str] = []
                        # 码域闸（终点）：依据节点无字典码（LabBasis 未锚
                        # K_LAB_SUBITEM_DICT / ExamBasis 不在 canonical 名单）
                        # 时，这条边同步出去 recommendBasis 按 b.code 永远
                        # join 不上——与节点级 basis_no_dict_code 同源，
                        # 边上显式打标，pending 面板可见。
                        if not node_code_map.get(end_name):
                            gate_flags.append("basis_endpoint_no_code")
                        if not str(rel_props.get(basis_edge_prop[str(rel_type)]) or "").strip():
                            gate_flags.append("basis_no_direction")
                        quote_for_check = str(rel_props.get("evidence_text") or rel_evidence or "").strip()
                        if not quote_for_check:
                            gate_flags.append("basis_no_evidence")
                        elif span_aligner is not None and _evidence_entry(quote_for_check) is None:
                            gate_flags.append("basis_evidence_unaligned")
                        # 证据成立性：支撑该依据的原句必须能落到这个疾病上。
                        # 注意上下文取**原文所在整段**（章节标题+全文），不能只看引句——
                        # 模型常只抄从句（"心电图表现PR段压低…"），主语在前一句里；
                        # 只看引句会把正确边误杀（实测一次误杀 10 条）。
                        if quote_for_check:
                            context = quote_for_check
                            span = None if span_aligner is None else _evidence_entry(quote_for_check)
                            if span is not None:
                                try:
                                    chunk = span_aligner.chunk_at(span["chunk_index"]) or {}
                                    context = (
                                        f"{chunk.get('section_title') or ''}"
                                        f"{chunk.get('content') or ''}"
                                    ) or quote_for_check
                                except Exception:
                                    context = quote_for_check
                            names = {start_name}
                            for alias in (node_props_by_name.get(start_name) or {}).get("aliases") or []:
                                if str(alias).strip():
                                    names.add(str(alias).strip())
                            if not any(n and n in context for n in names):
                                gate_flags.append("basis_evidence_mismatch")
                            # 否定/干扰判定只看**模型引用的那一句**，不能看整段：
                            # 临床指南每段都有"排除/鉴别/禁忌"，按段判定会全灭（实测 22/26 被拦）。
                            if self._BASIS_NEGATION_RE.search(quote_for_check):
                                gate_flags.append("basis_negation_context")
                            # 方向与原文符号矛盾：原文是上限条件（≤/<）却说"升高"，
                            # 或原文是下限（≥/>）却说"降低"。实测 `肾功能不全→血钾`
                            # 引的是"血钾≤5.0 mmol/L"（用药条件），方向被抽成 HIGH。
                            direction_value = str(
                                rel_props.get(basis_edge_prop[str(rel_type)]) or ""
                            ).strip().upper()
                            if direction_value == "HIGH" and re.search(r"[≤<]", quote_for_check):
                                gate_flags.append("basis_direction_contradicts_quote")
                            elif direction_value == "LOW" and re.search(r"[≥>]", quote_for_check):
                                gate_flags.append("basis_direction_contradicts_quote")
                        if gate_flags:
                            rel_status = "pending"
                            for flag in gate_flags:
                                if flag not in rel_flags:
                                    rel_flags.append(flag)

                else:
                    # 端点缺失或已被拒：关系拒绝，重抽时重新生成评估
                    if "endpoint_missing" not in rel_flags:
                        rel_flags.append("endpoint_missing")
                    rel_status = "rejected"
                rel_evidence_payload: dict[str, Any] = {}
                if rel_evidence:
                    rel_evidence_payload["quote"] = rel_evidence[:200]
                    rel_span = _evidence_entry(rel_evidence)
                    if rel_span is not None:
                        rel_evidence_payload["page_no"] = rel_span["page_no"]
                        rel_evidence_payload["section_title"] = rel_span["section_title"]
                        rel_evidence_payload["chunk_index"] = rel_span["chunk_index"]
                rel_evidence_json = self.db.json_dumps(rel_evidence_payload) if rel_evidence_payload else ""
                rel_confidence = float(r.get("confidence") or 0)
                existing = conn.execute(
                    "SELECT id, properties_json FROM kg_relationships WHERE doc_id = ? AND start_node_name = ? "
                    "AND relation_type = ? AND end_node_name = ?",
                    (doc_id, start_name, rel_type, end_name),
                ).fetchone()
                if existing:
                    previous = self.db.json_loads(existing["properties_json"], {})
                    if isinstance(previous, dict):
                        for code, schema in fields.items():
                            if code not in rel_props and valid_relation_property(previous.get(code), schema):
                                rel_props[code] = previous[code]
                    rid = existing["id"]
                    conn.execute(
                        "UPDATE kg_relationships SET start_node_id = ?, end_node_id = ?, "
                        "relation_name = ?, properties_json = ?, status = ?, quality_score = ?, quality_flags = ?, "
                        "evidence_json = ?, confidence = ?, updated_at = ? WHERE id = ?",
                        (start_id, end_id, rel_cn_name, self.db.json_dumps(rel_props),
                         rel_status, rel_q, self.db.json_dumps(rel_flags),
                         rel_evidence_json, rel_confidence, now, rid),
                    )
                else:
                    rid = f"kg_rel_{uuid.uuid4().hex[:12]}"
                    conn.execute(
                        "INSERT INTO kg_relationships(id, doc_id, start_node_id, start_node_name, end_node_id, end_node_name, "
                        "relation_type, relation_name, properties_json, status, quality_score, quality_flags, "
                        "evidence_json, confidence, created_at, updated_at) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                        (rid, doc_id, start_id, start_name, end_id, end_name, rel_type, rel_cn_name,
                         self.db.json_dumps(rel_props), rel_status, rel_q, self.db.json_dumps(rel_flags),
                         rel_evidence_json, rel_confidence, now, now),
                    )
                relationships.append({
                    "id": rid, "doc_id": doc_id, "start_node_id": start_id, "start_node_name": start_name,
                    "end_node_id": end_id, "end_node_name": end_name,
                    "relation_type": rel_type, "relation_name": rel_cn_name, "properties": rel_props,
                    "status": rel_status, "quality_score": rel_q, "quality_flags": rel_flags,
                })

            # Pass 3: 入图资格（status）在关系全部落库后统一结算：
            # 根类有出边才算入图，叶子经 active 关系挂到根上才入图。
            # pass 1 已把所有非拒节点写成 pending，这里只需把挂上的点亮。
            attached = self._graph_attached_ids(conn, doc_id, root_classes)
            activate_ids = [
                n["id"] for n in nodes
                if n["status"] != "rejected" and n["id"] in attached
            ]
            if activate_ids:
                conn.execute(
                    "UPDATE kg_nodes SET status = 'active', updated_at = ? WHERE id IN ({})".format(
                        ",".join("?" * len(activate_ids))
                    ),
                    (now, *activate_ids),
                )
            for n in nodes:
                if n["status"] != "rejected":
                    n["status"] = "active" if n["id"] in attached else "pending"

            # ── 疾病模板专属规则（2026-11 产品决策）─────────────────────
            # ── 未挂接 = 删除（2026-11 产品决策，取代上一版"只拒疾病"）───────
            # 判据统一：CDSS 的查询永远是"疾病 → X"，一个节点只要挂不到任何
            # 已入图疾病上，**没有任何查询路径能到达它** —— 不管它是疾病本身
            # 还是药品/检验/症状，留着都只是占空间、误导审核（"100% 可信但
            # 未挂接"这种自相矛盾的展示就是这么来的）。
            # 所以：判定不过的节点与关系一律并入 rejected，由下面的 purge 清掉。
            # 代价已知：原文"不推荐用比伐芦定"这类信息会丢，因为模板没有"禁忌"
            # 这种边能表达它 —— 那是模板要补的事，不是留孤儿节点的理由。
            detached_nodes = [n for n in nodes if n["status"] == "pending"]
            if detached_nodes:
                detached_names = {str(n["name"]) for n in detached_nodes}
                conn.executemany(
                    "UPDATE kg_nodes SET status = 'rejected', updated_at = ? WHERE id = ?",
                    [(now, n["id"]) for n in detached_nodes],
                )
                conn.executemany(
                    "UPDATE kg_relationships SET status = 'rejected', updated_at = ? "
                    "WHERE doc_id = ? AND (start_node_name = ? OR end_node_name = ?)",
                    [(now, doc_id, name, name) for name in detached_names],
                )
                for node in detached_nodes:
                    node["status"] = "rejected"
                    if "unattached" not in node["quality_flags"]:
                        node["quality_flags"].append("unattached")
                for rel in relationships:
                    if rel["status"] == "pending":
                        rel["status"] = "rejected"
                        if "unattached" not in rel["quality_flags"]:
                            rel["quality_flags"].append("unattached")
                logger.info(
                    "detached purge: rejected %d unattached node(s) (root=%s)",
                    len(detached_nodes), "Disease" in root_classes,
                )


        # 同名异类旧行清理：归名/同名折叠只在内存里合并，上一轮落库的行
        # （如 AMI 改名后与上一轮的 Complication 急性心肌梗死 同名）会留下来，
        # 因为 upsert 键是 (label, name)。这里只删"名字在本次图里、但
        # (label, name) 不在本次图里"的行——不碰本次没抽到的其它数据。
        try:
            keep_pairs = {(str(n["label"]), str(n["name"])) for n in nodes}
            keep_names = {name for _, name in keep_pairs}
            with self.db.connect() as conn:
                stale_ids = [
                    row["id"]
                    for row in conn.execute(
                        "SELECT id, label, name FROM kg_nodes WHERE doc_id = ?", (doc_id,))
                    if str(row["name"]) in keep_names
                    and (str(row["label"]), str(row["name"])) not in keep_pairs
                ]
                for stale_id in stale_ids:
                    conn.execute(
                        "DELETE FROM kg_relationships WHERE start_node_id = ? OR end_node_id = ?",
                        (stale_id, stale_id),
                    )
                    conn.execute("DELETE FROM kg_nodes WHERE id = ?", (stale_id,))
            if stale_ids:
                logger.info("graph stale duplicate purge: %d row(s)", len(stale_ids))
        except Exception as exc:  # 清理失败不影响本次结果，下轮重抽会再试
            logger.warning("graph stale duplicate purge skipped (non-fatal): %s", exc)

        # Physical purge: drop only outright rejects. `pending`（前端“未挂接”）
        # 是数据保留态——资产库展示 active+pending，人工补一条关系或修改
        # 结构后由 _refresh_graph_attachment 重新结算；业务同步只推送
        # active 行。这里绝不能顺手删 pending，否则未挂接数据连同补挂入口
        # 一起消失。
        if bool(self._get_config("graph_purge_low_score", True)):
            with self.db.connect() as conn:
                conn.execute(
                    "DELETE FROM kg_nodes WHERE doc_id = ? AND status = 'rejected'",
                    (doc_id,),
                )
                conn.execute(
                    "DELETE FROM kg_relationships WHERE doc_id = ? AND status = 'rejected'",
                    (doc_id,),
                )

        logger.info(
            "graph persist doc=%s nodes=%d (active=%d pending=%d rejected=%d) rels=%d (active=%d rejected=%d)",
            doc_id, len(nodes),
            sum(1 for n in nodes if n["status"] == "active"),
            sum(1 for n in nodes if n["status"] == "pending"),
            sum(1 for n in nodes if n["status"] == "rejected"),
            len(relationships),
            sum(1 for r in relationships if r["status"] == "active"),
            sum(1 for r in relationships if r["status"] == "rejected"),
        )
        return nodes, relationships

    def _cache_key(self, kind: str, doc_id: str, template_id: str, model: str, content_hash: str) -> str:
        return f"{kind}:{doc_id}:{template_id}:{model}:{content_hash}"

    def _cache_get(self, key: str) -> dict[str, Any] | None:
        val = self.extract_cache.get(key)
        if val is not None:
            # move to end (MRU)
            del self.extract_cache[key]
            self.extract_cache[key] = val
            return val
        try:
            with self.db.connect() as conn:
                row = conn.execute(
                    "SELECT result_json FROM extraction_cache WHERE cache_key = ?", (key,)
                ).fetchone()
                if row:
                    data = self.db.json_loads(row["result_json"])
                    if isinstance(data, dict):
                        self.extract_cache[key] = data
                        return data
        except Exception:
            pass
        return None

    def _cache_put(self, key: str, val: dict[str, Any]) -> None:
        cap = self.settings.llm_extract_cache_size
        if cap > 0:
            if key in self.extract_cache:
                del self.extract_cache[key]
            elif len(self.extract_cache) >= cap:
                self.extract_cache.pop(next(iter(self.extract_cache)))
            self.extract_cache[key] = val
        try:
            with self.db.connect() as conn:
                conn.execute(
                    "INSERT OR REPLACE INTO extraction_cache(cache_key, result_json, created_at) "
                    "VALUES (?, ?, ?)",
                    (key, self.db.json_dumps(val), utc_now()),
                )
        except Exception:
            pass

    def _split_text(self, text: str) -> list[str]:
        """Split a long document into overlapping segments for map-reduce (A4)."""
        limit = self._get_config("llm_max_input_chars", 15000)
        if len(text) <= limit:
            return [text]
        overlap = self._get_config("llm_extract_overlap", 2000)
        segments = []
        start = 0
        while start < len(text):
            end = min(start + limit, len(text))
            segments.append(text[start:end])
            if end >= len(text):
                break
            start = max(end - overlap, start + 1)
        return segments

    def _split_by_sections(self, text: str, limit: int | None = None) -> list[str]:
        """Split by markdown headings (## ...), merging small chapters so each
        segment stays under the per-call character budget. Chapters are kept
        whole whenever possible — cutting at heading boundaries preserves the
        semantic unit the template catalog maps to."""
        limit = limit if limit else self._get_config("llm_max_input_chars", 15000)
        if len(text) <= limit:
            return [text]
        parts = re.split(r"(?=^##\s)", text, flags=re.MULTILINE)
        segments: list[str] = []
        current = ""
        for part in parts:
            if not part.strip():
                continue
            if len(current) + len(part) <= limit:
                current += part
                continue
            if current:
                segments.append(current)
            current = part
            # A single oversized chapter is hard-split by window (rare).
            while len(current) > limit:
                segments.append(current[:limit])
                current = current[limit:]
        if current:
            segments.append(current)
        return segments or [text]

    # ── graph review workflow ──
    def merge_graph_nodes(
        self, source_id: str, target_id: str, also_dict_synonym: bool = False,
    ) -> dict[str, Any]:
        """人工合并同类型节点：source 并入 target（target 为主名称保留）。

        审核期发现同病异名节点（抽取归并漏掉的）在图谱页一键合并：
        - 关系端点全部改写到 target，自环删除，(doc, start, type, end)
          重复边去重；
        - 属性按"target 空缺取 source 值"合并，字典码保留命中方；
        - source 标记 merged_into=target、status='merged'（不物理删，溯源）；
        - 可选把 source 名称记入字典同义词——审核员在看见重复的此刻
          顺手沉淀字典，下一篇文档抽取期即自动归并（graph_auto_merge）。
        """
        if source_id == target_id:
            raise ValueError("源节点与目标节点相同")
        with self.db.connect() as conn:
            src = conn.execute("SELECT * FROM kg_nodes WHERE id = ?", (source_id,)).fetchone()
            tgt = conn.execute("SELECT * FROM kg_nodes WHERE id = ?", (target_id,)).fetchone()
            if src is None or tgt is None:
                raise ValueError("源/目标节点不存在")
            if src["merged_into"]:
                raise ValueError(f"源节点已合并过（into {src['merged_into']}）")
            if (src["label"] or "").strip() != (tgt["label"] or "").strip():
                raise ValueError("只能合并同类型节点")

            now = utc_now()
            tgt_name = str(tgt["name"] or "")
            # 合并前记下源节点上的边：合并后要把它们在业务库/Neo4j 里也取消同步，
            # 否则图谱里会同时存在 source 与 target 两份数据。
            affected_rel_ids = [r["id"] for r in conn.execute(
                "SELECT id FROM kg_relationships WHERE start_node_id = ? OR end_node_id = ?",
                (source_id, source_id)).fetchall()]
            # 1) 关系端点改写 + 自环清理
            migrated_start = conn.execute(
                "UPDATE kg_relationships SET start_node_id = ?, start_node_name = ? WHERE start_node_id = ?",
                (target_id, tgt_name, source_id),
            ).rowcount
            migrated_end = conn.execute(
                "UPDATE kg_relationships SET end_node_id = ?, end_node_name = ? WHERE end_node_id = ?",
                (target_id, tgt_name, source_id),
            ).rowcount
            loops = conn.execute(
                "DELETE FROM kg_relationships WHERE start_node_id = end_node_id"
            ).rowcount
            # (doc, start, type, end) 唯一：合并后出现的重复边只留一条
            dupes = conn.execute(
                "DELETE FROM kg_relationships WHERE id NOT IN ("
                " SELECT MIN(id) FROM kg_relationships"
                " GROUP BY doc_id, start_node_id, relation_type, end_node_id)"
            ).rowcount

            # 2) 属性合并（target 空缺补 source 值）+ 字典码保留 + 别名记录
            try:
                tgt_props = json.loads(tgt["properties_json"] or "{}")
            except (TypeError, ValueError):
                tgt_props = {}
            try:
                src_props = json.loads(src["properties_json"] or "{}")
            except (TypeError, ValueError):
                src_props = {}
            for key, value in (src_props or {}).items():
                if str(value or "").strip() and not str(tgt_props.get(key) or "").strip():
                    tgt_props[key] = value
            try:
                tgt_ev = json.loads(tgt["evidence_json"] or "{}")
            except (TypeError, ValueError):
                tgt_ev = {}
            try:
                src_ev = json.loads(src["evidence_json"] or "{}")
            except (TypeError, ValueError):
                src_ev = {}
            aliases = {str(a) for a in (tgt_ev.get("aliases") or [])}
            aliases |= {str(a) for a in (src_ev.get("aliases") or [])}
            if str(src["name"] or "").strip() and src["name"] != tgt_name:
                aliases.add(src["name"])
            tgt_ev["aliases"] = sorted(a for a in aliases if a)
            dict_code = str(tgt["dict_code"] or "") or str(src["dict_code"] or "")
            dict_term_code = str(tgt["dict_term_code"] or "") or str(src["dict_term_code"] or "")
            conn.execute(
                "UPDATE kg_nodes SET properties_json = ?, evidence_json = ?, dict_code = ?, "
                "dict_term_code = ?, updated_at = ? WHERE id = ?",
                (self.db.json_dumps(tgt_props), self.db.json_dumps(tgt_ev),
                 dict_code, dict_term_code, now, target_id),
            )
            # 3) source 标记合并（保留行，同步/列表按 merged 过滤）
            conn.execute(
                "UPDATE kg_nodes SET merged_into = ?, status = 'merged', updated_at = ? WHERE id = ?",
                (target_id, now, source_id),
            )

        # 3.1) 取消同步：源节点与其旧边在业务库置失效、Neo4j 删边/删孤立节点
        self._invalidate_business_rows([source_id, *affected_rel_ids])

        # 4) 可选：把源名称沉淀为字典同义词（有标准码才挂，防脏字典）
        dict_synonym_added = False
        if also_dict_synonym and dict_term_code and tgt_name:
            dict_synonym_added = self._add_dict_synonym(dict_code, dict_term_code, str(src["name"] or ""))

        return {
            "merged": source_id, "into": target_id, "canonical": tgt_name,
            "migrated_relationships": migrated_start + migrated_end,
            "removed_self_loops": loops,
            "deduplicated_relationships": dupes,
            "dict_synonym_added": dict_synonym_added,
        }

    def _add_dict_synonym(self, dict_code: str, term_code: str, synonym: str) -> bool:
        """把人工合并确认的同义词写入字典镜像（nlp_lexicon_terms.synonyms_json）。

        只在词条已有标准编码时挂靠；写入后失效匹配器缓存（行数不变，
        _built_rows 比对感知不到 synonyms 变化，必须显式置脏）。
        """
        synonym = (synonym or "").strip()
        if not synonym or not term_code:
            return False
        with self.db.connect() as conn:
            row = conn.execute(
                "SELECT id, term, synonyms_json FROM nlp_lexicon_terms WHERE code = ? LIMIT 1",
                (term_code,),
            ).fetchone()
            if row is None:
                return False
            try:
                synonyms = json.loads(row["synonyms_json"] or "[]")
            except (TypeError, ValueError):
                synonyms = []
            if synonym == row["term"] or synonym in synonyms:
                return False
            synonyms.append(synonym)
            conn.execute(
                "UPDATE nlp_lexicon_terms SET synonyms_json = ?, updated_at = ? WHERE id = ?",
                (json.dumps(synonyms, ensure_ascii=False), utc_now(), row["id"]),
            )
        try:
            self._dict_matcher_reset()
        except Exception:
            pass
        return True

    def _dict_matcher_reset(self) -> None:
        """Invalidate the cached dict matcher so new synonyms take effect.

        抽取路径每次 new DictMatcher 都从镜像表重建，无需失效；只有
        app.api.dict 的进程级单例持有旧自动机，置空让它下次重建。
        """
        from app.api import dict as dict_api  # noqa: PLC0415

        dict_api._matcher = None

    # ── knowledge review workflow ──

    def approve_pending_knowledge(self, doc_id: str, item_ids: list[str] | None = None) -> dict[str, int]:
        """Flip pending knowledge items of a doc to active (approved).

        If `item_ids` is None, every pending item of the doc is approved.
        Only approved (active) items may later be synced to the business DB.
        """
        now = utc_now()
        with self.db.connect() as conn:
            if item_ids:
                placeholders = ",".join("?" * len(item_ids))
                approved = conn.execute(
                    f"UPDATE knowledge_items SET status = 'active', updated_at = ? "
                    f"WHERE doc_id = ? AND status = 'pending' AND id IN ({placeholders})",
                    (now, doc_id, *item_ids),
                ).rowcount or 0
            else:
                approved = conn.execute(
                    "UPDATE knowledge_items SET status = 'active', updated_at = ? "
                    "WHERE doc_id = ? AND status = 'pending'",
                    (now, doc_id),
                ).rowcount or 0
        return {"approved_items": int(approved)}

    def reject_pending_knowledge(self, doc_id: str, item_ids: list[str] | None = None) -> dict[str, int]:
        """Discard pending knowledge items (and their sections).

        If `item_ids` is None, every pending item of the doc is removed.
        Approved items are never touched.
        """
        with self.db.connect() as conn:
            if item_ids:
                placeholders = ",".join("?" * len(item_ids))
                where = f"doc_id = ? AND status = 'pending' AND id IN ({placeholders})"
                params: tuple[Any, ...] = (doc_id, *item_ids)
            else:
                where = "doc_id = ? AND status = 'pending'"
                params = (doc_id,)
            deleted_sections = conn.execute(
                f"DELETE FROM knowledge_sections WHERE knowledge_id IN "
                f"(SELECT id FROM knowledge_items WHERE {where})",
                params,
            ).rowcount or 0
            deleted_items = conn.execute(
                f"DELETE FROM knowledge_items WHERE {where}", params,
            ).rowcount or 0
        return {"deleted_items": int(deleted_items), "deleted_sections": int(deleted_sections)}

    # ── cascade & per-row delete ──

    def _invalidate_business_rows(self, local_ids: list[str], doc_title: str | None = None) -> dict:
        """删除知识图谱实体前通知业务库：置 ``VALID_FLAG=0, SYNC_STATUS=0``。

        只处理 business_sync_log 里有映射的实体，且**不删映射**——消费端靠它
        重试、对账脚本靠它定位业务行。Oracle 不可用/映射缺失时静默跳过，
        不阻断本地删除，由 scripts/reconcile_graph_sync.py 兜底。
        """
        ids = [str(x) for x in local_ids if str(x or "").strip()]
        if not ids:
            return {}
        try:
            with self.db.connect() as conn:
                hit = conn.execute(
                    "SELECT 1 FROM business_sync_log "
                    "WHERE entity_type IN ('kg_node','kg_relationship') "
                    f"AND local_id IN ({','.join('?' * len(ids))}) LIMIT 1",
                    ids,
                ).fetchone()
            if not hit and not doc_title:
                return {}
        except Exception:
            return {}
        try:
            if getattr(self, "_biz_sync_service", None) is None:
                from .business_sync_service import BusinessSyncService

                self._biz_sync_service = BusinessSyncService(self.db, self.settings)
            return self._biz_sync_service.invalidate_local_entities(ids, doc_title=doc_title) or {}
        except Exception as exc:  # 删除主流程不能被业务库可用性阻塞
            logger.warning("business invalidation failed (%d ids): %s", len(ids), exc)
            return {}

    def delete_document_cascade(self, doc_id: str) -> dict[str, int]:
        """Hard-delete every knowledge / graph artefact tied to a document.

        Knowledge property chunks (id = `<kid>_prop_<pid>`) are not in
        `knowledge_sections` and become orphans here — acceptable for MVP
        because their `source_id` no longer points anywhere in SQLite, so
        search results won't surface them.
        """
        graph_stats: dict = {}
        with self.db.connect() as conn:
            doc_row = conn.execute("SELECT title FROM documents WHERE id = ?", (doc_id,)).fetchone()
            doc_title = str(doc_row["title"] or "") if doc_row else ""
            section_ids = [r["id"] for r in conn.execute(
                "SELECT id FROM knowledge_sections WHERE knowledge_id IN "
                "(SELECT id FROM knowledge_items WHERE doc_id = ?)", (doc_id,),
            ).fetchall()]
            node_ids = [r["id"] for r in conn.execute(
                "SELECT id FROM kg_nodes WHERE doc_id = ?", (doc_id,),
            ).fetchall()]
            rel_ids = [r["id"] for r in conn.execute(
                "SELECT id FROM kg_relationships WHERE doc_id = ?", (doc_id,),
            ).fetchall()]
            item_ids = [r["id"] for r in conn.execute(
                "SELECT id FROM knowledge_items WHERE doc_id = ?", (doc_id,),
            ).fetchall()]
            # 图谱实体先通知业务库置失效；business_sync_log 映射保留，供消费端
            # 重试与对账脚本定位（knowledge 条目暂不做删除传播，映射照旧清理）。
            # 带文档标题：重抽/重传留下的旧批次没有映射，只能按标题兜底扫出来，
            # 否则 Oracle 侧"看起来删了"、Neo4j 侧还留着（用户报的问题）。
            graph_stats = self._invalidate_business_rows(node_ids + rel_ids, doc_title=doc_title)
            if item_ids:
                ph = ",".join("?" * len(item_ids))
                try:
                    conn.execute(f"DELETE FROM business_sync_log WHERE local_id IN ({ph})", item_ids)
                except Exception:
                    pass

            d_sections = conn.execute(
                "DELETE FROM knowledge_sections WHERE knowledge_id IN "
                "(SELECT id FROM knowledge_items WHERE doc_id = ?)", (doc_id,),
            ).rowcount or 0
            d_items = conn.execute(
                "DELETE FROM knowledge_items WHERE doc_id = ?", (doc_id,),
            ).rowcount or 0
            d_nodes = conn.execute("DELETE FROM kg_nodes WHERE doc_id = ?", (doc_id,)).rowcount or 0
            # 关系按两端也清一遍：doc_id 为空/不一致的悬挂关系（历史数据、人工
            # 合并产物）不会随节点删除消失，留着下次同步就把已删实体写回业务库。
            if node_ids:
                ph = ",".join("?" * len(node_ids))
                d_rels = conn.execute(
                    f"DELETE FROM kg_relationships WHERE doc_id = ? "
                    f"OR start_node_id IN ({ph}) OR end_node_id IN ({ph})",
                    (doc_id, *node_ids, *node_ids),
                ).rowcount or 0
            else:
                d_rels = conn.execute(
                    "DELETE FROM kg_relationships WHERE doc_id = ?", (doc_id,),
                ).rowcount or 0

            # 任务记录：多文档任务要等它引用的文档全删完才清，否则会丢掉
            # 其它文档的抽取历史。doc_ids_json 由 task_service 补充建列，
            # 只起过 KnowledgeCenterService 的库里可能还没有。
            surviving_docs = {r["id"] for r in conn.execute("SELECT id FROM documents").fetchall()}
            job_cols = {r["name"] for r in conn.execute(
                "PRAGMA table_info(knowledge_extraction_jobs)").fetchall()}
            if "doc_ids_json" in job_cols:
                job_rows = conn.execute(
                    "SELECT id, doc_id, doc_ids_json FROM knowledge_extraction_jobs "
                    "WHERE doc_id = ? OR instr(COALESCE(doc_ids_json, ''), ?) > 0",
                    (doc_id, f'"{doc_id}"'),
                ).fetchall()
            else:
                job_rows = conn.execute(
                    "SELECT id, doc_id, '' AS doc_ids_json FROM knowledge_extraction_jobs WHERE doc_id = ?",
                    (doc_id,),
                ).fetchall()
            job_ids: list[str] = []
            for job in job_rows:
                try:
                    referenced = json.loads(job["doc_ids_json"] or "[]") or [job["doc_id"]]
                except (TypeError, ValueError):
                    referenced = [job["doc_id"]]
                if [d for d in referenced if d != doc_id and d in surviving_docs]:
                    continue
                job_ids.append(job["id"])
            d_jobs = 0
            if job_ids:
                ph = ",".join("?" * len(job_ids))
                d_jobs = conn.execute(
                    f"DELETE FROM knowledge_extraction_jobs WHERE id IN ({ph})", job_ids,
                ).rowcount or 0
            # 抽取缓存：键形如 `<kind>:<doc_id>:<模板>:<模型>:<哈希>`
            d_cache = conn.execute(
                "DELETE FROM extraction_cache WHERE instr(cache_key, ?) > 0",
                (f":{doc_id}:",),
            ).rowcount or 0
        vector_ids = section_ids + node_ids + rel_ids
        deleted_vectors = self.vector_service.delete_by_ids(vector_ids) if self.vector_service else 0
        stats = {
            "deleted_sections": int(d_sections),
            "deleted_knowledge_items": int(d_items),
            "deleted_kg_nodes": int(d_nodes),
            "deleted_kg_relationships": int(d_rels),
            "deleted_extraction_jobs": int(d_jobs),
            "deleted_cache_rows": int(d_cache),
            "deleted_vectors": int(deleted_vectors),
        }
        # 业务库 / Neo4j 侧的删除传播结果（Oracle 不可用不影响本地删除）。
        for key in ("invalidated_nodes", "invalidated_relationships", "failed",
                    "neo_deleted_nodes", "neo_deleted_relationships", "neo_skipped",
                    "neo_left_nodes", "neo_left_relationships"):
            stats[f"graph_{key}"] = int(graph_stats.get(key) or 0) if graph_stats else 0
        return stats

    def delete_knowledge_item(self, item_id: str) -> dict[str, int]:
        """Delete a single knowledge_item + its sections + section vector chunks."""
        with self.db.connect() as conn:
            if not conn.execute("SELECT 1 FROM knowledge_items WHERE id = ?", (item_id,)).fetchone():
                raise KeyError(f"Knowledge item not found: {item_id}")
            section_ids = [r["id"] for r in conn.execute(
                "SELECT id FROM knowledge_sections WHERE knowledge_id = ?", (item_id,),
            ).fetchall()]
            try:
                conn.execute("DELETE FROM business_sync_log WHERE local_id = ? AND entity_type = 'knowledge'", (item_id,))
            except Exception:
                pass
            d_sections = conn.execute("DELETE FROM knowledge_sections WHERE knowledge_id = ?", (item_id,)).rowcount or 0
            d_items = conn.execute("DELETE FROM knowledge_items WHERE id = ?", (item_id,)).rowcount or 0
        deleted_vectors = self.vector_service.delete_by_ids(section_ids) if self.vector_service else 0
        return {"deleted_sections": int(d_sections), "deleted_knowledge_items": int(d_items), "deleted_vectors": int(deleted_vectors)}

    def delete_kg_node(self, node_id: str) -> dict[str, int]:
        """Delete a single kg_node + its relationships (active + pending) + vector chunks."""
        with self.db.connect() as conn:
            node = conn.execute("SELECT doc_id FROM kg_nodes WHERE id = ?", (node_id,)).fetchone()
            if not node:
                raise KeyError(f"KG node not found: {node_id}")
            rel_ids = [r["id"] for r in conn.execute(
                "SELECT id FROM kg_relationships WHERE start_node_id = ? OR end_node_id = ?", (node_id, node_id),
            ).fetchall()]
            self._invalidate_business_rows([node_id] + rel_ids)
            d_rels = conn.execute(
                "DELETE FROM kg_relationships WHERE start_node_id = ? OR end_node_id = ?", (node_id, node_id),
            ).rowcount or 0
            d_nodes = conn.execute("DELETE FROM kg_nodes WHERE id = ?", (node_id,)).rowcount or 0
            # 删节点会带走它的边，可能让其邻居失去挂靠：重算该文件状态
            if node["doc_id"]:
                self._refresh_graph_attachment(node["doc_id"], conn)
        deleted_vectors = self.vector_service.delete_by_ids([node_id, *rel_ids]) if self.vector_service else 0
        return {"deleted_kg_nodes": int(d_nodes), "deleted_kg_relationships": int(d_rels), "deleted_vectors": int(deleted_vectors)}

    def delete_kg_relationship(self, rel_id: str) -> dict[str, int]:
        with self.db.connect() as conn:
            rel = conn.execute("SELECT doc_id FROM kg_relationships WHERE id = ?", (rel_id,)).fetchone()
            if not rel:
                raise KeyError(f"KG relationship not found: {rel_id}")
            self._invalidate_business_rows([rel_id])
            d = conn.execute("DELETE FROM kg_relationships WHERE id = ?", (rel_id,)).rowcount or 0
            # 关系删掉可能让节点失去唯一挂靠：重新结算该文件的状态，
            # 断开的主干/叶子回到“未挂接”（数据保留，等人工补关系）。
            demoted = self._refresh_graph_attachment(rel["doc_id"], conn) if rel["doc_id"] else 0
        deleted_vectors = self.vector_service.delete_by_ids([rel_id]) if self.vector_service else 0
        return {"deleted_kg_relationships": int(d), "deleted_vectors": int(deleted_vectors),
                "attachment_changed": int(demoted)}

    def purge_orphan_graph(self, apply: bool = False) -> dict[str, int]:
        """清理无主图谱节点 + 悬空关系（可 dry-run）。

        无主 = ``doc_id`` 为空、或指向已不存在的文档——典型来源是绕过服务
        直接写库的种子脚本（如 scripts/import_exam_basis_seeds.py）和历史
        数据的 doc_id 丢失。它们不属于任何文档，按文档级联删除永远碰不到，
        于是"文档删完了，图谱节点实例里还剩 N 条"。

        只删**没有被任何存活关系引用**的无主节点：仍挂在有效边上的节点是
        别的文档在用的概念节点，删了会连带毁掉那些图。悬空关系（任一端节点
        已不存在）先删——它们还会把已删实体重新同步回业务库。

        删除前先走业务库传播（Oracle 置失效 + Neo4j 删边/孤立节点）。
        ``apply=False`` 只统计不落库。
        """
        with self.db.connect() as conn:
            doc_ids = {r["id"] for r in conn.execute("SELECT id FROM documents").fetchall()}
            node_rows = conn.execute("SELECT id, doc_id FROM kg_nodes").fetchall()
            rel_rows = conn.execute(
                "SELECT id, start_node_id, end_node_id FROM kg_relationships").fetchall()
        node_ids = {r["id"] for r in node_rows}
        orphan_nodes = {r["id"] for r in node_rows
                        if not r["doc_id"] or str(r["doc_id"]) not in doc_ids}
        dangling = {r["id"] for r in rel_rows
                    if r["start_node_id"] not in node_ids or r["end_node_id"] not in node_ids}
        live_rels = [r for r in rel_rows if r["id"] not in dangling]
        referenced = {r["start_node_id"] for r in live_rels} | {r["end_node_id"] for r in live_rels}
        drop_nodes = sorted(orphan_nodes - referenced)
        stats = {
            "orphan_nodes": len(drop_nodes),
            "orphan_nodes_kept": len(orphan_nodes) - len(drop_nodes),
            "dangling_relationships": len(dangling),
            "deleted_nodes": 0, "deleted_relationships": 0, "deleted_vectors": 0,
        }
        if not apply or (not drop_nodes and not dangling):
            return stats
        try:
            self._invalidate_business_rows(drop_nodes + sorted(dangling))
        except Exception as exc:  # 清理不能被业务库可用性阻塞
            logger.warning("orphan graph invalidation failed: %s", exc)
        with self.db.connect() as conn:
            if dangling:
                ph = ",".join("?" * len(dangling))
                stats["deleted_relationships"] = conn.execute(
                    f"DELETE FROM kg_relationships WHERE id IN ({ph})", tuple(dangling),
                ).rowcount or 0
            if drop_nodes:
                ph = ",".join("?" * len(drop_nodes))
                stats["deleted_nodes"] = conn.execute(
                    f"DELETE FROM kg_nodes WHERE id IN ({ph})", tuple(drop_nodes),
                ).rowcount or 0
        ids = drop_nodes + sorted(dangling)
        if self.vector_service and ids:
            stats["deleted_vectors"] = int(self.vector_service.delete_by_ids(ids) or 0)
        logger.info("orphan graph purged: %s", stats)
        return stats

    def update_knowledge_item(self, item_id: str, title: str | None = None, content: dict[str, Any] | None = None) -> dict[str, Any]:
        with self.db.connect() as conn:
            row = conn.execute("SELECT * FROM knowledge_items WHERE id = ?", (item_id,)).fetchone()
            if not row:
                raise KeyError(f"Knowledge item not found: {item_id}")
            current_title = title if title is not None else row["title"]
            current_content = self.db.json_loads(row["content_json"], {}) or {}
            if content is not None:
                current_content.update(content)
            now = utc_now()
            # Recalculate quality_score and quality_flags on update
            spec = {}
            template_id = row["template_id"] if "template_id" in row.keys() else None
            if template_id:
                tpl_row = conn.execute("SELECT payload_json FROM knowledge_templates WHERE id = ?", (template_id,)).fetchone()
                if tpl_row:
                    spec = self.db.json_loads(tpl_row["payload_json"], {}) or {}
            quality_score, quality_flags = self._knowledge_quality(
                spec, current_title, current_title,
                current_content.get("properties") or {},
                current_content.get("content") or {},
            )
            conn.execute(
                "UPDATE knowledge_items SET title = ?, content_json = ?, quality_score = ?, quality_flags = ?, updated_at = ? WHERE id = ?",
                (current_title, self.db.json_dumps(current_content), quality_score, self.db.json_dumps(quality_flags), now, item_id),
            )
            if content and "content" in content and isinstance(content["content"], dict):
                for sid, text in content["content"].items():
                    conn.execute(
                        "UPDATE knowledge_sections SET content = ? WHERE knowledge_id = ? AND section_id = ?",
                        (str(text), item_id, str(sid)),
                    )
            updated_row = dict(conn.execute("SELECT * FROM knowledge_items WHERE id = ?", (item_id,)).fetchone())
            updated_row["content"] = self.db.json_loads(updated_row.pop("content_json"), {})
            return updated_row

    def update_kg_node(
        self,
        node_id: str,
        name: str | None = None,
        label: str | None = None,
        code: str | None = None,
        properties: dict[str, Any] | None = None,
        status: str | None = None,
    ) -> dict[str, Any]:
        with self.db.connect() as conn:
            row = conn.execute("SELECT * FROM kg_nodes WHERE id = ?", (node_id,)).fetchone()
            if not row:
                raise KeyError(f"KG node not found: {node_id}")
            old_name = row["name"]
            new_name = name.strip() if name is not None and name.strip() else row["name"]
            new_label = label.strip() if label is not None and label.strip() else row["label"]
            new_code = code if code is not None else row["code"]
            new_status = status if status is not None else row["status"]

            curr_props = self.db.json_loads(row["properties_json"], {}) or {}
            if properties is not None:
                curr_props = dict(properties)
            # 溯源联动：人工改值的属性不再是抽取原文的产物，对应
            # evidence 条目作废（改写值=人工断言，保留旧 span 会误导
            # 审核与同步）。值未变的条目保留；非结构化旧格式不动。
            evidence_doc = self.db.json_loads(row["evidence_json"], {}) or {}
            if properties is not None and isinstance(evidence_doc, dict) and evidence_doc.get("properties"):
                old_props = self.db.json_loads(row["properties_json"], {}) or {}
                changed = {
                    pid for pid, val in (properties or {}).items()
                    if str(val or "").strip() != str(old_props.get(pid) or "").strip()
                }
                kept_spans = {
                    pid: span for pid, span in evidence_doc["properties"].items()
                    if pid not in changed
                }
                if kept_spans != evidence_doc["properties"]:
                    evidence_doc["properties"] = kept_spans
                    conn.execute(
                        "UPDATE kg_nodes SET evidence_json = ? WHERE id = ?",
                        (self.db.json_dumps(evidence_doc), node_id),
                    )
            now = utc_now()
            # Recalculate quality_score and quality_flags on update
            all_classes: list[dict[str, Any]] = []
            for tpl in conn.execute("SELECT payload_json FROM knowledge_templates WHERE template_type = 'graph'").fetchall():
                p = self.db.json_loads(tpl["payload_json"], {}) or {}
                nc = p.get("node_classes") or p.get("nodeClasses") or []
                if isinstance(nc, list):
                    all_classes.extend(nc)
            expected_map = self._class_expected_props(all_classes)
            # 质量分只由身份/内容/证据决定，边数不参与（入图资格在 status）。
            dict_term = new_code if code is not None else row["dict_term_code"]
            # 人工改码/改类别时字典身份跟着换：否则节点会带着新码、旧字典归属，
            # 同步出去 dictCode 与编码不是同一本字典的码。码被清空则身份也清空。
            dict_code = row["dict_code"]
            if code is not None or label is not None:
                from app.services import dict_bindings

                binding = (
                    dict_bindings.binding_for(self.db, new_label)
                    if str(dict_term or "").strip()
                    else None
                )
                dict_code = (binding.dict_code if binding else "") or ""
            has_code = bool(
                str(dict_term or "").strip() or str(curr_props.get("code") or "").strip()
            )
            mention = evidence_doc.get("mention") if isinstance(evidence_doc, dict) else None
            has_evidence = bool(str((mention or {}).get("quote") or "").strip())
            quality_score, quality_flags, score_detail = self._graph_node_quality(
                new_label, curr_props, expected_map,
                has_code=has_code,
                has_evidence=has_evidence,
                codable=self._dict_codable_label(new_label),
                min_score=float(self._get_config("graph_min_node_quality", 0.6)),
                reject_score=float(self._get_config("graph_reject_node_quality", 0.3)),
            )
            # 手工编辑编码：code 列与字典编码列同步——列表/抽屉/业务同步
            # 都以 dict_term_code 为权威展示，只写 code 会让编号"改完又跳回"。
            conn.execute(
                "UPDATE kg_nodes SET name = ?, label = ?, code = ?, properties_json = ?, status = ?, "
                "quality_score = ?, quality_flags = ?, score_detail_json = ?, dict_term_code = ?, "
                "dict_code = ?, updated_at = ? WHERE id = ?",
                (new_name, new_label, new_code, self.db.json_dumps(curr_props), new_status,
                 quality_score, self.db.json_dumps(quality_flags), self.db.json_dumps(score_detail),
                 dict_term, dict_code, now, node_id),
            )
            if new_name != old_name:
                conn.execute(
                    "UPDATE kg_relationships SET start_node_name = ?, updated_at = ? WHERE start_node_id = ? OR start_node_name = ?",
                    (new_name, now, node_id, old_name),
                )
                conn.execute(
                    "UPDATE kg_relationships SET end_node_name = ?, updated_at = ? WHERE end_node_id = ? OR end_node_name = ?",
                    (new_name, now, node_id, old_name),
                )
            # 改标签可能改变主干归属（叶子↔主干）：按挂靠规则重算本文件状态。
            # 人工显式指定 status 时不覆盖。
            if status is None:
                self._refresh_graph_attachment(row["doc_id"], conn, keep_ids={node_id})
            updated_row = conn.execute("SELECT * FROM kg_nodes WHERE id = ?", (node_id,)).fetchone()
            if updated_row is None:
                # 本次编辑让节点失去唯一挂接 → 已按"未挂接即删除"策略删掉。
                # 这里必须显式报错，不能返回空（否则调用方拿到 None 会崩在更远的地方）。
                raise KeyError(
                    "该节点在本次修改后不再挂接到任何已入图疾病，已按策略删除"
                )
            updated_row = dict(updated_row)
            updated_row["properties"] = self.db.json_loads(updated_row.pop("properties_json"), {})
            return updated_row

    def _validate_relationship_properties(
        self, conn: Any, relation_type: str, start_id: str, end_id: str, properties: dict[str, Any],
    ) -> None:
        if not properties:
            return
        labels = {
            row["id"]: row["label"] for row in conn.execute(
                "SELECT id, label FROM kg_nodes WHERE id IN (?, ?)", (start_id, end_id),
            )
        }
        schemas = {}
        for row in conn.execute(
            "SELECT payload_json FROM kg_relation_templates WHERE relation_code = ? "
            "ORDER BY (template_id LIKE 'tpl_biz_%') DESC, template_id",
            (relation_type,),
        ):
            template = self.db.json_loads(row["payload_json"], {})
            schemas.setdefault(relation_template_key(template), relation_property_schema(template))
        fields = relation_fields_for_edge(
            schemas, relation_type, labels.get(start_id, ""), labels.get(end_id, ""),
        ) or {}
        for code, schema in fields.items():
            if code in properties and not valid_relation_property(properties[code], schema):
                raise ValueError(f"关系属性「{schema['description']}」的值无效")

    def update_kg_relationship(
        self,
        rel_id: str,
        relation_name: str | None = None,
        relation_type: str | None = None,
        properties: dict[str, Any] | None = None,
        status: str | None = None,
    ) -> dict[str, Any]:
        with self.db.connect() as conn:
            row = conn.execute("SELECT * FROM kg_relationships WHERE id = ?", (rel_id,)).fetchone()
            if not row:
                raise KeyError(f"KG relationship not found: {rel_id}")
            new_name = relation_name.strip() if relation_name is not None and relation_name.strip() else row["relation_name"]
            new_type = relation_type.strip() if relation_type is not None and relation_type.strip() else row["relation_type"]
            new_status = status if status is not None else row["status"]
            curr_props = self.db.json_loads(row["properties_json"], {}) or {}
            if properties is not None:
                curr_props = dict(properties)
                self._validate_relationship_properties(
                    conn, new_type, row["start_node_id"], row["end_node_id"], curr_props,
                )
            now = utc_now()
            conn.execute(
                "UPDATE kg_relationships SET relation_name = ?, relation_type = ?, properties_json = ?, status = ?, updated_at = ? WHERE id = ?",
                (new_name, new_type, self.db.json_dumps(curr_props), new_status, now, rel_id),
            )
            if new_status != row["status"] and row["doc_id"]:
                # 关系启停会改变连通性：重算该文件节点的入图资格
                self._refresh_graph_attachment(row["doc_id"], conn)
            updated_row = dict(conn.execute("SELECT * FROM kg_relationships WHERE id = ?", (rel_id,)).fetchone())
            updated_row["properties"] = self.db.json_loads(updated_row.pop("properties_json"), {})
            return updated_row

    def create_kg_relationship(self, payload: dict[str, Any]) -> dict[str, Any]:
        now = utc_now()
        rel_id = f"rel_{uuid.uuid4().hex[:12]}"
        with self.db.connect() as conn:
            relation_type = payload.get("relation_type") or "RELATED_TO"
            properties = payload.get("properties") or {}
            self._validate_relationship_properties(
                conn, relation_type, payload["start_node_id"], payload["end_node_id"], properties,
            )
            conn.execute(
                "INSERT INTO kg_relationships(id, doc_id, start_node_id, start_node_name, end_node_id, end_node_name, relation_type, relation_name, properties_json, status, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    rel_id,
                    payload.get("doc_id"),
                    payload["start_node_id"],
                    payload["start_node_name"],
                    payload["end_node_id"],
                    payload["end_node_name"],
                    relation_type,
                    payload.get("relation_name") or payload.get("relation_type") or "关联",
                    self.db.json_dumps(properties),
                    payload.get("status") or "pending",
                    now,
                    now,
                ),
            )
            # 手工加关系是人工断言：active 边落地后按挂靠规则重算该文件的
            # 节点状态——原来孤立的叶子/主干可能因此获得入图资格。
            doc_id = payload.get("doc_id")
            if doc_id and (payload.get("status") or "pending") == "active":
                self._refresh_graph_attachment(doc_id, conn)
            row = dict(conn.execute("SELECT * FROM kg_relationships WHERE id = ?", (rel_id,)).fetchone())
            row["properties"] = self.db.json_loads(row.pop("properties_json"), {})
            return row


    # ── listing / search ──

    def get_disease_graph(self, node_id: str) -> dict[str, Any]:
        def disease_code(node: dict[str, Any]) -> str:
            props = self.db.json_loads(node["properties_json"], {})
            if not isinstance(props, dict):
                props = {}
            return next(
                (str(value).strip() for value in (
                    node["dict_term_code"], node["code"], props.get("code"),
                    props.get("dictTermCode"), props.get("icd10"),
                ) if value is not None and str(value).strip()),
                "",
            )

        with self.db.connect() as conn:
            node = conn.execute(
                "SELECT * FROM kg_nodes WHERE id = ? AND lower(label) = 'disease' AND status = 'active'",
                (node_id,),
            ).fetchone()
            if node is None:
                raise KeyError(node_id)
            code = disease_code(dict(node))
            disease_nodes = [{key: node[key] for key in ("id", "name", "doc_id")}]
            if code:
                candidates = conn.execute(
                    "SELECT id, name, doc_id, dict_term_code, code, properties_json FROM kg_nodes "
                    "WHERE lower(label) = 'disease' AND status = 'active' AND id <> ? ORDER BY doc_id, id",
                    (node_id,),
                )
                disease_nodes.extend(
                    {key: row[key] for key in ("id", "name", "doc_id")}
                    for row in candidates if disease_code(dict(row)) == code
                )
            rows = conn.execute(
                """
                WITH disease_ids AS (SELECT value AS id FROM json_each(?)),
                links AS (
                    SELECT r.*, r.end_node_id AS related_id, r.start_node_name AS disease_name,
                           'outbound' AS direction
                    FROM kg_relationships r JOIN disease_ids d ON d.id = r.start_node_id
                    WHERE r.status = 'active'
                    UNION ALL
                    SELECT r.*, r.start_node_id AS related_id, r.end_node_name AS disease_name,
                           'inbound' AS direction
                    FROM kg_relationships r JOIN disease_ids d ON d.id = r.end_node_id
                    WHERE r.status = 'active' AND r.start_node_id NOT IN (SELECT id FROM disease_ids)
                )
                SELECT links.id, links.doc_id, links.disease_name, links.direction,
                       links.relation_type, links.relation_name, links.evidence_json,
                       related.id AS node_id, related.name AS node_name, related.label AS node_label,
                       related.doc_id AS node_doc_id
                FROM links JOIN kg_nodes related ON related.id = links.related_id
                WHERE related.status = 'active'
                ORDER BY links.doc_id, related.label, related.name, links.id
                """,
                (self.db.json_dumps([item["id"] for item in disease_nodes]),),
            ).fetchall()

        related = []
        for row in rows:
            item = dict(row)
            evidence = self.db.json_loads(item.pop("evidence_json"), {}) or {}
            if isinstance(evidence, list):
                evidence = {"quote": str(evidence[0])} if evidence else {}
            item["evidence"] = evidence if isinstance(evidence, dict) else {}
            related.append(item)
        return {"disease_code": code, "disease_nodes": disease_nodes, "related": related}

    def list_generated(self, page: int = 1, page_size: int = 50) -> dict[str, Any]:
        offset = (max(1, page) - 1) * page_size
        with self.db.connect() as conn:
            # 排序 = 审核优先级：可疑项优先（见 NODE_RISK_ORDER），同级按质量分升序。
            knowledge_items = [dict(row) for row in conn.execute(f"SELECT * FROM knowledge_items ORDER BY {self.ITEM_RISK_ORDER} LIMIT ? OFFSET ?", (page_size, offset)).fetchall()]
            sections = [dict(row) for row in conn.execute("SELECT * FROM knowledge_sections ORDER BY sort_no LIMIT ? OFFSET ?", (page_size * 3, offset)).fetchall()]
            active_nodes = [dict(row) for row in conn.execute(f"SELECT * FROM kg_nodes WHERE status = 'active' ORDER BY {self.NODE_RISK_ORDER} LIMIT ? OFFSET ?", (page_size, offset)).fetchall()]
            active_rels = [dict(row) for row in conn.execute(f"SELECT * FROM kg_relationships WHERE status = 'active' ORDER BY {self.REL_RISK_ORDER} LIMIT ? OFFSET ?", (page_size, offset)).fetchall()]
            
            try:
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS business_sync_log (
                        local_id TEXT NOT NULL,
                        entity_type TEXT NOT NULL,
                        business_table TEXT NOT NULL,
                        business_id TEXT NOT NULL,
                        batch_id TEXT,
                        synced_at TEXT NOT NULL,
                        PRIMARY KEY (local_id, entity_type)
                    )
                    """
                )
                sync_rows = conn.execute("SELECT local_id, entity_type, synced_at FROM business_sync_log").fetchall()
                sync_log_map = {(r["local_id"], r["entity_type"]): r["synced_at"] for r in sync_rows}
            except Exception:
                sync_log_map = {}

        for item in knowledge_items:
            content = self.db.json_loads(item.pop("content_json"), {})
            if not isinstance(content, dict):
                content = {}
            content.setdefault("properties", {})
            content.setdefault("catalog", [])
            content.setdefault("content", {})
            item["content"] = content
            item["is_synced"] = (item["id"], "knowledge") in sync_log_map or (item["id"], "knowledge_item") in sync_log_map
            item["synced_at"] = sync_log_map.get((item["id"], "knowledge")) or sync_log_map.get((item["id"], "knowledge_item"))
        for node in active_nodes:
            node["properties"] = self.db.json_loads(node.pop("properties_json"), {})
            # 分项明细：前端展示“身份/内容/证据”三段分，不再猜公式
            node["score_detail"] = self.db.json_loads(node.pop("score_detail_json", "{}"), {}) or {}
            node["is_synced"] = (node["id"], "kg_node") in sync_log_map
            node["synced_at"] = sync_log_map.get((node["id"], "kg_node"))
        # 依据出处要能落到原文档：证据 span 只带页码/章节，文档名从 documents 补，
        # 否则审核页只看到章节标题（如「1 STEMI 早期快速诊断」），像一篇独立文档。
        doc_title_map: dict[str, str] = {}
        try:
            # conn 在 with 块结束时已关闭；这里必须开新连接，否则查询抛
            # ProgrammingError 被兜底吞掉，doc_title 恒为空——审核页只剩页码。
            with self.db.connect() as doc_conn:
                for row in doc_conn.execute("SELECT id, title, filename FROM documents").fetchall():
                    fname = str(row["filename"] or "")
                    doc_title_map[row["id"]] = str(row["title"] or "").strip() or fname.rsplit(".", 1)[0]
        except Exception:
            doc_title_map = {}
        for rel in active_rels:
            rel["properties"] = self.db.json_loads(rel.pop("properties_json"), {})
            rel["doc_title"] = doc_title_map.get(str(rel.get("doc_id") or "")) or ""
            rel["is_synced"] = (rel["id"], "kg_relationship") in sync_log_map
            rel["synced_at"] = sync_log_map.get((rel["id"], "kg_relationship"))

        synced_knowledge_count = sum(1 for item in knowledge_items if item.get("is_synced"))
        synced_nodes_count = sum(1 for node in active_nodes if node.get("is_synced"))
        synced_rels_count = sum(1 for rel in active_rels if rel.get("is_synced"))

        return {
            "knowledge_items": knowledge_items,
            "knowledge_sections": sections,
            "kg_nodes": active_nodes,
            "kg_relationships": active_rels,
            "merged_knowledge_items": self.list_merged(page=page, page_size=page_size),
            "sync_stats": {
                "synced_knowledge_count": synced_knowledge_count,
                "synced_nodes_count": synced_nodes_count,
                "synced_relationships_count": synced_rels_count,
            },
        }

    # ── graph template storage ──

    @_serialized_merge
    def merge_documents(
        self,
        doc_ids: list[str],
        knowledge_template_id: str,
        knowledge_type: str,
    ) -> dict[str, Any]:
        """Merge per-document knowledge items into one record per logical item.

        Multi-document accuracy comes from provenance + conflict detection,
        not from feeding every document into one giant prompt.  Property and
        document-meta fields keep the first non-empty value in document order
        and record conflicts; content sections are concatenated (duplicates
        removed) so evidence from every source is preserved.
        """
        if not doc_ids:
            raise ValueError("at least one document is required")
        if not knowledge_template_id:
            raise ValueError("knowledge_template_id is required for merging")
        template = self.get_template(knowledge_template_id)
        spec = self._pick_knowledge_spec(template["payload"], knowledge_type)
        item_key = str(spec.get("item_key") or "").strip()

        placeholders = ",".join("?" * len(doc_ids))
        with self.db.connect() as conn:
            rows = conn.execute(
                f"SELECT id, doc_id, title, content_json FROM knowledge_items "
                f"WHERE doc_id IN ({placeholders}) AND template_id = ?",
                (*doc_ids, knowledge_template_id),
            ).fetchall()

        items_by_doc: dict[str, list[dict[str, Any]]] = {}
        for row in rows:
            items_by_doc.setdefault(row["doc_id"], []).append(dict(row))

        merged: dict[str, dict[str, Any]] = {}

        def merge_value(base: dict[str, str], incoming: dict[str, Any], conflicts: dict[str, list[str]], prefix: str) -> None:
            for key, raw in (incoming or {}).items():
                value = str(raw).strip() if raw is not None else ""
                if not value:
                    continue
                existing = base.get(key)
                if not existing:
                    base[key] = value
                elif existing != value:
                    # Accumulate every distinct value so a third source with a
                    # different value does not drop earlier conflict records.
                    conflict_key = f"{prefix}.{key}" if prefix else str(key)
                    seen = set(conflicts.get(conflict_key, [existing]))
                    seen.add(value)
                    conflicts[conflict_key] = sorted(seen)

        def merge_content(base: dict[str, str], incoming: dict[str, Any]) -> None:
            for key, raw in (incoming or {}).items():
                value = str(raw).strip() if raw is not None else ""
                if not value:
                    continue
                existing = base.get(key)
                if not existing:
                    base[key] = value
                elif value not in existing:
                    base[key] = f"{existing}\n{value}"

        for doc_id in doc_ids:
            for item in items_by_doc.get(doc_id, []):
                content = self.db.json_loads(item.get("content_json"), {})
                if not isinstance(content, dict):
                    content = {}
                key = str(content.get("item_key") or "single").strip() or "single"
                group = merged.setdefault(
                    key,
                    {
                        "properties": {},
                        "content": {},
                        "document_meta": {},
                        "conflicts": {},
                        "source_doc_ids": [],
                        "sources": [],
                    },
                )
                if doc_id not in group["source_doc_ids"]:
                    group["source_doc_ids"].append(doc_id)
                group["sources"].append(
                    {"doc_id": doc_id, "title": item.get("title") or "", "knowledge_id": item.get("id")}
                )
                merge_value(group["properties"], content.get("properties"), group["conflicts"], "properties")
                merge_content(group["content"], content.get("content"))
                merge_value(group["document_meta"], content.get("document_meta"), group["conflicts"], "document_meta")

        merge_group = f"{knowledge_template_id}:{knowledge_type or '9999'}"
        now = utc_now()

        persisted = 0
        with self.db.connect() as conn:
            conn.execute("DELETE FROM knowledge_merged_items WHERE merge_group = ?", (merge_group,))
            for key, group in merged.items():
                title = next(
                    (source.get("title") for source in group["sources"] if source.get("title")),
                    key,
                )
                content_json: dict[str, Any] = {
                    "properties": group["properties"],
                    "content": group["content"],
                    "document_meta": group["document_meta"],
                }
                if item_key:
                    content_json["item_key"] = key
                conn.execute(
                    "INSERT INTO knowledge_merged_items"
                    "(id, merge_group, merge_key, title, content_json, source_doc_ids_json, source_count, conflict_fields_json, status, created_at, updated_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'pending', ?, ?)",
                    (
                        f"merged_{uuid.uuid4().hex[:12]}",
                        merge_group,
                        key,
                        title,
                        self.db.json_dumps(content_json),
                        self.db.json_dumps(group["source_doc_ids"]),
                        len(group["source_doc_ids"]),
                        self.db.json_dumps(group["conflicts"]),
                        now,
                        now,
                    ),
                )
                persisted += 1

        return {
            "merge_group": merge_group,
            "merged_count": persisted,
            "source_doc_count": len(doc_ids),
            "conflict_count": sum(len(group["conflicts"]) for group in merged.values()),
        }

    def list_merged(
        self,
        merge_group: str | None = None,
        page: int = 1,
        page_size: int = 50,
    ) -> list[dict[str, Any]]:
        """List merged knowledge items, decoding JSON payloads."""
        offset = (max(1, page) - 1) * page_size
        sql = "SELECT * FROM knowledge_merged_items"
        args: list[Any] = []
        if merge_group:
            sql += " WHERE merge_group = ?"
            args.append(merge_group)
        sql += " ORDER BY updated_at DESC LIMIT ? OFFSET ?"
        args.extend([page_size, offset])
        with self.db.connect() as conn:
            rows = [dict(row) for row in conn.execute(sql, args).fetchall()]
        for item in rows:
            item["content"] = self.db.json_loads(item.pop("content_json"), {})
            item["source_doc_ids"] = self.db.json_loads(item.pop("source_doc_ids_json"), [])
            item["conflict_fields"] = self.db.json_loads(item.pop("conflict_fields_json"), {})
        return rows

    def _store_graph_template(self, template_id: str, payload: dict[str, Any]) -> None:
        now = utc_now()
        node_classes = payload.get("node_classes") or payload.get("nodeClasses") or []
        relation_templates = payload.get("relation_templates") or payload.get("relationTemplates") or []
        with self.db.connect() as conn:
            conn.execute("DELETE FROM kg_node_classes WHERE template_id = ?", (template_id,))
            conn.execute("DELETE FROM kg_relation_templates WHERE template_id = ?", (template_id,))
            for item in node_classes:
                class_code = item.get("classCode") or item.get("class_code") or item.get("code") or item.get("label") or ""
                class_name = item.get("className") or item.get("class_name") or item.get("name") or class_code
                conn.execute(
                    "INSERT INTO kg_node_classes(id, template_id, class_code, class_name, payload_json, created_at) "
                    "VALUES (?, ?, ?, ?, ?, ?)",
                    (f"node_class_{uuid.uuid4().hex[:12]}", template_id, class_code, class_name, self.db.json_dumps(item), now),
                )
            for item in relation_templates:
                relation_code = item.get("relationCode") or item.get("relation_code") or item.get("code") or item.get("type") or ""
                relation_name = item.get("relationName") or item.get("relation_name") or item.get("name") or relation_code
                conn.execute(
                    "INSERT INTO kg_relation_templates(id, template_id, source_class_code, target_class_code, relation_code, relation_name, payload_json, created_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (f"rel_tpl_{uuid.uuid4().hex[:12]}", template_id,
                     item.get("sourceClassCode") or item.get("source_class_code") or "",
                     item.get("targetClassCode") or item.get("target_class_code") or "",
                     relation_code, relation_name, self.db.json_dumps(item), now),
                )

    # ── internal helpers ──

    def _document_text(self, doc_id: str) -> tuple[str, str]:
        with self.db.connect() as conn:
            doc = conn.execute("SELECT * FROM documents WHERE id = ?", (doc_id,)).fetchone()
            rows = conn.execute(
                "SELECT content, chunk_index, metadata_json FROM chunks WHERE doc_id = ?",
                (doc_id,),
            ).fetchall()
        if not doc:
            raise KeyError(f"Document not found: {doc_id}")
        # Tables first, then text; within each, preserve chunk_index order.
        # Chunks carry a section_title; rebuild the document with those as
        # markdown headings so the LLM sees structure (A2), not a flat blob.
        typed: list[tuple[int, int, str, str]] = []
        for r in rows:
            meta = self.db.json_loads(r["metadata_json"], {})
            priority = 0 if meta.get("content_type") == "table" else 1
            typed.append((priority, r["chunk_index"], r["content"], meta.get("section_title") or ""))
        typed.sort(key=lambda x: (x[0], x[1]))

        parts: list[str] = []
        current_title: str | None = None
        buffer: list[str] = []
        for _, _, content, section_title in typed:
            if section_title != current_title:
                if buffer:
                    parts.append("\n\n".join(buffer))
                    buffer = []
                current_title = section_title
                if section_title:
                    parts.append(f"## {section_title}")
            buffer.append(content)
        if buffer:
            parts.append("\n\n".join(buffer))
        text = "\n\n".join(parts)
        if not text.strip():
            raise ValueError("Document has no parsed chunks")
        return text, doc["title"]

    @staticmethod
    def _map_template(row: dict[str, Any]) -> dict[str, Any]:
        row["payload"] = Database.json_loads(row.pop("payload_json"), {})
        return row

    @staticmethod
    def _pick_knowledge_spec(payload: dict[str, Any], knowledge_type: str) -> dict[str, Any]:
        default = {"comment": "General Knowledge", "properties": [], "catalog": [{"id": "summary", "label": "summary"}], "content": {}}
        if knowledge_type in payload and isinstance(payload[knowledge_type], dict):
            return payload[knowledge_type]
        # User's template format: {comment, properties:[...], catalog:[...], content:{...}}
        # at top level. Return the payload itself only when it carries a
        # non-empty template (otherwise we'd lose the catalog fallback).
        if isinstance(payload.get("properties"), list) and payload["properties"]:
            return payload
        if isinstance(payload.get("catalog"), list) and payload["catalog"]:
            return payload
        # Legacy format: each value is a knowledge-type dict.
        for value in payload.values():
            if isinstance(value, dict):
                return value
        return default


if __name__ == "__main__":
    # ponytail self-check: _pick_knowledge_spec must always return a dict
    default = {"comment": "General Knowledge", "properties": [], "catalog": [{"id": "summary", "label": "summary"}], "content": {}}
    cases = [
        ("9999 with all-string values falls through to default", {"comment": "疾病知识", "catalog": []}, "9999", default),
        ("knowledge_type matches a dict key", {"1": {"comment": "ok", "catalog": []}}, "1", {"comment": "ok", "catalog": []}),
        ("empty payload", {}, "9999", default),
        ("non-dict knowledge_type value falls through to default", {"9999": "string-not-dict"}, "9999", default),
        ("mixed: first value is string, second is dict", {"comment": "x", "spec": {"catalog": []}}, "9999", {"catalog": []}),
    ]
    for name, payload, kt, expected in cases:
        result = KnowledgeCenterService._pick_knowledge_spec(payload, kt)
        assert isinstance(result, dict), f"{name}: expected dict, got {type(result).__name__} {result!r}"
        assert result == expected, f"{name}: expected {expected!r}, got {result!r}"
    print(f"OK: {len(cases)} cases all returned correct dicts")
