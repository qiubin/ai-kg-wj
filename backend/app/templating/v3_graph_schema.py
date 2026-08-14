"""V3.0 Standard Graph Schema and Template Definitions.

Strictly conforms to 《专科知识图谱Schema标准.md》 (V3.0 CDSS落地稳定版).
Defines standard entities (37+ classes), relationships, and properties.
"""

from typing import Any


def make_prop(
    code: str,
    name: str,
    order: int,
    field_type: str = "string",
    display: str = "展示",
) -> dict[str, Any]:
    return {
        "id": code,
        "code": code,
        "label": name,
        "name": name,
        "order": order,
        "field_type": field_type,
        "type": field_type,
        "display": display,
    }


def get_universal_properties(start_order: int = 1) -> list[dict[str, Any]]:
    """5.1 所有业务节点通用字段"""
    return [
        make_prop("id", "图谱内部ID", start_order + 0, "string", "不展示"),
        make_prop("entityType", "实体类型", start_order + 1, "string", "展示"),
        make_prop("code", "图谱编码", start_order + 2, "string", "展示"),
        make_prop("name", "标准主名称", start_order + 3, "string", "展示"),
        make_prop("display_name", "展示名称", start_order + 4, "string", "展示"),
        make_prop("aliases", "别名", start_order + 5, "string", "展示"),
        make_prop("description", "描述", start_order + 6, "textarea", "展示"),
        make_prop("status", "数据状态", start_order + 7, "select", "展示"),
        make_prop("source", "来源名称", start_order + 8, "string", "展示"),
        make_prop("schema_version", "Schema版本", start_order + 9, "string", "展示"),
    ]


def get_standard_dict_properties(source_table: str = "", start_order: int = 11) -> list[dict[str, Any]]:
    """5.2 标准字典字段"""
    return [
        make_prop("cdss_dict_id", "CDSS字典主键", start_order + 0, "string", "展示"),
        make_prop("standard_code", "标准编码", start_order + 1, "string", "展示"),
        make_prop("standard_name", "标准名称", start_order + 2, "string", "展示"),
        make_prop("source_table", f"来源表({source_table})" if source_table else "来源表", start_order + 3, "string", "展示"),
        make_prop("valid_flag", "有效标志", start_order + 4, "number", "展示"),
        make_prop("dictionary_validation_status", "字典校验状态", start_order + 5, "select", "展示"),
        make_prop("dictionary_snapshot_version", "字典快照版本", start_order + 6, "string", "展示"),
    ]


def get_demographics_properties(start_order: int = 18) -> list[dict[str, Any]]:
    """5.3 基础人群和有效性限制"""
    return [
        make_prop("sex_limit_code", "性别限制编码", start_order + 0, "string", "展示"),
        make_prop("sex_limit_name", "性别限制名称", start_order + 1, "string", "展示"),
        make_prop("age_min", "最小年龄", start_order + 2, "number", "展示"),
        make_prop("age_max", "最大年龄", start_order + 3, "number", "展示"),
        make_prop("age_unit", "年龄单位", start_order + 4, "string", "展示"),
        make_prop("pregnancy_limit_code", "妊娠限制编码", start_order + 5, "string", "展示"),
        make_prop("pregnancy_limit_name", "妊娠限制名称", start_order + 6, "string", "展示"),
        make_prop("lactation_limit_code", "哺乳限制编码", start_order + 7, "string", "展示"),
        make_prop("lactation_limit_name", "哺乳限制名称", start_order + 8, "string", "展示"),
        make_prop("valid_from", "生效时间", start_order + 9, "string", "展示"),
        make_prop("valid_to", "失效时间", start_order + 10, "string", "展示"),
    ]




def make_rel(code: str, name: str, source: str, target: str, order: int) -> dict[str, Any]:
    return {
        "relationCode": code,
        "relation_code": code,
        "relationName": name,
        "relation_name": name,
        "sourceClassCode": source,
        "source_class_code": source,
        "targetClassCode": target,
        "target_class_code": target,
        "order": order,
    }


