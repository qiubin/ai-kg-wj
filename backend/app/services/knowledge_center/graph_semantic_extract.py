"""Semantic Clinical Fact Extraction Pipeline (v2 — High-Precision Knowledge Graph).

架构核心思想：
  传统「先字典全量扫词 → 轻模型打勾 → chunk 共现凑 80 候选对」的范式存在四大结构性瓶颈：
  1. 词典噪声直接灌入（如症状词典混入房颤/室速/SCD/卒中、生僻字断词）；
  2. 22 个重叠模板类同时暴露给 LLM，导致 Check/EXAM_PLAN/Imageology/ExamBasis 互相抄作业；
  3. 临床推荐等级（Ⅰ~Ⅲ）、证据级别（A~C）、适用亚型条件（梗阻性 vs 非梗阻性）与剂量被拆散，
     造成 46% 节点空属性、86% 关系无属性、禁忌药召回不稳定。

本模块实现「语义临床事实先行 → 确定性临床归一与字典挂码 → 单一归口模板投影」三段闭环：
  1. 章节感知打包（build_clinical_bundles）：按章节树附带父级面包屑打包，严格隔离鉴别诊断子树；
  2. 强模型一次性结构化抽取完整临床事实 IR（含推荐等级/证据级别/适用条件/剂量/术后并发症/原文）；
  3. 确定性临床清洗、单一归口投影（消除 Check vs EXAM_PLAN 等跨类重复）、精确字典码对齐合并，
     输出完全兼容既有 `_persist_graph`、`basis_standards`、`disease_panorama` 与业务同步契约的图谱。
"""

from __future__ import annotations

import json
import logging
import re
import unicodedata
from dataclasses import dataclass, field
from typing import Any, Callable

from app.clients.llm_client import LLMTransientError
from app.services.knowledge_center.graph_extract import (
    _clean_guideline_title,
    classify_chunk_roles,
)
from app.services.clinical_support import in_source, preserve_claims
from app.services.explicit_diagnosis import anchored_statements, compact, differential_statements, lead_finding, statement
from app.services.evidence_aligner import literal_action_in
from app.services.recommendation_evidence import recommendation_markers, source_context_flags
from app.templating import SchemaValidator

logger = logging.getLogger("zoe-cdss")

# ── 章节角色识别 ──────────────────────────────────────────────────────────────
_DECIMAL_NUM_RE = re.compile(r"^(\d+(?:\.\d+)*)(?![\d.])")
_DIAGNOSIS_SEC_RE = re.compile(
    r"(?:摘要|更新要点|定义|分型|分类|流行病学|病因|发病机制|临床表现|症状|体征|病程|"
    r"诊断|辅助检查|检查|检验|实验室|心电|超声|磁共振|影像|核素|造影|病理|基因|筛查|家系)"
)
_TREATMENT_SEC_RE = re.compile(
    r"(?:治疗|药物|介入|手术|切除|消融|起搏|器械|心衰|心律失常|房颤|猝死|SCD|危险分层|"
    r"风险评估|风险预测|终末期|移植|康复|随访|生活|饮食|运动|心理|妊娠|遗传阻断|多学科|预防|护理|管理)"
)

# ── 确定性临床名称归一与硬净闸 ────────────────────────────────────────────────
_SPACE_IN_CJK_RE = re.compile(
    r"(?<=[\u4e00-\u9fff\d])\s+(?=[\u4e00-\u9fff])|(?<=[\u4e00-\u9fff])\s+(?=[\dA-Za-z])"
)
_LEADING_BULLET_RE = re.compile(r"^(?:[（(]\d+[）)]|\d+[\.、]|[-·•*])\s*")
_TRAILING_PAREN_RE = re.compile(r"\((CMR|TEE|TTE|ECG|NT-?proBNP|LGE|HCM|SAM)\)$", re.I)
_SANGER_RE = re.compile(r".*Sanger.*测序.*", re.I)
_DRUG_DOSE_PREFIX_RE = re.compile(r"^(?:小剂量|低剂量|大剂量|高剂量|常规剂量?|口服|静脉(?:注射|滴注)?|长期)\s*")
_HCM_PREFIX_RE = re.compile(r"^(?:成人|儿童)?\s*(?:HCM|肥厚型心肌病)\s*(?:患者)?")
_GENE_TEST_UNIFY_RE = re.compile(r"^(?:基因检测|遗传学检测)$", re.I)
_IMAGEOLOGY_STAT_NOISE_RE = re.compile(r"(?:^(?:\d+/\d+|比例约?|发生率|约?\d+%)|的HCM患者$)")
_VARIANT_FIXES: tuple[tuple[re.Pattern[str], Any], ...] = (
    (re.compile(r"地尔硫(?:草卓|䓬|\ue108)?(?![卓片缓控胶囊])"), "地尔硫卓"),
    (re.compile(r"经食道"), "经食管"),
    (re.compile(r"[βΒ]\s*受体阻滞剂"), "β受体阻滞剂"),
    (re.compile(r"血管紧张素\s*II\s*受体", re.I), "血管紧张素Ⅱ受体"),
    (re.compile(r"Sanger\s*法", re.I), "Sanger法"),
    (re.compile(r"评分系统$|评分表$"), "评分"),
    (re.compile(r"预测模型$"), ""),
    (re.compile(r"(?:超声心动图|心脏磁共振成像|心脏磁共振|冠状动脉造影|心电图)检查$"), lambda m: m.group(0)[:-2]),
)

# 临床同义短名归一（保持医学等价，不同标准编码上下位绝不乱合）
_CANONICAL_SYNONYMS: dict[str, dict[str, str]] = {
    "Symptom": {
        "劳力性呼吸困难样症状": "劳力性呼吸困难",
        "喷射性收缩期杂音": "收缩期喷射性杂音",
    },
    "Complication": {
        "心衰": "心力衰竭",
        "室速": "室性心动过速",
        "室颤": "心室颤动",
        "房颤": "心房颤动",
        "心脏性猝死": "猝死",
        "SCD": "猝死",
        "二尖瓣关闭不全": "二尖瓣反流",
        "左心室心尖部室壁瘤": "左心室心尖室壁瘤",
    },
    "Check": {
        "常规12导联心电图": "12导联心电图",
        "48h动态心电图": "48小时动态心电图",
        "CMR": "心脏磁共振成像",
        "心脏磁共振": "心脏磁共振成像",
        "TTE": "经胸超声心动图",
        "TEE": "经食管超声心动图",
        "运动负荷检查": "运动负荷试验",
        "胸部X线": "胸部X线检查",
        "X线胸片": "胸部X线检查",
        "冠状动脉计算机断层血管成像": "冠状动脉CTA",
        "亚硝酸异戊酯吸入药物负荷试验": "亚硝酸异戊酯吸入负荷超声心动图",
        "吸入亚硝酸异戊酯负荷试验": "亚硝酸异戊酯吸入负荷超声心动图",
    },
    "LabCheck": {
        "N末端B型利钠肽原": "N端-B型钠尿肽前体",
        "N端-B型利钠肽前体": "N端-B型钠尿肽前体",
        "NT-proBNP": "N端-B型钠尿肽前体",
        "NTproBNP": "N端-B型钠尿肽前体",
        "B型利钠肽": "B型钠尿肽(BNP)测定",
        "BNP": "B型钠尿肽(BNP)测定",
        "免疫固定电泳": "免疫固定电泳测定",
        "α-半乳糖苷酶A活性": "α-半乳糖苷酶测定",
        "α-半乳糖苷酶": "α-半乳糖苷酶测定",
        "LAMDA轻链": "LAMBDA轻链",
        "遗传学检测": "基因检测",
        "铁代谢指标": "铁代谢",
        "血生化指标": "血生化检查",
        "血生化": "血生化检查",
    },
    "ExamBasis": {
        "左心室壁肥厚": "左心室壁增厚",
        "左心室壁厚度增加": "左心室壁增厚",
        "LGE": "钆对比剂延迟强化",
        "心肌延迟强化": "钆对比剂延迟强化",
        "巨大倒置T波": "T波深倒置",
        "二尖瓣前叶收缩期前向运动": "SAM征",
    },
    "LabBasis": {
        "N端-B型利钠肽前体": "N端-B型钠尿肽前体",
        "NT-proBNP": "N端-B型钠尿肽前体",
        "NTproBNP": "N端-B型钠尿肽前体",
        "N末端B型利钠肽原": "N端-B型钠尿肽前体",
        "eGFR": "估算肾小球滤过率",
    },
    "Operation": {
        "经典Morrow手术": "室间隔心肌切除术",
        "Morrow手术": "室间隔心肌切除术",
        "改良扩大Morrow手术": "室间隔心肌切除术",
        "肥厚心肌切除": "室间隔心肌切除术",
        "肥厚心肌切除术": "室间隔心肌切除术",
        "外科室间隔心肌切除术": "室间隔心肌切除术",
        "PTSMA": "经皮室间隔心肌消融术",
        "室间隔心肌消融术": "经皮室间隔心肌消融术",
        "经皮腔内室间隔心肌消融术": "经皮室间隔心肌消融术",
        "PIMSRA": "经皮心肌内室间隔射频消融术",
        "导管消融治疗": "导管消融术",
        "导管消融": "导管消融术",
        "经导管消融": "导管消融术",
        "心脏移植": "心脏移植术",
    },
    "Treatment": {
        "ICD": "植入型心律转复除颤器",
        "植入ICD": "植入型心律转复除颤器",
        "植入型心律转复除颤器（ICD）": "植入型心律转复除颤器",
        "植入型心律转复除颤器(ICD)": "植入型心律转复除颤器",
        "LVAD": "左心室辅助装置",
        "电复律": "心脏电复律术",
        "体外直流电复律": "心脏电复律术",
        "双腔起搏": "双腔起搏器",
        "双腔起搏器植入": "双腔起搏器",
        "DDD起搏器植入": "双腔起搏器",
        "植入双腔起搏器": "双腔起搏器",
    },
    "Drug": {
        "ACEI": "血管紧张素转化酶抑制剂",
        "血管紧张素转换酶抑制剂": "血管紧张素转化酶抑制剂",
        "血管紧张素转化酶抑制剂（ACEI）": "血管紧张素转化酶抑制剂",
        "ARB": "血管紧张素Ⅱ受体拮抗剂",
        "血管紧张素II受体拮抗剂": "血管紧张素Ⅱ受体拮抗剂",
        "血管紧张素Ⅱ受体拮抗剂（ARB）": "血管紧张素Ⅱ受体拮抗剂",
        "DOAC": "直接口服抗凝剂",
        "NOAC": "直接口服抗凝剂",
        "新型口服抗凝药": "直接口服抗凝剂",
        "VKA": "维生素K拮抗剂",
        "心律平": "盐酸普罗帕酮",
        "Mavacamten": "玛伐凯泰",
        "mavacamten": "玛伐凯泰",
        "Aficamten": "阿伐凯泰",
        "aficamten": "阿伐凯泰",
    },
    "AssessmentScale": {
        "HCM-Risk SCD": "HCM Risk-SCD",
        "HCM-Risk SCD评分": "HCM Risk-SCD",
        "肥厚型心肌病心脏性猝死风险预测": "HCM Risk-SCD",
        "肥厚型心肌病心脏性猝死风险": "HCM Risk-SCD",
        "HCM Risk-Kids 模型": "HCM Risk-Kids",
        "儿童HCM风险": "HCM Risk-Kids",
        "CHA2DS2-VASc 评分": "CHA2DS2-VASc评分",
        "HAS-BLED 评分": "HAS-BLED评分",
    },
    "Disease": {
        "Fabry病": "法布里病",
        "法布雷病": "法布里病",
        "Noonan综合征": "努南综合征",
        "庞贝氏病": "庞贝病",
        "冠心病": "冠状动脉粥样硬化性心脏病",
        "限制型心肌病": "限制性心肌病",
        "糖尿病导致的心肌病": "糖尿病性心肌病",
        "甲状腺功能减退相关的心肌病": "甲状腺功能减退性心脏病",
        "甲状腺功能减退相关心肌病": "甲状腺功能减退性心脏病",
        "淀粉样变心肌病": "心脏淀粉样变性",
        "心肌淀粉样变": "心脏淀粉样变性",
        "心脏淀粉样变": "心脏淀粉样变性",
        "系统性淀粉样变": "心脏淀粉样变性",
        "线粒体心肌病": "线粒体脑肌病",
        "线粒体疾病": "线粒体脑肌病",
        "强化运动引起的心肌肥厚": "运动员心脏综合征",
        "生理性心肌肥厚": "运动员心脏综合征",
        "生理性心肌肥厚(如运动员)": "运动员心脏综合征",
        "生理性心肌肥厚（如运动员）": "运动员心脏综合征",
        "运动员心脏": "运动员心脏综合征",
        "运动员心脏改变": "运动员心脏综合征",
        "运动诱导的生理性心肌肥厚": "运动员心脏综合征",
        "药物因素所致左心室壁肥厚": "药物所致心肌肥厚",
        "药物导致的心肌肥厚": "药物所致心肌肥厚",
        "药物性/继发性心肌肥厚": "药物所致心肌肥厚",
        "高血压引起的心肌肥厚": "高血压性心脏病",
        "高血压性心肌肥厚": "高血压性心脏病",
        "高血压心脏病": "高血压性心脏病",
    },
    "PopulationStratum": {
        "HCM患者": "通用",
        "肥厚型心肌病患者": "通用",
        "HCM妊娠女性": "妊娠女性",
        "HCM合并房颤": "合并房颤",
        "流出道梗阻HCM": "梗阻性HCM",
    },
}

_EXAM_DEVICE_NOT_BASIS_RE = re.compile(
    r"^(?:12导联心电图|常规心电图|心电图|超声心动图|经胸超声心动图|经食管超声心动图|"
    r"心脏磁共振(?:成像)?|动态心电图|冠状动脉造影)(?:[和与及/].*)?$"
)
_GENERIC_DIFF_UMBRELLA_RE = re.compile(r"(?:其他.{0,8}疾病|拟表型疾病|代谢性疾病|全身性疾病|等疾病)$")

