"""判定口径（judgment）的单一实现：识别、展示文本、校验、质量标记。

四种可执行口径，另用 review 暂存尚不支持的派生指标：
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
- 阈值必须和指标绑定：只认「含指标名的那一个分句」里的数值。整句首个
  数字是别的事（心梗定义句里的「99 百分位」说的是肌钙蛋白、统计句的
  P<0.05、纳入标准的年龄）时一律不取，回落方向型。
"""
from __future__ import annotations

import json
import math
import re
import unicodedata
from typing import Any

from app.services.explicit_diagnosis import missing_lead_scope

DIRECTIONS = {"HIGH", "LOW", "POS", "NEG"}
DIRECTION_LABELS = {"HIGH": "升高", "LOW": "降低", "POS": "阳性", "NEG": "阴性"}

POPULATION_SCOPES = ("", "adult", "child", "pregnant", "elderly", "genetic_family")
POPULATION_SCOPE_LABELS = {
    "": "通用",
    "adult": "成人",
    "child": "儿童",
    "pregnant": "妊娠",
    "elderly": "老年",
    "genetic_family": "基因阳性/家系成员",
}
_CHILD_SCOPE_RE = re.compile(r"儿童|小儿|婴幼儿|新生儿|未成年|青少年|儿科")
_ADULT_SCOPE_RE = re.compile(r"成人|成年")
_PREGNANT_SCOPE_RE = re.compile(r"妊娠|孕妇|孕产妇|孕期")
_ELDERLY_SCOPE_RE = re.compile(r"老年|高龄")
_GENETIC_FAMILY_SCOPE_RE = re.compile(r"致病基因(?:检测)?阳性|基因(?:检测)?阳性|遗传受累家系|家系成员|一级亲属|家族史")


def normalize_population_scope(value: Any) -> str:
    s = str(value or "").strip().lower()
    if s in {"adult", "成人", "成年"}:
        return "adult"
    if s in {"child", "pediatric", "儿童", "小儿"}:
        return "child"
    if s in {"pregnant", "pregnancy", "妊娠", "孕妇"}:
        return "pregnant"
    if s in {"elderly", "geriatric", "老年"}:
        return "elderly"
    if s in {"genetic_family", "基因阳性/家系成员", "基因阳性", "家系成员"}:
        return "genetic_family"
    return ""


def population_scope_label(scope: Any) -> str:
    return POPULATION_SCOPE_LABELS.get(normalize_population_scope(scope), "通用")


def infer_population_scope(
    evidence_text: str,
    doc_title: str = "",
    source_name: str = "",
) -> str:
    """Infer explicit clinical population scope from quote first, then doc title/source.

    Returns '' when general or ambiguous across conflicting strata.
    """
    for text in (str(evidence_text or ""), f"{doc_title or ''} {source_name or ''}"):
        compact = re.sub(r"\s+", "", unicodedata.normalize("NFKC", text))
        if not compact:
            continue
        has_child = bool(_CHILD_SCOPE_RE.search(compact))
        has_adult = bool(_ADULT_SCOPE_RE.search(compact))
        has_preg = bool(_PREGNANT_SCOPE_RE.search(compact))
        has_elderly = bool(_ELDERLY_SCOPE_RE.search(compact))
        if has_preg and not has_child:
            return "pregnant"
        if has_child and not has_adult:
            return "child"
        if has_adult and not has_child:
            return "adult"
        if has_elderly and not (has_child or has_adult):
            return "elderly"
        # Quote explicitly mentions both adult and child — do not guess from title.
        if has_child and has_adult and text == str(evidence_text or ""):
            return ""
    return ""

JUDGMENT_KINDS = {"direction", "percentile", "uln_multiplier", "absolute"}
OPERATORS = {">", ">=", "<", "<="}
ULN_RANGE = set(range(2, 11))
# 检查所见是定性指标：百分位和倍数是化验项目相对参考上限的概念，不适用于检查
EXAM_ALLOWED_KINDS = {"direction", "absolute"}

