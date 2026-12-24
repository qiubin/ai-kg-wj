"""专科扩展注册表，仅挂载在预研目录，不注册正式引擎。"""

from .catalog import RULES


# 专属属性落在有出处的陈述上，避免不同来源的同一表型被重复建成多个概念。
MODELS = {
    "Subtype": (
        "疾病分型",
        "HAS_SUBTYPE",
        "分型",
        "phenotype",
        ["测量状态", "压力阶差", "单位"],
    ),
    "Stage": ("疾病分期", "HAS_STAGE", "分期", "stage", ["指标", "界值", "单位"]),
    "RiskFactor": (
        "风险评估要素",
        "HAS_RISK_FACTOR",
        "评估要素",
        "risk",
        ["评估结局", "复评周期", "评估指标"],
    ),
    "Genetics": (
        "遗传与家系",
        "HAS_GENETIC_CONTEXT",
        "家系线索",
        "family",
        ["变异状态", "亲属范围", "判读限制"],
    ),
    "Epidemiology": (
        "流行病学",
        "HAS_EPIDEMIOLOGY",
        "流行病学资料",
        "epi",
        ["研究人群", "患病率", "调查方式"],
    ),
    "Etiology": ("病因", "HAS_ETIOLOGY", "病因关联", "cause", ["遗传方式", "基因"]),
    "Mechanism": (
        "发病机制",
        "HAS_MECHANISM",
        "机制关联",
        "mechanism",
        ["关联因素", "观察改变"],
    ),
    "Outcome": (
        "预后与结局",
        "HAS_OUTCOME",
        "结局关联",
        "outcome",
        ["结局事件", "关联说明"],
    ),
    "CareContext": (
        "特殊人群管理",
        "HAS_CARE_CONTEXT",
        "管理场景",
        "special",
        ["适用人群"],
    ),
}


def attributes(s):
    name = s["attributes"]["标准概念"]
    claim = s["claim"]
    import re

    def match(pattern):
        m = re.search(pattern, claim)
        return m.group() if m else ""

    topic = s["topic"]
    if topic == "outcome":
        return {"结局事件": name, "关联说明": claim}
    if topic == "phenotype":
        return {
            "测量状态": "、".join(v for v in ["静息", "激发后"] if v in claim),
            "压力阶差": claim,
            "单位": match("mmHg"),
        }
    if topic == "special":
        return {"适用人群": s["population"]}
    if topic == "family":
        return {
            "变异状态": match("先证者已检出明确致病变异|肌小节相关基因筛查阴性"),
            "亲属范围": match("直系亲属|一级亲属"),
            "判读限制": claim,
        }
    if topic == "risk":
        return {
            "评估结局": match("心脏性猝死|猝死"),
            "复评周期": match(r"初诊及其后每 [0-9–]+ 年"),
            "评估指标": name if name in claim else "",
        }
    if topic == "stage":
        return {"指标": match("LVEF"), "界值": match(r"[≤≥<>]\d+"), "单位": match("%")}
    if topic == "epi":
        return {
            "研究人群": s["population"],
            "患病率": match(r"约 [0-9]+/[0-9]+ 万"),
            "调查方式": match("超声筛查"),
        }
    if topic == "cause":
        return {
            "遗传方式": match("常染色体显性遗传"),
            "基因": "、".join(re.findall(r"\b[A-Z]{2,}[0-9]+\b", claim)),
        }
    if topic == "mechanism":
        return {"关联因素": claim, "观察改变": name}
    return {}


# 每类模板指定可接收的主题、必要条件角色和执行边界。
PROFILES = {
    "diagnosis": (
        ["diagnosis"],
        ["measurement", "exclusion"],
        "复核影像和排除条件，不自动诊断",
    ),
    "subtype": (
        ["phenotype", "stage"],
        ["measurement"],
        "区分静息与激发状态，不外推手术指征",
    ),
    "exam": (["exam"], ["context"], "补充检查安排或适宜性复核"),
    "risk": (["risk"], ["context"], "提示复评，不生成风险分值"),
    "treatment": (["event", "drug"], ["event", "context"], "核对治疗计划，不下达医嘱"),
    "medication": (["drug"], ["drug", "context"], "核对用药前安全记录，不提供剂量"),
    "operation": (
        ["surgery"],
        ["measurement", "context"],
        "提示多学科复核，不自动判定手术",
    ),
    "alert": (["event"], ["event", "measurement"], "提示现场复核，未命中不能排除风险"),
    "followup": (["followup", "special"], ["context"], "区分时间窗和人群管理"),
    "family": (["family"], ["context"], "区分变异验证、筛查和阴性结果复核"),
}


def templates():
    result = {}
    for code, title, _ in RULES:
        if code not in PROFILES:
            continue
        topics, required, action = PROFILES[code]
        result[code] = dict(
            category=code,
            display_name=title,
            topics=topics,
            required=required,
            action=action,
            logic="all",
            minLeaves=1 if code == "subtype" else max(2, len(required)),
            maxLeaves=8,
            missing="资料不足",
            research=True,
        )
    return result


def role(c):
    if c["unit"] == "月":
        return "interval"
    if c["unit"]:
        return "measurement"
    if c["field"].startswith("已排除"):
        return "exclusion"
    if c["field"].startswith("拟使用"):
        return "drug"
    if c["field"].startswith(("出现", "合并")):
        return "event"
    return "context"


def validate_template(template, r):
    if not template:
        return []
    errors = []
    cs = r["conditions"]
    if r["topic"] not in template["topics"]:
        errors.append("主题不适用")
    if not template["minLeaves"] <= len(cs) <= template["maxLeaves"]:
        errors.append("条件数不符合预研模板")
    if (
        template["category"] == "subtype"
        and any("激发后" in c["field"] for c in cs)
        and not any("静息" in c["field"] for c in cs)
    ):
        errors.append("激发后分型需静息对照")
    if r["mode"] != template["logic"]:
        errors.append("组合逻辑不匹配")
    for key in sorted(set(template["required"]) - {role(c) for c in cs}):
        errors.append("缺少必要角色 " + key)
    for c in cs:
        unit = c["unit"]
        if (
            unit not in ("", "月", "mmHg", "mm")
            or (unit and c["op"] == "=")
            or (not unit and (c["op"] != "=" or c["value"] not in ("是", "否")))
        ):
            errors.append("单位或比较方式未支持")
    return errors