# 症状硬净闸：疾病/心律失常/死亡事件/检查结论/空泛修饰词绝不落入 Symptom
_INVALID_SYMPTOM_EXACT = frozenset({
    "心衰症状", "心力衰竭症状",
    "scd", "猝死", "心脏性猝死", "心跳骤停", "心脏停搏",
    "房颤", "心房颤动", "心房扑动", "室速", "室性心动过速", "持续性室性心动过速",
    "非持续性室性心动过速", "nsvt", "室颤", "心室颤动", "室上性心动过速", "心律失常",
    "卒中", "脑卒中", "心力衰竭", "心衰", "阻塞性睡眠呼吸暂停", "微循环障碍",
    "心电图异常", "超声心动图异常", "血压升高", "血压降低", "低血压", "高血压",
    "不适", "异常", "功能障碍", "劳累", "反流", "肥胖", "超重", "高龄", "低体重",
})
# 并发症硬净闸：纯症状或独立生活/代谢合并症不作为继发并发症
_INVALID_COMPLICATION_EXACT = frozenset({
    "呼吸困难", "劳力性呼吸困难", "胸痛", "胸闷", "疼痛", "心悸", "头晕", "乏力",
    "肥胖", "超重", "糖尿病", "高血压", "高脂血症", "心肌桥", "冠状动脉病变",
})
# 非治疗药拦截：溶剂/消融化学剂/检查激发剂/常规生化物质
_INVALID_DRUG_EXACT = frozenset({
    "酒精", "无水酒精", "乙醇", "无水乙醇", "注射用水", "灭菌注射用水", "纯化水",
    "亚硝酸异戊酯", "胆固醇", "凝血酶", "甘油三酯", "脱氧核糖核酸",
})
# 检验依据硬净闸：明显属于超声/心电/影像而非血液检验的指标自动纠偏到 ExamBasis
_NOT_LAB_BASIS_RE = re.compile(r"^(?:LVEF|左心室?射血分数|LVOTG|SAM征?|ST段|T波|Q波|室壁厚度)", re.I)
# 非检验项目：样本物质或超声激发试验
_INVALID_LAB_CHECK_RE = re.compile(r"(?:脱氧核糖核酸|核糖核酸|激发试验|新鲜冰冻血浆|^维生素K$)", re.I)
# 非检查项目：造影耗材/辅料
_INVALID_CHECK_EXACT = frozenset({"声学增强剂", "超声造影剂", "造影剂"})
# 叙述从句式伪项目名拦截（如"可能独立于HCM而单独导致这些并发症的遗传学病因检测"）
_CLAUSE_TEST_NAME_RE = re.compile(r"(?:可能独立于|单独导致|这些并发症|而单独|用于鉴别|有助于诊断)")
# 明确属于血/生化/免疫指标的检查名，即使模型错填进 exams 也归位到 labs
_ANALYTE_EXAM_TO_LAB_RE = re.compile(r"(?:水平|活性|浓度)(?:检测|测定)?$|^(?:血清|血浆|尿液?)?(?:肌酸激酶|生长激素|α-?半乳糖苷酶|铁蛋白|转铁蛋白)")
# 复合项拆分保护词（如"激发/负荷""静息/负荷""E/A""T1/T2"属于单项修饰语，绝不拆开）
_PROTECTED_SLASH_RE = re.compile(
    r"(?:激发|静息|运动|收缩|舒张|二维|三维|多普勒|无创|有创|左|右|上|下|前|后|Ⅰ|Ⅱ|Ⅲ|T1|T2|E|ST|mg|mmol|μmol|ng|pg|ml|mL|次)/"
    r"(?:负荷|激发|静息|舒张|收缩|多普勒|三维|有创|无创|右|左|下|上|后|前|Ⅱ|Ⅲ|Ⅳ|T2|A|e'?|T|dL|L|d|min|分|h)",
    re.I,
)
_COMPLETE_CHECK_HEAD_RE = re.compile(
    r"(?:检查|造影|活检|超声|超声心动图|心电图|CT|CTA|MRI|CMR|显像|扫描|测序|监测|导管|试验|筛查|分析|成像|成像术)$",
    re.I,
)
_COMPLETE_LAB_HEAD_RE = re.compile(
    r"(?:检测|测定|检验|检查|筛查|测序|分析|电泳|常规|生化|代谢|轻链|蛋白|利钠肽|钠尿肽|BNP|NT-?proBNP|酶|活性|水平|浓度|指标)$",
    re.I,
)
_COMPLETE_OP_HEAD_RE = re.compile(r"(?:手术|术|切开|切除|消融|移植|搭桥|成形|置换|修补|疏通|植入|置入)$")
# 边缘非核心产科/麻醉词：不作为心血管主病种常规推荐治疗/检查
_PERIPHERAL_TREATMENT_EXACT = frozenset({"麻醉", "产前检查", "羊水穿刺", "羊膜穿刺术", "体重指数"})


def _split_outside_parens(text: str, sep_re: re.Pattern[str]) -> list[str]:
    """Split text by sep_re only at parenthesis depth 0."""
    parts: list[str] = []
    depth = 0
    start = 0
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        if ch in "（(":
            depth += 1
            i += 1
            continue
        if ch in "）)":
            depth = max(0, depth - 1)
            i += 1
            continue
        if depth == 0:
            m = sep_re.match(text, i)
            if m:
                parts.append(text[start:i].strip())
                i = m.end()
                start = i
                continue
        i += 1
    parts.append(text[start:].strip())
    return [p for p in parts if p]


def _split_compound_names(label: str, raw: str) -> list[str]:
    """确定性拆分模型合并输出的复合枚举项，避免落库被 multi_item_node 误拒或污染词表。"""
    s = unicodedata.normalize("NFKC", str(raw or "")).strip()
    if not s:
        return []
    if label == "Drug" and s.startswith("复方"):
        return [s]

    # 1) 括号外枚举分隔符（、 ， ,）
    items = _split_outside_parens(s, re.compile(r"\s*[、，,]\s*"))
    if len(items) > 1 and label == "LabCheck":
        # 过滤拆分后失去主语的泛化残尾（如"α-半乳糖苷酶A活性、底物及衍生物水平检测"的后半截）
        filtered = [p for p in items if not re.match(r"^(?:底物|衍生物|相关指标|等)", p)]
        if filtered:
            items = filtered

    # 2) 括号外斜杠（仅拆独立并列项，保护"激发/负荷""E/A"等修饰复合词）
    if label in {"Check", "LabCheck", "Drug", "Disease", "Operation"}:
        expanded: list[str] = []
        for item in items:
            if "/" in item and not _PROTECTED_SLASH_RE.search(item):
                subs = _split_outside_parens(item, re.compile(r"\s*/\s*"))
                if len(subs) >= 2 and all(len(sub) >= 2 for sub in subs):
                    if label == "Check" and not all(_COMPLETE_CHECK_HEAD_RE.search(sub) for sub in subs):
                        expanded.append(item)
                    else:
                        expanded.extend(subs)
                        continue
            expanded.append(item)
        items = expanded

    # 3) 括号外"或者/或"（仅当两侧均是独立完整的临床实体名，保留"全外显子或全基因组测序"等共享中心词写法）
    if label in {"Check", "LabCheck", "Disease", "Operation"}:
        expanded = []
        for item in items:
            if re.search(r"或者|或", item):
                subs = _split_outside_parens(item, re.compile(r"\s*(?:或者|或)\s*"))
                if len(subs) >= 2 and all(len(sub) >= 2 for sub in subs):
                    ok = False
                    if label == "Check":
                        ok = all(_COMPLETE_CHECK_HEAD_RE.search(sub) for sub in subs)
                    elif label == "LabCheck":
                        ok = all(_COMPLETE_LAB_HEAD_RE.search(sub) for sub in subs)
                    elif label == "Operation":
                        ok = all(_COMPLETE_OP_HEAD_RE.search(sub) for sub in subs)
                    elif label == "Disease":
                        ok = all(len(sub) >= 3 or sub.endswith(("病", "症", "炎", "瘤", "梗阻", "狭窄")) for sub in subs)
                    if ok:
                        expanded.extend(subs)
                        continue
            expanded.append(item)
        items = expanded

    return [p for p in items if p]


def _norm_key(text: str) -> str:
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", str(text or "")).strip()).casefold()


def _clean_entity_name(label: str, raw: str) -> str:
    s = unicodedata.normalize("NFKC", str(raw or "")).strip()
    s = _LEADING_BULLET_RE.sub("", s)
    s = _SPACE_IN_CJK_RE.sub("", s)
    s = s.strip(" 《》\"'“”‘’。；;，,：:")
    if label in {"Check", "LabCheck", "ExamBasis", "LabBasis", "Drug", "Operation", "Treatment", "Disease"}:
        # 只去掉已知缩写，保留括号内的部位、人群、方法和时长。
        stripped = _TRAILING_PAREN_RE.sub("", s).strip()
        if len(stripped) >= 2:
            s = stripped
    if label == "Drug":
        # 剥离剂量/途径修饰前缀（如 "小剂量地高辛"→"地高辛"、"低剂量利尿剂"→"利尿剂"）
        stripped_d = _DRUG_DOSE_PREFIX_RE.sub("", s).strip()
        if len(stripped_d) >= 2:
            s = stripped_d
    if label == "Check":
        duration = re.fullmatch(r"(\d+)(?:\s*[~–—-]\s*(\d+))?\s*(?:h|小时)动态心电图(?:监测)?", s, re.I)
        if duration:
            s = duration[1] + ("~" + duration[2] if duration[2] else "") + "小时动态心电图"
    if label == "LabCheck":
        if _SANGER_RE.match(s):
            s = "Sanger法一代测序"
        elif _GENE_TEST_UNIFY_RE.match(s):
            s = "基因检测"
    for pat, repl in _VARIANT_FIXES:
        s = pat.sub(repl, s).strip()
    syn_map = _CANONICAL_SYNONYMS.get(label)
    if syn_map:
        if s in syn_map:
            s = syn_map[s]
        else:
            nk = _norm_key(s)
            for k, v in syn_map.items():
                if _norm_key(k) == nk:
                    s = v
                    break
    return s.strip()


def _alias_definition(disease: str, alias: str, chunks: list[dict[str, Any]]) -> str:
    """Only trust an explicit local definition. A title alone cannot prove an alias."""
    if not alias or _norm_key(alias) == _norm_key(disease):
        return ""
    def literal(term: str) -> str:
        return r"\s*".join(re.escape(c) for c in term if not c.isspace())

    # The English expansion may wrap across lines. One interleaved layout
    # line is tolerated only before a standalone uppercase abbreviation.
    gap = r"(?:[^\n]{1,64}\n\s*)?" if re.fullmatch(r"[A-Z][A-Z0-9-]{1,12}", alias) else ""
    pattern = re.compile(
        literal(disease) + r"\s*(?:[（(]\s*(?:[a-zA-Z0-9\- \n]{3,100}[，,]\s*"
        + gap + r")?|(?:又称|简称|亦称|别称为|别名)\s*[:：]?\s*)" + literal(alias) + r"(?=[ \t]*(?:[）)、，,。；;]|$))"
    )
    for chunk in chunks:
        match = pattern.search(str(chunk.get("content") or ""))
        if match:
            return match.string[match.start():match.end()+1]
    return ""


def recover_exam_alternative(
    graph: dict[str, Any], db: Any, load_chunks: Callable[[], list[dict[str, Any]]],
) -> None:
    """Complete a partial OR only from the current document, before normal verification."""
    from app.services.exam_basis_dict import ExamBasisDict

    chunks = None
    edges = graph.get("relationships") or []
    nodes = graph.get("nodes") or []
    for edge in list(edges):
        if not isinstance(edge, dict) or edge.get("type") != "DISEASE_HAS_EXAM_BASIS":
            continue
        props = edge.get("properties") or {}
        quote = edge.get("evidence")
        if not isinstance(quote, str) or not isinstance(props, dict):
            continue
        parsed = statement(quote)
        if (not parsed or parsed.operator != "or" or props.get("role") != "DIAGNOSTIC"
                or props.get("polarity") != "POS" or edge.get("other_claims")
                or compact(props.get("evidence_text") or quote) != compact(quote)):
            continue
        start = edge.get("start")
        root = next((n for n in nodes if isinstance(n, dict) and n.get("label") == "Disease"
                     and n.get("name") == start), None)
        if not root or not start:
            continue
        if chunks is None:
            chunks = load_chunks()
        names = [start]
        if parsed.target != start:
            if (parsed.target not in ((root.get("properties") or {}).get("aliases") or [])
                    or not _alias_definition(start, parsed.target, chunks)):
                continue
            names.append(parsed.target)
        if not any(src == parsed for chunk in chunks
                   for src, _ in anchored_statements(chunk.get("content") or "", names)):
            continue
        terms = [ExamBasisDict.lookup(db, lead_finding(p)) for p in (parsed.left, parsed.right)]
        if not all(terms) or terms[0][0] == terms[1][0]:
            continue
        existing = ExamBasisDict.lookup(db, edge.get("end") or "")
        if existing not in terms:
            continue
        code, name = terms[1 - terms.index(existing)]
        if any(isinstance(n, dict) and n.get("label") == "ExamBasis" and
               (n.get("name") == name or ExamBasisDict.lookup(db, n.get("name")) == (code, name))
               for n in nodes):
            continue
        section = props.get("source_name") or ""
        basis = {"polarity": "POS", "evidence_text": quote, "source_name": section}
        nodes.append({"label": "ExamBasis", "name": name, "dict_term_code": code, "properties": basis})
        edges.append({"start": start, "end": name, "type": edge["type"], "evidence": quote,
                      "properties": {**basis, "role": "DIAGNOSTIC"}, "confidence": edge.get("confidence", 0.8)})
        graph.setdefault("_entity_info_cache", {})["ExamBasis\0" + name] = {
            "label": "ExamBasis", "name": name, "evidence": quote, "section": section, "mentions": 1,
        }


def _safe_name_merge(label: str, old: str, canonical: str) -> bool:
    """Uncoded proposals must preserve quantities, technique and population."""
    def identity(text: str) -> str:
        text = _norm_key(text).replace("心室率控制", "室率控制")
        if label == "Check":
            text = text.removesuffix("检查")
        return text

    return identity(old) == identity(canonical)


def _salvage_truncated_fact_json(raw: str) -> dict[str, Any]:
    """多键 JSON 截断抢救器：即使极长临床片段发生尾部截断，也能完整抢救每个顶层数组里已闭合的对象。"""
    text = str(raw or "").strip()
    if not text:
        return {}
    # 剥离可能的 markdown 代码围栏
    if text.startswith("```"):
        text = re.sub(r"^```[a-zA-Z]*\s*", "", text)
        text = re.sub(r"\s*```$", "", text)
    # Some providers emit literal newlines inside quotation fields. Decode
    # the complete envelope before looking at any nested JSON objects.
    decoder = json.JSONDecoder(strict=False)
    # 先尝试直接解析
    start = text.find("{")
    if start < 0:
        return {}
    try:
        obj, _ = decoder.raw_decode(text, start)
        if isinstance(obj, dict):
            return obj
    except ValueError:
        pass

    salvaged: dict[str, Any] = {}
    array_key_re = re.compile(r'"([A-Za-z_][A-Za-z0-9_]*)"\s*:\s*\[')
    for m in array_key_re.finditer(text):
        key = m.group(1)
        pos = m.end()
        items: list[Any] = []
        n = len(text)
        while pos < n:
            while pos < n and text[pos] in " \t\r\n,":
                pos += 1
            if pos >= n or text[pos] == "]":
                break
            try:
                val, end_pos = decoder.raw_decode(text, pos)
                items.append(val)
                pos = end_pos
            except ValueError:
                break
        if items:
            salvaged[key] = items
    return salvaged