# 质量标记（依据标准）。硬标记会拦住同步时的自动确认，留在待审。
FLAG_JUDGMENT_KIND_MISMATCH = "judgment_kind_mismatch"
FLAG_QUOTE_IS_TITLE = "quote_is_title"
FLAG_QUOTE_IS_FRAGMENT = "quote_is_fragment"
FLAG_ATTRIBUTION_UNCERTAIN = "attribution_uncertain"
FLAG_DERIVED_MEASURE = "derived_measure_requires_context"
FLAG_SOURCE_INVALID = "standard_source_invalid"
STANDARD_HARD_FLAGS = (FLAG_SOURCE_INVALID, FLAG_DERIVED_MEASURE, FLAG_JUDGMENT_KIND_MISMATCH, FLAG_QUOTE_IS_TITLE, FLAG_ATTRIBUTION_UNCERTAIN)
STANDARD_FLAG_LABELS = {
    FLAG_SOURCE_INVALID: "来源关系、文献或引文已失效，请重新起草标准",
    FLAG_DERIVED_MEASURE: "指标或分支条件尚未完整表达，不能直接启用",
    FLAG_JUDGMENT_KIND_MISMATCH: "口径与指标类型不符",
    FLAG_QUOTE_IS_TITLE: "原文依据是标题行",
    FLAG_QUOTE_IS_FRAGMENT: "原文依据过短",
    FLAG_ATTRIBUTION_UNCERTAIN: "引句提到别的病种人群，归属待确认",
}

# 分句：阈值要和指标名落在同一分句里才算这个指标的
_CLAUSE_SPLIT = re.compile(r"[，,；;。！？、\n]")
# 口径识别：百分位 → 倍数 → 绝对值（优先级从具体到一般）
_PERCENTILE_PATTERN = re.compile(r"([5-9][0-9])\s*百分位")
_ULN_PATTERNS = (
    re.compile(r"(?:超过|大于等于|大于|升至|达)[^0-9，,；;。！？]{0,6}([2-9]|10)\s*倍"),
    # 「诊断标准值至少应是正常上限值的 2 倍」
    re.compile(r"上限(?:值)?[的之]?\s*([2-9]|10)\s*倍"),
)
# 绝对值：排除统计显著性（P<0.05）和年龄等纳入条件（≥18岁），并支持复合分母单位如 ml/(min·1.73m²)
_ABSOLUTE_PATTERN = re.compile(
    r"(?<![PpＰｐ]\s)(?<![PpＰｐ])\s*(>=|<=|≥|≤|>|<)\s*(?![0-9]*\s*(?:岁|周岁))([0-9]+(?:\.[0-9]+)?)"
    r"\s*([a-zA-Zμ/%·]{1,12}(?:\s*[（(][a-zA-Z0-9\s·\.²³/\-]{2,24}[）)])?)?"
)


def _clean_unit(raw: str | None) -> str:
    u = unicodedata.normalize("NFKC", str(raw or "")).strip()
    if "(" in u or "/" in u:
        u = re.sub(r"\s+", "", u)
    return u.rstrip("/")

_CLAUSE_PUNCT = re.compile(r"[，。；：！？,.:;!?]")
_TITLE_MARKERS = re.compile(
    r"(?:指南|共识|建议|标准|规范|定义)[（(]\s*\d{4}|[（(]\s*\d{4}\s*[）)]|第[一二三四五六七八九十\d]+版"
    r"|\d{4}\s*版|(?:指南|共识|建议|标准|规范)\s*\d{4}|编写|起草|修订"
)
_TITLE_TAIL = re.compile(r"(?:指南|共识|建议|标准|规范|解读)$")
_FRAGMENT_VERB_CUES = (
    "提示", "诊断", "表现", "出现", "可见", "伴有", "常伴", "导致", "考虑", "为", "是", "有",
    "升高", "降低", "增加", "下降", "减低", "增高", "阳性", "阴性", "≥", "≤", ">", "<", "倍", "百分位",
    "应", "需", "可", "常", "多",
)
_PATIENT_PHRASE = re.compile(r"([\u4e00-\u9fa5A-Za-z0-9（）()·\-]{2,16}?)患者")
# 「X 患者」里的 X 按连接词拆开再看：「或心力衰竭的STEMI」→ [心力衰竭, STEMI]
_PATIENT_SPLIT = re.compile(r"或|和|与|及|合并|伴有|的")
# 这些词是在描述人群的入组方式或语气，不是在说归属病种
_NON_DISEASE_WORDS = (
    "所有", "全部", "本组", "该组", "本", "该", "例", "入选", "入组", "纳入", "排除", "老年", "成年",
    "成人", "儿童", "住院", "门诊", "就诊", "研究", "对照", "试验", "高危", "中危", "低危", "既往",
    "符合", "满足", "疑似", "疑诊", "确诊", "上述", "此类", "这类", "以下", "以上", "治疗", "观察",
    "推荐", "建议", "提示", "高度", "病史", "拟", "行", "接受", "对", "在", "凡", "有",
)


