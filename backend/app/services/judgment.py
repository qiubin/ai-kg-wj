"""判定口径（judgment）的单一实现：识别、展示文本、校验。

四种口径（覆盖指南真实表述）：
    direction       方向型：HIGH/LOW/POS/NEG（依据边本身的方向语义）
    percentile      百分位型：> 参考上限第 N 百分位（如心肌标志物 99）
    uln_multiplier  倍数型：> N× 参考上限（N 固定 2-10）
    absolute        绝对值型：操作符 + 数值 + 单位（指南写死的数值）

约定（全项目唯一）：
- 识别只有一个入口 `judge_from_quote`——依据标准与组合规则共用，
  禁止在别处另写一套（曾出现规则只认方向/倍数、标准认百分位导致
  同一依据两条判定分叉的事故）。
- 校验只有一个入口 `validate_judgment`。数值归属纪律：
  方向/百分位/倍数型的判定基数 = 患者当次 LIS 自带参考上限，运行时算，
  本系统不存参考范围数值；只有绝对值型的数值属于指南知识、随标准存储。
"""
from __future__ import annotations

import re
from typing import Any

DIRECTIONS = {"HIGH", "LOW", "POS", "NEG"}
DIRECTION_LABELS = {"HIGH": "升高", "LOW": "降低", "POS": "阳性", "NEG": "阴性"}

JUDGMENT_KINDS = {"direction", "percentile", "uln_multiplier", "absolute"}
OPERATORS = {">", ">=", "<", "<="}
ULN_RANGE = set(range(2, 11))

# 引句口径识别：百分位 → 倍数 → 绝对值（优先级从具体到一般）
_PERCENTILE_PATTERN = re.compile(r"([5-9][0-9])\s*百分位")
_ULN_PATTERN = re.compile(r"(?:超过|大于等于|大于|升至|达)[^0-9]{0,4}([2-9]|10)(?:\s*倍)")
_ABSOLUTE_PATTERN = re.compile(
    r"[（(]?\s*(>=|<=|≥|≤|>|<)\s*([0-9]+(?:\.[0-9]+)?)\s*([a-zA-Zμ/%·]{1,12})?\s*[）)]?"
)


def judge_from_quote(evidence_text: str, direction: str) -> dict[str, Any]:
    """从指南引句识别判定口径；识别不出回落方向型（边的方向语义）。"""
    quote = str(evidence_text or "")
    m = _PERCENTILE_PATTERN.search(quote)
    if m:
        return {"kind": "percentile", "percentile": int(m.group(1))}
    m = _ULN_PATTERN.search(quote)
    if m and int(m.group(1)) in ULN_RANGE:
        return {"kind": "uln_multiplier", "multiplier": int(m.group(1))}
    m = _ABSOLUTE_PATTERN.search(quote)
    if m:
        op = m.group(1)
        return {
            "kind": "absolute",
            "operator": {">=": ">=", "≥": ">=", "<=": "<=", "≤": "<=", ">": ">", "<": "<"}.get(op, ">"),
            "value": float(m.group(2)),
            "unit": (m.group(3) or "").strip(),
        }
    return {"kind": "direction", "direction": str(direction or "").upper()}


def judgment_text(judgment: dict[str, Any]) -> str:
    """判定口径 → 人读文本（列表/审核/详情展示的唯一渲染入口）。"""
    kind = str(judgment.get("kind") or "")
    if kind == "direction":
        return DIRECTION_LABELS.get(str(judgment.get("direction")), str(judgment.get("direction") or ""))
    if kind == "percentile":
        return f"> 参考上限第 {judgment.get('percentile')} 百分位"
    if kind == "uln_multiplier":
        return f"> {judgment.get('multiplier')}× 参考上限"
    if kind == "absolute":
        unit = judgment.get("unit") or ""
        return f"{judgment.get('operator')} {judgment.get('value')}{(' ' + unit) if unit else ''}"
    return kind


