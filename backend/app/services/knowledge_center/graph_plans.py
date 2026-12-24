"""治疗方案（TREATMENT_PALN）按章节构建。

指南里的治疗方案就是"治疗类章节标题"：「三、溶栓治疗」「4.4 抗血小板、抗凝治疗」
「二、康复治疗」。原来的做法把这个类交给 LLM 自由列名：模板里没有定义，LLM 把 PCI、
CABG 这类手术操作当成了方案；而真正的方案名（再灌注治疗、抗栓治疗）因为出现在治疗
字典里被归成了治疗项目。结果方案节点几乎为零，"方案→药品 / 手术"的关系也就无从谈起，
知识被压平成了"疾病→药品"。

现在（字典先行策略下）：
- 方案节点 = 治疗类章节标题，确定性生成，不依赖 LLM；
- 方案成员 = 该章节覆盖的切片里扫到的药品 / 手术 / 治疗 / 检查 / 检验字典词；
- 疾病→方案 = 该章节里出现最多的疾病。

章节归属按标题编号推导。层级只在同一种编号体系内部比较：
一、(1) ＞ （一）(2) ＞ 1.(3)；  4 (1) ＞ 4.4 (2) ＞ 4.4.1 (3)。无编号标题的层级取
解析结果的标题层级减 0.5，落在两级之间。
"""

from __future__ import annotations

import json
import logging
import re
import unicodedata
from dataclasses import dataclass, field
from typing import Any, Iterable, Sequence

from app.services.dict_matcher import DictHit, _context_around, _surface_pattern

logger = logging.getLogger(__name__)

PLAN_CLASS = "TREATMENT_PALN"
DISEASE_HAS_PLAN = "DISEASE_HAS_TREATMENT_PALN"

# 方案的成员：字典类别 → 关系编码。只有模板里声明了该关系编码时才会生成。
MEMBER_RELATIONS: dict[str, str] = {
    "drug": "TREATMENT_PALN_HAS_DRUG",
    "procedure": "TREATMENT_PALN_HAS_OPERATION",
    "treatment": "TREATMENT_PALN_HAS_TREATMENT",
    "exam": "TREATMENT_PALN_HAS_EXAM",
    "lab": "TREATMENT_PALN_HAS_LAB",
}
_PLAN_KEYWORDS = re.compile(r"治疗|策略|管理|康复|预防|随访|护理|方案")
# "治疗"出现在这些标题里不是方案：总标题、指征 / 禁忌、评估、原则、背景……
_PLAN_EXCLUDES = re.compile(
    r"指南|共识|解读|规范|标准|定义|诊断|选择|评估|结果|原则|指征|适应证|禁忌|监测|注意|目标|条件"
    r"|文件|体系|建设|技术要点|识别|影响|意义|概况|现状|背景|机制|病因|病理"
)
_PLAN_NAME_MAX_LEN = 16
# 过于笼统的 2 字总章标题（例如「6 治疗」）只是大章节容器，本身不代表具体方案，避免建出空壳节点
_GENERIC_PLAN_EXACT = frozenset({"治疗", "方案", "管理", "策略", "随访", "康复", "预防", "护理"})
# 随访/复查类章节只关联检查、检验与维持用药，不把文中顺带提到的既往手术/有创治疗误挂为随访成员
_FOLLOWUP_PLAN_RE = re.compile(r"随访|复查|监测")
_FOLLOWUP_DISALLOWED_CATEGORIES = frozenset({"procedure", "treatment"})
_TITLE_RE = re.compile(r"指南|共识|解读|规范|标准")
# 以这些词结尾的标题说的是人群或时机，不是方案。
_PLAN_TAIL_EXCLUDES = re.compile(r"(患者|人群|时机)$")
# 这些小节讲的是不该做什么，里面提到的词不算方案成员（"（二）禁忌证"里的华法林）；
# "适应证和禁忌证"这类混合小节不在此列，交给分句级的否定判断。
_SKIP_SECTION_RE = re.compile(r"禁忌|慎用|排除|不推荐|不宜|注意|副作用|不良反应")
_INDICATION_RE = re.compile(r"适应证|指征")
# 成员第一次出现所在分句里有这些词，是否定 / 禁忌语气，不算"方案包含这个成员"。
_NEGATION_RE = re.compile(
    r"禁用|禁忌|不推荐|不宜|避免|慎用|不应|不主张|反对|禁止|忌用|不能|不可|无效"
    r"|而不是|而非|停用|停药|尚不确定|安全性顾虑|稀释|溶解|替代|无明确证据|缺乏证据|未证实"
)
# 方案章节内检验词条（TREATMENT_PALN_HAS_LAB）极易由子串或背景提及误挂（如"维生素K拮抗剂"→维生素K），
# 必须所在分句明确含检验/监测动作，且词条不紧跟药理后缀（拮抗剂/抑制剂/受体等）才允许确定性建边。
_PLAN_LAB_INTENT_RE = re.compile(r"监测|复查|检测|测定|检查|化验|筛查|评估")
_PLAN_LAB_DRUG_SUFFIX_RE = re.compile(r"(?:拮抗剂|抑制剂|受体|阻滞剂|激动剂|制剂|类药物)")
# 整句级强烈有害 / 国际临床指南 Ⅲ 类推荐（Class III = 有害或无益、禁止推荐）：
# 跨逗号分句生效（如"采用硝苯地平……治疗有潜在的危险（Ⅲ，C）"、"4.Ⅲ类推荐：……可能有害（Ⅲ，B）"）。
_SENTENCE_HARM_RE = re.compile(
    r"(?:Ⅲ\s*类推荐|III\s*类推荐|Class\s*III|[（(]\s*(?:Ⅲ|III)\s*[,，、]\s*[A-C]\s*[）)]"
    r"|可能有害|是有害的|有害|有潜在的?危险|潜在危害|增加死亡风险|加重梗阻)",
    re.IGNORECASE,
)
# 当分句以"包括/如/例如/以及/及/和"承接上一分句列举时，向上回看前一分句的否定/避免语气。
_CONTINUATION_CLAUSE_RE = re.compile(r"^\s*(?:包括|如|例如|以及|及|和|或|[（(]\s*如)")
_SENTENCE_BREAKS = "。；;！!？?\n"
_CLAUSE_BREAKS = "，,；;。：:！!？?\n"