def norm_text(value: Any) -> str:
    """比较用归一：NFKC 折叠、去空白和常见连接符、转小写。"""
    text = unicodedata.normalize("NFKC", str(value or "")).lower()
    return re.sub(r"[\s\-_·“”\"'‘’（）()]+", "", text)


def _name_keys(item_name: str, aliases=()) -> set[str]:
    return {k for k in (norm_text(item_name), *(norm_text(a) for a in aliases or ())) if len(k) >= 2}


# 紧跟在指标分句后面、仍在说同一指标的延续分句（「…增高，且至少 1 次高于…99 百分位」）
_CONTINUATION = re.compile(r"^\s*(?:且|并|或|至少|其|该|上述|此|超过|高于|大于|不低于|达到|达|升至)")
# 阈值触发词及其前面那段话里的通用词；剩下的实词如果是别的指标，阈值就不属于本指标
_THRESHOLD_TRIGGER = re.compile(r"超过|高于|大于|达|升至|[5-9][0-9]\s*百分位|≥|≤|>=|<=|>|<")
_GENERIC_WORDS = re.compile(
    r"且|并|或|至少|其|该|也|仍|均|应|需|须|可|约|常|多|时|者|患者|水平|浓度|血清|血浆|测定|检测|结果"
    r"|正常|参考值|参考|上限|下限|范围|的|了|在|为|是|有|[0-9.\s次倍个项]"
)


def _mentions(clause_norm: str, key: str) -> bool:
    """指标名出现在分句里，且后面没跟着别的亚型标记（「肌钙蛋白I」不算提到「肌钙蛋白」）。"""
    start = 0
    while (pos := clause_norm.find(key, start)) >= 0:
        end = pos + len(key)
        if end == len(clause_norm) or not re.match(r"[a-z0-9]", clause_norm[end]):
            return True
        start = pos + 1
    return False


def _other_subject(clause: str, keys: set[str]) -> bool:
    """延续分句里的阈值是不是在说另一项指标（「且肌酐超过 2 倍上限」里的肌酐）。"""
    m = _THRESHOLD_TRIGGER.search(clause)
    if not m:
        return False
    leftover = _GENERIC_WORDS.sub("", norm_text(clause[: m.start()]))
    return bool(re.search(r"[\u4e00-\u9fa5a-z]{2,}", leftover)) and not any(k in leftover or leftover in k for k in keys)


def scoped_quote(evidence_text: str, item_name: str = "", aliases=()) -> tuple[str, bool]:
    """阈值识别的文本范围：含指标名（或别名）的分句，以及紧随其后仍在说它的延续分句。

    指标名不在引句里时退回整句。返回 (识别范围, 指标名是否出现)；
    没给指标名时保持整句识别（兼容只传引句的调用）。
    """
    quote = str(evidence_text or "")
    keys = _name_keys(item_name, aliases)
    if not keys:
        return quote, True
    clauses = [clause for clause in _CLAUSE_SPLIT.split(quote) if clause.strip()]
    named = [any(_mentions(norm_text(clause), k) for k in keys) for clause in clauses]
    hit: list[str] = []
    for idx, clause in enumerate(clauses):
        if not named[idx]:
            continue
        hit.append(clause)
        nxt = clauses[idx + 1] if idx + 1 < len(clauses) else ""
        if nxt and not named[idx + 1] and _CONTINUATION.match(nxt) and not _other_subject(nxt, keys):
            hit.append(nxt)
    return ("，".join(hit), True) if hit else (quote, False)


def _match_uln(text: str) -> re.Match | None:
    for pattern in _ULN_PATTERNS:
        m = pattern.search(text)
        if m and int(m.group(1)) in ULN_RANGE:
            return m
    return None


