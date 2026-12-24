"""Extract explicit restrictions for evidence review, never an executable prescription."""
from __future__ import annotations

import re
import unicodedata
from collections import Counter


def normalize(value):
    text = re.sub(r"\s+", "", unicodedata.normalize("NFKC", str(value or ""))).strip("。;,")
    for phrase, symbol in (
        ("成年", "成人"), ("不超过", "≤"), ("不高于", "≤"), ("不低于", "≥"),
        ("不少于", "≥"), ("不大于", "≤"), ("不小于", "≥"), ("大于等于", "≥"),
        ("小于等于", "≤"), ("至少", "≥"), ("超过", ">"), ("大于", ">"), ("小于", "<"),
        (">=", "≥"), ("<=", "≤"),
    ):
        text = text.replace(phrase, symbol)
    text = re.sub(r"(?<=\d)分钟", "min", text)
    return re.sub(r"(?<=\d)小时", "h", text)


_NUMBER = r"\d+(?:\.\d+)?"
_UNIT = r"mmol/L|μmol/L|mg/dL|mg/kg|mg/L|mmHg|mL/min|次/min|min|mm|mg|kg|cm|mL|h|岁|天|周|年|个月|月|日|%|秒"
BOUND = re.compile(rf"(?P<operator>[<>≥≤])(?P<value>{_NUMBER})(?P<unit>{_UNIT})?")
_RANGE = re.compile(
    rf"(?<![\d.])({_NUMBER})({_UNIT})?(?:~|至|到|–|—|-)({_NUMBER})({_UNIT})(?![a-zA-Z])"
)
_WINDOW = re.compile(
    rf"((?:发病|起病|入院|出院|术|用药|治疗|确诊|症状出现)[前后]?)?"
    rf"(?<![\d.])({_NUMBER})(min|h|天|周|年|个月|月|日|秒)(以内|之内|内|以前|之前|前|以后|之后|后)"
)
_EXCEPTION = re.compile(
    r"除(?!非|外)([^,;。]{1,28}?)以?外|(?:^|[,;。])([^,;。]{1,25}?)除外|除非([^,;。]{1,32})"
)
_JOIN = re.compile(r"并且|且|或者|或|同时满足|任一|但(?=[<>≥≤])")
_SUBJECT = re.compile(r"(?:[A-Za-z][A-Za-z0-9%]*|[\u4e00-\u9fff]{1,16})$")
_SPLIT = re.compile(r"[,;。():]|并且|且|或者|或|但|若|如果|当|对于|同时满足|任一|患者|推荐|建议")


def _subject(prefix):
    part = _SPLIT.split(prefix)[-1].rstrip("为")
    found = _SUBJECT.search(part)
    return found[0] if found else ""


def _logic(text):
    """Only explicit AND/OR, parentheses and no guessed precedence."""
    depth = 0
    levels = [set()]
    operators = []
    ambiguous = False
    for m in re.finditer(r"[()]|" + _JOIN.pattern, text):
        token = m[0]
        if token == "(":
            levels.append(set())
            depth += 1
        elif token == ")":
            if depth:
                levels.pop()
                depth -= 1
            else:
                ambiguous = True
        else:
            op = "OR" if token.startswith(("或", "任")) else "AND"
            operators.append((depth, op))
            levels[-1].add(op)
            ambiguous |= len(levels[-1]) > 1
    return operators, bool(operators and (ambiguous or depth))


def restrictions(value):
    text = normalize(value)
    bounds = []
    for m in BOUND.finditer(text):
        subject = _subject(text[:m.start()])
        if not subject and bounds and text[:m.start()].endswith(("且", "但", "或")):
            subject = bounds[-1]["subject"]
        bounds.append({"subject": subject, **m.groupdict(default="")})
    ranges = [dict(low=m[1], low_unit=m[2] or m[4], high=m[3], high_unit=m[4])
              for m in _RANGE.finditer(text)]
    windows = [dict(anchor=m[1] or "", value=m[2], unit=m[3], boundary=m[4].lstrip("以之"))
               for m in _WINDOW.finditer(text)]
    exceptions = [next(s for s in m.groups() if s) for m in _EXCEPTION.finditer(text)]
    operators, ambiguous = _logic(text)
    return dict(comparisons=bounds, ranges=ranges, windows=windows, exceptions=exceptions,
                operators=[dict(depth=d, op=op) for d, op in operators], ambiguous=ambiguous)