_CN = "一二三四五六七八九十"
_CN_VALUES = {"一": 1, "二": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9, "十": 10}
_CN_NUMERAL = f"[{_CN}]"
_CHAPTER_RE = re.compile(rf"^第{_CN_NUMERAL}+章")
_SECTION_RE = re.compile(rf"^第{_CN_NUMERAL}+节")
_CN_PAREN_RE = re.compile(rf"^[（(]{_CN_NUMERAL}+[）)]")
_ARABIC_PAREN_RE = re.compile(r"^[（(]\d+[）)]")
_CN_ITEM_RE = re.compile(rf"^{_CN_NUMERAL}+[、．.]")
_DECIMAL_RE = re.compile(r"^\d+(?:\.\d+)+(?![\d.])")
_NUMBER_PUNCT_RE = re.compile(r"^\d+[、．]")
_SINGLE_DOT_RE = re.compile(r"^\d+\.(?!\d)")
_PLAIN_NUMBER_RE = re.compile(r"^\d+(?![\d.])(?=\s|$)")
# 编号与标题粘连（"5高血压的治疗"）：数字后直接跟汉字也算编号；量词式的数字不算（"12导联心电图""3级预防"）。
_GLUED_NUMBER_RE = re.compile(r"^\d+(?![\d.])(?=[\u4e00-\u9fff])")
_NUMBER_LIKE_WORDS = ("导联", "小时", "分钟", "岁", "周", "月", "年", "例", "组", "次", "种", "期", "型", "级", "度", "类")
_PART_RE = re.compile(rf"^第{_CN_NUMERAL}+部分[:：\s]*")
_NUMERIC_PREFIX_RE = re.compile(r"^\d+(?:\.\d+)*")
_BODY_TRIM = " \t\r\n:：.．、，,;；·"


def _norm(text: str) -> str:
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", text or "")).lower()


def _compact(text: str) -> str:
    return re.sub(r"[\W_]+", "", unicodedata.normalize("NFKC", text or ""))


def _cn_to_int(numeral: str) -> int:
    if numeral == "十":
        return 10
    if "十" in numeral:                                   # 十一 / 二十一
        tens, _, ones = numeral.partition("十")
        return _CN_VALUES.get(tens, 1) * 10 + _CN_VALUES.get(ones, 0)
    return sum(_CN_VALUES[ch] for ch in numeral)


def _numbering_style(title: str) -> str:
    """编号体系：中文数字（一、/（一）/第一章）记 cn，其余记 num。一级编号只在同一体系内比较先后。"""
    return "cn" if re.match(rf"^[（(]?[{_CN}]|^第", unicodedata.normalize("NFKC", title)) else "num"