def derived_measure(quote: str, item_name: str = "") -> str:
    """Identify thresholds whose input cannot be an ordinary raw measurement."""
    text = re.sub(r"\s+", "", unicodedata.normalize("NFKC", str(quote or "")))
    # A concentration and its saturation percentage are distinct analytes.
    name = re.sub(r"\s+", "", str(item_name or ""))
    if name and not name.endswith("饱和度") and name + "饱和度" in text and not re.search(
        re.escape(name) + r"(?!饱和度)(?:浓度|水平)?(?:升高|降低|[<>≥≤])", text
    ):
        return "saturation"
    if re.search(r"(?<![A-Za-z])Z(?:值|分数|[-_]?score)(?:大于|小于|超过|高于|低于|不低于|不超过)[+-]?\d", text, re.I):
        return "z_score"
    # Repeated measurements with different cutoffs in distinct contexts
    # cannot be reduced to a single threshold or a generic positive test.
    # When item_name literally appears in specific clause(s) of a multi-item sentence
    # (e.g. "室间隔厚度/左室后壁厚度≥1.5:1; 二尖瓣前叶收缩期前向运动(SAM征)阳性"),
    # scope ratio detection to the clause(s) containing item_name so unrelated qualitative
    # signs are not falsely blocked by another metric's ratio.
    ratio_scope = text
    if name:
        clauses = [c for c in re.split(r"[。！？；;,]|(?=\(\d+\))", text) if c]
        matched_clauses = [c for c in clauses if name in c]
        if matched_clauses:
            ratio_scope = "；".join(matched_clauses)
    cutoffs = {}
    for hit in _ABSOLUTE_PATTERN.finditer(text):
        before, after = text[:hit.start()], text[hit.end():]
        metric = re.search(r"(厚度|直径|面积|容积|[A-Z]{2,12})$", before)
        if metric and hit.group(3):
            key = (metric.group(1), _clean_unit(hit.group(3)))
            cutoffs.setdefault(key, set()).add((hit.group(1), float(hit.group(2))))
        if re.search(r"(?<![a-z])Z(?:值|分数|[-_]?score)?[)）]?$", before or str(item_name or ""), re.I):
            return "z_score"
    for hit in _ABSOLUTE_PATTERN.finditer(ratio_scope):
        before, after = ratio_scope[:hit.start()], ratio_scope[hit.end():]
        if (re.match(r"[:∶]1(?:\D|$)", after)
                or re.search(r"(?:厚度|直径|面积|容积)/(?:[^,。;]{1,20})(?:厚度|直径|面积|容积)$", before)
                or re.search(r"(?:之比|比值|厚度比)$", before)):
            return "ratio"
    if re.search(
        r"(?:之比|比值|厚度比)(?:多|一般|通常|常)?(?:大于|小于|高于|低于|超过|不超过|不低于|至少|至多)\s*\d",
        ratio_scope,
    ):
        return "ratio"
    if any(len(values) > 1 for values in cutoffs.values()) and re.search(
        r"阳性者|家系成员|家族史|静息|负荷试验|激发后", text
    ):
        return "conditional_threshold"
    return ""


def split_conditional_thresholds(
    quote: str,
    item_name: str,
    direction: str,
    *,
    item_kind: str = "exam",
    base_scope: str = "",
) -> list[dict[str, Any]]:
    """将含「一般人群 vs 基因阳性/家系成员」多阈值的完整诊断句，确定性拆分为独立人群的逐字分句。

    仅在每个分句都各自具备单一明确绝对值阈值、无其他派生风险、且人群作用域互不相交时才拆分；
    否则返回空列表，保持原句落 review 人工审核。
    """
    raw = str(quote or "").strip()
    if not raw or derived_measure(raw, item_name) != "conditional_threshold":
        return []
    # 暂只拆分明确以「基因阳性/家系成员」区分的人群条件阈值，不拆分静息/激发分型阈值
    if not _GENETIC_FAMILY_SCOPE_RE.search(re.sub(r"\s+", "", unicodedata.normalize("NFKC", raw))):
        return []
    clauses = [c.strip() for c in re.split(r"[，,；;。！？\n]+", raw) if c.strip()]
    if len(clauses) < 2:
        return []

    norm_base = normalize_population_scope(base_scope)
    branches: list[dict[str, Any]] = []
    seen_scopes: set[str] = set()
    for clause in clauses:
        if len(clause) < 10:
            continue
        if derived_measure(clause, item_name):
            return []
        hits = list(_ABSOLUTE_PATTERN.finditer(clause))
        if len(hits) != 1:
            continue
        j = judge_from_quote(clause, direction, item_name=item_name, item_kind=item_kind)
        if j.get("kind") != "absolute":
            return []
        compact_clause = re.sub(r"\s+", "", unicodedata.normalize("NFKC", clause))
        if _GENETIC_FAMILY_SCOPE_RE.search(compact_clause):
            scope = "genetic_family"
        else:
            scope = norm_base
        if scope in seen_scopes:
            return []
        seen_scopes.add(scope)
        branches.append({
            "population_scope": scope,
            "evidence_text": clause,
            "judgment": j,
        })

    if len(branches) < 2 or "genetic_family" not in seen_scopes:
        return []
    return branches