def validate_judgment(judgment: dict[str, Any]) -> str | None:
    """校验并就地归一化判定口径；返回错误文案（None=通过）。"""
    kind = str(judgment.get("kind") or "")
    if kind not in JUDGMENT_KINDS:
        return f"判定类型仅支持 {'/'.join(sorted(JUDGMENT_KINDS))}"
    if kind == "direction":
        direction = str(judgment.get("direction") or "").upper()
        if direction not in DIRECTIONS:
            return f"方向必须是 {'/'.join(sorted(DIRECTIONS))}"
        judgment["direction"] = direction
    elif kind == "percentile":
        try:
            p = int(judgment.get("percentile") or 0)
        except (TypeError, ValueError):
            return "百分位必须是整数"
        if not (50 <= p <= 99):
            return "百分位范围 50-99"
        judgment["percentile"] = p
    elif kind == "uln_multiplier":
        try:
            n = int(judgment.get("multiplier") or 0)
        except (TypeError, ValueError):
            return "倍数必须是整数"
        if n not in ULN_RANGE:
            return "倍数范围 2-10"
        judgment["multiplier"] = n
    elif kind == "absolute":
        if str(judgment.get("operator") or "") not in OPERATORS:
            return f"操作符仅支持 {'/'.join(sorted(OPERATORS))}"
        try:
            v = float(judgment.get("value"))
        except (TypeError, ValueError):
            return "数值必填"
        if v <= 0:
            return "数值必须为正数"
        judgment["value"] = v
    return None


def evaluate_judgment(judgment: dict[str, Any], finding: dict[str, Any] | None) -> dict[str, Any]:
    """执行单条判定口径，供试算沙盒与正反例校验共用（None=信息缺失未出报告）。"""
    if not finding or finding.get("available") is False:
        return {"matched": None, "detail": "未出报告/待核实"}
    kind = str(judgment.get("kind") or "")
    if kind == "direction":
        target = str(judgment.get("direction") or "").upper()
        # 回归：direction+lab 且带回参考区间时按数值判定（与前端试算沙盒语义一致），
        # 缺参考上限 = 待查（matched=None），禁止默认数值兜底。
        try:
            ref_u = float(finding.get("ref_upper") or 0)
            ref_l = float(finding.get("ref_lower") or 0)
        except (TypeError, ValueError):
            ref_u, ref_l = 0.0, 0.0
        if target in ("HIGH", "LOW") and ref_u > 0:
            try:
                val = float(finding["value"])
            except (KeyError, TypeError, ValueError):
                return {"matched": None, "detail": "缺少定量实测值"}
            matched = val > ref_u if target == "HIGH" else val < ref_l
            op = ">" if target == "HIGH" else "<"
            bound = ref_u if target == "HIGH" else ref_l
            return {"matched": matched, "detail": f"{val:g} {op} {bound:g}"}
        actual = str(finding.get("dir") or finding.get("direction") or "").upper()
        matched = bool(target and actual == target)
        return {"matched": matched, "detail": f"当前 {DIRECTION_LABELS.get(actual, actual or '未知')}"}
    try:
        val = float(finding["value"])
    except (KeyError, TypeError, ValueError):
        return {"matched": None, "detail": "缺少定量实测值"}
    if kind == "percentile":
        ref_u = float(finding.get("ref_upper") or 0)
        if ref_u <= 0:
            return {"matched": None, "detail": "缺少参考上限"}
        return {"matched": val > ref_u, "detail": f"{val:g} vs 第{judgment.get('percentile')}百分位上限 {ref_u:g}"}
    if kind == "uln_multiplier":
        ref_u = float(finding.get("ref_upper") or 0)
        mult = int(judgment.get("multiplier") or 1)
        if ref_u <= 0:
            return {"matched": None, "detail": "缺少参考上限"}
        cutoff = mult * ref_u
        return {"matched": val > cutoff, "detail": f"{val:g} ({val / ref_u:.1f}×) vs {mult}×上限({cutoff:g})"}
    if kind == "absolute":
        op = str(judgment.get("operator") or ">")
        thr = float(judgment.get("value") or 0)
        ops = {">": val > thr, ">=": val >= thr, "<": val < thr, "<=": val <= thr}
        return {"matched": bool(ops.get(op, False)), "detail": f"{val:g} {op} {thr:g}"}
    return {"matched": False, "detail": "未知判定口径"}


# 临床常见检验项默认参考区间（抽取原文未写区间或存量旧数据时作为展示与试算参考兜底；
# 线上 CDSS 实际判定仍优先读取各医院 LIS 报告自带参考范围）。
_QUOTE_RANGE_RE = re.compile(
    r"(?:参考(?:范围|区间|值)|正常(?:范围|区间|值))[：:\s]*([0-9]+(?:\.[0-9]+)?\s*[-~～]\s*[0-9]+(?:\.[0-9]+)?\s*[a-zA-Zμ/%·×10^0-9]*)"
)