def _heading_number(title: str) -> int | None:
    """标题的编号数值（三、→3；4.4→4），用于判断一级编号是否从头再来。"""
    text = unicodedata.normalize("NFKC", title)
    matched = _CN_PAREN_RE.match(text) or _CN_ITEM_RE.match(text)
    if matched:
        return _cn_to_int(re.sub(r"^[（(]|[）)、．.]$", "", matched.group(0)))
    matched = re.match(r"^\d+", text)
    return int(matched.group(0)) if matched else None


_PLAN_WRAPPER_RE = re.compile(r"^关于(.+?)(?:的建议|的推荐|的专家建议)$")


def _clean_body(body: str) -> str:
    cleaned = body.strip(_BODY_TRIM)
    m = _PLAN_WRAPPER_RE.match(cleaned)
    if m and len(m.group(1).strip()) >= 2:
        cleaned = m.group(1).strip(_BODY_TRIM)
    return cleaned


@dataclass(frozen=True)
class Numbering:
    """整篇文档的编号体系：每种编号写法对应的层级。层级只在同一篇文档内比较。"""

    single_rank: float        # 「N.」「N、」「N xxx」「Nxxx」
    cn_item_rank: float       # 「一、」
    max_depth: float = 0.0    # 小数编号的最大层数（4.4.1 → 3）；没有小数编号时为 0
    primary_style: str = "cn"  # 文档主要用哪一种体系编一级标题

    @classmethod
    def for_document(cls, titles: Sequence[str]) -> "Numbering":
        """按整篇文档的标题定层级。

        - 中式编号的文档（"一、"出现两次以上）：一、(1) ＞（一）(2) ＞ 1.(3)；有"第X章 / 第X节"
          时中文数字整体下移，章、节排在上面；
        - 小数编号的文档：4 (1) ＞ 4.4 (2) ＞ 4.4.1 (3)，零星出现的"一、"只是小节，不会关掉上级方案。
        """
        texts = [unicodedata.normalize("NFKC", title) for title in titles]
        cn_items = sum(1 for text in texts if _CN_ITEM_RE.match(text))
        max_depth = max(
            (text.count(".", 0, matched.end()) + 1 for text in texts if (matched := _DECIMAL_RE.match(text))),
            default=0,
        )
        if cn_items >= 2:
            has_chapter = any(_CHAPTER_RE.match(text) for text in texts)
            has_section = any(_SECTION_RE.match(text) for text in texts)
            cn_item_rank = 3.0 if has_chapter else 2.0 if has_section else 1.0
            return cls(single_rank=cn_item_rank + 2.0, cn_item_rank=cn_item_rank, max_depth=max_depth)
        return cls(single_rank=1.0, cn_item_rank=2.0, max_depth=max_depth, primary_style="num")

    @property
    def cn_paren_rank(self) -> float:
        return self.cn_item_rank + 1.0              # （一）

    @property
    def arabic_paren_rank(self) -> float:
        return max(self.max_depth, self.single_rank) + 0.5   # （1）：比最深的编号再低半级

    @property
    def chapter_rank(self) -> float:
        return self.cn_item_rank - 2.0              # 第X章

    @property
    def section_rank(self) -> float:
        return self.cn_item_rank - 1.0              # 第X节


def split_heading(title: str, numbering: Numbering | None = None) -> tuple[float | None, str]:
    """章节标题 → (编号层级, 去掉编号后的名称)；无编号时层级为 None。"""
    numbering = numbering or Numbering(single_rank=3.0, cn_item_rank=1.0)
    text = unicodedata.normalize("NFKC", str(title or "")).strip()
    part = _PART_RE.match(text)
    if part:                                             # "第一部分：溶栓治疗"是分隔标题，按无编号处理
        return None, _clean_body(text[part.end():])
    styles = (
        (_CHAPTER_RE, numbering.chapter_rank), (_SECTION_RE, numbering.section_rank),
        (_CN_PAREN_RE, numbering.cn_paren_rank), (_ARABIC_PAREN_RE, numbering.arabic_paren_rank),
        (_CN_ITEM_RE, numbering.cn_item_rank), (_DECIMAL_RE, None), (_NUMBER_PUNCT_RE, numbering.single_rank),
        (_SINGLE_DOT_RE, numbering.single_rank), (_PLAIN_NUMBER_RE, numbering.single_rank),
    )
    for pattern, rank in styles:
        matched = pattern.match(text)
        if not matched:
            continue
        if rank is None:                                  # 4.4 → 2；4.4.1 → 3
            rank = float(text.count(".", 0, matched.end()) + 1)
        return rank, _clean_body(text[matched.end():])
    glued = _GLUED_NUMBER_RE.match(text)
    if glued and not text[glued.end():].startswith(_NUMBER_LIKE_WORDS):
        return numbering.single_rank, _clean_body(text[glued.end():])
    return None, text