def unsafe_measure(quote, item_name, judgment):
    return bool(judgment.get("kind") == "review" or judgment.get("derived_measure") or derived_measure(quote, item_name))


def standard_requires_context(row):
    raw = row.get("judgment_json") or row.get("judgment") or {}
    judgment = json.loads(raw) if isinstance(raw, str) else raw
    return (unsafe_measure(row.get("evidence_text"), row.get("item_name"), judgment)
            or missing_lead_scope(row.get("evidence_text"), row.get("item_name")))


def judge_from_quote(
    evidence_text: str,
    direction: str,
    *,
    item_name: str = "",
    item_kind: str = "",
    aliases=(),
) -> dict[str, Any]:
    """从指南引句识别判定口径；识别不出回落方向型（边的方向语义）。

    - 百分位 / 倍数：指标名必须出现在同一分句（它们描述的是该项化验相对参考上限的程度）。
    - 检查所见（item_kind='exam'）不识别百分位 / 倍数。
    - 绝对值：指标名不在引句里时，整句只能有一个不同的阈值才采信。
    """
    quote = str(evidence_text or "")
    measure = derived_measure(quote, item_name)
    if measure:
        # No executable fallback to a raw thickness or a binary positive test.
        return {"kind": "review", "derived_measure": measure}
    scope, named = scoped_quote(quote, item_name, aliases)
    if item_kind != "exam" and named:
        m = _PERCENTILE_PATTERN.search(scope)
        if m:
            return {"kind": "percentile", "percentile": int(m.group(1))}
        m = _match_uln(scope)
        if m:
            return {"kind": "uln_multiplier", "multiplier": int(m.group(1))}
    hits = list(_ABSOLUTE_PATTERN.finditer(scope))
    m = hits[0] if hits else None
    if m and not named:
        distinct = {(h.group(1), h.group(2), (h.group(3) or "").strip()) for h in hits}
        # A different ratio or analyte may own the only threshold in a
        # compound sentence. Do not assign it to an absent indicator.
        if len(distinct) > 1 or (item_name and re.search(r"[A-Za-z]+/[A-Za-z]+\s*$", scope[:m.start()])):
            m = None
    if m:
        op = m.group(1)
        return {
            "kind": "absolute",
            "operator": {">=": ">=", "≥": ">=", "<=": "<=", "≤": "<=", ">": ">", "<": "<"}.get(op, ">"),
            "value": float(m.group(2)),
            "unit": _clean_unit(m.group(3)),
        }
    return {"kind": "direction", "direction": str(direction or "").upper()}


def judgment_text(judgment: dict[str, Any]) -> str:
    """判定口径 → 人读文本（列表/审核/详情展示的唯一渲染入口）。"""
    kind = str(judgment.get("kind") or "")
    if judgment.get("derived_measure"):
        if judgment["derived_measure"] == "conditional_threshold":
            return "多种适用条件及阈值（暂停判定）"
        return {"z_score": "Z 值", "saturation": "饱和度"}.get(judgment["derived_measure"], "比值") + "（需专用指标，暂停判定）"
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


def validate_judgment(judgment: dict[str, Any], item_kind: str | None = None) -> str | None:
    """校验并就地归一化判定口径；返回错误文案（None=通过）。

    传入 item_kind 时按指标类型约束口径：检查所见只能是方向型或绝对值型。
    """
    kind = str(judgment.get("kind") or "")
    if kind not in JUDGMENT_KINDS:
        return f"判定类型仅支持 {'/'.join(sorted(JUDGMENT_KINDS))}"
    if item_kind == "exam" and kind not in EXAM_ALLOWED_KINDS:
        return "检查所见只支持方向型或绝对值型判定"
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


def patient_populations(quote: str) -> list[list[str]]:
    """引句里每个「X 患者」的 X：去掉人群词、按连接词拆开、归一后的片段。"""
    populations: list[list[str]] = []
    for m in _PATIENT_PHRASE.finditer(quote):
        core = m.group(1)
        for word in _NON_DISEASE_WORDS:
            core = core.replace(word, "")
        segments = [
            seg for seg in (norm_text(part) for part in _PATIENT_SPLIT.split(core))
            if len(seg) >= 2 and re.search(r"[\u4e00-\u9fa5a-z]", seg)
        ]
        if segments:
            populations.append(segments)
    return populations


def is_disease_name(segment: str, disease_surfaces) -> bool:
    """片段是不是疾病词典里的写法：整段命中，或以一个 4 字以上的词典写法结尾。"""
    if segment in disease_surfaces:
        return True
    return any(segment[-length:] in disease_surfaces for length in range(4, len(segment) + 1))