_COMMON_LAB_RANGES: list[tuple[tuple[str, ...], str]] = [
    (("超敏肌钙蛋白t", "hs-ctnt", "hsctnt"), "0-14 ng/L"),
    (("肌钙蛋白i", "ctni", "tni"), "0-0.04 ng/mL"),
    (("肌钙蛋白t", "ctnt", "tnt"), "0-0.1 ng/mL"),
    (("肌钙蛋白", "ctn"), "0-0.04 ng/mL"),
    (("肌酸激酶同工酶", "ck-mb", "ckmb"), "0-5 ng/mL"),
    (("肌酸激酶",), "40-200 U/L"),
    (("肌红蛋白", "myo"), "0-70 ng/mL"),
    (("nt-probnp", "ntprobnp", "氨基末端脑钠肽"), "0-125 pg/mL"),
    (("bnp", "脑钠肽", "利钠肽", "钠尿肽"), "0-100 pg/mL"),
    (("d-二聚体", "d二聚体", "d-dimer"), "0-0.5 mg/L"),
    (("降钙素原", "pct"), "0-0.05 ng/mL"),
    (("超敏c反应蛋白", "hs-crp"), "0-3 mg/L"),
    (("c反应蛋白", "crp"), "0-10 mg/L"),
    (("中性粒细胞百分比", "中性粒细胞比例"), "40-75 %"),
    (("中性粒细胞",), "1.8-6.3 ×10^9/L"),
    (("白细胞", "wbc"), "3.5-9.5 ×10^9/L"),
    (("血红蛋白", "hgb", "hb"), "115-150 g/L"),
    (("血小板", "plt"), "125-350 ×10^9/L"),
    (("血钾", "血清钾", "钾离子"), "3.5-5.3 mmol/L"),
    (("血钠", "血清钠", "钠离子"), "137-147 mmol/L"),
    (("血氯", "血清氯"), "99-110 mmol/L"),
    (("血钙", "血清钙"), "2.11-2.52 mmol/L"),
    (("估算肾小球滤过率", "egfr"), "90-120 mL/min"),
    (("肌酐", "scr", "cr"), "41-111 μmol/L"),
    (("尿素氮", "尿素", "bun"), "3.1-8.0 mmol/L"),
    (("尿酸", "ua"), "155-428 μmol/L"),
    (("丙氨酸氨基转移酶", "谷丙转氨酶", "alt"), "7-40 U/L"),
    (("天冬氨酸氨基转移酶", "谷草转氨酶", "ast"), "13-35 U/L"),
    (("总胆红素", "tbil"), "3.4-17.1 μmol/L"),
    (("直接胆红素", "dbil"), "0-6.8 μmol/L"),
    (("白蛋白", "alb"), "40-55 g/L"),
    (("脂肪酶", "lip"), "13-60 U/L"),
    (("淀粉酶", "amy"), "35-135 U/L"),
    (("糖化血红蛋白", "hba1c"), "4.0-6.0 %"),
    (("空腹血糖", "血糖", "glu", "fpg"), "3.9-6.1 mmol/L"),
    (("低密度脂蛋白", "ldl-c", "ldl"), "0-3.4 mmol/L"),
    (("总胆固醇", "tc"), "0-5.2 mmol/L"),
    (("甘油三酯", "tg"), "0-1.7 mmol/L"),
    (("国际标准化比值", "inr"), "0.8-1.2"),
    (("凝血酶原时间", "pt"), "11-14 s"),
    (("活化部分凝血活酶时间", "aptt"), "25-37 s"),
    (("纤维蛋白原", "fib"), "2.0-4.0 g/L"),
    (("乳酸", "lac"), "0.5-2.2 mmol/L"),
    (("动脉血氧分压", "氧分压", "pao2"), "80-100 mmHg"),
    (("二氧化碳分压", "paco2"), "35-45 mmHg"),
    (("血氧饱和度", "sao2", "spo2"), "95-100 %"),
    (("促甲状腺激素", "tsh"), "0.27-4.2 mIU/L"),
    (("收缩压",), "90-139 mmHg"),
    (("舒张压",), "60-89 mmHg"),
]


def infer_lab_reference_range(item_name: str, evidence_text: str = "") -> str:
    """提取或匹配检验指标的参考正常区间（原文明确提及优先，其次匹配常见检验参考值）。"""
    m = _QUOTE_RANGE_RE.search(str(evidence_text or ""))
    if m:
        return re.sub(r"\s+", " ", m.group(1)).strip()
    norm = re.sub(r"\s+", "", str(item_name or "")).lower()
    if not norm:
        return ""
    for keywords, ref_range in _COMMON_LAB_RANGES:
        if any(k in norm for k in keywords):
            return ref_range
    return ""