def _is_plan_name(name: str, rank: float | None) -> bool:
    compact = _norm(name)
    return (
        rank is not None and rank > 0
        and 2 <= len(compact) <= _PLAN_NAME_MAX_LEN
        and compact not in _GENERIC_PLAN_EXACT
        and bool(_PLAN_KEYWORDS.search(compact))
        and not _PLAN_EXCLUDES.search(compact) and not _PLAN_TAIL_EXCLUDES.search(compact)
    )


class _HeadingLevels:
    """按文档顺序在解析结果的标题块里查找无编号标题的层级。"""

    def __init__(self, heading_levels: Sequence[tuple[str, int]] = ()):
        self._levels = [(_norm(text), int(level or 0)) for text, level in heading_levels or ()]
        self._cursor = 0

    def lookup(self, name: str) -> int:
        key = _norm(name)
        for index in range(self._cursor, len(self._levels)):
            text, level = self._levels[index]
            # 解析出的标题块常与正文首行粘连（"1.3我国人群…危险因素高血压危险因"），按前缀匹配。
            if text.startswith(key) or (len(text) >= 4 and key.startswith(text)):
                self._cursor = index + 1
                return level
        return 0


@dataclass
class PlanSection:
    """一个由章节标题确定的治疗方案，以及它覆盖的切片。"""

    name: str                 # 去掉编号后的方案名
    title: str                # 原始章节标题
    rank: float
    first_chunk: int
    chunks: list[int] = field(default_factory=list)     # 归属该方案的切片序号（升序）
    opened_at: int = 0        # 它是第几个标题事件（用于判断一级编号重排时是否保留）
    prefix: str = ""          # 小数编号（"5.2.3"），用于判断下级标题是否在该方案之下

    @property
    def key(self) -> str:
        return _norm(self.name)


def _is_under(plan: PlanSection, rank: float, prefix: str, last_top_order: int) -> bool:
    """标题是否在某个方案之下。

    都有小数编号时看前缀（"5.2.3.x" 才在 5.2.3 之下）；标题有编号而方案没有时，无编号的
    上级方案只管它自己那一章（在上一个一级标题之后才打开的才算，一级标题自己的方案也算）；
    其余只比层级。prefix 只在小数编号的文档里才传，中式编号的文档一律按层级比。
    """
    if prefix and plan.prefix:
        return prefix.startswith(plan.prefix + ".")
    if prefix:
        return plan.opened_at >= last_top_order
    return rank > plan.rank