def _signature(items):
    return Counter(tuple(sorted(item.items())) for item in items)


_TREATMENT_GOAL = re.compile(
    rf"(?:治疗目标(?:为|是)?|目标(?:心率|血压|血糖|值)(?:为|是)?|"
    rf"(?:将)?(?:心率|血压|血糖)(?:应)?(?:控制|降|维持)(?:至|在))"
    rf"(?:心率|血压|血糖)?[<>≥≤]{_NUMBER}(?:{_UNIT})?"
)


def eligibility_text(value):
    """Exclude explicit treatment goals, retaining threshold-based entry criteria."""
    text = normalize(value)
    def retain_prerequisite(match):
        prefix = re.split(r"[,;。]", text[:match.start()])[-1]
        if (re.search(r"若|如果|仅当|对于|当$", prefix)
                or re.match(r"(?:的)?(?:患者|人群|时|者|方可|才可)", text[match.end():])):
            return match[0]
        return ""
    return _TREATMENT_GOAL.sub(retain_prerequisite, text)


def restriction_flags(quote, condition, population):
    text = eligibility_text(quote)
    # Do not count conjunctions between alternative treatments as patient predicates.
    premise = re.split(r"(?:推荐|建议|可选用|可使用|可考虑|禁用|首选)", text, maxsplit=1)[0]
    expected = restrictions(text)
    # Dose ranges describe the intervention, not the eligible population.
    # Check them here only when they appear in the supplied condition.
    if not re.search(r"mg|μg|mg/kg|mL", normalize(condition)):
        expected["ranges"] = [r for r in expected["ranges"] if r["high_unit"] not in {"mg", "mg/kg", "mL"}]
    fields = [normalize(condition), normalize(population)]
    if fields[1] in fields[0]:
        fields.pop()
    elif fields[0] in fields[1]:
        fields.pop(0)
    actual = restrictions(";".join(fields))
    flags = []
    for key in ("ranges", "windows"):
        if _signature(expected[key]) != _signature(actual[key]):
            flags.append("scope_interval_mismatch")
    if Counter(expected["exceptions"]) != Counter(actual["exceptions"]):
        flags.append("scope_exception_mismatch")
    # Associate numbers with their own endpoint. Comparing just the set of
    # quantities would also accept swapping two test limits.
    left, right = expected["comparisons"], actual["comparisons"]
    if left or right:
        def values(items):
            return Counter((x["operator"], x["value"], x["unit"]) for x in items)

        if values(left) != values(right):
            flags.append("scope_bound_mismatch")
        elif len(left) == 1:
            expected_name, actual_name = left[0]["subject"], right[0]["subject"]
            if expected_name and actual_name and not (
                    expected_name.endswith(actual_name) or actual_name.endswith(expected_name)):
                flags.append("scope_bound_mismatch")
        else:
            # A predicate moving across an OR changes which group can match.
            # Keep original order for mixed logical expressions.
            mixed_ops = len({op["op"] for op in expected["operators"]}) > 1
            if _signature(left) != _signature(right) or (mixed_ops and left != right):
                flags.append("scope_bound_mismatch")
    source_ops, uncertain = _logic(premise)
    extracted_ops, mixed = _logic(";".join(fields))
    if uncertain or mixed:
        flags.append("scope_logic_ambiguous")
    elif (any(fields) or left or right) and source_ops != extracted_ops:
        flags.append("scope_logic_mismatch")
    return list(dict.fromkeys(flags))