def attribution_uncertain(
    quote: str, disease_name: str, *, own_diseases=(), known_diseases=None
) -> bool:
    """引句以「X 患者」描述疾病词典里另一种病的人群时，这条依据归属到当前病种存疑。

    例：「非ST段抬高的稳定性心绞痛患者约30% cTnI 升高」被挂到急性ST段抬高型心肌梗死。
    片段是当前病种自己（名字或别名）不算；词典里查不到的片段（高危、本组）也不算——
    只在认得出是另一种病时才标记。known_diseases 为 None 表示没有词典，不做这项判断。
    """
    if known_diseases is None:
        return False
    own = {k for k in (norm_text(disease_name), *(norm_text(a) for a in own_diseases or ())) if len(k) >= 2}
    for segments in patient_populations(quote):
        # 片段里包含当前病种的名字或别名才算「说自己」；太短的片段（段抬高）碰巧是病名的一部分不算
        if any(any(k in seg or (len(seg) >= 4 and seg in k) for k in own) for seg in segments):
            continue
            continue
        if any(is_disease_name(seg, known_diseases) for seg in segments):
            return True
    return False


def standard_quality_flags(
    evidence_text: str,
    item_name: str,
    judgment: dict[str, Any],
    item_kind: str | None,
    *,
    disease_name: str = "",
    item_aliases=(),
    disease_aliases=(),
    own_diseases=(),
    known_diseases=None,
) -> list[str]:
    """依据标准的质量标记。硬标记（STANDARD_HARD_FLAGS）拦自动确认，其余只提示。

    归属存疑要查疾病词典：不传 known_diseases 就不做这项判断。
    """
    quote = str(evidence_text or "").strip()
    flat = norm_text(quote)
    kind = str((judgment or {}).get("kind") or "")
    flags: list[str] = []
    if unsafe_measure(quote, item_name, judgment) or missing_lead_scope(quote, item_name):
        flags.append(FLAG_DERIVED_MEASURE)
    elif item_kind == "exam" and kind not in EXAM_ALLOWED_KINDS:
        flags.append(FLAG_JUDGMENT_KIND_MISMATCH)
    prose = bool(_CLAUSE_PUNCT.search(quote))
    if quote and not prose and len(flat) <= 45 and (_TITLE_MARKERS.search(quote) or _TITLE_TAIL.search(quote)):
        flags.append(FLAG_QUOTE_IS_TITLE)
    elif quote and not prose and len(flat) < 12 and not any(cue in quote for cue in _FRAGMENT_VERB_CUES):
        flags.append(FLAG_QUOTE_IS_FRAGMENT)
    if quote and disease_name and attribution_uncertain(
        quote, disease_name,
        own_diseases=[*(own_diseases or ()), *(disease_aliases or ())],
        known_diseases=known_diseases,
    ):
        flags.append(FLAG_ATTRIBUTION_UNCERTAIN)
    return flags


def evaluate_judgment(judgment: dict[str, Any], finding: dict[str, Any] | None) -> dict[str, Any]:
    """执行单条判定口径，供试算沙盒与正反例校验共用（None=信息缺失未出报告）。"""
    if judgment.get("derived_measure") or judgment.get("kind") == "review":
        return {"matched": None, "detail": "需核验专用指标和人群条件，不能用普通测量值判定"}
    if not finding or finding.get("available") is False:
        return {"matched": None, "detail": "未出报告/待核实"}
    kind = str(judgment.get("kind") or "")
    if kind == "absolute":
        def unit(value):
            return re.sub(r"\s+", "", unicodedata.normalize("NFKC", str(value or "")))
        expected, actual_unit = unit(judgment.get("unit")), unit(finding.get("unit"))
        if expected != actual_unit:
            return {"matched": None, "detail": "实测单位与规则不一致，需核实换算"}
    for value in (finding.get("value") if kind != "direction" else None,
                  judgment.get("value") if kind == "absolute" else None):
        if value is not None:
            try:
                if isinstance(value, bool) or not math.isfinite(float(value)):
                    return {"matched": None, "detail": "数值无效"}
            except (TypeError, ValueError, OverflowError):
                return {"matched": None, "detail": "缺少定量实测值"}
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
        if judgment.get("value") is None or judgment.get("operator") not in {">", ">=", "<", "<="}:
            return {"matched": None, "detail": "阈值或比较符缺失"}
        thr = float(judgment["value"])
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