def extract_plan_sections(
    chunks: Sequence[dict[str, Any]],
    heading_levels: Sequence[tuple[str, int]] = (),
    doc_title: str = "",
) -> list[PlanSection]:
    """从切片的章节标题序列推导治疗方案，并给出每个切片归属的方案（PlanSection.chunks）。

    规则：
    - 第一个标题若是文档标题（去掉标点后与文档标题互为前缀，或含"指南 / 共识 / 解读"），不参与方案；
    - 名称含"治疗 / 策略 / 管理 / 康复 / 预防 / 随访 / 护理 / 方案"、且不含排除词的章节是方案；
    - 非方案的章节归上级方案（禁忌、慎用这类小节除外）；同级的方案互相替换；
    - 主要编号体系的一级编号从头再来（"四、"之后又出现"一、"）视为新章节：之前打开的方案全部关闭，
      只保留上一个一级标题之后才打开的无编号上级方案（如"再灌注治疗"）。
    """
    events: list[tuple[str, int]] = []                    # (标题, 该标题下第一个切片的序号)
    previous = None
    for index, chunk in enumerate(chunks):
        title = str(chunk.get("section_title") or "").strip()
        if title and title != previous:
            events.append((title, index))
            previous = title
    if not events:
        return []

    numbering = Numbering.for_document([title for title, _ in events])
    levels = _HeadingLevels(heading_levels)
    title_key = _compact(doc_title)
    parsed: list[list[Any]] = []
    for order, (title, first_chunk) in enumerate(events):
        rank, name = split_heading(title, numbering)
        is_title = order == 0 and rank is None and bool(
            (len(title_key) >= 4 and (_compact(title).startswith(title_key) or title_key.startswith(_compact(title))))
            or _TITLE_RE.search(title)
        )
        if is_title:
            rank = 0.0
        elif rank is None:
            rank = max(0.5, levels.lookup(name) - 0.5)
        parsed.append([title, first_chunk, rank, name, is_title])

    top_rank = min((item[2] for item in parsed if item[2] >= 1), default=None)
    plans: list[PlanSection] = []
    stack: list[PlanSection] = []
    owner: dict[int, PlanSection] = {}
    last_top: dict[tuple[float, str], int] = {}           # (层级, 编号体系) → 上一次的编号值
    last_top_order = -1                                  # 主要编号体系上最近一个一级标题的位置
    for order, (title, first_chunk, rank, name, is_title) in enumerate(parsed):
        end = parsed[order + 1][1] if order + 1 < len(parsed) else len(chunks)
        style = _numbering_style(title)
        if top_rank is not None and rank == top_rank and not is_title and style == numbering.primary_style:
            number = _heading_number(title)
            if number is not None and number <= last_top.get((rank, style), 0):
                # 一级编号从头再来：只保留上一个一级标题之后才打开的上级方案。
                stack = [plan for plan in stack if plan.opened_at > last_top_order and plan.rank < top_rank]
            if number is not None:
                last_top[(rank, style)] = number
            last_top_order = order
        matched_prefix = (
            _NUMERIC_PREFIX_RE.match(unicodedata.normalize("NFKC", title))
            if numbering.primary_style == "num" else None
        )
        prefix = matched_prefix.group(0) if matched_prefix else ""
        while stack and stack[-1].rank >= rank:
            stack.pop()
        if _is_plan_name(name, rank):
            plan = PlanSection(
                name=name, title=title, rank=rank, first_chunk=first_chunk, opened_at=order, prefix=prefix,
            )
            plans.append(plan)
            stack.append(plan)
            current = plan
        elif _SKIP_SECTION_RE.search(name) and not _INDICATION_RE.search(name):
            current = None                                 # 禁忌 / 慎用小节里提到的词不是方案成员
        else:
            # 小数编号的文档里，下级标题要以方案的编号为前缀才算在它之下：
            # "5.2.4.1 …"不在"5.2.3 高血压的器械治疗"之下，哪怕它是前面最近的方案。
            current = next(
                (plan for plan in reversed(stack) if _is_under(plan, rank, prefix, last_top_order)), None,
            )
        for index in range(first_chunk, end):
            if current is not None:
                owner[index] = current
    for plan in plans:
        plan.chunks = [index for index, belongs in owner.items() if belongs is plan]
    return plans


def _negated_clause(content: str, key: str) -> bool:
    """词条第一次出现所在分句/整句是否属于否定、禁忌或指南 Ⅲ 类有害推荐。

    - 分句级：只看当前分句（"对阿司匹林不能耐受者，可改用氯吡格雷"里氯吡格雷不受影响）；
    - 承接列举：若当前分句以"包括/如/例如/以及"承接前文，回看前一分句的否定词；
    - 整句级：含指南 Ⅲ 类推荐（Class III /（Ⅲ，A/B/C））或"可能有害/有潜在危险"时整句判为禁忌。
    """
    matched = re.search(_surface_pattern(key), content, flags=re.IGNORECASE) if key else None
    if not matched:
        return False
    # 1) 整句级强烈有害 / Ⅲ类推荐检查
    sent_start = max((content.rfind(mark, 0, matched.start()) for mark in _SENTENCE_BREAKS), default=-1) + 1
    sent_ends = [found for mark in _SENTENCE_BREAKS if (found := content.find(mark, matched.end())) >= 0]
    sentence = content[sent_start : min(sent_ends) if sent_ends else len(content)]
    if _SENTENCE_HARM_RE.search(sentence):
        return True
    # 2) 当前分句否定检查
    start = max(content.rfind(mark, 0, matched.start()) for mark in _CLAUSE_BREAKS) + 1
    ends = [found for mark in _CLAUSE_BREAKS if (found := content.find(mark, matched.end())) >= 0]
    clause = content[start : min(ends) if ends else len(content)]
    if _NEGATION_RE.search(clause):
        return True
    # 3) 列举承接分句（如"应避免使用扩张剂，包括硝酸盐类药物"）回看同一句内的前一分句
    if start > sent_start and _CONTINUATION_CLAUSE_RE.match(clause):
        prev_slice = content[sent_start:start]
        prev_start = max((prev_slice.rfind(mark, 0, max(0, len(prev_slice) - 1)) for mark in _CLAUSE_BREAKS), default=-1) + 1
        if _NEGATION_RE.search(prev_slice[prev_start:]):
            return True
    return False