def build_v3_graph_templates() -> list[dict[str, Any]]:
    """Build all 37+ V3.0 Graph Templates."""
    templates: list[dict[str, Any]] = []

    # 1. 目录层 (3个)
    templates.append({
        "id": "tpl_v3_specialty",
        "name": "专科 图谱模型",
        "node_classes": [{
            "classCode": "Specialty",
            "className": "专科",
            "properties": get_universal_properties(),
        }],
        "relation_templates": [
            make_rel("has_category", "专科包含疾病大类", "Specialty", "DiseaseCategory", 1),
        ],
    })

    templates.append({
        "id": "tpl_v3_disease_category",
        "name": "疾病大类 图谱模型",
        "node_classes": [{
            "classCode": "DiseaseCategory",
            "className": "疾病大类",
            "properties": get_universal_properties(),
        }],
        "relation_templates": [
            make_rel("has_subcategory", "大类包含疾病亚类", "DiseaseCategory", "DiseaseSubcategory", 1),
            make_rel("has_disease", "大类包含疾病诊断", "DiseaseCategory", "Disease", 2),
        ],
    })

    templates.append({
        "id": "tpl_v3_disease_subcategory",
        "name": "疾病亚类 图谱模型",
        "node_classes": [{
            "classCode": "DiseaseSubcategory",
            "className": "疾病亚类",
            "properties": get_universal_properties(),
        }],
        "relation_templates": [
            make_rel("has_disease", "亚类包含疾病诊断", "DiseaseSubcategory", "Disease", 1),
        ],
    })

    # 2. 临床诊断层 (2个)
    templates.append({
        "id": "tpl_v3_disease",
        "name": "疾病 图谱模型",
        "node_classes": [{
            "classCode": "Disease",
            "className": "疾病",
            "properties": (
                get_universal_properties()
                + [make_prop("diagnostic_role", "诊断角色", 11, "select", "展示")]
                + get_demographics_properties(12)
            ),
        }],
        "relation_templates": [
            make_rel("has_clinical_subtype", "待分型诊断包含具体分型", "Disease", "Disease", 1),
            make_rel("has_standard_diagnosis", "疾病绑定标准诊断", "Disease", "StandardDiagnosis", 2),
            make_rel("has_alias", "疾病别名", "Disease", "MedicalTermAlias", 3),
            make_rel("has_definition", "有疾病定义", "Disease", "Definition", 4),
            make_rel("has_etiology", "有病因", "Disease", "Etiology", 5),
            make_rel("has_pathophysiology", "有病理生理", "Disease", "Pathophysiology", 6),
            make_rel("has_epidemiology", "有流行病学", "Disease", "Epidemiology", 7),
            make_rel("has_symptom", "有症状", "Disease", "Symptom", 8),
            make_rel("has_sign", "有体征", "Disease", "Sign", 9),
            make_rel("has_exam_item", "疾病有检查项目", "Disease", "ExamItem", 10),
            make_rel("has_lab_item", "疾病有检验项目", "Disease", "LabItem", 11),
            make_rel("has_exam_observation", "疾病有检查发现", "Disease", "ExamObservation", 12),
            make_rel("has_lab_subitem", "疾病有检验细项", "Disease", "LabSubitem", 13),
            make_rel("has_medication", "疾病有推荐药物", "Disease", "Medication", 14),
            make_rel("has_procedure", "疾病有推荐手术", "Disease", "Procedure", 15),
            make_rel("has_treatment_item", "疾病有治疗项目", "Disease", "TreatmentItem", 16),
            make_rel("has_risk_factor", "有危险因素", "Disease", "RiskFactor", 17),
            make_rel("has_complication", "有并发症", "Disease", "Complication", 18),
            make_rel("has_differential_diagnosis", "有鉴别诊断对象", "Disease", "DifferentialDiagnosis", 19),
            make_rel("has_diagnostic_criteria", "有诊断标准", "Disease", "DiagnosisCriteria", 20),
            make_rel("has_risk_stratification", "有风险分层", "Disease", "RiskStratification", 21),
            make_rel("has_followup", "有随访", "Disease", "FollowUp", 22),
            make_rel("has_prognosis", "有预后", "Disease", "Prognosis", 23),
            make_rel("has_prevention", "有预防", "Disease", "Prevention", 24),
            make_rel("has_exam_plan", "疾病有检查方案", "Disease", "ExamPlan", 25),
            make_rel("has_lab_plan", "疾病有检验方案", "Disease", "ExamPlan", 26),
            make_rel("has_treatment_plan", "疾病有治疗方案", "Disease", "TreatmentPlan", 27),
            make_rel("has_clinical_rule", "疾病有临床规则", "Disease", "ClinicalRule", 28),
            make_rel("has_threshold_rule", "疾病有阈值规则", "Disease", "ThresholdRule", 29),
            make_rel("has_clinical_pathway", "疾病有专病路径", "Disease", "ClinicalPathway", 30),
            make_rel("based_on_guideline", "疾病基于指南", "Disease", "Guideline", 31),
            make_rel("supported_by_evidence", "知识有证据支撑", "Disease", "Evidence", 32),
        ],
    })

    templates.append({
        "id": "tpl_v3_standard_diagnosis",
        "name": "标准诊断 图谱模型",
        "node_classes": [{
            "classCode": "StandardDiagnosis",
            "className": "标准诊断",
            "properties": (
                get_universal_properties()
                + get_standard_dict_properties("K_ICD10_DICT", 11)
                + [make_prop("coding_system", "编码体系(ICD-10/ICD-11)", 18, "string", "展示")]
                + get_demographics_properties(19)
            ),
        }],
        "relation_templates": [
            make_rel("supported_by_evidence", "知识有证据支撑", "StandardDiagnosis", "Evidence", 1),
        ],
    })

    # 2. 医学事实 (16个)
    templates.append({
        "id": "tpl_v3_definition",
        "name": "疾病定义 图谱模型",
        "node_classes": [{
            "classCode": "Definition",
            "className": "疾病定义",
            "properties": get_universal_properties(),
        }],
        "relation_templates": [
            make_rel("has_definition_component", "定义拆解明细", "Definition", "DefinitionComponent", 1),
            make_rel("supported_by_evidence", "知识有证据支撑", "Definition", "Evidence", 2),
        ],
    })

    templates.append({
        "id": "tpl_v3_definition_component",
        "name": "定义明细 图谱模型",
        "node_classes": [{
            "classCode": "DefinitionComponent",
            "className": "定义明细",
            "properties": get_universal_properties(),
        }],
        "relation_templates": [
            make_rel("supported_by_evidence", "知识有证据支撑", "DefinitionComponent", "Evidence", 1),
        ],
    })

    templates.append({
        "id": "tpl_v3_etiology",
        "name": "病因 图谱模型",
        "node_classes": [{
            "classCode": "Etiology",
            "className": "病因",
            "properties": get_universal_properties(),
        }],
        "relation_templates": [
            make_rel("supported_by_evidence", "知识有证据支撑", "Etiology", "Evidence", 1),
        ],
    })

    templates.append({
        "id": "tpl_v3_pathophysiology",
        "name": "病理生理 图谱模型",
        "node_classes": [{
            "classCode": "Pathophysiology",
            "className": "病理生理",
            "properties": get_universal_properties(),
        }],
        "relation_templates": [
            make_rel("supported_by_evidence", "知识有证据支撑", "Pathophysiology", "Evidence", 1),
        ],
    })

    templates.append({
        "id": "tpl_v3_epidemiology",
        "name": "流行病学 图谱模型",
        "node_classes": [{
            "classCode": "Epidemiology",
            "className": "流行病学",
            "properties": get_universal_properties(),
        }],
        "relation_templates": [
            make_rel("supported_by_evidence", "知识有证据支撑", "Epidemiology", "Evidence", 1),
        ],
    })

    templates.append({
        "id": "tpl_v3_symptom",
        "name": "症状 图谱模型",
        "node_classes": [{
            "classCode": "Symptom",
            "className": "症状",
            "properties": (
                get_universal_properties()
                + get_standard_dict_properties("K_SYMPTOM_DICT", 11)
                + get_demographics_properties(18)
            ),
        }],
        "relation_templates": [
            make_rel("has_alias", "症状别名", "Symptom", "MedicalTermAlias", 1),
            make_rel("supported_by_evidence", "知识有证据支撑", "Symptom", "Evidence", 2),
        ],
    })

    templates.append({
        "id": "tpl_v3_sign",
        "name": "体征 图谱模型",
        "node_classes": [{
            "classCode": "Sign",
            "className": "体征",
            "properties": (
                get_universal_properties()
                + get_standard_dict_properties("K_CLINICAL_SIGN_DICT", 11)
                + get_demographics_properties(18)
            ),
        }],
        "relation_templates": [
            make_rel("has_alias", "体征别名", "Sign", "MedicalTermAlias", 1),
            make_rel("supported_by_evidence", "知识有证据支撑", "Sign", "Evidence", 2),
        ],
    })

    templates.append({
        "id": "tpl_v3_vital_sign_item",
        "name": "生命体征 图谱模型",
        "node_classes": [{
            "classCode": "VitalSignItem",
            "className": "生命体征",
            "properties": get_universal_properties(),
        }],
        "relation_templates": [
            make_rel("supported_by_evidence", "知识有证据支撑", "VitalSignItem", "Evidence", 1),
        ],
    })

    templates.append({
        "id": "tpl_v3_risk_factor",
        "name": "危险因素 图谱模型",
        "node_classes": [{
            "classCode": "RiskFactor",
            "className": "危险因素",
            "properties": get_universal_properties(),
        }],
        "relation_templates": [
            make_rel("supported_by_evidence", "知识有证据支撑", "RiskFactor", "Evidence", 1),
        ],
    })

    templates.append({
        "id": "tpl_v3_complication",
        "name": "并发症 图谱模型",
        "node_classes": [{
            "classCode": "Complication",
            "className": "并发症",
            "properties": get_universal_properties(),
        }],
        "relation_templates": [
            make_rel("supported_by_evidence", "知识有证据支撑", "Complication", "Evidence", 1),
        ],
    })

    templates.append({
        "id": "tpl_v3_differential_diagnosis",
        "name": "鉴别诊断 图谱模型",
        "node_classes": [{
            "classCode": "DifferentialDiagnosis",
            "className": "鉴别诊断",
            "properties": get_universal_properties(),
        }],
        "relation_templates": [
            make_rel("has_differential_rule", "有鉴别规则", "DifferentialDiagnosis", "ClinicalRule", 1),
            make_rel("supported_by_evidence", "知识有证据支撑", "DifferentialDiagnosis", "Evidence", 2),
        ],
    })

    templates.append({
        "id": "tpl_v3_diagnosis_criteria",
        "name": "诊断标准 图谱模型",
        "node_classes": [{
            "classCode": "DiagnosisCriteria",
            "className": "诊断标准",
            "properties": get_universal_properties(),
        }],
        "relation_templates": [
            make_rel("has_diagnostic_component", "诊断标准明细", "DiagnosisCriteria", "DiagnosisCriteriaComponent", 1),
            make_rel("supported_by_evidence", "知识有证据支撑", "DiagnosisCriteria", "Evidence", 2),
        ],
    })

    templates.append({
        "id": "tpl_v3_diagnosis_criteria_component",
        "name": "诊断标准明细 图谱模型",
        "node_classes": [{
            "classCode": "DiagnosisCriteriaComponent",
            "className": "诊断标准明细",
            "properties": get_universal_properties(),
        }],
        "relation_templates": [
            make_rel("supported_by_evidence", "知识有证据支撑", "DiagnosisCriteriaComponent", "Evidence", 1),
        ],
    })

    templates.append({
        "id": "tpl_v3_risk_stratification",
        "name": "风险分层 图谱模型",
        "node_classes": [{
            "classCode": "RiskStratification",
            "className": "风险分层",
            "properties": get_universal_properties(),
        }],
        "relation_templates": [
            make_rel("supported_by_evidence", "知识有证据支撑", "RiskStratification", "Evidence", 1),
        ],
    })

    templates.append({
        "id": "tpl_v3_prognosis",
        "name": "预后 图谱模型",
        "node_classes": [{
            "classCode": "Prognosis",
            "className": "预后",
            "properties": get_universal_properties(),
        }],
        "relation_templates": [
            make_rel("supported_by_evidence", "知识有证据支撑", "Prognosis", "Evidence", 1),
        ],
    })

    templates.append({
        "id": "tpl_v3_prevention",
        "name": "预防 图谱模型",
        "node_classes": [{
            "classCode": "Prevention",
            "className": "预防",
            "properties": get_universal_properties(),
        }],
        "relation_templates": [
            make_rel("supported_by_evidence", "知识有证据支撑", "Prevention", "Evidence", 1),
        ],
    })

    templates.append({
        "id": "tpl_v3_follow_up",
        "name": "随访 图谱模型",
        "node_classes": [{
            "classCode": "FollowUp",
            "className": "随访",
            "properties": get_universal_properties(),
        }],
        "relation_templates": [
            make_rel("supported_by_evidence", "知识有证据支撑", "FollowUp", "Evidence", 1),
        ],
    })

    templates.append({
        "id": "tpl_v3_contraindication",
        "name": "禁忌 图谱模型",
        "node_classes": [{
            "classCode": "Contraindication",
            "className": "禁忌",
            "properties": get_universal_properties(),
        }],
        "relation_templates": [
            make_rel("supported_by_evidence", "知识有证据支撑", "Contraindication", "Evidence", 1),
        ],
    })

    # 3. 检查、检验、治疗和动作 (10个)
    templates.append({
        "id": "tpl_v3_exam_plan",
        "name": "检查方案 图谱模型",
        "node_classes": [{
            "classCode": "ExamPlan",
            "className": "检查方案",
            "properties": get_universal_properties(),
        }],
        "relation_templates": [
            make_rel("includes_exam_item", "检查方案包含检查项目", "ExamPlan", "ExamItem", 1),
            make_rel("includes_lab_item", "检验方案包含检验项目", "ExamPlan", "LabItem", 2),
            make_rel("supported_by_evidence", "知识有证据支撑", "ExamPlan", "Evidence", 3),
        ],
    })

    templates.append({
        "id": "tpl_v3_exam_item",
        "name": "检查项目 图谱模型",
        "node_classes": [{
            "classCode": "ExamItem",
            "className": "检查项目",
            "properties": (
                get_universal_properties()
                + get_standard_dict_properties("K_EXAM_ITEM_DICT", 11)
                + get_demographics_properties(18)
            ),
        }],
        "relation_templates": [
            make_rel("exam_item_has_observation", "检查项目产生检查发现", "ExamItem", "ExamObservation", 1),
            make_rel("has_alias", "检查项目别名", "ExamItem", "MedicalTermAlias", 2),
            make_rel("supported_by_evidence", "知识有证据支撑", "ExamItem", "Evidence", 3),
        ],
    })

    templates.append({
        "id": "tpl_v3_exam_observation",
        "name": "检查发现 图谱模型",
        "node_classes": [{
            "classCode": "ExamObservation",
            "className": "检查发现",
            "properties": (
                get_universal_properties()
                + get_standard_dict_properties("K_EXAM_OBSERVATION_DICT", 11)
            ),
        }],
        "relation_templates": [
            make_rel("has_alias", "检查发现别名", "ExamObservation", "MedicalTermAlias", 1),
            make_rel("supported_by_evidence", "知识有证据支撑", "ExamObservation", "Evidence", 2),
        ],
    })

    templates.append({
        "id": "tpl_v3_lab_item",
        "name": "检验项目 图谱模型",
        "node_classes": [{
            "classCode": "LabItem",
            "className": "检验项目",
            "properties": (
                get_universal_properties()
                + get_standard_dict_properties("K_LAB_ITEM_DICT", 11)
                + get_demographics_properties(18)
            ),
        }],
        "relation_templates": [
            make_rel("lab_item_has_subitem", "检验项目包含检验细项", "LabItem", "LabSubitem", 1),
            make_rel("has_alias", "检验项目别名", "LabItem", "MedicalTermAlias", 2),
            make_rel("supported_by_evidence", "知识有证据支撑", "LabItem", "Evidence", 3),
        ],
    })

    templates.append({
        "id": "tpl_v3_lab_subitem",
        "name": "检验细项 图谱模型",
        "node_classes": [{
            "classCode": "LabSubitem",
            "className": "检验细项",
            "properties": (
                get_universal_properties()
                + get_standard_dict_properties("K_LAB_SUBITEM_DICT", 11)
                + get_demographics_properties(18)
            ),
        }],
        "relation_templates": [
            make_rel("uses_lab_sample", "检验细项使用标本", "LabSubitem", "LabSample", 1),
            make_rel("has_alias", "检验细项别名", "LabSubitem", "MedicalTermAlias", 2),
            make_rel("supported_by_evidence", "知识有证据支撑", "LabSubitem", "Evidence", 3),
        ],
    })

    templates.append({
        "id": "tpl_v3_lab_sample",
        "name": "检验标本 图谱模型",
        "node_classes": [{
            "classCode": "LabSample",
            "className": "检验标本",
            "properties": (
                get_universal_properties()
                + get_standard_dict_properties("K_LAB_SAMPLE_DICT", 11)
            ),
        }],
        "relation_templates": [
            make_rel("supported_by_evidence", "知识有证据支撑", "LabSample", "Evidence", 1),
        ],
    })

    templates.append({
        "id": "tpl_v3_treatment_plan",
        "name": "治疗方案 图谱模型",
        "node_classes": [{
            "classCode": "TreatmentPlan",
            "className": "治疗方案",
            "properties": get_universal_properties(),
        }],
        "relation_templates": [
            make_rel("includes_medication", "方案包含药品", "TreatmentPlan", "Medication", 1),
            make_rel("includes_procedure", "方案包含手术/操作", "TreatmentPlan", "Procedure", 2),
            make_rel("includes_treatment_item", "方案包含其他治疗项目", "TreatmentPlan", "TreatmentItem", 3),
            make_rel("supported_by_evidence", "知识有证据支撑", "TreatmentPlan", "Evidence", 4),
        ],
    })

    templates.append({
        "id": "tpl_v3_medication",
        "name": "药品 图谱模型",
        "node_classes": [{
            "classCode": "Medication",
            "className": "药品",
            "properties": (
                get_universal_properties()
                + get_standard_dict_properties("K_DRUG_DICT", 11)
                + get_demographics_properties(18)
            ),
        }],
        "relation_templates": [
            make_rel("has_alias", "药品别名", "Medication", "MedicalTermAlias", 1),
            make_rel("supported_by_evidence", "知识有证据支撑", "Medication", "Evidence", 2),
        ],
    })

    templates.append({
        "id": "tpl_v3_procedure",
        "name": "手术/操作 图谱模型",
        "node_classes": [{
            "classCode": "Procedure",
            "className": "手术/操作",
            "properties": (
                get_universal_properties()
                + get_standard_dict_properties("K_OPERATION_HANDLE_DICT", 11)
                + get_demographics_properties(18)
            ),
        }],
        "relation_templates": [
            make_rel("has_alias", "手术/操作别名", "Procedure", "MedicalTermAlias", 1),
            make_rel("supported_by_evidence", "知识有证据支撑", "Procedure", "Evidence", 2),
        ],
    })

    templates.append({
        "id": "tpl_v3_treatment_item",
        "name": "治疗项目 图谱模型",
        "node_classes": [{
            "classCode": "TreatmentItem",
            "className": "治疗项目",
            "properties": (
                get_universal_properties()
                + get_standard_dict_properties("", 11)
                + get_demographics_properties(18)
            ),
        }],
        "relation_templates": [
            make_rel("has_alias", "治疗项目别名", "TreatmentItem", "MedicalTermAlias", 1),
            make_rel("supported_by_evidence", "知识有证据支撑", "TreatmentItem", "Evidence", 2),
        ],
    })

    # 4. 来源、证据、推荐与别名 (6个)
    templates.append({
        "id": "tpl_v3_guideline",
        "name": "指南/教材/共识/说明书 图谱模型",
        "node_classes": [{
            "classCode": "Guideline",
            "className": "指南/教材/共识/说明书",
            "properties": (
                get_universal_properties()
                + [
                    make_prop("source_name", "文献名称", 11, "string", "展示"),
                    make_prop("source_type", "来源类型(textbook/guideline/consensus/drug_label)", 12, "select", "展示"),
                    make_prop("publish_year", "发布年份", 13, "number", "展示"),
                    make_prop("version", "版本号", 14, "string", "展示"),
                    make_prop("publisher", "发布机构/作者", 15, "string", "展示"),
                ]
            ),
        }],
        "relation_templates": [
            make_rel("has_source_section", "文献包含章节", "Guideline", "SourceSection", 1),
        ],
    })

    templates.append({
        "id": "tpl_v3_source_section",
        "name": "来源章节 图谱模型",
        "node_classes": [{
            "classCode": "SourceSection",
            "className": "来源章节",
            "properties": (
                get_universal_properties()
                + [
                    make_prop("section_title", "章节标题", 11, "string", "展示"),
                    make_prop("chapter_no", "章节编号", 12, "string", "展示"),
                    make_prop("page_start", "起始页码", 13, "number", "展示"),
                    make_prop("page_end", "结束页码", 14, "number", "展示"),
                ]
            ),
        }],
        "relation_templates": [
            make_rel("has_evidence", "章节包含证据片段", "SourceSection", "Evidence", 1),
        ],
    })

    templates.append({
        "id": "tpl_v3_evidence",
        "name": "证据片段 图谱模型",
        "node_classes": [{
            "classCode": "Evidence",
            "className": "证据片段",
            "properties": (
                get_universal_properties()
                + [
                    make_prop("source_name", "来源名称", 11, "string", "展示"),
                    make_prop("source_type", "来源类型", 12, "select", "展示"),
                    make_prop("source_year", "来源年份", 13, "number", "展示"),
                    make_prop("page_start", "起始页", 14, "number", "展示"),
                    make_prop("page_end", "结束页", 15, "number", "展示"),
                    make_prop("section_title", "章节标题", 16, "string", "展示"),
                    make_prop("evidence_text", "证据原文摘要", 17, "textarea", "展示"),
                    make_prop("recommendation_class", "推荐等级(I/IIa/IIb/III/N/A)", 18, "string", "展示"),
                    make_prop("evidence_level", "证据等级(A/B/C/N/A)", 19, "string", "展示"),
                    make_prop("language", "语言(zh/en)", 20, "string", "展示"),
                ]
            ),
        }],
        "relation_templates": [],
    })

    templates.append({
        "id": "tpl_v3_clinical_rule",
        "name": "临床规则 图谱模型",
        "node_classes": [{
            "classCode": "ClinicalRule",
            "className": "临床规则",
            "properties": get_universal_properties(),
        }],
        "relation_templates": [
            make_rel("recommends_action", "规则触发正式推荐", "ClinicalRule", "RecommendationStatement", 1),
            make_rel("supported_by_evidence", "知识有证据支撑", "ClinicalRule", "Evidence", 2),
        ],
    })

    templates.append({
        "id": "tpl_v3_recommendation_statement",
        "name": "推荐陈述 图谱模型",
        "node_classes": [{
            "classCode": "RecommendationStatement",
            "className": "推荐陈述",
            "properties": (
                get_universal_properties()
                + [
                    make_prop("clinical_scene", "临床场景(急诊/门诊/住院/随访)", 11, "string", "展示"),
                    make_prop("applicable_population", "适用人群", 12, "textarea", "展示"),
                    make_prop("trigger_condition", "触发条件", 13, "textarea", "展示"),
                    make_prop("exclusion_condition", "排除条件", 14, "textarea", "展示"),
                    make_prop("recommendation_text", "推荐文字", 15, "textarea", "展示"),
                    make_prop("recommendation_class", "推荐等级(I/IIa/IIb/III)", 16, "string", "展示"),
                    make_prop("evidence_level", "证据等级(A/B/C)", 17, "string", "展示"),
                    make_prop("primary_source_name", "主依据来源", 18, "string", "展示"),
                    make_prop("primary_evidence_id", "主证据ID", 19, "string", "展示"),
                    make_prop("clinical_review_status", "临床使用状态", 20, "select", "展示"),
                ]
            ),
        }],
        "relation_templates": [
            make_rel("recommends_medication", "推荐药品", "RecommendationStatement", "Medication", 1),
            make_rel("recommends_procedure", "推荐手术/操作", "RecommendationStatement", "Procedure", 2),
            make_rel("recommends_treatment_item", "推荐治疗项目", "RecommendationStatement", "TreatmentItem", 3),
            make_rel("has_contraindication", "推荐有禁忌或排除条件", "RecommendationStatement", "Contraindication", 4),
            make_rel("uses_primary_evidence", "推荐使用主证据", "RecommendationStatement", "Evidence", 5),
            make_rel("uses_supporting_evidence", "推荐使用支持证据", "RecommendationStatement", "Evidence", 6),
            make_rel("uses_primary_guideline", "推荐主依据文献", "RecommendationStatement", "Guideline", 7),
        ],
    })

    templates.append({
        "id": "tpl_v3_medical_term_alias",
        "name": "术语别名 图谱模型",
        "node_classes": [{
            "classCode": "MedicalTermAlias",
            "className": "术语别名",
            "properties": (
                get_universal_properties()
                + get_standard_dict_properties("K_TERM", 11)
            ),
        }],
        "relation_templates": [],
    })

    # 5. 专病差异扩展 (第 10 章)
    templates.append({
        "id": "tpl_v3_gene",
        "name": "基因 图谱模型",
        "node_classes": [{
            "classCode": "Gene",
            "className": "基因",
            "properties": get_universal_properties(),
        }],
        "relation_templates": [
            make_rel("supported_by_evidence", "知识有证据支撑", "Gene", "Evidence", 1),
        ],
    })

    templates.append({
        "id": "tpl_v3_genetic_variant",
        "name": "基因变异 图谱模型",
        "node_classes": [{
            "classCode": "GeneticVariant",
            "className": "基因变异",
            "properties": get_universal_properties(),
        }],
        "relation_templates": [
            make_rel("supported_by_evidence", "知识有证据支撑", "GeneticVariant", "Evidence", 1),
        ],
    })

    templates.append({
        "id": "tpl_v3_inheritance_pattern",
        "name": "遗传模式 图谱模型",
        "node_classes": [{
            "classCode": "InheritancePattern",
            "className": "遗传模式",
            "properties": get_universal_properties(),
        }],
        "relation_templates": [
            make_rel("supported_by_evidence", "知识有证据支撑", "InheritancePattern", "Evidence", 1),
        ],
    })

    templates.append({
        "id": "tpl_v3_family_history",
        "name": "家族史 图谱模型",
        "node_classes": [{
            "classCode": "FamilyHistory",
            "className": "家族史",
            "properties": get_universal_properties(),
        }],
        "relation_templates": [
            make_rel("supported_by_evidence", "知识有证据支撑", "FamilyHistory", "Evidence", 1),
        ],
    })

    templates.append({
        "id": "tpl_v3_imaging_pattern",
        "name": "影像学表现 图谱模型",
        "node_classes": [{
            "classCode": "ImagingPattern",
            "className": "影像学表现",
            "properties": get_universal_properties(),
        }],
        "relation_templates": [
            make_rel("supported_by_evidence", "知识有证据支撑", "ImagingPattern", "Evidence", 1),
        ],
    })

    templates.append({
        "id": "tpl_v3_device",
        "name": "器械/装置 图谱模型",
        "node_classes": [{
            "classCode": "Device",
            "className": "器械/装置",
            "properties": get_universal_properties(),
        }],
        "relation_templates": [
            make_rel("supported_by_evidence", "知识有证据支撑", "Device", "Evidence", 1),
        ],
    })

    templates.append({
        "id": "tpl_v3_threshold_rule",
        "name": "阈值规则 图谱模型",
        "node_classes": [{
            "classCode": "ThresholdRule",
            "className": "阈值规则",
            "properties": get_universal_properties(),
        }],
        "relation_templates": [
            make_rel("supported_by_evidence", "知识有证据支撑", "ThresholdRule", "Evidence", 1),
        ],
    })

    return templates
