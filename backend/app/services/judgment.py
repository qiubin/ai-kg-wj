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
    r"[（(]?[>≥<≤]\s*([0-9]+(?:\.[0-9]+)?)\s*([a-zA-Zμ/%·]{1,10})?[）)]?"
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
        op = m.group(0)[:1]
        return {
            "kind": "absolute",
            "operator": {">=": ">=", "≥": ">=", "<=": "<=", "≤": "<=", ">": ">", "<": "<"}.get(op, ">"),
            "value": float(m.group(1)),
            "unit": (m.group(2) or "").strip(),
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