def _any_harm_in_scope(
    chunks: Sequence[dict[str, Any]], indexes: Iterable[int], surfaces: Iterable[str],
) -> bool:
    """检查词条在方案覆盖的全部切片中，是否存在任意一句属于强烈有害 / Ⅲ 类禁忌推荐。

    仅查首句会漏掉"前文中性提及、后文明确写『可能有害（Ⅲ，B）』"的情况（如梗阻性 HCM 的 ACEI/ARB）。
    """
    for index in sorted(set(indexes)):
        if not 0 <= index < len(chunks):
            continue
        content = unicodedata.normalize("NFKC", str(chunks[index].get("content") or ""))
        for key in surfaces:
            if not key:
                continue
            for matched in re.finditer(_surface_pattern(key), content, flags=re.IGNORECASE):
                sent_start = max((content.rfind(mark, 0, matched.start()) for mark in _SENTENCE_BREAKS), default=-1) + 1
                sent_ends = [found for mark in _SENTENCE_BREAKS if (found := content.find(mark, matched.end())) >= 0]
                sentence = content[sent_start : min(sent_ends) if sent_ends else len(content)]
                if _SENTENCE_HARM_RE.search(sentence):
                    return True
    return False


def _first_mention(
    chunks: Sequence[dict[str, Any]], indexes: Iterable[int], surfaces: Iterable[str],
) -> tuple[str, bool]:
    """这些切片里词条第一次出现的位置：(所在句子, 该分句是否定语气)。都没出现时返回 ("", False)。"""
    for index in sorted(set(indexes)):
        if not 0 <= index < len(chunks):
            continue
        content = unicodedata.normalize("NFKC", str(chunks[index].get("content") or ""))
        for key in surfaces:
            if key and re.search(_surface_pattern(key), content, flags=re.IGNORECASE):
                return _context_around(content, key)[:200], _negated_clause(content, key)
    return "", False