@dataclass
class ClinicalBundle:
    bundle_id: int
    role: str  # "diagnosis" | "differential" | "treatment" | "general"
    section_path: str
    chunk_indexes: list[int] = field(default_factory=list)
    text: str = ""


def build_clinical_bundles(
    chunks: list[dict[str, Any]],
    *,
    max_chars: int = 3800,
) -> list[ClinicalBundle]:
    """按章节树与临床语义角色聚合正文切片，保留完整父子章节面包屑与表格上下文。"""
    if not chunks:
        return []
    roles_info = classify_chunk_roles(chunks)
    diff_set = roles_info["differential"]

    # 维护十进制章节父标题栈（如 6 -> 6 治疗, 6.2 -> 6.2 梗阻性HCM治疗）
    heading_by_num: dict[str, str] = {}
    tagged: list[tuple[int, str, str, str]] = []  # (chunk_idx, role, breadcrumb, block_text)

    for idx, ch in enumerate(chunks):
        sec = unicodedata.normalize("NFKC", str(ch.get("section_title") or "")).strip()
        content = unicodedata.normalize("NFKC", str(ch.get("content") or "")).strip()
        if not content:
            continue

        breadcrumb = sec or "正文"
        if sec:
            m = _DECIMAL_NUM_RE.match(sec)
            if m:
                num = m.group(1)
                heading_by_num[num] = sec
                parts = num.split(".")
                ancestors: list[str] = []
                for depth in range(1, len(parts)):
                    prefix = ".".join(parts[:depth])
                    if prefix in heading_by_num:
                        ancestors.append(heading_by_num[prefix])
                if ancestors:
                    breadcrumb = " > ".join([*ancestors, sec])

        if idx in diff_set:
            role = "differential"
        elif sec and _TREATMENT_SEC_RE.search(breadcrumb) and not _DIAGNOSIS_SEC_RE.search(sec):
            role = "treatment"
        elif sec and _DIAGNOSIS_SEC_RE.search(sec):
            role = "diagnosis"
        elif sec and _TREATMENT_SEC_RE.search(breadcrumb):
            role = "treatment"
        else:
            role = "general"

        # A single long paragraph or table can itself exceed the budget.
        # Prefer complete rows/sentences and keep the original chunk index.
        heading = f"【章节：{breadcrumb}】\n"[:max(0, max_chars // 3)]
        room = max(1, max_chars - len(heading))
        if content.startswith("[TABLE]") and len(content) > room:
            lines = content.splitlines(keepends=True)
            if (len(lines) > 2 and "\t" in lines[1] and len(lines[0] + lines[1]) < room // 2
                    and re.search(r"推荐|人群|条件|分型|证据|项目|名称|类别", lines[1])):
                header = lines[0] + lines[1]
                part = header
                for row in lines[2:]:
                    if len(part) + len(row) > room and part != header:
                        tagged.append((idx, role, breadcrumb, heading + part))
                        part = header
                    if len(row) > room - len(header):
                        # Keep the original chunk for review. Never send a detached
                        # fragment with neither a header nor a population column.
                        logger.warning("Table row exceeds semantic budget in chunk %s", idx)
                        continue
                    else:
                        part += row
                if part != header:
                    tagged.append((idx, role, breadcrumb, heading + part))
                continue
        start = 0
        while start < len(content):
            end = min(len(content), start + room)
            if end < len(content):
                boundary = max(content.rfind(sep, start + room // 2, end) for sep in ("\n", "。", "；", "！", "？"))
                if boundary >= start:
                    end = boundary + 1
            tagged.append((idx, role, breadcrumb, heading + content[start:end]))
            start = end

    bundles: list[ClinicalBundle] = []
    cur_role = ""
    cur_idxs: list[int] = []
    cur_sections: list[str] = []
    cur_parts: list[str] = []
    cur_len = 0

    def flush() -> None:
        nonlocal cur_role, cur_idxs, cur_sections, cur_parts, cur_len
        if not cur_parts:
            return
        bundles.append(
            ClinicalBundle(
                bundle_id=len(bundles) + 1,
                role=cur_role,
                section_path=" / ".join(dict.fromkeys(cur_sections))[:160],
                chunk_indexes=list(cur_idxs),
                text="\n\n".join(cur_parts),
            )
        )
        cur_role = ""
        cur_idxs = []
        cur_sections = []
        cur_parts = []
        cur_len = 0

    for idx, role, breadcrumb, block in tagged:
        sibling = (cur_parts and role == "treatment" and breadcrumb != cur_sections[-1]
                   and not breadcrumb.startswith(cur_sections[-1] + " > "))
        if cur_parts and (role != cur_role or sibling or cur_len + len(block) > max_chars):
            flush()
        cur_role = role
        cur_idxs.append(idx)
        cur_sections.append(breadcrumb)
        cur_parts.append(block)
        cur_len += len(block) + 2
    flush()
    # 合并极短的非鉴别诊断碎片（<800 字过场/小节），减少冗余 LLM 调用；
    # 鉴别诊断（differential）始终严格隔离，绝不与主病种段落混拼。
    if len(bundles) > 1:
        coalesced: list[ClinicalBundle] = []
        for b in bundles:
            if (
                coalesced
                and ("treatment" not in (b.role, coalesced[-1].role)
                     or b.section_path == coalesced[-1].section_path)
                and b.role != "differential"
                and coalesced[-1].role != "differential"
                and (len(b.text) < 800 or len(coalesced[-1].text) < 800)
                and (b.role == coalesced[-1].role or "general" in (b.role, coalesced[-1].role))
                and len(coalesced[-1].text) + len(b.text) + 2 <= max_chars
            ):
                prev = coalesced[-1]
                merged_role = prev.role if prev.role == b.role else "general"
                merged_sections = " / ".join(
                    dict.fromkeys(
                        s.strip()
                        for s in (prev.section_path.split(" / ") + b.section_path.split(" / "))
                        if s.strip()
                    )
                )[:160]
                coalesced[-1] = ClinicalBundle(
                    bundle_id=prev.bundle_id,
                    role=merged_role,
                    section_path=merged_sections,
                    chunk_indexes=[*prev.chunk_indexes, *b.chunk_indexes],
                    text=f"{prev.text}\n\n{b.text}",
                )
            else:
                coalesced.append(b)
        for idx_b, item in enumerate(coalesced, start=1):
            item.bundle_id = idx_b
        bundles = coalesced
    return bundles


# ── Prompt 构建器（按角色极简高密、强临床约束）────────────────────────────────
_SYS_BASE = (
    "你是资深三甲医院临床医学知识图谱架构师，正在为临床决策支持系统（CDSS）从权威医学指南中抽取"
    "高精度、零噪音的结构化临床知识事实。\n"
    "通用铁律：\n"
    "1. 严格忠实于给定指南原文，绝不编造原文没有的数值、阈值、推荐等级或药物；\n"
    "2. 每条抽取事实的 evidence_text 必须直接连续逐字摘录含主语、适用条件、否定和例外的完整支撑句，严禁改写拼接；\n"
    "3. 宁缺毋滥：背景闲聊、流行病学顺带提及、参考文献引述一律不抽；\n"
    "表格逐行读取，首列人群或条件必须保留，禁止跨行借用。流程图只读明确连接并保留分支前提。\n"
    "先定位本段主语与事件，再分清前提、动作、结果。鉴别疾病及其亚型的所见不得转给主病或上位病。\n"
    "鉴别事实按目标病和原句分别输出。仅列举一组疾病、概述治疗差异、描述检查效能时，不填鉴别所见。"
    "diff_points 逐字摘录本病的区分点及完整限定语。共同表现填 overlap_points，建议补查只填 key_tests。"
    "不得将‘甲或乙病’的共同表现写成某一病的独立阳性证据。不从通用病名推断具体器官或亚型。\n"
    "exams/labs 只收明确建议、用途或适应证。若甲异常应查乙，只推荐乙；不推荐甲、仅报阳性比例均不生成正向推荐。"
    "试验或用药后出现的反应不填疾病症状。原文未说明的系统、等级和条件留空。\n"
    "检查与检验分列，同一项目不重复。保留部位、导联、方法、时长、单位、比较符和人群。"
    "上位概念不推断具体部位，饱和度不简写为浓度；或、且、除外均按原文保留，无法表达则省略。\n"
    "4. 仅输出合法 JSON 对象，不要 markdown 代码块，不要任何额外解释文字。"
)


def _build_bundle_prompt(
    title: str,
    focus_disease: str,
    bundle: ClinicalBundle,
) -> tuple[str, str]:
    header = (
        f"文档标题：{title}\n"
        f"目标聚焦病种：{focus_disease}（含其亚型与英文缩写，只抽归属于该病种的临床知识）\n"
        f"当前章节范围：{bundle.section_path}\n\n"
        f"指南原文片段：\n{bundle.text}\n\n"
    )
    if bundle.role == "differential":
        schema_doc = (
            "本片段为【鉴别诊断章节】，只抽取目标病种与鉴别病种的对比事实，绝不抽取他病药物/他病检验作为主病种知识。\n"
            "返回 JSON：\n"
            '{\n'
            '  "differentials": [\n'
            '    {\n'
            '      "target_disease": "鉴别疾病原名，保留器官和亚型限定，不自行扩写病名",\n'
            '      "priority": "MUST_RULE_OUT 或 COMMON",\n'
            '      "overlap_points": "仅填与主病种共同/相似的表型（如左心室壁肥厚、胸痛）；严禁把待鉴别病特有的病因或检验指标异常（如生长激素/IGF-1分泌过多）塞进这里",\n'
            '      "diff_points": "具体可结构化的鉴别要点（包含心电图/超声/CMR具体异常、数值阈值如室壁厚度≤15 mm、特异检验指标异常及典型临床体征，勿只写笼统总述）",\n'
            '      "key_tests": "关键鉴别检查或检验",\n'
            '      "evidence_text": "原文逐字支撑句"\n'
            '    }\n'
            '  ]\n'
            '}'
        )
        return _SYS_BASE, header + schema_doc

    diag_fields = (
        '  "disease_profile": {"aliases": ["缩写或常见亚型名如HCM/梗阻性HCM"], "diagnostic_criteria": "核心诊断标准摘要(原文有才填)", "specialty": "所属专科"},\n'
        '  "symptoms": [\n'
        '    {"name": "本病自身症状或体征（不良反应、试验后症状一律不填）；严禁放房颤/室速/室颤/猝死/SCD/卒中/睡眠呼吸暂停/心电图异常/不适", '
        '"body_system": "所属系统", "is_danger_signal": false, "applicable_population": "成人/儿童/通用", '
        '"clinical_note": "特点说明", "evidence_text": "原文逐字句"}\n'
        '  ],\n'
        '  "complications": [\n'
        '    {"name": "本病继发并发症标准名(严禁放纯症状/肥胖/高血压/冠心病/心肌桥/手术操作并发症)", '
        '"typical_manifestation": "典型表现", "high_risk_factor": "高危因素", "warning_window": "预警时间窗", "evidence_text": "原文逐字句"}\n'
        '  ],\n'
        '  "exams": [\n'
        '    {"action_quote": "原文中指向该检查的建议或明确用途短语（必填）", "name": "具体检查项目标准名(合并等价写法，如超声心动图/12导联心电图/24~48小时动态心电图/心脏磁共振成像/运动负荷试验/冠状动脉造影)", '
        '"exam_class": "超声/心电图/影像学/核医学/有创检查/功能检查/病理", "exam_site": "部位", '
        '"indication": "具体临床适用指征", "contraindication": "禁忌(有才填)", '
        '"recommendation_class": "Ⅰ/Ⅱa/Ⅱb/Ⅲ(原文有才填)", "evidence_level": "A/B/C(原文有才填)", "evidence_text": "原文逐字句"}\n'
        '  ],\n'
        '  "labs": [\n'
        '    {"action_quote": "原文中指向该检验的建议或明确用途短语（必填）", "name": "具体血液/生化/基因检验项目名(严禁放超声/心电图/激发试验/DNA样本)", '
        '"lab_class": "血液检查/生化检查/遗传学检测/标志物", "clinical_meaning": "临床意义", '
        '"indication": "适用指征", "recommendation_class": "", "evidence_level": "", "evidence_text": "原文逐字句"}\n'
        '  ],\n'
        '  "exam_bases": [\n'
        '    {"name": "检查异常发现标准短名，保留所见自身限定，勿写检查设备名（优先用标准词：室间隔肥厚/左心室壁增厚/SAM征/左心室流出道梗阻/钆对比剂延迟强化/T波倒置/T波深倒置/病理性Q波/ST-T改变/QT间期延长/左心室高电压/左心房增大/左心室增大/心室壁瘤/电轴左偏/异常P波/冠状动脉狭窄；严禁抽否定句）", '
        '"polarity": "POS", "role": "DIAGNOSTIC/SUPPORT/MONITOR", "strength": 0.9, '
        '"quant_imageology": "仅原文有明确数值阈值或典型形态时填简短影像特征如左心室壁厚度≥15mm，无数值留空", '
        '"description": "人群限定/形态与阈值说明", "evidence_text": "原文逐字句"}\n'
        '  ],\n'
        '  "lab_bases": [\n'
        '    {"name": "血液/体液检验指标标准短名（如肌钙蛋白/N端-B型钠尿肽前体/B型利钠肽/肾小球滤过率/尿酸；严禁放LVEF等超声指标，严禁放基因检测名单）", '
        '"direction": "HIGH或LOW", "role": "DIAGNOSTIC/SUPPORT/MONITOR", "reference_range": "参考区间(有才填)", '
        '"strength": 0.7, "evidence_text": "原文逐字句"}\n'
        '  ],\n'
        '  "differentials": [{"target_disease": "若正文显式提到需鉴别疾病才填", "priority": "COMMON", "overlap_points": "", "diff_points": "", "key_tests": "", "evidence_text": ""}],\n'
    )

    header += (
        "同一治疗在不同人群、阶段、时长区间或推荐等级下分别输出，每条只绑定本条件对应的等级。"
        "保留若、仅限、除非、无禁忌、阈值、单位与例外。引文必须包含适用前提和干预原句。"
        "方案名只引用本节明确列出的方案，不能从邻节借用。未明确归属时留空。"
        "仅提及、疗效不确定、慎用、避免与证据不足均不得转成正向推荐或明确禁忌。"
        "人群和条件尽量逐字摘录，不要拼接多条结论。\n"
    )
    treat_fields = (
        '  "treatment_plans": [\n'
        '    {"name": "清晰的临床分场景方案短名(4~14字，如梗阻性HCM药物治疗/合并心衰的治疗/合并房颤的抗凝与室率控制/室间隔减容治疗/心脏性猝死预防/终末期治疗/妊娠期管理)", '
        '"applicable_subtype": "适用亚型/分期", "treatment_principle": "治疗原则摘要", "stage": "阶段", "evidence_level": "", "evidence_text": "原文逐字句"}\n'
        '  ],\n'
        '  "drug_decisions": [\n'
        '    {"drug_name": "优先具体药品通用名(如美托洛尔/比索洛尔/普萘洛尔/维拉帕米/地尔硫卓/丙吡胺/胺碘酮/索他洛尔/美西律/华法林/地高辛/硝苯地平/硝酸甘油/多巴胺/多巴酚丁胺/螺内酯/达格列净/恩格列净/玛伐凯泰)；无具体药名才填药类(如β受体阻滞剂/直接口服抗凝剂/襻利尿剂/ACEI/ARB)；严禁抽无水酒精和亚硝酸异戊酯", '
        '"pharm_class": "药理分类", '
        '"polarity": "INDICATED(推荐/可用) 或 CONTRAINDICATED(原文明确禁用或禁忌)", '
        '"recommendation_class": "Ⅰ/Ⅱa/Ⅱb/Ⅲ(原文有才填)", "evidence_level": "A/B/C(原文有才填)", '
        '"applicable_condition": "必填！写清临床适用或禁忌前提条件(如：有症状梗阻性HCM一线；无梗阻合并房颤控制室率；梗阻性HCM可能有害禁用)", '
        '"population_stratum": "简短人群/亚型标签(如梗阻性HCM/非梗阻性HCM/合并房颤/LVEF<50%心衰/妊娠女性/儿童，通用留空)", '
        '"dosage": {"summary": "仅原文明确给出具体剂量用法时填如普萘洛尔起始10mg/次3~4次/d最大200mg/d，无具体剂量整项填null", "single_dose_min": "", "single_dose_default": "", "single_dose_max": "", "dose_unit": "", "freq_code": "", "route": ""}, '
        '"adverse_reaction": "仅原文提到明确不良反应症状时填(如低血压/心动过缓/房室传导阻滞)，严禁填药名列表", '
        '"plan_name": "对应treatment_plans中的方案名", "evidence_text": "原文逐字句"}\n'
        '  ],\n'
        '  "procedures_and_treatments": [\n'
        '    {"name": "标准术式或器械治疗名(严禁抽麻醉/产前检查/羊水穿刺)", '
        '"kind": "Operation(外科/介入手术，如室间隔心肌切除术/经皮室间隔心肌消融术/导管消融术/心脏移植术) 或 Treatment(器械/电治疗，如植入型心律转复除颤器/双腔起搏器/左心室辅助装置/心脏电复律术)", '
        '"polarity": "INDICATED或CONTRAINDICATED", "recommendation_class": "", "evidence_level": "", '
        '"population_stratum": "原文适用人群", "indication": "具体适应证", "contraindication": "禁忌证(有才填)", '
        '"post_complications": ["仅填该手术/介入操作自身并发症如心肌梗死/Ⅲ度房室传导阻滞"], '
        '"plan_name": "对应方案名", "evidence_text": "原文逐字句"}\n'
        '  ],\n'
        '  "scales": [\n'
        '    {"name": "标准风险评分/预测模型名(如HCM Risk-SCD/HCM Risk-Kids/PRIMACY/CHA2DS2-VASc评分/HAS-BLED评分)", '
        '"abbr": "", "applicable_population": "适用人群", "item_composition": "评估指标构成", "score_stratification": "风险分层阈值与决策", "evidence_text": "原文逐字句"}\n'
        '  ],\n'
        '  "management_and_followup": [\n'
        '    {"name": "简洁短语≤18字(如每1~2年SCD风险评估/每12~24个月心电图超声随访/遗传咨询，严禁抄长句或适应证条件)", '
        '"interval": "随访周期如每6~12个月", "applicable_population": "适用人群", "description": "具体随访管理要求", "evidence_text": "原文逐字句"}\n'
        '  ],\n'
        '  "rehab_prescriptions": [\n'
        '    {"name": "简洁短语≤16字(如个体化低中强度运动/避免高强度竞技运动/限制饮酒/均衡饮食/少食多餐/心理筛查支持)", '
        '"category": "运动/饮食/生活方式/心理", "applicable_population": "适用人群", "recommendation_class": "", '
        '"prescription_content": "具体建议内容", "evidence_text": "原文逐字句"}\n'
        '  ],\n'
    )

    if bundle.role in {"diagnosis", "general"}:
        header += (
            "exams、labs 将直接生成正向检查/检验推荐。先逐字定位 action_quote，再填写 name；"
            "找不到指向该项目的动作或明确用途时，不创建该项。每个项目单独一项，保留原文的备选关系。"
            "以下是字段边界示例（仅示意，不要照抄）：\n"
            "• 已有甲检查异常，应进一步行乙检查 → 只填乙，甲是前提。"
            "甲检测阳性者采用另一诊断阈值 → 阈值及前提写入诊断依据，labs=[]。\n"
            "• 某基因变异是病因、存在于一定比例的患者 → 没有检测动作，labs=[]，不得自造基因检测项目。"
            "建议某人群行该检测 → 可填 labs，须保留人群和建议原句。\n"
            "• 不推荐用甲激发，乙试验后可出现丙 → 甲不进 exams，丙不进 symptoms。问诊和家族史采集不属于设备检查。\n"
            "复查每条分号后的独立建议，尤其不要漏掉「必要时行甲、乙或丙筛查」。"
            "甲、乙、丙分别提取，indication 写清必要时及三者可选关系，action_quote 逐字保留整个条件分句。"
            "原文明确要求用某项技术评估具体指标时，保留技术和用途；仅作方法举例的不单独推荐。不能将「甲检测阳性者」改写为「建议甲检测」。\n"
        )
    if bundle.role == "diagnosis":
        schema_doc = (
            "本片段为【定义、临床表现与诊断检查章节】，请抽取目标病种的高质量诊断与临床表现事实（没有的数组返回 []）：\n"
            "{\n"
            + diag_fields
            + '  "scales": [{"name": "标准评分名", "abbr": "", "applicable_population": "", "item_composition": "", "score_stratification": "", "evidence_text": ""}]\n'
            "}"
        )
        return _SYS_BASE, header + schema_doc

    if bundle.role == "treatment":
        schema_doc = (
            "本片段为【风险分层、治疗决策、随访与康复管理章节】，请重点抽全推荐与禁忌用药、适用亚型前提条件、推荐等级、剂量、手术器械、量表、随访和康复建议（没有的数组返回 []）：\n"
            "{\n"
            + treat_fields
            + '  "complications": [{"name": "仅在文中明确提到本病并发症且非手术并发症时填", "typical_manifestation": "", "high_risk_factor": "", "warning_window": "", "evidence_text": ""}],\n'
            '  "exams": [{"name": "仅在治疗/随访章节明确推荐的监测检查时填", "exam_class": "", "exam_site": "", "indication": "", "contraindication": "", "recommendation_class": "", "evidence_level": "", "evidence_text": ""}]\n'
            "}"
        )
        return _SYS_BASE, header + schema_doc

    # general: full compact clinical fact IR
    schema_doc = (
        "请从本片段中抽取目标病种的高精度结构化临床事实（没有的数组返回 []）：\n"
        "{\n"
        + diag_fields
        + treat_fields.rstrip(",\n") + "\n"
        "}"
    )
    return _SYS_BASE, header + schema_doc


# ── 确定性临床事实 IR → 图谱投影器 ───────────────────────────────────────────
def _non_empty_dict(d: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in d.items() if v not in (None, "", [], {})}


def _merge_str(old: str, new: str) -> str:
    o = str(old or "").strip()
    n = str(new or "").strip()
    if not n:
        return o
    if not o:
        return n
    if n in o:
        return o
    if o in n:
        return n
    return f"{o}；{n}"


def _format_rec_grade(rec_cls: str, ev_lvl: str) -> str:
    r = str(rec_cls or "").strip()
    e = str(ev_lvl or "").strip()
    if r and e:
        return f"{r}，{e}"
    return r or e


def _unsupported_fact(kind: str, name: str, quote: str, context: str = "", action: str | None = None) -> str:
    """Check each claim before it can create a node or overwrite a supported claim."""
    text = _norm_key(quote)
    if not text:
        return "missing_quote"
    if kind == "HAS_SYMPTOM":
        # A list of adverse reactions may not contain the preceding procedure.
        for clause in re.split(r"[。;！？]", text):
            if "不良反应" in clause and _norm_key(name) in clause:
                return "provoked_symptom"
    if kind == "RECOMMEND_CHECK" and re.fullmatch(r"(?:系统)?(?:家族史|病史)?(?:问询|询问|问诊|采集)", name):
        return "history_not_test"
    if kind != "HAS_SYMPTOM":
        if action is not None:
            if (not isinstance(action, str) or not literal_action_in(quote, action)
                    or (context and not literal_action_in(context, action))):
                return "unsupported_action"
        # An agent can be separated from the negation by a risk clause.
        stem = re.sub(r"(?:负荷试验|激发试验)$", "", _norm_key(name))
        if len(stem) >= 3 and stem != _norm_key(name) and re.search(
                r"不(?:再)?推荐(?:常规)?(?:使用|利用|采用)?" + re.escape(stem), text):
            return "positive_recommendation_negated"
        if len(stem) >= 3 and stem != _norm_key(name) and re.search(
                re.escape(stem) + r"[^。;]{0,45}(?:也|故|因而)不作为推荐(?:的)?方法", text):
            return "positive_recommendation_negated"
        if (text.rstrip("。;，,").endswith(_norm_key(name) + "异常")
                and not re.search(r"推荐|建议|应行|需行|应当|可行|用于|有助", text)):
            return "test_result_is_premise"
        # Recover a negation cut off immediately before a model quotation.
        if text.startswith(("推荐", "建议", "应行", "应进行", "可行")):
            full = _norm_key(context)
            if full.count(text) == 1 and full.partition(text)[0].endswith(("不", "未曾", "并非")):
                return "truncated_negation"
        if (re.search(r"(?:约|超过|有研究提示|研究显示|占|超半数).{0,65}(?:\d+%|半数)", text)
                and not re.search(r"推荐|建议|应行|需行|应当|可行|检查|可用于|有助|评估|筛查|检测|诊断", text)):
            return "descriptive_statistic"
        if ("基因检测" in name and re.search(r"基因检测(?:结果)?阳性(?:者|结果|时)", text)
                and not re.search(r"推荐|建议|应行|需行|应当|可行", text)):
            return "test_result_is_premise"
    flags = source_context_flags(kind, "", name, {}, {"quote": quote})
    return flags[0] if flags else ""


def _test_items(data: dict[str, Any]) -> tuple[list[dict], list[dict]]:
    """Route duplicate or misclassified laboratory items out of exams into labs."""
    labs = [v for v in data.get("labs") or [] if isinstance(v, dict)]
    lab_keys = {(_norm_key(v.get("name")), _norm_key(v.get("evidence_text"))) for v in labs}
    exams = []
    for item in data.get("exams") or []:
        if not isinstance(item, dict):
            continue
        raw_name = str(item.get("name") or "").strip()
        name = _norm_key(raw_name)
        quote = _norm_key(item.get("evidence_text"))
        analyte = name.removesuffix("检测")
        if (analyte.endswith(("水平", "活性", "浓度")) and analyte in quote
                and (analyte, quote) in lab_keys):
            # Preserve both conditions as separate claims when they differ.
            labs.append({**item, "name": raw_name.removesuffix("检测")})
        elif name in {"血常规", "血生化检查", "血生化指标", "血常规和血生化检查"} or _ANALYTE_EXAM_TO_LAB_RE.search(raw_name):
            labs.append(item)
        else:
            exams.append(item)
    return exams, labs


def project_clinical_facts_to_graph(
    bundle_outputs: list[tuple[ClinicalBundle, dict[str, Any]]],
    *,
    doc_title: str,
    focus_disease_name: str,
    focus_disease_code: str = "",
    chunks: list[dict[str, Any]],
    relation_templates: list[dict[str, Any]],
    node_classes: list[dict[str, Any]],
    dict_matcher: Any | None = None,
    pack_categories: list[str] | None = None,
) -> dict[str, Any]:
    """将多章节抽取出的 Clinical Fact IR 确定性清洗、字典对齐去重并单一归口投影到模板图谱。"""
    allowed_labels = {
        str(nc.get("classCode") or nc.get("code") or nc.get("label") or "").strip()
        for nc in (node_classes or ())
    }
    allowed_rels = {
        str(rt.get("relationCode") or rt.get("code") or "").strip()
        for rt in (relation_templates or ())
    }

    # (label, norm_key) -> node dict
    nodes_by_key: dict[tuple[str, str], dict[str, Any]] = {}
    entity_info_cache: dict[str, dict[str, Any]] = {}
    # (start_label, start_key, rel_type, end_label, end_key) -> rel dict
    rels_by_key: dict[tuple[str, str, str, str, str], dict[str, Any]] = {}

    def ensure_node(
        label: str,
        raw_name: str,
        props: dict[str, Any] | None = None,
        *,
        evidence: str = "",
        section: str = "",
        extra_attrs: dict[str, Any] | None = None,
    ) -> tuple[str, str] | None:
        if allowed_labels and label not in allowed_labels:
            return None
        name = _clean_entity_name(label, raw_name)
        if not name or len(name) < 2 and not (label == "Alias" and name):
            return None
        nk = _norm_key(name)
        if not nk:
            return None
        key = (label, nk)
        clean_p = _non_empty_dict(props or {})
        if key not in nodes_by_key:
            node_obj: dict[str, Any] = {
                "label": label,
                "name": name,
                "properties": dict(clean_p),
            }
            if extra_attrs:
                node_obj.update(extra_attrs)
            nodes_by_key[key] = node_obj
        else:
            existing_p = nodes_by_key[key]["properties"]
            for pk, pv in clean_p.items():
                if isinstance(pv, list):
                    prev = existing_p.get(pk)
                    merged_l = list(prev) if isinstance(prev, list) else ([prev] if prev else [])
                    for x in pv:
                        if x and x not in merged_l:
                            merged_l.append(x)
                    if merged_l:
                        existing_p[pk] = merged_l
                elif pk not in existing_p or not str(existing_p[pk]).strip():
                    existing_p[pk] = pv
                elif pk in {"indication", "indication2", "contraindication", "highRiskFactor", "typicalManifestation", "diagnosticCriteria"}:
                    existing_p[pk] = _merge_str(existing_p[pk], str(pv))
            if extra_attrs:
                for ak, av in extra_attrs.items():
                    if av and ak not in nodes_by_key[key]:
                        nodes_by_key[key][ak] = av

        cache_k = f"{label}\u0000{name}"
        if cache_k not in entity_info_cache and (evidence or section):
            entity_info_cache[cache_k] = {
                "label": label,
                "name": name,
                "evidence": str(evidence or "")[:200],
                "section": str(section or "")[:100],
                "mentions": 1,
                "candidate_score": 0.9,
            }
        elif cache_k in entity_info_cache:
            entity_info_cache[cache_k]["mentions"] = int(entity_info_cache[cache_k].get("mentions") or 1) + 1
            if not entity_info_cache[cache_k].get("evidence") and evidence:
                entity_info_cache[cache_k]["evidence"] = str(evidence)[:200]
        return key

    def ensure_rel(
        start_ref: tuple[str, str] | None,
        rel_type: str,
        end_ref: tuple[str, str] | None,
        *,
        evidence: str = "",
        props: dict[str, Any] | None = None,
        confidence: float = 0.9,
    ) -> None:
        if not start_ref or not end_ref or start_ref == end_ref:
            return
        if allowed_rels and rel_type not in allowed_rels:
            return
        rkey = (start_ref[0], start_ref[1], rel_type, end_ref[0], end_ref[1])
        clean_p = _non_empty_dict(props or {})
        if (rel_type in {"RECOMMEND_CHECK", "RECOMMEND_LAB_CHECK", "RECOMMEND_OPERATION",
                          "RECOMMEND_TREATMENT", "DISEASE_HAS_INDICATED_DRUG"}
                and not clean_p.get("recommendation_class") and not clean_p.get("evidence_level")):
            # A single terminal marker in the quoted clause, with a literal
            # target. Never borrow a grade from the following recommendation.
            markers = list(recommendation_markers(evidence))
            if len(markers) == 1:
                mark = markers[0]
                clause = re.split(r"[；;。！？]", evidence[:mark["start"]])[-1]
                target = nodes_by_key[end_ref]["name"]
                if (not evidence[mark["end"]:].strip("。；; \n\t.")
                        and re.sub(r"\s+", "", target) in re.sub(r"\s+", "", clause)
                        and not re.search(r"不推荐|禁用|不应|避免", clause)):
                    clean_p.update(recommendation_class=mark["recommendation_class"],
                                   evidence_level=mark["evidence_level"])
        if rkey not in rels_by_key:
            rels_by_key[rkey] = {
                "start_ref": start_ref,
                "end_ref": end_ref,
                "type": rel_type,
                "evidence": str(evidence or ""),
                "properties": dict(clean_p),
                "confidence": confidence,
            }
        else:
            existing = rels_by_key[rkey]
            if preserve_claims(existing, {"evidence": evidence, "properties": clean_p}):
                return
            if not existing["evidence"] and evidence:
                existing["evidence"] = str(evidence)
            ep = existing["properties"]
            for pk, pv in clean_p.items():
                if pk not in ep or not str(ep[pk]).strip():
                    ep[pk] = pv
                elif pk in {"condition", "usage_note", "overlap_points", "diff_points", "key_tests"}:
                    ep[pk] = _merge_str(ep[pk], str(pv))

    # 1) 创建目标主疾病根节点与本篇入库指南节点（1 篇文档最多 1 个 CLINICAL_GUIDELINES）
    head_ev = str(chunks[0].get("content") or "").strip()[:180] if chunks else doc_title
    head_sec = str(chunks[0].get("section_title") or "").strip()[:100] if chunks else ""
    root_props: dict[str, Any] = {}
    if focus_disease_code:
        root_props["icd10"] = focus_disease_code
    root_ref = ensure_node(
        "Disease",
        focus_disease_name,
        root_props,
        evidence=head_ev,
        section=head_sec,
        extra_attrs={"dict_term_code": focus_disease_code} if focus_disease_code else None,
    )

    clean_guide = _clean_guideline_title(doc_title)
    guide_ref: tuple[str, str] | None = None
    if clean_guide and "CLINICAL_GUIDELINES" in allowed_labels:
        year_m = re.search(r"(199\d|20[0-3]\d)", doc_title or "")
        guide_props = _non_empty_dict({
            "applicableDisease": focus_disease_name,
            "publishYear": year_m.group(1) if year_m else "",
            "reference": doc_title,
        })
        guide_ref = ensure_node(
            "CLINICAL_GUIDELINES", clean_guide, guide_props,
            evidence=head_ev, section=head_sec,
        )
        ensure_rel(root_ref, "DISEASE_HAS_CLINICAL_GUIDELINES", guide_ref, evidence=head_ev, confidence=0.95)

    # 2) 遍历所有 Bundle 抽取出的临床事实 IR，按单一归口投影

    definitions: dict[str, str] = {}
    # Recover explicit comparisons within ECG/imaging chapters as well as
    # differential chapters. Only use aliases defined in this document.
    for _, facts in bundle_outputs:
        profile = facts.get("disease_profile") if isinstance(facts, dict) else None
        if isinstance(profile, dict):
            for alias in profile.get("aliases") or []:
                if isinstance(alias, str) and alias not in definitions:
                    definitions[alias] = _alias_definition(focus_disease_name, alias, chunks)
    for chunk in chunks:
        for alias in re.findall(r"\b([A-Z][A-Z0-9-]{1,12})(?=\s*鉴别诊断)",
                                chunk.get("content") or "", flags=re.ASCII):
            if alias not in definitions:
                definitions[alias] = _alias_definition(focus_disease_name, alias, chunks)
    anchors = [focus_disease_name, *(a for a, definition in definitions.items() if definition)]
    for chunk in chunks:
        for parsed, quote in differential_statements(chunk.get("content") or "", anchors):
            target = parsed.target
            if (dict_matcher is None or not root_ref
                    or (allowed_rels and "DISEASE_HAS_DIFFERENTIAL" not in allowed_rels)):
                continue
            # Only consider exact dictionary entries. The optional suffix must
            # belong to a registered alias group, never infer an organ/subtype.
            from app.services.differential_rule_drafter import _target_search_aliases
            names = [n for n in _target_search_aliases(target) if n in (target, target + "性")]
            try:
                matches = dict_matcher.match_nodes(
                    [{"id": n, "label": "Disease", "name": n} for n in names], "",
                    category_whitelist=set(pack_categories) if pack_categories else None,
                )
            except Exception:
                logger.warning("Skipped explicit comparison without a disease dictionary match", exc_info=True)
                continue
            standard = next((n for n in names if n in matches and matches[n].exact
                             and matches[n].matched and not matches[n].conflict and matches[n].term_code), None)
            if not standard or _norm_key(standard) == _norm_key(focus_disease_name):
                continue
            section = str(chunk.get("section_title") or "")
            ref = ensure_node("Disease", standard, {}, evidence=quote, section=section,
                              extra_attrs={"_differential_ref": True})
            ensure_rel(root_ref, "DISEASE_HAS_DIFFERENTIAL", ref, evidence=quote, props={
                "priority": "COMMON", "diff_points": quote, "evidence_text": quote,
                "source_name": section or "鉴别诊断",
            })
    for bundle, data in bundle_outputs:
        if not isinstance(data, dict):
            continue
        # A plan name may recur under unrelated subgroups in another section.
        plan_refs_by_norm: dict[str, tuple[str, str]] = {}
        sec = bundle.section_path.split(" / ")[0] if bundle.section_path else ""

        # 2.1 疾病档案与别名
        profile = data.get("disease_profile")
        if isinstance(profile, dict) and root_ref:
            prof_props = _non_empty_dict({
                "diagnosticCriteria": str(profile.get("diagnostic_criteria") or "").strip(),
                "specialty": str(profile.get("specialty") or "").strip(),
            })
            if prof_props:
                ensure_node("Disease", focus_disease_name, prof_props, section=sec)
            for al in profile.get("aliases") or []:
                al_name = str(al or "").strip()
                if al_name and _norm_key(al_name) != _norm_key(focus_disease_name) and len(al_name) <= 24:
                    if al_name not in definitions:
                        definitions[al_name] = _alias_definition(focus_disease_name, al_name, chunks)
                    definition = definitions[al_name]
                    if not definition:
                        continue
                    aliases = nodes_by_key[root_ref]["properties"].setdefault("aliases", [])
                    if al_name not in aliases:
                        aliases.append(al_name)
                    al_ref = ensure_node("Alias", al_name, {"name": al_name}, evidence=definition, section=sec)
                    ensure_rel(root_ref, "ALIAS_IS", al_ref, evidence=definition, confidence=0.9)

        # 2.2 症状（严格净闸，排除疾病/心律失常/猝死/泛词）
        for item in data.get("symptoms") or []:
            if not isinstance(item, dict):
                continue
            raw_nm = str(item.get("name") or "").strip()
            nm = _clean_entity_name("Symptom", raw_nm)
            if not nm or _norm_key(nm) in _INVALID_SYMPTOM_EXACT:
                continue
            ev = str(item.get("evidence_text") or "").strip()
            if _unsupported_fact("HAS_SYMPTOM", nm, ev, bundle.text):
                continue
            is_danger = bool(item.get("is_danger_signal"))
            pop = str(item.get("applicable_population") or "").strip()
            note = str(item.get("clinical_note") or "").strip()
            s_props = _non_empty_dict({
                "bodySystem": str(item.get("body_system") or "").strip(),
                "dangerSignalFlag": "是" if is_danger else "",
                "clinicalManifestation": note,
            })
            s_ref = ensure_node("Symptom", nm, s_props, evidence=ev, section=sec)
            rel_t = "DISEASE_HAS_DANGER_SYMPTOM" if (is_danger and "DISEASE_HAS_DANGER_SYMPTOM" in allowed_rels) else "HAS_SYMPTOM"
            ensure_rel(
                root_ref, rel_t, s_ref,
                evidence=ev,
                props=_non_empty_dict({"condition": pop, "usage_note": note, "evidence_text": ev}),
            )

        # 2.3 并发症（严格净闸，排除纯症状/独立合并症）
        for item in data.get("complications") or []:
            if not isinstance(item, dict):
                continue
            raw_nm = str(item.get("name") or "").strip()
            nm = _clean_entity_name("Complication", raw_nm)
            if not nm or _norm_key(nm) in _INVALID_COMPLICATION_EXACT:
                continue
            ev = str(item.get("evidence_text") or "").strip()
            c_props = _non_empty_dict({
                "relatedOpDisease": focus_disease_name,
                "typicalManifestation": str(item.get("typical_manifestation") or "").strip(),
                "highRiskFactor": str(item.get("high_risk_factor") or "").strip(),
                "warningWindow": str(item.get("warning_window") or "").strip(),
            })
            c_ref = ensure_node("Complication", nm, c_props, evidence=ev, section=sec)
            ensure_rel(
                root_ref, "DISEASE_HAS_COMPLICATION", c_ref,
                evidence=ev,
                props=_non_empty_dict({
                    "usage_note": c_props.get("typicalManifestation") or c_props.get("highRiskFactor") or "",
                    "evidence_text": ev,
                }),
            )

        # 2.4 推荐检查项目（单一归口 Check，绝不复制进 EXAM_PLAN！）
        exam_items, lab_items = _test_items(data)
        for item in exam_items:
            raw_exam = str(item.get("name") or "")
            ev = str(item.get("evidence_text") or "").strip()
            rec_cls = str(item.get("recommendation_class") or "").strip()
            ev_lvl = str(item.get("evidence_level") or "").strip()
            ind = str(item.get("indication") or "").strip()
            contra = str(item.get("contraindication") or "").strip()
            e_props = _non_empty_dict({
                "examClass": str(item.get("exam_class") or "").strip(),
                "examSite": str(item.get("exam_site") or "").strip(),
                "indication": ind,
                "contraindicatedPhysiology": contra,
            })
            for part in _split_compound_names("Check", raw_exam):
                nm = _clean_entity_name("Check", part)
                if (
                    not nm
                    or _norm_key(nm) in _PERIPHERAL_TREATMENT_EXACT
                    or _norm_key(nm) in _INVALID_CHECK_EXACT
                    or (len(nm) > 22 and _CLAUSE_TEST_NAME_RE.search(nm))
                ):
                    continue
                if _unsupported_fact("RECOMMEND_CHECK", nm, ev, bundle.text, item.get("action_quote")):
                    continue
                e_ref = ensure_node("Check", nm, e_props, evidence=ev, section=sec)
                ensure_rel(
                    root_ref, "RECOMMEND_CHECK", e_ref,
                    evidence=ev,
                    props=_non_empty_dict({
                        "recommendation_class": rec_cls,
                        "evidence_level": ev_lvl,
                        "condition": ind,
                        "evidence_text": ev,
                    }),
                )

        # 2.5 推荐检验项目（单一归口 LabCheck）
        for item in lab_items:
            raw_lab = str(item.get("name") or "")
            ev = str(item.get("evidence_text") or "").strip()
            rec_cls = str(item.get("recommendation_class") or "").strip()
            ev_lvl = str(item.get("evidence_level") or "").strip()
            l_props = _non_empty_dict({
                "labClass": str(item.get("lab_class") or "").strip(),
                "clinicalMeaning": str(item.get("clinical_meaning") or "").strip(),
                "indication": str(item.get("indication") or "").strip(),
            })
            for part in _split_compound_names("LabCheck", raw_lab):
                nm = _clean_entity_name("LabCheck", part)
                if (
                    not nm
                    or _INVALID_LAB_CHECK_RE.search(nm)
                    or _CLAUSE_TEST_NAME_RE.search(nm)
                    or len(nm) > 26
                ):
                    continue
                if _unsupported_fact("RECOMMEND_LAB_CHECK", nm, ev, bundle.text, item.get("action_quote")):
                    continue
                l_ref = ensure_node("LabCheck", nm, l_props, evidence=ev, section=sec)
                ensure_rel(
                    root_ref, "RECOMMEND_LAB_CHECK", l_ref,
                    evidence=ev,
                    props=_non_empty_dict({
                        "recommendation_class": rec_cls,
                        "evidence_level": ev_lvl,
                        "condition": l_props.get("indication") or l_props.get("clinicalMeaning") or "",
                        "evidence_text": ev,
                    }),
                )

        # 2.6 检查诊断依据（ExamBasis）+ 仅量化特征投影精炼 Imageology
        for item in data.get("exam_bases") or []:
            if not isinstance(item, dict):
                continue
            nm = _clean_entity_name("ExamBasis", str(item.get("name") or ""))
            if not nm or _EXAM_DEVICE_NOT_BASIS_RE.match(nm):
                continue
            ev = str(item.get("evidence_text") or "").strip()
            pol = str(item.get("polarity") or "").strip().upper()
            if pol not in {"POS", "NEG"}:
                pol = ""  # Leave unknown polarity for the basis review gate.
            role = str(item.get("role") or "SUPPORT").strip().upper()
            if role not in {"DIAGNOSTIC", "SUPPORT", "MONITOR"}:
                role = "SUPPORT"
            try:
                strength = max(0.3, min(1.0, float(item.get("strength") or 0.8)))
            except (TypeError, ValueError):
                strength = 0.8
            eb_props = _non_empty_dict({
                "polarity": pol,
                "evidence_text": ev,
                "source_name": sec,
            })
            eb_ref = ensure_node("ExamBasis", nm, eb_props, evidence=ev, section=sec)
            ensure_rel(
                root_ref, "DISEASE_HAS_EXAM_BASIS", eb_ref,
                evidence=ev,
                props=_non_empty_dict({
                    "polarity": pol,
                    "role": role,
                    "strength": strength,
                    "evidence_text": ev,
                    "source_name": sec,
                }),
            )
            quant = str(item.get("quant_imageology") or "").strip()
            if (
                quant
                and len(quant) <= 28
                and not _IMAGEOLOGY_STAT_NOISE_RE.search(quant)
                and re.search(r"(?:厚度|内径|比值|室壁|LGE|SAM|室壁瘤|排列紊乱|纤维化|mm|cm|SD|Z值)", quant, re.I)
            ):
                img_desc = str(item.get("description") or ev).strip()
                img_ref = ensure_node(
                    "Imageology", quant, _non_empty_dict({"description": img_desc}),
                    evidence=ev, section=sec,
                )
                ensure_rel(
                    root_ref, "DISEASE_HAS_IMAGEOLOGY", img_ref,
                    evidence=ev,
                    props=_non_empty_dict({"evidence_text": ev}),
                )

        # 2.7 检验诊断依据（LabBasis；若混入 LVEF 等超声指标自动纠偏到 ExamBasis，基因检测转 LabCheck）
        for item in data.get("lab_bases") or []:
            if not isinstance(item, dict):
                continue
            raw_nm = str(item.get("name") or "").strip()
            if not raw_nm:
                continue
            ev = str(item.get("evidence_text") or "").strip()
            if "基因检测" in raw_nm or "测序" in raw_nm:
                # A positive result or eligibility criterion does not order a test.
                nm = _clean_entity_name("LabCheck", raw_nm)
                if (not re.search(r"(?:建议|推荐|应|需|可)(?:考虑)?(?:进行|行|做|采用)?[^。，；]{0,18}(?:基因检测|测序)", ev)
                        or re.search(r"阳性|阴性|异常|突变阳性", nm)
                        or _unsupported_fact("RECOMMEND_LAB_CHECK", nm, ev, bundle.text)):
                    continue
                l_ref = ensure_node("LabCheck", nm, {"labClass": "遗传学检测", "clinicalMeaning": ev[:100]}, evidence=ev, section=sec)
                ensure_rel(root_ref, "RECOMMEND_LAB_CHECK", l_ref, evidence=ev, props=_non_empty_dict({"evidence_text": ev}))
                continue
            nm_clean = _clean_entity_name("LabBasis", raw_nm)
            if not nm_clean:
                continue
            if _NOT_LAB_BASIS_RE.match(nm_clean):
                # 自动纠偏到 ExamBasis 而非污染 LabBasis
                eb_ref = ensure_node(
                    "ExamBasis", nm_clean, _non_empty_dict({"polarity": "POS", "evidence_text": ev, "source_name": sec}),
                    evidence=ev, section=sec,
                )
                ensure_rel(
                    root_ref, "DISEASE_HAS_EXAM_BASIS", eb_ref,
                    evidence=ev,
                    props=_non_empty_dict({"polarity": "POS", "role": "MONITOR", "strength": 0.75, "evidence_text": ev, "source_name": sec}),
                )
                continue
            raw_nm = nm_clean
            direction = str(item.get("direction") or "").strip().upper()
            if direction not in {"HIGH", "LOW"}:
                direction = ""
                # A nearby finding may have the opposite direction. Only
                # infer a single unnegated predicate tied to this analyte.
                subject = re.sub(r"\s+", "", raw_nm)
                predicates = re.findall(re.escape(subject) + r"(?:水平)?(?:明显|显著)?(升高|增高|高于|上升|降低|减低|低于|下降)",
                                        re.sub(r"\s+", "", ev))
                if len(predicates) == 1 and not re.search(r"不|未|无|否认", ev):
                    direction = "HIGH" if predicates[0] in {"升高","增高","高于","上升"} else "LOW"
            role = str(item.get("role") or "SUPPORT").strip().upper()
            if role not in {"DIAGNOSTIC", "SUPPORT", "MONITOR"}:
                role = "SUPPORT"
            try:
                strength = max(0.3, min(1.0, float(item.get("strength") or 0.75)))
            except (TypeError, ValueError):
                strength = 0.75
            ref_range = str(item.get("reference_range") or "").strip()
            lb_props = _non_empty_dict({
                "direction": direction,
                "evidence_text": ev,
                "source_name": sec,
            })
            lb_ref = ensure_node("LabBasis", raw_nm, lb_props, evidence=ev, section=sec)
            ensure_rel(
                root_ref, "DISEASE_HAS_LAB_BASIS", lb_ref,
                evidence=ev,
                props=_non_empty_dict({
                    "direction": direction,
                    "role": role,
                    "strength": strength,
                    "reference_range": ref_range,
                    "evidence_text": ev,
                    "source_name": sec,
                }),
            )

        # 2.8 鉴别诊断（单向：聚焦主病种 -> 鉴别病种）
        for item in data.get("differentials") or []:
            if not isinstance(item, dict):
                continue
            raw_target = str(item.get("target_disease") or "").strip()
            ev = str(item.get("evidence_text") or "").strip()
            if not ev or (bundle.text and not in_source(ev, bundle.text)):
                continue
            points = str(item.get("diff_points") or "").strip()
            # Multiple extracts may be separated by semicolons. Validate each
            # independently so a paraphrase cannot discard a grounded finding.
            points = "；".join(p.strip() for p in re.split(r"[;；]", points) if p.strip() and in_source(p, ev))
            if not points and not item.get("key_tests") and not item.get("overlap_points"):
                continue
            prio = str(item.get("priority") or "COMMON").strip().upper()
            if prio not in {"MUST_RULE_OUT", "COMMON"}:
                prio = "COMMON"
            for raw_part in _split_compound_names("Disease", raw_target):
                tgt = _clean_entity_name("Disease", raw_part)
                if not tgt or _norm_key(tgt) == _norm_key(focus_disease_name) or len(tgt) > 26:
                    continue
                if _GENERIC_DIFF_UMBRELLA_RE.search(tgt):
                    continue
                # The target must own this comparison. Check both the original surface
                # name (before synonym normalization, e.g. 法布雷病 -> 法布里病, 冠心病 ->
                # 冠状动脉粥样硬化性心脏病) and the canonical name against quote/section.
                core_raw = re.sub(r"[（(][^（）()]*[）)]$", "", raw_part).strip()
                grounding_names = dict.fromkeys(
                    n for n in (raw_part, core_raw, tgt) if n and len(n) >= 2
                )
                if not any(
                    in_source(gn, ev) or in_source(gn, bundle.section_path)
                    for gn in grounding_names
                ):
                    continue
                tgt_ref = ensure_node(
                    "Disease", tgt, {},
                    evidence=ev, section=sec,
                    extra_attrs={"_differential_ref": True},
                )
                ensure_rel(
                    root_ref, "DISEASE_HAS_DIFFERENTIAL", tgt_ref,
                    evidence=ev,
                    props=_non_empty_dict({
                        "priority": prio,
                        "overlap_points": str(item.get("overlap_points") or "").strip(),
                        "diff_points": points,
                        "key_tests": str(item.get("key_tests") or "").strip(),
                        "evidence_text": ev,
                        "source_name": sec,
                    }),
                )

        # 2.9 治疗方案容器（TREATMENT_PALN）
        for item in data.get("treatment_plans") or []:
            if not isinstance(item, dict):
                continue
            pname = _clean_entity_name("TREATMENT_PALN", str(item.get("name") or ""))
            if not pname or len(pname) > 22:
                continue
            ev = str(item.get("evidence_text") or "").strip()
            subtype = str(item.get("applicable_subtype") or "").strip()
            p_props = _non_empty_dict({
                "applicableDisease": focus_disease_name,
                "applicableDiseaseSubtype": subtype,
                "treatmentPrinciple": str(item.get("treatment_principle") or "").strip(),
                "stage": str(item.get("stage") or "").strip(),
                "evidenceLevel": str(item.get("evidence_level") or "").strip(),
                "sourceGuideline": clean_guide,
            })
            p_ref = ensure_node("TREATMENT_PALN", pname, p_props, evidence=ev, section=sec)
            if p_ref:
                plan_refs_by_norm[_norm_key(pname)] = p_ref
                ensure_rel(
                    root_ref, "DISEASE_HAS_TREATMENT_PALN", p_ref,
                    evidence=ev,
                    props=_non_empty_dict({"condition": subtype, "evidence_text": ev}),
                )
                if guide_ref:
                    ensure_rel(p_ref, "TREATMENT_PALN_BASED_ON_GUIDELINE", guide_ref, evidence=ev, confidence=0.85)
                if subtype and len(subtype) <= 20:
                    ps_ref = ensure_node("PopulationStratum", subtype, {}, evidence=ev, section=sec)
                    ensure_rel(p_ref, "TREATMENT_PALN_APPLIES_POPULATION_STRATUM", ps_ref, evidence=ev, confidence=0.85)

        # 2.10 用药决策（完整承载推荐/禁忌、推荐等级、适用亚型前提条件、具体剂量方案与不良反应）
        for item in data.get("drug_decisions") or []:
            if not isinstance(item, dict):
                continue
            raw_drug = str(item.get("drug_name") or "")
            ev = str(item.get("evidence_text") or "").strip()
            pol = str(item.get("polarity") or "").strip().upper()
            rec_cls = str(item.get("recommendation_class") or "").strip()
            ev_lvl = str(item.get("evidence_level") or "").strip()
            cond = str(item.get("applicable_condition") or "").strip()
            pop = str(item.get("population_stratum") or "").strip()
            dosage = item.get("dosage") if isinstance(item.get("dosage"), dict) else None
            d_props = _non_empty_dict({
                "pharmClass": str(item.get("pharm_class") or "").strip(),
                "route": str((dosage or {}).get("route") or "").strip(),
                "doseUnit": str((dosage or {}).get("dose_unit") or "").strip(),
                # Indications belong only to scoped edges, never the shared drug node.
            })
            drug_parts = _split_compound_names("Drug", raw_drug)
            for drug_part in drug_parts:
                dname = _clean_entity_name("Drug", drug_part)
                if not dname or _norm_key(dname) in _INVALID_DRUG_EXACT:
                    continue
                d_ref = ensure_node("Drug", dname, d_props, evidence=ev, section=sec)
                if not d_ref:
                    continue

                edge_props = _non_empty_dict({
                    "recommendation_class": rec_cls,
                    "evidence_level": ev_lvl,
                    "condition": cond,
                    "usage_note": cond,
                    "population": pop,
                    "evidence_text": ev,
                })
                rel_t = "DISEASE_HAS_CONTRAINDICATED_DRUG" if pol == "CONTRAINDICATED" else "DISEASE_HAS_INDICATED_DRUG"
                if pol in {"INDICATED", "CONTRAINDICATED"}:
                    ensure_rel(root_ref, rel_t, d_ref, evidence=ev, props=edge_props)

                # 仅正向推荐且存在对应方案时挂入 TREATMENT_PALN_HAS_DRUG（禁忌药绝不挂入正向方案！）
                pname = _clean_entity_name("TREATMENT_PALN", str(item.get("plan_name") or ""))
                p_ref = plan_refs_by_norm.get(_norm_key(pname)) if pname else None
                if pol == "INDICATED" and p_ref:
                    ensure_rel(p_ref, "TREATMENT_PALN_HAS_DRUG", d_ref, evidence=ev, props=edge_props)

                # 禁忌人群关系
                pop_ref: tuple[str, str] | None = None
                if pop and len(pop) <= 20:
                    pop_ref = ensure_node("PopulationStratum", pop, {}, evidence=ev, section=sec)
                    if pol == "CONTRAINDICATED":
                        ensure_rel(d_ref, "DRUG_CONTRAINDICATED_FOR_POPULATION_STRATUM", pop_ref, evidence=ev, props=edge_props)

                # 结构化剂量方案：只有明确含剂量数值/频次/用法的才建 DosageRegimen，彻底杜绝空壳裸药名！
                if dosage and pol == "INDICATED" and len(drug_parts) == 1:
                    dose_min = str(dosage.get("single_dose_min") or "").strip()
                    dose_def = str(dosage.get("single_dose_default") or "").strip()
                    dose_max = str(dosage.get("single_dose_max") or "").strip()
                    dose_unit = str(dosage.get("dose_unit") or "").strip()
                    freq = str(dosage.get("freq_code") or "").strip()
                    route = str(dosage.get("route") or "").strip()
                    summary = str(dosage.get("summary") or "").strip()
                    has_real_dose = any((dose_min, dose_def, dose_max, freq)) or bool(
                        re.search(r"\d+\s*(?:mg|g|μg|ug|ml|次|d|天|小时)", summary, re.I)
                    )
                    if has_real_dose:
                        tag = pop or (pname if pname and len(pname) <= 10 else "")
                        reg_name = f"{dname}（{tag}）" if tag else f"{dname}给药方案"
                        if len(reg_name) > 26:
                            reg_name = f"{dname}给药方案"
                        reg_props = _non_empty_dict({
                            "singleDoseMin": dose_min,
                            "singleDoseDefault": dose_def or summary,
                            "singleDoseMax": dose_max,
                            "doseUnit": dose_unit,
                            "freqCode": freq,
                            "route": route,
                            "evidenceLevel": _format_rec_grade(rec_cls, ev_lvl),
                            "source": clean_guide,
                        })
                        reg_ref = ensure_node("DosageRegimen", reg_name, reg_props, evidence=ev, section=sec)
                        ensure_rel(d_ref, "DRUG_HAS_DOSAGE_REGIMEN", reg_ref, evidence=ev, props=edge_props)
                        ensure_rel(root_ref, "DISEASE_HAS_DOSAGE_REGIMEN", reg_ref, evidence=ev, props=edge_props)
                        if p_ref and pol == "INDICATED":
                            ensure_rel(p_ref, "TREATMENT_PALN_HAS_REGIMEN", reg_ref, evidence=ev, props=edge_props)
                        if pop_ref:
                            ensure_rel(reg_ref, "DOSAGE_REGIMEN_APPLIES_POPULATION_STRATUM", pop_ref, evidence=ev, props=edge_props)

                # 药品不良反应（仅接受具体症状/临床事件，拦截纯药名清单）
                adr = str(item.get("adverse_reaction") or "").strip()
                if adr and len(adr) <= 24 and _norm_key(adr) != _norm_key(dname) and "、" not in adr:
                    adr_ref = ensure_node(
                        "AdverseReaction", adr,
                        _non_empty_dict({"relatedDrug": dname, "clinicalManifestation": cond or ev[:80]}),
                        evidence=ev, section=sec,
                    )
                    ensure_rel(d_ref, "DRUG_HAS_ADVERSE_REACTION", adr_ref, evidence=ev, props=_non_empty_dict({"evidence_text": ev}))

        # 2.11 手术（Operation）与器械/物理治疗（Treatment）+ 术后并发症独立挂接
        for item in data.get("procedures_and_treatments") or []:
            if not isinstance(item, dict):
                continue
            kind = str(item.get("kind") or "Treatment").strip()
            if kind not in {"Operation", "Treatment"}:
                kind = "Operation" if re.search(r"手术|切除术|消融术|移植术|搭桥术", str(item.get("name") or "")) else "Treatment"
            raw_proc = str(item.get("name") or "")
            ev = str(item.get("evidence_text") or "").strip()
            pol = str(item.get("polarity") or "").strip().upper()
            rec_cls = str(item.get("recommendation_class") or "").strip()
            ev_lvl = str(item.get("evidence_level") or "").strip()
            ind = str(item.get("indication") or "").strip()
            contra = str(item.get("contraindication") or "").strip()
            post_comps = [
                _clean_entity_name("Complication", str(c or ""))
                for c in (item.get("post_complications") or [])
                if str(c or "").strip()
            ]
            for proc_part in _split_compound_names(kind, raw_proc):
                nm = _clean_entity_name(kind, proc_part)
                if not nm or _norm_key(nm) in _PERIPHERAL_TREATMENT_EXACT:
                    continue
                if kind == "Operation":
                    pt_props = _non_empty_dict({
                        "commonComplication": "、".join(dict.fromkeys(post_comps)) if post_comps else "",
                        "opClass": "心血管外科/介入手术",
                    })
                    rel_t = "DISEASE_HAS_CONTRAINDICATED_OPERATION" if pol == "CONTRAINDICATED" else "RECOMMEND_OPERATION"
                    plan_rel_t = "TREATMENT_PALN_HAS_OPERATION"
                else:
                    pt_props = _non_empty_dict({
                        "treatmentClass": "器械与非药物治疗",
                    })
                    rel_t = "DISEASE_HAS_CONTRAINDICATED_TREATMENT" if pol == "CONTRAINDICATED" else "RECOMMEND_TREATMENT"
                    plan_rel_t = "TREATMENT_PALN_HAS_TREATMENT"
                pt_ref = ensure_node(kind, nm, pt_props, evidence=ev, section=sec)
                edge_props = _non_empty_dict({
                    "recommendation_class": rec_cls,
                    "evidence_level": ev_lvl,
                    "population": str(item.get("population_stratum") or "").strip(),
                    "condition": ind if pol != "CONTRAINDICATED" else (contra or ind),
                    "evidence_text": ev,
                })
                if pol in {"INDICATED", "CONTRAINDICATED"}:
                    ensure_rel(root_ref, rel_t, pt_ref, evidence=ev, props=edge_props)
                pname = _clean_entity_name("TREATMENT_PALN", str(item.get("plan_name") or ""))
                p_ref = plan_refs_by_norm.get(_norm_key(pname)) if pname else None
                if pol == "INDICATED" and p_ref:
                    ensure_rel(p_ref, plan_rel_t, pt_ref, evidence=ev, props=edge_props)
                # 手术自身并发症挂到 Operation -[OPERATION_POST_COMPLICATION]-> Complication，绝不误挂主病种！
                if kind == "Operation" and pt_ref:
                    for pc in post_comps:
                        if not pc or _norm_key(pc) in _INVALID_COMPLICATION_EXACT:
                            continue
                        pc_ref = ensure_node(
                            "Complication", pc,
                            _non_empty_dict({"relatedOpDisease": nm, "typicalManifestation": f"{nm}术后并发症"}),
                            evidence=ev, section=sec,
                        )
                        ensure_rel(pt_ref, "OPERATION_POST_COMPLICATION", pc_ref, evidence=ev, props=_non_empty_dict({"evidence_text": ev}))

        # 2.12 风险评估量表
        for item in data.get("scales") or []:
            if not isinstance(item, dict):
                continue
            nm = _clean_entity_name("AssessmentScale", str(item.get("name") or ""))
            if not nm or len(nm) > 28:
                continue
            ev = str(item.get("evidence_text") or "").strip()
            sc_props = _non_empty_dict({
                "abbrAlias": str(item.get("abbr") or "").strip(),
                "applicableDiseaseDept": str(item.get("applicable_population") or focus_disease_name).strip(),
                "itemComposition": str(item.get("item_composition") or "").strip(),
                "scoreStratification": str(item.get("score_stratification") or "").strip(),
                "source": clean_guide,
            })
            sc_ref = ensure_node("AssessmentScale", nm, sc_props, evidence=ev, section=sec)
            ensure_rel(root_ref, "DISEASE_HAS_EVALUATION_FORM", sc_ref, evidence=ev, props=_non_empty_dict({"evidence_text": ev}))

        # 2.13 随访与疗程管理（短语命名 ≤20 字）
        for item in data.get("management_and_followup") or []:
            if not isinstance(item, dict):
                continue
            nm = _clean_entity_name("TREATMENT_MANAGEMENT", str(item.get("name") or ""))
            if not nm or len(nm) > 22:
                continue
            ev = str(item.get("evidence_text") or "").strip()
            m_props = _non_empty_dict({
                "treatmentDescribe": str(item.get("description") or ev).strip(),
                "treatmentDays": str(item.get("interval") or "").strip(),
            })
            m_ref = ensure_node("TREATMENT_MANAGEMENT", nm, m_props, evidence=ev, section=sec)
            ensure_rel(
                root_ref, "DISEASE_HAS_TREATMENT_MANAGEMENT", m_ref,
                evidence=ev,
                props=_non_empty_dict({
                    "condition": str(item.get("applicable_population") or "").strip(),
                    "evidence_text": ev,
                }),
            )

        # 2.14 康复与生活方式处方
        for item in data.get("rehab_prescriptions") or []:
            if not isinstance(item, dict):
                continue
            nm = _clean_entity_name("RehabPrescription", str(item.get("name") or ""))
            if not nm or len(nm) > 20:
                continue
            ev = str(item.get("evidence_text") or "").strip()
            r_props = _non_empty_dict({
                "category": str(item.get("category") or "生活方式").strip(),
                "applicableDisease": focus_disease_name,
                "applicablePopulation": str(item.get("applicable_population") or "").strip(),
                "prescriptionContent": str(item.get("prescription_content") or ev).strip(),
            })
            r_ref = ensure_node("RehabPrescription", nm, r_props, evidence=ev, section=sec)
            ensure_rel(
                root_ref, "DISEASE_HAS_REHAB_PRESCRIPTION", r_ref,
                evidence=ev,
                props=_non_empty_dict({
                    "recommendation_class": str(item.get("recommendation_class") or "").strip(),
                    "evidence_text": ev,
                }),
            )

    # 3) 确定性字典对齐与同标准码去重合并（Dict-Align AFTER Semantic Extraction）
    ref_redirect: dict[tuple[str, str], tuple[str, str]] = {}
    if dict_matcher is not None and nodes_by_key:
        codable_labels = {"Disease", "Complication", "Symptom", "Drug", "Check", "LabCheck", "Operation", "Treatment", "ExamBasis", "LabBasis"}
        probe_nodes = [
            {"id": f"{lbl}\u0000{nk}", "label": lbl, "name": node["name"]}
            for (lbl, nk), node in nodes_by_key.items()
            if lbl in codable_labels
        ]
        try:
            matches = dict_matcher.match_nodes(probe_nodes, "", category_whitelist=set(pack_categories) if pack_categories else None)
        except Exception as exc:
            logger.warning("semantic pipeline dict align skipped: %s", exc)
            matches = {}

        code_owner: dict[tuple[str, str], tuple[str, str]] = {}
        for (lbl, nk), node in list(nodes_by_key.items()):
            if lbl not in codable_labels:
                continue
            m = matches.get(f"{lbl}\u0000{nk}")
            if not (m and getattr(m, "matched", False) and getattr(m, "term_code", "")):
                continue
            std_code = str(m.term_code).strip()
            std_name = str(getattr(m, "standard_term", "") or "").strip()
            # 保护目标主病种与显式通用名不被字典改成怪异剂型名（仅精确匹配时收编同码重复）
            if lbl == "Disease" and root_ref and (lbl, nk) == root_ref:
                node["dict_term_code"] = std_code
                code_owner[(lbl, std_code)] = (lbl, nk)
                continue
            node["dict_term_code"] = std_code
            # 若已有同 (label, std_code) 的规范节点，将当前同义节点合并进去并重定向边！
            owner_ref = code_owner.get((lbl, std_code))
            if owner_ref is not None and owner_ref != (lbl, nk):
                owner_node = nodes_by_key[owner_ref]
                old_name = node["name"]
                if old_name != owner_node["name"]:
                    aliases = list(owner_node["properties"].get("aliases") or [])
                    if old_name not in aliases:
                        aliases.append(old_name)
                    owner_node["properties"]["aliases"] = aliases
                for pk, pv in (node.get("properties") or {}).items():
                    if pk not in owner_node["properties"] or not str(owner_node["properties"][pk]).strip():
                        owner_node["properties"][pk] = pv
                ref_redirect[(lbl, nk)] = owner_ref
                del nodes_by_key[(lbl, nk)]
            else:
                code_owner[(lbl, std_code)] = (lbl, nk)
                # 仅在精确命中且标准名更规范（非带多余剂型前缀破坏临床可读性）时对齐标准名
                if std_name and getattr(m, "exact", False) and std_name != node["name"]:
                    old_name = node["name"]
                    aliases = list(node["properties"].get("aliases") or [])
                    if old_name not in aliases:
                        aliases.append(old_name)
                    node["properties"]["aliases"] = aliases
                    node["name"] = std_name
                    # 同步更新 entity_info_cache 键
                    old_ck = f"{lbl}\u0000{old_name}"
                    new_ck = f"{lbl}\u0000{std_name}"
                    if old_ck in entity_info_cache and new_ck not in entity_info_cache:
                        entity_info_cache[new_ck] = {**entity_info_cache[old_ck], "name": std_name}

    # 3.5) 跨角色同名消歧（防止下游 _fold_same_name_nodes 吃掉不同关系契约的节点）：
    # - TREATMENT_PALN 与 Operation/Treatment 同名（如"室间隔心肌切除术"）→ 方案容器加"方案"后缀，
    #   既避免 TREATMENT_PALN_HAS_OPERATION 自环，又保住 Operation 及术后并发症边；
    # - LabCheck 与 LabBasis 同名（如"肌钙蛋白"）→ 检验项目加"检测"后缀，
    #   同时保住 RECOMMEND_LAB_CHECK 与 DISEASE_HAS_LAB_BASIS。
    proc_names = {
        _norm_key(n["name"])
        for (lbl, _), n in nodes_by_key.items()
        if lbl in {"Operation", "Treatment"}
    }
    lab_basis_names = {
        _norm_key(n["name"])
        for (lbl, _), n in nodes_by_key.items()
        if lbl == "LabBasis"
    }
    taken_names = {_norm_key(n["name"]) for n in nodes_by_key.values()}
    for (lbl, _), node in list(nodes_by_key.items()):
        old_name = node["name"]
        nk_cur = _norm_key(old_name)
        new_name = ""
        if lbl == "TREATMENT_PALN" and nk_cur in proc_names and not old_name.endswith("方案"):
            cand = f"{old_name}方案"
            if _norm_key(cand) not in taken_names:
                new_name = cand
        elif (
            lbl == "LabCheck"
            and nk_cur in lab_basis_names
            and not re.search(r"(?:检测|测定|检验|检查|筛查|测序)$", old_name)
        ):
            cand = f"{old_name}检测"
            if _norm_key(cand) not in taken_names:
                new_name = cand
        if new_name:
            node["name"] = new_name
            taken_names.add(_norm_key(new_name))
            old_ck = f"{lbl}\u0000{old_name}"
            new_ck = f"{lbl}\u0000{new_name}"
            if old_ck in entity_info_cache and new_ck not in entity_info_cache:
                entity_info_cache[new_ck] = {**entity_info_cache[old_ck], "name": new_name}

    # 4) 组装最终 {"nodes": [...], "relationships": [...]}
    final_nodes: list[dict[str, Any]] = list(nodes_by_key.values())
    final_rels: list[dict[str, Any]] = []
    seen_triples: dict[tuple[str, str, str], dict] = {}

    for rel in rels_by_key.values():
        s_ref = ref_redirect.get(rel["start_ref"], rel["start_ref"])
        e_ref = ref_redirect.get(rel["end_ref"], rel["end_ref"])
        if s_ref not in nodes_by_key or e_ref not in nodes_by_key or s_ref == e_ref:
            continue
        s_name = nodes_by_key[s_ref]["name"]
        e_name = nodes_by_key[e_ref]["name"]
        triple = (s_name, rel["type"], e_name)
        if triple in seen_triples:
            preserve_claims(seen_triples[triple], rel)
            continue
        final_rels.append({
            "start": s_name,
            "type": rel["type"],
            "end": e_name,
            "evidence": rel["evidence"],
            **({"other_claims": rel["other_claims"]} if rel.get("other_claims") else {}),
            "properties": rel["properties"] or None,
            "confidence": rel["confidence"],
        })
        seen_triples[triple] = final_rels[-1]

    from app.services.hcm_evidence import supplement_graph
    supplement_graph(final_nodes, final_rels, chunks, allowed_labels, allowed_rels, doc_title)
    return {
        "nodes": final_nodes,
        "relationships": final_rels,
        "_dictionary_entities": [],
        "_entity_info_cache": entity_info_cache,
    }


async def extract_graph_semantic_facts(
    service: Any,
    doc_id: str,
    title: str,
    chunks: list[dict[str, Any]],
    payload: dict[str, Any],
    model: str,
    *,
    focus_diseases: list[str] | None = None,
    pack_categories: list[str] | None = None,
    progress: Callable[..., None] | None = None,
) -> dict[str, Any]:
    """端到端语义临床事实抽取入口：章节打包 → 并发强模型结构化抽取 → 确定性归一与字典对齐投影。"""
    from app.services.dict_matcher import get_dict_matcher

    node_classes = payload.get("node_classes") or payload.get("nodeClasses") or []
    relation_templates = payload.get("relation_templates") or payload.get("relationTemplates") or []

    # 确定目标聚焦病种名与标准编码
    focus_name = ""
    focus_code = ""
    if focus_diseases:
        raw_first = str(focus_diseases[0] or "").strip()
        m = re.match(r"^(.+?)\s*[（(]([A-Za-z0-9._-]+)[)）]\s*$", raw_first)
        if m:
            focus_name = m.group(1).strip()
            focus_code = m.group(2).strip()
        else:
            focus_name = raw_first
    if not focus_name:
        focus_name = _clean_guideline_title(title) or "未知疾病"

    bundle_chars = int(service._get_config("graph_semantic_bundle_chars", 4200) or 4200)
    bundles = build_clinical_bundles(chunks, max_chars=max(1400, bundle_chars))
    if not bundles:
        return {"nodes": [], "relationships": [], "_dictionary_entities": [], "_entity_info_cache": {}}

    if progress:
        progress(f"semantic clinical extraction ({len(bundles)} section bundles)", 20)

    # 优先使用配置的主力模型（支持专门配置 graph_semantic_model，否则沿用传入的 model）
    semantic_model = str(service._get_config("graph_semantic_model", "") or "").strip() or model
    max_tokens = int(service._get_config("graph_semantic_max_tokens", 8192) or 8192)
    global_conc = max(1, int(service._get_config("llm_extract_max_concurrency", 8) or 8))
    if hasattr(service, "_llm_gate") and hasattr(service._llm_gate, "set_max"):
        service._llm_gate.set_max(global_conc)
    raw_sem_conc = str(service._get_config("graph_semantic_max_concurrency", "") or "").strip()
    if raw_sem_conc:
        max_conc = max(1, int(raw_sem_conc))
    else:
        # glm 系列在代理网关侧并发配额偏低，默认保守限 3；deepseek-flash 等快模型可跑高并发
        max_conc = min(global_conc, 3) if "glm" in semantic_model.lower() else min(global_conc, 6)

    completed_bundles = 0
    total_bundles = len(bundles)

    def _report_bundle_done() -> None:
        nonlocal completed_bundles
        completed_bundles += 1
        if progress:
            pct = 20 + int(58 * completed_bundles / max(1, total_bundles))
            progress(f"semantic clinical extraction ({completed_bundles}/{total_bundles})", pct)

    async def extract_bundle(bundle: ClinicalBundle) -> tuple[ClinicalBundle, dict[str, Any]]:
        import asyncio as _asyncio

        system, prompt = _build_bundle_prompt(title, focus_name, bundle)
        try:
            for attempt in range(3):
                try:
                    async with service._llm_gate:
                        try:
                            raw = await service.llm._chat(
                                prompt,
                                system=system,
                                model=semantic_model,
                                temperature=0.0,
                                max_tokens=max_tokens,
                                json_mode=True,
                                allow_partial=True,
                            )
                        except LLMTransientError:
                            service._llm_gate.on_failure()
                            raise
                    service._llm_gate.on_success()
                    parsed = _salvage_truncated_fact_json(raw) if raw.lstrip().startswith(("{", "```")) else {}
                    if not parsed:
                        parsed = SchemaValidator.parse_llm_json(raw)
                    return bundle, (parsed if isinstance(parsed, dict) else {})
                except LLMTransientError as exc:
                    if attempt < 2:
                        wait_s = 4 * (attempt + 1)
                        logger.warning(
                            "semantic bundle #%d (%s) transient error doc=%s (retry %d/2 in %ds): %s",
                            bundle.bundle_id, bundle.role, doc_id, attempt + 1, wait_s, exc,
                        )
                        await _asyncio.sleep(wait_s)
                        continue
                    logger.warning(
                        "semantic bundle #%d (%s) failed after retries doc=%s: %s",
                        bundle.bundle_id, bundle.role, doc_id, exc,
                    )
                    return bundle, {}
                except Exception as exc:
                    logger.warning(
                        "semantic bundle #%d (%s) failed doc=%s: %s",
                        bundle.bundle_id, bundle.role, doc_id, exc,
                    )
                    return bundle, {}
            return bundle, {}
        finally:
            _report_bundle_done()

    results = await service._gather_bounded(
        [extract_bundle(b) for b in bundles],
        max_conc,
    )
    valid_outputs = [r for r in results if isinstance(r, tuple) and isinstance(r[1], dict)]
    if progress:
        progress("aligning clinical facts to standard dictionaries", 80)

    import asyncio as _asyncio

    try:
        matcher = await _asyncio.to_thread(get_dict_matcher, service.db)
    except Exception:
        matcher = None

    projected = await _asyncio.to_thread(
        project_clinical_facts_to_graph,
        valid_outputs,
        doc_title=title,
        focus_disease_name=focus_name,
        focus_disease_code=focus_code,
        chunks=chunks,
        relation_templates=relation_templates,
        node_classes=node_classes,
        dict_matcher=matcher,
        pack_categories=pack_categories,
    )
    # Stage 3.5: 1-call LLM 文档级受控同义聚类合并（压缩跨 Bundle 同义自由表达如 TREATMENT_PALN /
    # PopulationStratum / TREATMENT_MANAGEMENT / Disease(diff) / Check / Complication，严守临床红线）
    projected = await consolidate_semantic_graph_llm(
        service,
        projected,
        focus_disease_name=focus_name,
        model=semantic_model,
        dict_matcher=matcher,
        pack_categories=pack_categories,
    )
    logger.info(
        "semantic fact extraction doc=%s model=%s bundles=%d nodes=%d rels=%d",
        doc_id, semantic_model, len(bundles),
        len(projected.get("nodes") or []),
        len(projected.get("relationships") or []),
    )
    return projected


_CONSOLIDATE_LABELS = (
    "TREATMENT_PALN",
    "PopulationStratum",
    "TREATMENT_MANAGEMENT",
    "RehabPrescription",
    "Check",
    "LabCheck",
    "Complication",
    "Symptom",
    "Operation",
    "Treatment",
    "Disease",
    "AdverseReaction",
)


async def consolidate_semantic_graph_llm(
    service: Any,
    graph: dict[str, Any],
    *,
    focus_disease_name: str,
    model: str,
    dict_matcher: Any | None = None,
    pack_categories: list[str] | None = None,
) -> dict[str, Any]:
    """单次受控 LLM 同义聚类合并：消除跨章节 Bundle 产生的同类写法变体，严守临床红线。

    红线：
    - 标准编码不同的上下位绝不合并；
    - 适用人群/年龄/亚型/剂量梯度实质不同的方案绝不合并；
    - 仅合并真正同义或同一概念的细碎写法（如「合并房颤的室率控制」与「合并房颤的心室率控制」、
      「强化运动引起的心肌肥厚」与「运动员心脏」），原名自动写入 aliases。
    """
    nodes = list(graph.get("nodes") or [])
    rels = list(graph.get("relationships") or [])
    if len(nodes) < 12:
        return graph

    grouped: dict[str, list[dict[str, Any]]] = {}
    for n in nodes:
        lbl = str(n.get("label") or "")
        if lbl in _CONSOLIDATE_LABELS:
            grouped.setdefault(lbl, []).append(n)

    prompt_groups: list[str] = []
    for lbl in _CONSOLIDATE_LABELS:
        items = grouped.get(lbl) or []
        names = [str(n.get("name") or "") for n in items if str(n.get("name") or "") != focus_disease_name]
        if len(names) >= 2:
            prompt_groups.append(f"- {lbl} ({len(names)}): " + " | ".join(names))
    if not prompt_groups:
        return graph

    system = (
        "你是资深临床医学知识图谱归一专家。对同一病种不同章节抽出的同类节点，找出【医学语义等价的重复写法】进行受控合并。\n"
        "临床红线（绝不可违背）：\n"
        "1. 不同疾病、不同药物、不同手术、不同检查方式绝不合并；\n"
        "2. 适用人群/亚型/随访频率/风险分层实质不同的方案或人群绝不合并（如 梗阻性HCM ≠ 非梗阻性HCM，每6个月随访 ≠ 每年随访，HFrEF ≠ HFpEF）；\n"
        "3. 同一概念的不同措辞必须合并（如 合并房颤的室率控制/合并房颤的心室率控制、终末期心脏移植/终末期心脏移植治疗、运动员心脏/生理性心肌肥厚/强化运动引起的心肌肥厚、HCM基因检测/HCM致病基因筛查/基因检测、心脏淀粉样变/心肌淀粉样变、房颤发作时心室率增快/房颤患者心室率增加）；\n"
        "4. 规范名 canonical 尽量选用标准医学短名（便于匹配医院字典）；\n"
        "5. 只返回 JSON 对象，不要 markdown 代码块。"
    )
    prompt = (
        f"目标病种：{focus_disease_name}\n"
        "以下按节点类别列出候选名称，请仅输出需要合并的组（没有重复的不要输出）：\n"
        + "\n".join(prompt_groups)
        + '\n\n返回 JSON 格式：{"merges": [{"label": "类别名", "canonical": "规范标准短名", "aliases": ["被合并旧名1", "被合并旧名2"]}]}'
    )

    try:
        async with service._llm_gate:
            try:
                raw = await service.llm._chat(
                    prompt, system=system, model=model, temperature=0.0,
                    max_tokens=4096, json_mode=True, allow_partial=True,
                )
            except LLMTransientError:
                service._llm_gate.on_failure()
                raise
        service._llm_gate.on_success()
        data = SchemaValidator.parse_llm_json(raw)
    except Exception as exc:
        logger.warning("semantic consolidation LLM pass skipped (non-fatal): %s", exc)
        return graph

    merges = data.get("merges") if isinstance(data, dict) else None
    if not isinstance(merges, list) or not merges:
        return graph

    # 构建 (label, old_name) -> canonical_name 映射（拒绝合并拥有不同非空标准码的两个节点）
    code_by_ln = {
        (str(n.get("label") or ""), str(n.get("name") or "")): str(n.get("dict_term_code") or "").strip()
        for n in nodes
    }
    rename_map: dict[tuple[str, str], str] = {}
    for entry in merges:
        if not isinstance(entry, dict):
            continue
        lbl = str(entry.get("label") or "").strip()
        canon = _clean_entity_name(lbl, str(entry.get("canonical") or ""))
        if not lbl or not canon or lbl not in _CONSOLIDATE_LABELS:
            continue
        canon_code = code_by_ln.get((lbl, canon), "")
        for al in entry.get("aliases") or []:
            old = str(al or "").strip()
            if not old or old == canon or old == focus_disease_name:
                continue
            if (lbl, old) not in code_by_ln:
                continue
            old_code = code_by_ln.get((lbl, old), "")
            # 红线：不同非空标准码绝不合并
            if canon_code and old_code and canon_code != old_code:
                continue
            if not (canon_code and canon_code == old_code) and not _safe_name_merge(lbl, old, canon):
                continue
            rename_map[(lbl, old)] = canon

    if not rename_map:
        return graph

    # 合并节点并重定向关系端点
    merged_nodes: dict[tuple[str, str], dict[str, Any]] = {}
    name_redirect: dict[str, str] = {}
    for n in nodes:
        lbl = str(n.get("label") or "")
        old_name = str(n.get("name") or "")
        new_name = rename_map.get((lbl, old_name), old_name)
        if new_name != old_name:
            name_redirect[old_name] = new_name
        key = (lbl, _norm_key(new_name))
        if key not in merged_nodes:
            copy_n = {**n, "name": new_name, "properties": dict(n.get("properties") or {})}
            if new_name != old_name:
                als = list(copy_n["properties"].get("aliases") or [])
                if old_name not in als:
                    als.append(old_name)
                copy_n["properties"]["aliases"] = als
            merged_nodes[key] = copy_n
        else:
            target = merged_nodes[key]
            als = list(target["properties"].get("aliases") or [])
            if old_name != target["name"] and old_name not in als:
                als.append(old_name)
            for a in (n.get("properties") or {}).get("aliases") or []:
                if a and a != target["name"] and a not in als:
                    als.append(a)
            if als:
                target["properties"]["aliases"] = als
            if not target.get("dict_term_code") and n.get("dict_term_code"):
                target["dict_term_code"] = n["dict_term_code"]
            for pk, pv in (n.get("properties") or {}).items():
                if pk == "aliases":
                    continue
                if pk not in target["properties"] or not str(target["properties"][pk]).strip():
                    target["properties"][pk] = pv

    # 对合并后新规范名再跑一次字典对齐，提升挂码率
    if dict_matcher is not None:
        codable = {"Disease", "Complication", "Symptom", "Drug", "Check", "LabCheck", "Operation", "Treatment", "ExamBasis", "LabBasis"}
        probe = [
            {"id": f"{k[0]}\u0000{k[1]}", "label": k[0], "name": nd["name"]}
            for k, nd in merged_nodes.items()
            if k[0] in codable and not nd.get("dict_term_code")
        ]
        if probe:
            try:
                m_res = dict_matcher.match_nodes(probe, "", category_whitelist=set(pack_categories) if pack_categories else None)
                for k, nd in merged_nodes.items():
                    if k[0] not in codable or nd.get("dict_term_code"):
                        continue
                    mm = m_res.get(f"{k[0]}\u0000{k[1]}")
                    if mm and getattr(mm, "matched", False) and getattr(mm, "term_code", ""):
                        nd["dict_term_code"] = str(mm.term_code).strip()
            except Exception:
                pass

    valid_names = {nd["name"] for nd in merged_nodes.values()}
    merged_rels: dict[tuple[str, str, str], dict[str, Any]] = {}
    for r in rels:
        s = name_redirect.get(str(r.get("start") or ""), str(r.get("start") or ""))
        e = name_redirect.get(str(r.get("end") or ""), str(r.get("end") or ""))
        rt = str(r.get("type") or "")
        if not s or not e or s == e or s not in valid_names or e not in valid_names:
            continue
        tkey = (s, rt, e)
        if tkey not in merged_rels:
            merged_rels[tkey] = {**r, "start": s, "end": e, "properties": dict(r.get("properties") or {}) or None}
        else:
            existing = merged_rels[tkey]
            if preserve_claims(existing, r):
                continue
            ep = dict(existing.get("properties") or {})
            for pk, pv in (r.get("properties") or {}).items():
                if not pv:
                    continue
                if pk not in ep or not str(ep[pk]).strip():
                    ep[pk] = pv
                elif pk in {"condition", "usage_note", "overlap_points", "diff_points", "key_tests"}:
                    ep[pk] = _merge_str(ep[pk], str(pv))
            existing["properties"] = ep or None

    logger.info(
        "semantic LLM consolidation: nodes %d -> %d, rels %d -> %d",
        len(nodes), len(merged_nodes), len(rels), len(merged_rels),
    )
    return {
        **graph,
        "nodes": list(merged_nodes.values()),
        "relationships": list(merged_rels.values()),
    }