def build_plan_relations(
    plans: Sequence[PlanSection],
    hits: Sequence[DictHit],
    nodes: Sequence[dict[str, Any]],
    relation_templates: Sequence[dict[str, Any]],
    chunks: Sequence[dict[str, Any]],
    *,
    contraindicated_targets: set[str] | None = None,
    focus_roots: set[str] | None = None,
) -> list[dict[str, Any]]:
    """按章节归属生成"方案→成员"与"疾病→方案"关系（确定性，不经 LLM 验证）。

    - 成员：方案覆盖的切片里出现的药品 / 手术 / 治疗 / 检查 / 检验字典词，且该节点已在图里；
      成员第一次出现所在分句是否定语气时不连（"不推荐……合并磺达肝癸钠"）；
    - 疾病→方案：方案覆盖的切片里出现切片数最多的疾病（并列时取全文出现更多的），
      该切片里没有疾病时退到全文最主要的疾病。疾病只从已在图里的节点里选——
      选一个没进图的疾病，方案就没有入边，落库时整个方案会被判成未挂接。
    关系类型只在模板声明了对应编码时生成；方案节点不在图里时整个方案跳过。
    """
    codes = {
        str(template.get("relationCode") or template.get("code") or "").strip()
        for template in relation_templates or ()
    }
    if not codes:
        return []
    node_names: dict[str, str] = {}
    for node in nodes or ():
        name = str(node.get("name") or "").strip()
        if name:
            node_names.setdefault(_norm(name), name)
    plan_keys = {plan.key for plan in plans}
    relations: list[dict[str, Any]] = []
    for plan in plans:
        plan_name = node_names.get(plan.key)
        if not plan_name:                                 # 方案节点没进图（被质量门 / 合并去掉）
            continue
        scope = set(plan.chunks)
        is_followup_plan = bool(_FOLLOWUP_PLAN_RE.search(plan.name))
        diseases: list[tuple[int, int, DictHit]] = []     # (方案内切片数, 全文切片数, 词条)
        for term in hits or ():
            inside = [index for index in term.chunk_indexes if index in scope]
            if not inside or term.key in plan_keys:       # 方案名（含与字典词同名的方案）不做成员
                continue
            if term.category == "disease":
                if term.key in node_names:
                    diseases.append((len(inside), term.mentions, term))
                continue
            if is_followup_plan and term.category in _FOLLOWUP_DISALLOWED_CATEGORIES:
                continue
            code = MEMBER_RELATIONS.get(term.category)
            target = node_names.get(term.key)
            if not code or code not in codes or not target or target == plan_name:
                continue
            if contraindicated_targets and term.key in contraindicated_targets:
                continue
            if _any_harm_in_scope(chunks, inside, term.surfaces):
                continue
            evidence, negated = _first_mention(chunks, inside, term.surfaces)
            if not evidence or negated:
                continue
            if term.category == "lab":
                # 排除药理名称中的子串（如"维生素K拮抗剂"），且要求当前分句具备检验/监测意图
                ev_norm = unicodedata.normalize("NFKC", evidence)
                lab_ok = False
                for key in term.surfaces:
                    if not key:
                        continue
                    m_lab = re.search(_surface_pattern(key), ev_norm, flags=re.IGNORECASE)
                    if not m_lab:
                        continue
                    tail = ev_norm[m_lab.end() : m_lab.end() + 8]
                    if _PLAN_LAB_DRUG_SUFFIX_RE.match(tail):
                        continue
                    c_start = max((ev_norm.rfind(mark, 0, m_lab.start()) for mark in _CLAUSE_BREAKS), default=-1) + 1
                    c_ends = [found for mark in _CLAUSE_BREAKS if (found := ev_norm.find(mark, m_lab.end())) >= 0]
                    lab_clause = ev_norm[c_start : min(c_ends) if c_ends else len(ev_norm)]
                    if _PLAN_LAB_INTENT_RE.search(lab_clause):
                        lab_ok = True
                        break
                if not lab_ok:
                    continue
            relations.append({
                "start": plan_name, "type": code, "end": target, "evidence": evidence,
                "properties": {}, "confidence": 0.6, "structural": "plan_chapter",
            })
        if DISEASE_HAS_PLAN not in codes:
            continue
        # 聚焦病种模式下，优先锚定到目标聚焦病种根（如「肥厚型心肌病」），
        # 避免正文多用英文缩写（如 HCM）导致方案被高频泛称/合并症（心肌肥厚/心房颤动）抢走。
        focus_target = ""
        if focus_roots:
            for r_name in sorted(focus_roots, key=len, reverse=True):
                matched_root = node_names.get(_norm(r_name))
                if matched_root and matched_root != plan_name:
                    focus_target = matched_root
                    break
        if focus_target and plan.first_chunk < len(chunks):
            content = unicodedata.normalize("NFKC", str(chunks[plan.first_chunk].get("content") or ""))
            evidence = _context_around(content, "")[:200]
            if evidence:
                relations.append({
                    "start": focus_target, "type": DISEASE_HAS_PLAN, "end": plan_name, "evidence": evidence,
                    "properties": {}, "confidence": 0.75, "structural": "plan_chapter",
                })
                continue
        disease, evidence = None, ""
        if diseases:
            # 主疾病：方案内出现切片数最多者；并列时取全文出现更多的（合并症只是顺带提到）。
            disease = max(diseases, key=lambda item: (item[0], item[1], -len(item[2].name)))[2]
            evidence = _first_mention(chunks, [i for i in disease.chunk_indexes if i in scope], disease.surfaces)[0]
        elif plan.first_chunk < len(chunks):
            # 章节里没有已入图的疾病：退到全文最主要的疾病，引句用方案首句。
            topic_hits = [h for h in hits or () if h.category == "disease" and h.key in node_names]
            disease = max(topic_hits, key=lambda h: h.mentions, default=None)
            if disease:
                content = unicodedata.normalize("NFKC", str(chunks[plan.first_chunk].get("content") or ""))
                evidence = _context_around(content, "")[:200]
        target = node_names.get(disease.key) if disease else None
        if disease and target and target != plan_name and evidence:
            relations.append({
                "start": target, "type": DISEASE_HAS_PLAN, "end": plan_name, "evidence": evidence,
                "properties": {}, "confidence": 0.6, "structural": "plan_chapter",
            })
    return relations


class GraphPlanMixin:
    """KnowledgeCenterService 的治疗方案能力（章节层级、清理与挂接）。"""

    def _document_headings(self, doc_id: str) -> tuple[str, list[tuple[str, int]]]:
        """(文档标题, 解析结果里的标题块 [(文本, 层级)])；没有解析产物时返回空列表。"""
        with self.db.connect() as conn:
            row = conn.execute("SELECT title, parsed_path, parse_quality_json FROM documents WHERE id = ?", (doc_id,)).fetchone()
        if not row:
            return "", []
        quality = self.db.json_loads(row["parse_quality_json"] or "{}", {})
        if quality.get("extraction_scope"):
            # Partial documents derive chapters exclusively from eligible chunks.
            return str(row["title"] or ""), []
        headings: list[tuple[str, int]] = []
        try:
            with open(row["parsed_path"], encoding="utf-8") as handle:
                blocks = json.load(handle).get("blocks") or ()
            headings = [
                (str(block.get("text") or ""), int(block.get("level") or 0))
                for block in blocks if block.get("type") == "heading"
            ]
        except (OSError, ValueError, TypeError, AttributeError, KeyError):
            headings = []                               # 解析产物缺失或结构不对：当作没有层级信息
        return str(row["title"] or ""), headings

    def _plan_sections(self, doc_id: str, chunks: list[dict[str, Any]]) -> list[PlanSection]:
        title, heading_levels = self._document_headings(doc_id)
        return extract_plan_sections(chunks, heading_levels=heading_levels, doc_title=title)

    def _apply_plan_structure(
        self,
        merged: dict[str, Any],
        chunks: list[dict[str, Any]],
        plans: list[PlanSection],
        hits: list[DictHit],
        relation_templates: list[dict[str, Any]],
        *,
        focus_roots: set[str] | None = None,
    ) -> dict[str, int]:
        """LLM 抽取结果合并后的清理与挂接（字典先行策略下方案只来自章节）。

        - LLM 自己造的方案节点丢弃（"PTCA"这类其实是手术）；
        - 与方案同名的其它类节点丢弃（LLM 把"溶栓治疗"当成了治疗项目），方案优先；
          端点因此失效、且关系类型对方案不成立的关系一并丢弃；
        - 追加按章节确定的"方案→成员""疾病→方案"关系，已有的不重复。
        """
        plan_keys = {plan.key for plan in plans}
        kept_nodes: list[dict[str, Any]] = []
        dropped_nodes = 0
        for node in merged.get("nodes") or ():
            label = str(node.get("label") or "")
            key = _norm(str(node.get("name") or ""))
            if (label == PLAN_CLASS) != (key in plan_keys):  # 方案类 ⇔ 方案名
                dropped_nodes += 1
                continue
            kept_nodes.append(node)
        labels = {_norm(str(node.get("name") or "")): str(node.get("label") or "") for node in kept_nodes}
        pairs: dict[str, set[tuple[str, str]]] = {}
        for template in relation_templates or ():
            pairs.setdefault(str(template.get("relationCode") or template.get("code") or "").strip(), set()).add((
                str(template.get("sourceClassCode") or ""), str(template.get("targetClassCode") or ""),
            ))

        def usable(relation: dict[str, Any]) -> bool:
            start, end = _norm(str(relation.get("start") or "")), _norm(str(relation.get("end") or ""))
            if start not in labels or end not in labels:   # 端点已被丢弃
                return False
            rel_type = str(relation.get("type") or "")
            allowed = pairs.get(rel_type)
            if allowed and (start in plan_keys or end in plan_keys):
                if (labels[start], labels[end]) not in allowed:
                    return False
            # 正向方案成员边的 usage_note 或引句若明确写"可能有害/禁用/Ⅲ类推荐"，绝不放行
            if rel_type in MEMBER_RELATIONS.values():
                rprops = relation.get("properties") or {}
                note = str(rprops.get("usage_note") or rprops.get("notes") or "")
                ev = str(relation.get("evidence") or "")
                if (note and (_SENTENCE_HARM_RE.search(note) or _NEGATION_RE.search(note))) or (
                    ev and _SENTENCE_HARM_RE.search(ev)
                ):
                    return False
            return True

        kept_relations = [r for r in merged.get("relationships") or () if usable(r)]
        dropped_relations = len(merged.get("relationships") or ()) - len(kept_relations)
        # 已在同文档中被明确判为纯禁忌（且无正向适应证）的药品，禁止方案规则反向强行挂为正向用药
        indicated_drugs = {
            _norm(str(r.get("end") or ""))
            for r in kept_relations
            if str(r.get("type") or "") == "DISEASE_HAS_INDICATED_DRUG"
        }
        pure_contraindicated = {
            _norm(str(r.get("end") or ""))
            for r in kept_relations
            if str(r.get("type") or "").startswith("DISEASE_HAS_CONTRAINDICATED_")
        } - indicated_drugs
        existing = {(_norm(str(r.get("start") or "")), str(r.get("type") or ""), _norm(str(r.get("end") or ""))) for r in kept_relations}
        added = 0
        for relation in build_plan_relations(
            plans, hits, kept_nodes, relation_templates, chunks,
            contraindicated_targets=pure_contraindicated,
            focus_roots=focus_roots,
        ):
            signature = (_norm(relation["start"]), relation["type"], _norm(relation["end"]))
            if signature not in existing:
                kept_relations.append(relation)
                existing.add(signature)
                added += 1
        merged["nodes"], merged["relationships"] = kept_nodes, kept_relations
        stats = {"dropped_nodes": dropped_nodes, "dropped_relations": dropped_relations, "added_relations": added}
        if dropped_nodes or dropped_relations or added:
            logger.info(
                "graph plan structure: plans=%d dropped_nodes=%d dropped_relations=%d added_relations=%d",
                len(plans), dropped_nodes, dropped_relations, added,
            )
        return stats
