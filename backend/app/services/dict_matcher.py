"""Dictionary AC matching — entity linking for extraction nodes.

Builds a process-wide Aho-Corasick automaton over the local dictionary
mirror (nlp_lexicon_terms + synonyms) and links extracted graph nodes to
standard dictionary terms. Zero LLM cost: one automaton pass per document
(~90ms/300k chars at 100k terms, measured).

Results flow into kg_nodes (dict_code / dict_term_code columns and
properties), so business sync no longer needs Oracle lookups for identity
resolution — matched nodes carry their standard codes end to end.
"""


import bisect
import json
import logging
import re
import threading
import time
import unicodedata
from dataclasses import dataclass, field
from typing import Any

from app.services import dict_bindings, dict_local_synonyms, exam_basis_dict

# 查询键里视为噪声的字符：空白、连字符、下划线、间隔号、引号。
# 字典词条写 "D-二聚体"，临床写 "D二聚体"；"β 受体阻滞剂" 也多带空格。
_NOISE_RE = re.compile(r"[\s\-_·'\"“”‘’]")
# 医学异体字 / PUA 造字 / PDF 拆字折叠：指南常写"地尔硫䓬"或被 PDF 拆成"地尔硫草卓"，
# 药品库里既有"地尔硫卓"也有 PUA "\ue108"。
_VARIANT_CHAR_FOLDS: dict[str, str] = {"䓬": "卓", "\ue108": "卓"}
_VARIANT_CHAR_TRANS = str.maketrans(_VARIANT_CHAR_FOLDS)
_VARIANT_CHAR_CLASSES: dict[str, str] = {"卓": "(?:草卓|[卓䓬\ue108])"}
# 匹配器逻辑版本：变更词干派生/过滤/消歧策略时递增，使抽取缓存自动失效。
_MATCHER_LOGIC_VERSION = 5

# ICD-10 第 18 章（R00-R99）绝大多数为症状、体征与临床异常所见，
# 仅急危重症并发症白名单（R57 休克、R58 出血、R96 猝死）保留为疾病/并发症；
# 其余 R 码词条若与 symptom 字典同位置命中，则让位给 symptom，避免纯症状落入 Complication。
_ICD10_R_CODE_RE = re.compile(r"^R\d{2}", re.IGNORECASE)
_ICD10_R_CRITICAL_COMPLICATION_PREFIXES: tuple[str, ...] = ("R57", "R58", "R96")


def is_icd10_r_symptom_code(code: str) -> bool:
    """判断编码是否属于应归症状的 ICD-10 R 码（排除休克/出血/猝死等急危重症白名单）。"""
    c = str(code or "").strip().upper()
    if not _ICD10_R_CODE_RE.match(c):
        return False
    return not any(c.startswith(p) for p in _ICD10_R_CRITICAL_COMPLICATION_PREFIXES)


# 西药中文名化学取代基/衍生前缀：紧贴在短药名前出现时代表完全不同的另一种药
# （如"苯肾上腺素/去甲肾上腺素/异丙肾上腺素"≠"肾上腺素"、"去甲万古霉素"≠"万古霉素"、"羟氯喹"≠"氯喹"），
# 全文扫描不得截断后缀短药名造成错挂。
_DRUG_CHEM_PREFIX_2: tuple[str, ...] = (
    "去甲", "去氧", "异丙", "左旋", "右旋", "二氢", "环丙", "氯苯", "甲泼", "氨氯", "羟乙", "消旋",
)
_DRUG_CHEM_PREFIX_1: frozenset[str] = frozenset("苯羟氯氟溴碘氨硝亚")

# 短中文药名紧贴特定前后字时构成完全不同的固定医学词（如"洋地黄"≠"地黄"、
# "尿激酶原"≠"尿激酶"、"总胆固醇/高胆固醇"≠"胆固醇"、"抗凝血酶"≠"凝血酶"），
# 全文扫描必须做前后缀边界守卫。
_DRUG_BOUNDARY_PREFIX_DENY: dict[str, tuple[str, ...]] = {
    "地黄": ("洋", "生", "熟", "干", "鲜"),
    "胆固醇": ("总", "高", "低", "血", "血清", "游离", "脂蛋白"),
    "凝血酶": ("抗", "促", "类"),
    "肝素": ("类",),
    "肌酸": ("磷", "磷酸"),
}
_DRUG_BOUNDARY_SUFFIX_DENY: dict[str, tuple[str, ...]] = {
    "尿激酶": ("原",),
    "凝血酶": ("原", "时间", "受体"),
    "纤溶酶": ("原",),
    "胆固醇": ("酯", "血症", "水平", "升高", "降低"),
    "肾上腺素": ("能", "受体"),
    "乙酰胆碱": ("酯", "受体"),
    "地黄": ("类", "毒", "中"),
    "酒精": ("性", "肝", "中毒", "依赖", "戒断", "消融", "注射"),
    "乙醇": ("消融", "注射", "中毒", "依赖"),
}

# 按字典类别拦截明显非推荐药物辅料/溶剂/常规生化物质与明显错类词（值均为 _norm 后形式）
_SCAN_CATEGORY_STOPWORDS: dict[str, frozenset[str]] = {
    "disease": frozenset({"发病", "其他"}),
    "drug": frozenset({
        "注射用水", "灭菌注射用水", "纯化水",
        "无水酒精", "无水乙醇", "酒精", "乙醇", "医用酒精",
        "胆固醇", "凝血酶", "甘油三酯", "低密度脂蛋白", "高密度脂蛋白",
        "脱氧核糖核酸", "核糖核酸", "硬脂酸镁", "羧甲基纤维素钠",
    }),
    "symptom": frozenset({
        "高龄", "老龄", "低体重", "超重",
        "机械通气", "有创机械通气", "无创机械通气", "无创通气", "气管插管",
        "血液透析", "腹膜透析", "心肺复苏", "电除颤",
    }),
    "lab": frozenset({
        "新鲜冰冻血浆", "冰冻血浆", "冷沉淀", "浓缩红细胞", "悬浮红细胞", "血小板悬液",
        "维生素k", "维生素k1", "脱氧核糖核酸", "核糖核酸",
    }),
    "lab_subitem": frozenset({
        "其他",
        "新鲜冰冻血浆", "冰冻血浆", "冷沉淀", "浓缩红细胞", "悬浮红细胞", "血小板悬液",
        "脱氧核糖核酸", "核糖核酸",
    }),
}

# ICD-9-CM-3 第 16 章中非手术评估/检查/核素显像/康复理疗/量表测验编码段：
# 87/88 诊断性放射学与超声/MRI/造影，89 心电图/检查评估，90/91 显微镜检验，
# 92.0-92.1 诊断性核素显像，93 理疗康复训练，94 精神量表评估，95 眼耳检查。
# 剔除后不再把"心电图""超声心动图""心肌核素显像""训练""康复"误抽为手术（Operation）。
_NON_SURGICAL_ICD9_EXAM_RE = re.compile(r"^(?:87|88|89|90|91|93|94|95)\.|^92\.[01]")
_STANDARD_EXAM_CODE_RE = re.compile(r"^E\d", re.IGNORECASE)
_LEGACY_VJC_EXAM_CODE_RE = re.compile(r"^VJC", re.IGNORECASE)
_STANDARD_LAB_CODE_RE = re.compile(r"^L\d", re.IGNORECASE)
_LEGACY_JC_LAB_CODE_RE = re.compile(r"^JC\d", re.IGNORECASE)
_STANDARD_LAB_SUBITEM_CODE_RE = re.compile(r"^S\d", re.IGNORECASE)
_PURE_NUMERIC_CODE_RE = re.compile(r"^\d+$")
_ICD10_CODE_PREFIX_RE = re.compile(r"^[A-Z]\d{2}")
_ICD10_DAGGER_COMBO_RE = re.compile(r"^[A-Z]\d{2}.*\+[A-Z]\d{2}")
_ICDO_MORPHOLOGY_RE = re.compile(r"M\d{4,5}/", re.IGNORECASE)
_TIERED_CODE_CATEGORIES = frozenset({"disease", "exam", "lab", "lab_subitem"})

# 药品通用名词干派生（覆盖盐基前缀 + 剂型后缀 + 末尾盐离子，如"盐酸普萘洛尔片"→"普萘洛尔"、
# "富马酸比索洛尔片"→"比索洛尔"、"硫酸氢氯吡格雷片"→"氯吡格雷"、"华法林钠片"→"华法林"）。
_DRUG_COMPOUND_RE = re.compile(r"(?:复方|[/+＋、与和])")
_DRUG_TRAILING_PAREN_RE = re.compile(r"[（(][^（）()]{1,16}[）)]$")
_DRUG_SALT_PREFIX_RE = re.compile(
    r"^(?:注射用|口服|外用|滴眼用)?"
    r"(?:硫酸氢|重酒石酸|酒石酸氢|酒石酸|富马酸氢|富马酸|琥珀酸|马来酸氢|马来酸|"
    r"对甲苯磺酸|甲苯磺酸|苯磺酸|甲磺酸|乙磺酸|樟脑磺酸|羟苯磺酸|"
    r"磷酸二氢|磷酸氢|磷酸|门冬氨酸|葡萄糖酸|枸橼酸|柠檬酸|乳糖酸|"
    r"硝酸|硫酸|盐酸|氢溴酸|氢氯酸|醋酸|乙酸|草酸|苯甲酸|水杨酸|泛酸|烟酸|谷氨酸|精氨酸|赖氨酸)?"
)
_DRUG_DOSAGE_SUFFIX_RE = re.compile(
    r"(?:缓释片|控释片|肠溶片|分散片|咀嚼片|口腔崩解片|口崩片|泡腾片|含片|薄膜衣片|糖衣片|双层片|舌下片|阴道片|"
    r"缓释胶囊|肠溶胶囊|控释胶囊|软胶囊|硬胶囊|肠溶软胶囊|微丸胶囊|"
    r"干混悬剂|混悬液|混悬剂|口服溶液|口服液|注射用浓溶液|注射液|冻干粉针|粉针剂|粉针|"
    r"气雾剂|喷雾剂|吸入剂|粉吸入剂|滴眼液|滴耳液|滴鼻液|眼用凝胶|眼膏|软膏|乳膏|凝胶|透皮贴剂|贴剂|"
    r"颗粒剂|颗粒|散剂|滴丸|丸剂|糖浆剂|糖浆|栓剂|栓|洗剂|搽剂|溶液剂|片|胶囊|针)$"
)
_DRUG_SALT_SUFFIX_RE = re.compile(r"(?<![化酸氧氢硫磷氮氨硅氯溴碘氟])(?:钠|钾|钙|镁|锌|酯)$")
_DRUG_INJECTION_OR_TOPICAL_RE = re.compile(
    r"注射|粉针|滴眼|滴耳|滴鼻|软膏|乳膏|凝胶|栓|贴|气雾|喷雾|洗剂|搽剂|吸入"
)
_DRUG_MODIFIED_RELEASE_RE = re.compile(r"(?:缓释|控释|肠溶|分散|咀嚼|崩解|泡腾|双层|舌下)")
_DRUG_VALID_STEM_RE = re.compile(r"^[\u4e00-\u9fffA-Za-z0-9\-]+$")
_DRUG_BAD_STEM_END_RE = re.compile(r"[用型类]$")

# LabBasis 抽取时常把方向/状态词粘在指标名末尾（如"血清肌钙蛋白增高"、"肌钙蛋白升高"），
# 匹配检验字典时剥离这些方向后缀，避免误判为无码或污染同义词表。
_LAB_DIRECTION_SUFFIX_RE = re.compile(
    r"(?:水平)?(?:显著|明显|持续|进行性|轻度|中度|重度)?(?:增高|升高|上升|偏高|降低|下降|减低|偏低|阳性|阴性|异常)$"
)


def _norm(surface: str) -> str:
    """归一化查询键：NFKC 折叠 + 医学异体字归一 + 去噪声字符 + 小写。

    PDF 解析残留的空格（"急性 ST 段抬高型心肌梗死"）曾让全称精确匹配
    全部落空；连字符/全角/大小写差异（D-二聚体 vs D二聚体、STEMI vs
    stemi）以及异体字（地尔硫䓬 vs 地尔硫卓）同样会让同一个概念对不上。
    索引与查询两侧统一走这里，对干净名称是恒等变换。
    """
    s = unicodedata.normalize("NFKC", surface or "").translate(_VARIANT_CHAR_TRANS)
    s = s.replace("地尔硫草卓", "地尔硫卓")
    return _NOISE_RE.sub("", s).lower()


def _extract_drug_generic_stem(term: str) -> str:
    """从制剂全称剥离盐基与剂型，提取至少 3 字符的通用名词干（复方跳过）。"""
    cleaned = unicodedata.normalize("NFKC", term or "").translate(_VARIANT_CHAR_TRANS).strip()
    if not cleaned or _DRUG_COMPOUND_RE.search(cleaned):
        return ""
    base = _DRUG_TRAILING_PAREN_RE.sub("", cleaned).strip()
    no_dosage = _DRUG_DOSAGE_SUFFIX_RE.sub("", base).strip()
    stem = _DRUG_SALT_PREFIX_RE.sub("", no_dosage).strip()
    if len(stem) >= 4:
        ion_stripped = _DRUG_SALT_SUFFIX_RE.sub("", stem)
        if len(ion_stripped) >= 3 and re.fullmatch(r"[\u4e00-\u9fff]+", ion_stripped):
            stem = ion_stripped
    if not stem or stem == cleaned or len(stem) < 3:
        return ""
    if _DRUG_BAD_STEM_END_RE.search(stem) or not _DRUG_VALID_STEM_RE.match(stem):
        return ""
    return stem


def _drug_stem_rank(term: str, code: str) -> tuple[int, int, str]:
    """为同一药品通用名词干选出唯一最具代表性的标准词条（避免多码冲突）。

    优先级：纯原料/通用名（无剂型）> 普通口服片 > 普通胶囊 > 缓释/肠溶/控释口服 >
    其他口服剂型 > 注射/外用剂型；同档取更短名称，再按编码稳定排序。
    """
    t = unicodedata.normalize("NFKC", term or "")
    if _DRUG_INJECTION_OR_TOPICAL_RE.search(t):
        form_rank = 5
    elif _DRUG_MODIFIED_RELEASE_RE.search(t):
        form_rank = 3
    elif t.endswith("片"):
        form_rank = 1
    elif t.endswith("胶囊"):
        form_rank = 2
    elif not _DRUG_DOSAGE_SUFFIX_RE.search(_DRUG_TRAILING_PAREN_RE.sub("", t).strip()):
        form_rank = 0
    else:
        form_rank = 4
    return (form_rank, len(t), code)


def _strip_lab_direction_suffix(surface: str) -> str:
    """剥离检验依据名称末尾的方向/状态修饰词（保留至少 2 个字符的主指标名）。"""
    cleaned = _LAB_DIRECTION_SUFFIX_RE.sub("", (surface or "").strip()).strip()
    return cleaned if len(_norm(cleaned)) >= 2 else ""


def code_priority_tier(category: str, code: str) -> int:
    """同一字典类别的新旧/标准/组合编码层级（越小越优先）。

    仅在同名命中多个编码且跨层级时用于筛除低层级旧码/形态学码/单边星剑码；
    同层级多标准码全部保留，继续作为真冲突交人工确认，绝不盲猜。
    """
    c = str(code or "").strip()
    if not c:
        return 9
    if category == "exam":
        if _STANDARD_EXAM_CODE_RE.match(c):
            return 0
        if _LEGACY_VJC_EXAM_CODE_RE.match(c):
            return 1
        return 2
    if category == "lab":
        if _STANDARD_LAB_CODE_RE.match(c):
            return 0
        if _LEGACY_JC_LAB_CODE_RE.match(c):
            return 1
        if _PURE_NUMERIC_CODE_RE.match(c):
            return 2
        return 3
    if category == "lab_subitem":
        if _STANDARD_LAB_SUBITEM_CODE_RE.match(c):
            return 0
        if _PURE_NUMERIC_CODE_RE.match(c):
            return 1
        return 2
    if category == "disease":
        if _ICDO_MORPHOLOGY_RE.search(c):
            return 4
        if _ICD10_DAGGER_COMBO_RE.match(c):
            return 1
        if _ICD10_CODE_PREFIX_RE.match(c):
            if "+" in c:
                return 2
            if "*" in c:
                return 3
            return 0
        return 4
    return 0


def filter_preferred_standard_codes(category: str, items: list[Any], code_getter: Any) -> list[Any]:
    """同名命中多编码且跨层级时仅保留最高标准层级，避免新旧编码/形态学码造成的伪冲突。"""
    if len(items) <= 1 or category not in _TIERED_CODE_CATEGORIES:
        return items
    tiers = [code_priority_tier(category, str(code_getter(item) or "").strip()) for item in items]
    best = min(tiers)
    if all(t == best for t in tiers):
        return items
    return [item for item, t in zip(items, tiers) if t == best]

logger = logging.getLogger("zoe-cdss")

try:
    import ahocorasick

    _AHO_AVAILABLE = True
except ImportError:  # pragma: no cover - optional dependency
    _AHO_AVAILABLE = False


@dataclass
class DictTerm:
    """One dictionary entry (standard term + synonyms)."""

    code: str          # 标准编码（ICD / 药品编码等）
    term: str          # 标准名
    category: str      # disease / drug / symptom / procedure …
    dict_code: str     # TableNameEnum 枚举名（dict_identity 口径）
    business_id: str = ""


@dataclass
class DictMatch:
    """A match between a node name and dictionary terms."""

    name: str
    matched: bool = False
    exact: bool = False            # 名称与标准名完全一致（唯一命中）
    conflict: bool = False         # 同名命中多个不同标准码：不自动挂码，留人工确认
    dict_code: str = ""
    dict_name: str = ""
    term_code: str = ""
    standard_term: str = ""
    aliases: list[str] = field(default_factory=list)
    doc_frequency: int = 0         # 词在文档正文中的出现次数（证据强度）
    business_id: str = ""
    # 名称是文档中某个更长标准词的一部分（「心电图」之于「动态心电图」）：相近词条，
    # 只供字典补充审核参考，不自动挂码
    suggestions: list[dict[str, str]] = field(default_factory=list)



# ── 全文扫描（字典先行识别）──────────────────────────────────────────
# 实测字典里有数千个 1~3 个字符的英文/数字写法（mi、hf、pa、mg、12，其中 12、In、Mg 还是
# 标准名），全文扫描时会命中剂量单位、化学符号和任意数字：纯英文/数字的写法统一受
# _scan_alias_allowed 约束，含汉字的写法一律可以。
_SCAN_ASCII_ALIAS_MIN_LEN = 3
# 同一写法同时命中多个字典时的保留顺序。症状字典里混入了约一万个疾病名（"高血压"同时有
# 疾病码和症状码），疾病字典优先于症状字典；本地所见字典（exam_basis）是人工维护的检查所见
# 名单（束支传导阻滞等同时也是疾病名），它是规则中心的依据端点，优先于疾病字典。
_SCAN_CATEGORY_PRIORITY: tuple[str, ...] = (
    "exam_basis", "disease", "drug", "lab_subitem", "lab", "exam", "procedure", "treatment",
    "symptom", "tcm",
)
# 扫描把各切片的归一化文本拼成一串，切片之间用它隔断，避免跨切片误匹配。
_SCAN_CHUNK_SEPARATOR = "\x00"


@dataclass
class DictHit:
    """One dictionary term found in a document by :meth:`DictMatcher.scan_chunks`."""

    category: str                 # 字典类别（disease / drug / lab_subitem …）
    name: str                     # 节点名：标准名（文中出现时）或文中出现最多的写法
    standard_term: str            # 字典标准名
    codes: tuple[str, ...]        # 命中的标准编码；多于一个 = 同名多码
    surfaces: dict[str, int]      # 文中命中的写法（归一化）→ 命中次数
    mentions: int                 # 出现在多少个切片里
    first_chunk: int              # 首次出现的切片序号
    context: str                  # 首次出现处的上下文引句
    section: str                  # 首次出现处的章节标题
    chunk_indexes: tuple[int, ...] = ()   # 出现过的切片序号（升序）

    @property
    def code(self) -> str:
        """唯一编码；同名多码时为空（不自动挂码，留给字典候选处理）。"""
        return self.codes[0] if len(self.codes) == 1 else ""

    @property
    def key(self) -> str:
        return _norm(self.name)


def _scan_category_rank(category: str) -> int:
    try:
        return _SCAN_CATEGORY_PRIORITY.index(category)
    except ValueError:
        return len(_SCAN_CATEGORY_PRIORITY)


def _scan_hit_rank(term: "DictTerm", *, has_symptom: bool) -> int:
    """跨类优先级：当同位置同时命中 symptom 时，非急危重症的 ICD-10 R 码疾病让位给 symptom。"""
    if has_symptom and term.category == "disease" and is_icd10_r_symptom_code(term.code):
        return len(_SCAN_CATEGORY_PRIORITY) + 1
    return _scan_category_rank(term.category)


def _scan_stopword_blocked(category: str, key: str, term_norm: str) -> bool:
    stops = _SCAN_CATEGORY_STOPWORDS.get(category)
    if not stops:
        return False
    return key in stops or term_norm in stops


def _scan_alias_allowed(key: str, start: int, end: int, text: str) -> bool:
    """写法是否可以参与全文扫描：纯英文/数字的写法受长度与整词约束，含汉字的写法一律可以。"""
    if not re.search(r"[\u3400-\u9fff]", key):
        if not re.search(r"[a-z]", key):
            return False                                   # 纯数字别名
        if len(key) < _SCAN_ASCII_ALIAS_MIN_LEN:
            return False                                   # mi / hf / pa / mg / na …
    before = text[start - 1] if start > 0 else ""
    after = text[end + 1] if end + 1 < len(text) else ""
    if key[0].isascii() and re.fullmatch(r"[a-z0-9]", before):
        return False                                       # 夹在英文单词/数字中间
    if key[-1].isascii() and re.fullmatch(r"[a-z0-9]", after):
        return False
    return True


def _scan_drug_boundary_allowed(key: str, start: int, text: str, end: int | None = None) -> bool:
    """西药中文词条的前后缀边界检查：阻止从更长衍生物或固定医学词中截断出错误短药名。"""
    if not key or not ("\u3400" <= key[0] <= "\u9fff"):
        return True
    actual_end = (start + len(key) - 1) if end is None else end
    if start > 0:
        prev1 = text[start - 1]
        if prev1 in _DRUG_CHEM_PREFIX_1:
            return False
        if start >= 2 and text[start - 2 : start] in _DRUG_CHEM_PREFIX_2:
            return False
        if prev1 == "抗" and key.endswith("酶"):
            return False
        for prefix in _DRUG_BOUNDARY_PREFIX_DENY.get(key, ()):
            plen = len(prefix)
            if start >= plen and text[start - plen : start] == prefix:
                return False
    after_pos = actual_end + 1
    if after_pos < len(text):
        after1 = text[after_pos]
        if key.endswith("酶") and after1 == "原":
            return False
        for suffix in _DRUG_BOUNDARY_SUFFIX_DENY.get(key, ()):
            slen = len(suffix)
            if text[after_pos : after_pos + slen] == suffix:
                return False
    return True


def _surface_pattern(key: str) -> str:
    """匹配原文里该写法的正则：字符之间允许夹空白与 _norm 会去掉的噪声符，兼容异体字。"""
    return r"[\s\u3000\-_·'\"“”‘’]*".join(
        _VARIANT_CHAR_CLASSES.get(ch, re.escape(ch)) for ch in key
    )


def _raw_surface(content: str, key: str) -> str:
    """从（NFKC 后的）原文取回词条的原始写法；找不到时返回空串。

    归一化会去掉换行，所以表格/分栏里被换行拆开的词（"完\\n全闭塞"）也能命中；
    节点名里不能带换行。
    """
    matched = re.search(_surface_pattern(key), content, flags=re.IGNORECASE) if key else None
    if not matched:
        return ""
    return re.sub(r"[\r\n]+", "", matched.group(0)).strip()


def _context_around(content: str, key: str, before: int = 50, after: int = 70) -> str:
    """首次出现处的上下文：向两侧扩到句读符，保留原文（作为识别证据）。"""
    matched = re.search(_surface_pattern(key), content, flags=re.IGNORECASE) if key else None
    pos = matched.start() if matched else 0
    breaks = "。；;！!？?\n"
    start = pos
    while start > 0 and pos - start < before and content[start - 1] not in breaks:
        start -= 1
    # 至少包住整个词条：词条本身可能跨行，句读符不能把它截断。
    end = matched.end() if matched else pos
    while end < len(content) and end - start < before + after and content[end] not in breaks:
        end += 1
    if end < len(content) and content[end] in breaks:
        end += 1
    return content[start:end].strip()


class DictMatcher:
    """AC-automaton entity linker built from the local dictionary mirror.

    The automaton is built once per process (thread-safe, lazy) and rebuilt
    only when the mirror content changes (row count + latest update time).
    Falls back to exact-name lookup
    when pyahocorasick is missing — matching still works, just without
    substring evidence.
    """

    def __init__(self, db: Any) -> None:
        self._db = db
        self._lock = threading.Lock()
        self._automaton: Any | None = None
        self._terms: list[DictTerm] = []
        self._alias_to_idx: dict[str, list[int]] = {}
        self._name_to_idx: dict[str, int] = {}
        self._term_norms: list[str] = []
        self._term_categories: set[str] = set()
        self._built_key: tuple = (-1, "", (-1, ""))

    def invalidate(self) -> None:
        """强制下次匹配时重建自动机（字典导入/词条修改/同义词补充后调用）。"""
        with self._lock:
            self._built_key = (-1, "", (-1, ""))
            self._automaton = None

    # ----------------------------------------------------------- building

    def _load_terms(self) -> list[DictTerm]:
        # category → dict_code 来自 dict_bindings 表（迁移前是
        # category_to_label + dict_identity 两个代码常量）。空串 = 该
        # category 不参与匹配：exam_basis 走本地所见字典，tcm 字典未接入。
        category_codes = dict_bindings.category_dict_code(self._db)
        # 本地所见字典（exam_basis）没有业务码表，但它是正式的字典类别：字典先行的
        # 全文扫描与 ExamBasis 节点的精确锚定都需要它的词条进自动机（码 = canonical
        # 所见码，与 ExamBasisDict.lookup 同源）。
        if not category_codes.get("exam_basis"):
            category_codes["exam_basis"] = exam_basis_dict.DICT_TYPE

        terms: list[DictTerm] = []
        alias_cache: dict[int, list[str]] = {}
        code_to_idx: dict[tuple[str, str], int] = {}
        term_to_idx: dict[tuple[str, str], int] = {}
        disease_ids: dict[str, int] = {}
        clinical_rows = []
        with self._db.connect() as conn:
            columns = {r[1] for r in conn.execute("PRAGMA table_info(nlp_lexicon_terms)")}
            business_id_col = "business_id" if "business_id" in columns else "''"
            rows = conn.execute(
                f"SELECT code, term, synonyms_json, category, {business_id_col} FROM nlp_lexicon_terms"
            ).fetchall()
            if "metadata_json" in columns:
                clinical_rows = conn.execute(
                    "SELECT term,synonyms_json,metadata_json FROM nlp_lexicon_terms WHERE category='clinical_term'"
                ).fetchall()
        for row in rows:
            code, term, synonyms_json, raw_category, business_id = row
            category = str(raw_category or "").strip()
            dict_code = category_codes.get(category, "")
            if not dict_code:
                continue  # 无字典身份的词条不参与（避免误挂）
            norm_code = str(code or "").strip()
            if category == "procedure" and _NON_SURGICAL_ICD9_EXAM_RE.match(norm_code):
                # ICD-9 87/88/89 章是放射/超声/心电图等检查评估，不是手术（Operation），
                # 剔除后不再把"心电图""超声心动图""心脏磁共振检查"误抽为手术节点。
                continue
            idx = len(terms)
            terms.append(
                DictTerm(
                    code=norm_code,
                    term=term,
                    category=category,
                    dict_code=dict_code,
                    business_id=business_id or "",
                )
            )
            if norm_code:
                code_to_idx.setdefault((category, norm_code), idx)
            if category == "disease" and business_id:
                disease_ids[business_id] = idx
            term_to_idx.setdefault((category, _norm(term)), idx)
            try:
                synonyms = json.loads(synonyms_json or "[]")
            except (TypeError, ValueError):
                synonyms = []
            aliases = [str(s).strip() for s in synonyms if str(s).strip() and str(s).strip() != term]
            if aliases:
                # key 用 terms 内的下标（无身份词条已被跳过，enumerate 会错位）。
                alias_cache[idx] = aliases

        for term, synonyms, metadata in clinical_rows:
            ids = set(json.loads(metadata).get("icd10_ids") or [])
            if len(ids) == 1:
                idx = disease_ids.get(next(iter(ids)))
                if idx is not None:
                    alias_cache.setdefault(idx, []).extend([term, *json.loads(synonyms)])

        # 叠加独立本地同义词表 dict_synonyms（与字典镜像表解耦，永不被重导覆盖）
        for syn_row in dict_local_synonyms.load_enabled_rows(self._db):
            cat = syn_row["category"]
            dict_code = category_codes.get(cat, "")
            if not dict_code:
                continue
            tcode = syn_row["target_code"]
            tterm = syn_row["target_term"]
            syn = syn_row["synonym"]
            idx = code_to_idx.get((cat, tcode))
            if idx is None and tterm:
                idx = term_to_idx.get((cat, _norm(tterm)))
            if idx is None:
                # 兜底：即使镜像尚未导入该词条，也能凭本地同义词正常挂码
                idx = len(terms)
                terms.append(
                    DictTerm(
                        code=tcode,
                        term=tterm or syn,
                        category=cat,
                        dict_code=dict_code,
                    )
                )
                if tcode:
                    code_to_idx.setdefault((cat, tcode), idx)
                if tterm:
                    term_to_idx.setdefault((cat, _norm(tterm)), idx)
            existing_aliases = alias_cache.setdefault(idx, [])
            existing_norms = {_norm(a) for a in existing_aliases}
            if _norm(syn) not in existing_norms and _norm(syn) != _norm(terms[idx].term):
                existing_aliases.append(syn)

        # 药品通用名词干派生：指南几乎都写无盐基、无剂型的学术通用名（普萘洛尔、比索洛尔、
        # 地尔硫䓬、华法林、利伐沙班…），而药品库只收制剂全称。为每个尚未被精确词条或显式
        # 同义词占用的通用名词干，绑定到唯一最优代表词条，兼顾高召回与零多码冲突。
        all_exact_norms = {norm for _cat, norm in term_to_idx}
        explicit_drug_surfaces = {
            norm for cat, norm in term_to_idx if cat == "drug"
        }
        for idx, entry in enumerate(terms):
            if entry.category != "drug":
                continue
            for alias in alias_cache.get(idx, ()):
                explicit_drug_surfaces.add(_norm(alias))
        stem_best: dict[str, tuple[tuple[int, int, str], int, str]] = {}
        for idx, entry in enumerate(terms):
            if entry.category != "drug":
                continue
            stem = _extract_drug_generic_stem(entry.term)
            if not stem:
                continue
            stem_norm = _norm(stem)
            if not stem_norm or stem_norm in explicit_drug_surfaces or stem_norm in all_exact_norms:
                continue
            rank = _drug_stem_rank(entry.term, entry.code)
            prev = stem_best.get(stem_norm)
            if prev is None or rank < prev[0]:
                stem_best[stem_norm] = (rank, idx, stem)
        for _stem_norm, (_rank, idx, stem) in stem_best.items():
            existing_aliases = alias_cache.setdefault(idx, [])
            existing_norms = {_norm(a) for a in existing_aliases}
            if _norm(stem) not in existing_norms and _norm(stem) != _norm(terms[idx].term):
                existing_aliases.append(stem)

        self._alias_cache = alias_cache
        return terms

    def _prefer_standard_codes(self, idxs: list[int]) -> list[int]:
        """同一类别出现新旧/标准/组合编码同名并存时，优先最高标准层级编码避免伪冲突。"""
        if len(idxs) <= 1:
            return idxs
        cats = {self._terms[i].category for i in idxs}
        if len(cats) != 1:
            return idxs
        return filter_preferred_standard_codes(
            next(iter(cats)), idxs, lambda i: self._terms[i].code,
        )

    def _prefer_standard_exam_codes(self, idxs: list[int]) -> list[int]:
        """兼容旧名：委派到通用的 4 类标准编码优先级过滤。"""
        return self._prefer_standard_codes(idxs)

    def signature(self) -> tuple[int, str, Any, Any, int]:
        """字典内容指纹（不构建自动机）：词条数、最近更新时间、类绑定、同义词指纹与匹配逻辑版本。

        字典先行的识别结果取决于字典内容，抽取缓存键必须带上它，否则导入字典
        或补充同义词之后重抽仍会命中旧结果。
        """
        with self._db.connect() as conn:
            exists = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='nlp_lexicon_terms'"
            ).fetchone()
            if exists:
                # 缓存键带上 MAX(updated_at)：补同义词是 UPDATE，行数不变；
                # 只按行数判断会让常驻实例永远用旧词典。
                count, latest = conn.execute(
                    "SELECT COUNT(*), COALESCE(MAX(updated_at), '') FROM nlp_lexicon_terms"
                ).fetchone()
            else:
                count, latest = 0, ""
        return (
            int(count or 0),
            str(latest or ""),
            dict_bindings.current_signature(self._db),
            dict_local_synonyms.fingerprint(self._db),
            _MATCHER_LOGIC_VERSION,
        )

    def categories(self) -> set[str]:
        """自动机里实际有词条的字典类别（未导入字典的类别不在其中）。"""
        return set(self._term_categories)

    def _ensure_built(self) -> bool:
        if not _AHO_AVAILABLE:
            # 静默降级曾让线上 3 个版本的抽取编码全空（tier1 索引也为空），
            # 必须留痕：缺依赖时一次 warning，修复安装后重启即恢复。
            if not getattr(self, "_missing_logged", False):
                self._missing_logged = True
                logger.warning(
                    "pyahocorasick missing: dict linking degraded to zero matches "
                    "(pip install pyahocorasick and restart)"
                )
            return False
        build_key = self.signature()
        if self._automaton is not None and build_key == self._built_key:
            return True
        with self._lock:
            if self._automaton is not None and build_key == self._built_key:
                return True
            started = time.perf_counter()
            with self._db.connect() as conn:
                mirror_exists = conn.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='nlp_lexicon_terms'"
                ).fetchone()
            if not mirror_exists:
                # 镜像表尚未建立（空库）：没有词条可匹配，等同字典未导入。
                self._terms, self._term_norms, self._term_categories = [], [], set()
                self._alias_to_idx, self._name_to_idx = {}, {}
                self._automaton = None
                self._built_key = build_key
                return False
            self._terms = self._load_terms()
            self._term_norms = [_norm(entry.term) for entry in self._terms]
            self._term_categories = {entry.category for entry in self._terms}
            self._alias_to_idx = {}
            self._name_to_idx = {}
            automaton = ahocorasick.Automaton()
            for idx, entry in enumerate(self._terms):
                self._name_to_idx.setdefault(_norm(entry.term), idx)
                for surface in (entry.term, *self._aliases_of(idx)):
                    key = _norm(surface)
                    if key and len(key) >= 2:
                        # 自动机词条与文档文本都走 _norm：空格、连字符、
                        # 全半角、大小写差异在两侧同时折叠，才能对上。
                        automaton.add_word(key, (key, idx))
                        self._alias_to_idx.setdefault(key, []).append(idx)
            if not len(automaton):
                self._automaton = None
                return False
            automaton.make_automaton()
            self._automaton = automaton
            self._built_key = build_key
            logger.info(
                "dict matcher built: %d terms, %d surfaces, %.2fs",
                len(self._terms), len(self._alias_to_idx), time.perf_counter() - started,
            )
            return True

    def _aliases_of(self, idx: int) -> list[str]:
        # 同义词在构建时从 DB 原始行读取；这里用缓存过的映射。
        return getattr(self, "_alias_cache", {}).get(idx, [])

    # ----------------------------------------------------------- matching

    def _categories(self) -> dict[str, str]:
        """节点 label → 期望字典 category（``dict_bindings`` 表，非代码常量）。

        类别硬约束：跨字典同名词条（"低血压"同时在 ICD10 和症状表）必须按
        节点本体类别取码——症状节点挂 ICD10 码、检查节点挂疾病码都是错配，
        宁可留空待人工补，不挂语义错误的编码。

        绑定从代码搬到表后，加一个类只加一行数据；未配置的类不挂码。
        """
        return dict_bindings.category_map(self._db)

    def match_nodes(
        self, nodes: list[dict[str, Any]], document_text: str,
        category_whitelist: set[str] | None = None,
    ) -> dict[str, DictMatch]:
        """Link node names to dictionary terms.

        category_whitelist（知识整包的字典域）：节点期望 category 不在包内
        时不挂码——中医文档抽出的 Drug 不挂西医药品码。None = 全部（旧口径）。

        Matching tiers, each constrained to the node's expected dictionary
        category when the label maps to one (unmapped labels such as
        VITAL_SIGNS / Alias get no code rather than a cross-dictionary one):
        1. exact standard name or alias hit (unique) → high confidence
        2. name is a substring of a document hit → NOT linked; the closest
           longer terms are returned as `suggestions` for dictionary review
        """
        results: dict[str, DictMatch] = {}
        if not nodes:
            return results
        built = self._ensure_built()
        categories = self._categories()
        # 文本命中频次（证据强度）：同一标准词在文中出现次数。
        # 自动机词条存的是去空白形态，文档文本同步归一后再扫（PDF 空格
        # 不归一则全称在正文中永远扫不到，tier2 与词频全部失效）。
        surface_counts: dict[int, int] = {}
        if built and document_text:
            for _end, (_surface, idx) in self._automaton.iter(_norm(document_text)):
                surface_counts[idx] = surface_counts.get(idx, 0) + 1
        for node in nodes:
            name = (node.get("name") or "").strip()
            label = (node.get("label") or "").strip()
            want_category = categories.get(label)
            match = DictMatch(name=name)
            # 已知类别但没有字典身份（ExamBasis / Alias / 计划 / 影像…）：
            # 直接不挂码。旧行为会跨字典命中——实测 "ST段抬高"(依据) 命中
            # "急性非ST段抬高型心肌梗死"(疾病码)，依据节点带着疾病码同步出去
            # 就是错数据。空 label 的历史调用方仍按旧口径放行。
            if name and (not label or want_category is not None):
                key = _norm(name)

                def _accept(idx: int) -> bool:
                    """Category guard: entry must match the node's expected
                    dictionary (and the pack whitelist when present). Nodes
                    without a mapped label keep the legacy cross-dictionary
                    behaviour — tests and ad-hoc callers pass bare names."""
                    if want_category is None:
                        return True
                    if category_whitelist is not None and want_category not in category_whitelist:
                        return False
                    return self._terms[idx].category == want_category

                def _try_exact_or_alias(query_key: str) -> bool:
                    if not query_key:
                        return False
                    idxs = list(dict.fromkeys(
                        i for i in self._alias_to_idx.get(query_key, []) if _accept(i)
                    )) if built else []
                    standard_hits = [i for i in idxs if _norm(self._terms[i].term) == query_key]
                    idxs = standard_hits or idxs
                    idxs = self._prefer_standard_codes(idxs)
                    codes = {self._terms[i].business_id or self._terms[i].code for i in idxs}
                    codes.discard("")
                    if len(codes) > 1:
                        # 同一个写法在不同码下都有登记（同义词越补越容易撞车）。
                        # 宁缺毋错：不自动挂码，标记 conflict 交人工确认。
                        match.conflict = True
                        return False
                    if idxs:
                        entry = self._terms[idxs[0]]
                        match.matched = True
                        match.exact = True
                        match.dict_code = entry.dict_code
                        match.term_code = entry.code
                        match.standard_term = entry.term
                        match.business_id = entry.business_id
                        return True
                    return False

                # 1) 名称本身就是标准名或别名（两侧去空白比对）
                _try_exact_or_alias(key)
                # 仅补全检查标准名的格式。不得按子串猜测部位、时长或方法；
                # 只查询标准名，不能串联两次别名，冲突交给字典审核。
                if not match.matched and not match.conflict and want_category in {"exam", "lab"}:
                    variants = []
                    if want_category == "exam" and key.endswith(("超声心动图", "心电图", "造影")):
                        acronym = {"经食管超声心动图": "TEE", "经胸超声心动图": "TTE"}.get(key)
                        variants.append(key + "检查")
                        if acronym:
                            variants.append(_norm(f"{key}({acronym})"))
                    elif want_category == "lab" and key == _norm("N端-B型钠尿肽前体"):
                        variants.append(_norm("N端-B型钠尿肽前体(NT-ProBNP)测定"))
                    hits = [variant for variant in variants if any(
                        _accept(i) and _norm(self._terms[i].term) == variant
                        for i in self._alias_to_idx.get(variant, [])
                    )]
                    if len(hits) == 1:
                        _try_exact_or_alias(hits[0])
                    elif hits:
                        match.conflict = True
                # 1b) 检验依据名称带方向尾巴时（如"血清肌钙蛋白增高"），剥离方向词再精确/别名匹配
                if not match.matched and not match.conflict and want_category == "lab_subitem":
                    stripped = _strip_lab_direction_suffix(name)
                    if stripped and _norm(stripped) != key:
                        _try_exact_or_alias(_norm(stripped))
                if not match.matched and not match.conflict and built and surface_counts and want_category != "exam_basis":
                    # 检查依据只认本地所见字典的精确名/别名（ExamBasisDict 同口径），
                    # 不做子串挂码——"弓背"不能因此挂上"ST段抬高(弓背向上)"。
                    # 2) 名称是文档中出现的某个更长标准词的一部分（「心电图」之于「动态心电图」）。
                    #    真实数据里约四成是错挂（负荷超声心动图、低分子量肝素钠、间脑出血…），
                    #    所以不自动挂码，只把相近词条留给字典补充审核，由人决定绑不绑。
                    seen_codes: set[str] = set()
                    for idx in sorted(surface_counts, key=lambda i: len(_norm(self._terms[i].term))):
                        entry = self._terms[idx]
                        standard = _norm(entry.term)
                        code_key = entry.business_id or entry.code
                        if not _accept(idx) or surface_counts[idx] <= 0 or not key or key not in standard:
                            continue
                        if code_key in seen_codes:
                            continue
                        seen_codes.add(code_key)
                        match.suggestions.append({
                            "dict_code": entry.dict_code,
                            "code": entry.code,
                            "term": entry.term,
                            "business_id": entry.business_id,
                        })
                    match.suggestions = match.suggestions[:5]
                if match.matched:
                    match.doc_frequency = surface_counts.get(
                        self._name_to_idx.get(_norm(match.standard_term), -1), 0
                    )
            results[node["id"]] = match
        return results

    def scan_chunks(
        self, chunks: list[dict[str, Any]], *, category_whitelist: set[str] | None = None,
    ) -> list[DictHit]:
        """Dictionary-first scan: every dictionary term that occurs in the document.

        返回自带标准编码的候选词条（标准名或别名命中），带出现切片数、首次出现的
        章节与上下文引句。零 LLM 成本，结果只取决于字典内容与文档。

        噪声规则（实测字典里有数千个 1~3 个字符的英文/数字别名）：
        - 数字别名与不足 3 个字符的纯英文别名不参与扫描，较长的英文别名要求整词；
        - 被更长词条完全包含的命中不计（"肾实质性高血压"里的"高血压"）；
        - 同一写法命中多个字典时只留优先级最高的类别；
        - 同一写法连到同一字典的多个编码时合并成一个候选（``codes`` 多于一个即
          不自动挂码，交给字典候选处理）。
        """
        if not chunks or not self._ensure_built():
            return []
        pieces: list[str] = []
        starts: list[int] = []
        offset = 0
        for chunk in chunks:
            piece = _norm(str(chunk.get("content") or ""))
            starts.append(offset)
            pieces.append(piece)
            offset += len(piece) + 1
        joined = _SCAN_CHUNK_SEPARATOR.join(pieces)

        hits: list[tuple[int, int, int, str]] = []        # (start, end, idx, key)
        for end, (key, _idx) in self._automaton.iter(joined):
            start = end - len(key) + 1
            if not _scan_alias_allowed(key, start, end, joined):
                continue                                   # 纯英文/数字写法的噪声规则
            # 自动机同一个写法只存一个值；该写法的全部词条（各字典同名 + 共用别名）在 _alias_to_idx。
            for idx in self._alias_to_idx.get(key, []):
                cat = self._terms[idx].category
                if category_whitelist is not None and cat not in category_whitelist:
                    continue
                if _scan_stopword_blocked(cat, key, self._term_norms[idx]):
                    continue
                if cat == "drug" and not _scan_drug_boundary_allowed(key, start, joined, end):
                    continue
                hits.append((start, end, idx, key))
        if not hits:
            return []

        # 同一区间只留优先级最高的字典；被更长命中完全包含的区间整组丢弃。
        hits.sort(key=lambda hit: (hit[0], -hit[1], hit[2]))
        spans: list[tuple[int, int, int, str]] = []
        cover_end = -1
        position = 0
        total = len(hits)
        while position < total:
            start, end = hits[position][0], hits[position][1]
            group_end = position
            while group_end < total and hits[group_end][0] == start and hits[group_end][1] == end:
                group_end += 1
            group = hits[position:group_end]
            position = group_end
            if end <= cover_end:
                continue
            has_symptom = any(self._terms[hit[2]].category == "symptom" for hit in group)
            best = min(_scan_hit_rank(self._terms[hit[2]], has_symptom=has_symptom) for hit in group)
            spans.extend(
                hit for hit in group
                if _scan_hit_rank(self._terms[hit[2]], has_symptom=has_symptom) == best
            )
            cover_end = end

        # 每个词条：命中的写法 → 次数、出现的切片
        per_term: dict[int, dict[str, Any]] = {}
        first_chunk_of: dict[tuple[int, str], int] = {}      # (词条, 写法) → 首次出现的切片
        for start, _end, idx, key in spans:
            info = per_term.setdefault(idx, {"surfaces": {}, "chunks": set()})
            info["surfaces"][key] = info["surfaces"].get(key, 0) + 1
            index = bisect.bisect_right(starts, start) - 1
            info["chunks"].add(index)
            first_chunk_of.setdefault((idx, key), index)

        # 同一字典里共享写法或标准名的词条属于同一个概念（"替罗非班"是两个制品的别名）→ 并查集合并。
        parent: dict[int, int] = {idx: idx for idx in per_term}

        def find(node: int) -> int:
            while parent[node] != node:
                parent[node] = parent[parent[node]]
                node = parent[node]
            return node

        first_by_term: dict[tuple[str, str], int] = {}
        first_by_surface: dict[tuple[str, str], int] = {}
        for idx, info in per_term.items():
            category = self._terms[idx].category
            shared_keys = [(first_by_term, (category, self._term_norms[idx]))]
            shared_keys += [(first_by_surface, (category, key)) for key in info["surfaces"]]
            for seen, shared in shared_keys:
                if shared in seen:
                    parent[find(idx)] = find(seen[shared])
                else:
                    seen[shared] = idx

        groups: dict[int, list[int]] = {}
        for idx in per_term:
            groups.setdefault(find(idx), []).append(idx)
        raw_chunks = [unicodedata.normalize("NFKC", str(chunk.get("content") or "")) for chunk in chunks]
        results: list[DictHit] = []
        for members in groups.values():
            surfaces: dict[str, int] = {}
            chunk_set: set[int] = set()
            codes: list[str] = []
            for idx in members:
                for key, count in per_term[idx]["surfaces"].items():
                    surfaces[key] = surfaces.get(key, 0) + count
                chunk_set |= per_term[idx]["chunks"]
            effective_members = self._prefer_standard_codes(members)
            for idx in effective_members:
                code = self._terms[idx].code
                if code and code not in codes:
                    codes.append(code)
            lead = min(effective_members, key=lambda i: (min(per_term[i]["chunks"]), self._term_norms[i]))
            # 节点名：标准名在文中出现就用出现最多的标准名，否则用出现最多的写法（保持原文形式）
            present = [i for i in effective_members if self._term_norms[i] in surfaces]
            if present:
                anchor = max(present, key=lambda i: (surfaces[self._term_norms[i]], -len(self._term_norms[i])))
                name, name_key = self._terms[anchor].term, self._term_norms[anchor]
                standard_term = self._terms[anchor].term
            else:
                name_key = max(surfaces, key=lambda key: (surfaces[key], -len(key)))
                standard_term = self._terms[lead].term
                name = ""
            first_chunk = min(chunk_set)
            # 引句与原文写法取自"节点名对应写法"首次出现的切片，而不是任意别名最早出现的切片
            # （别名常先于标准名出现，否则引句会落到一个与词条无关的句子）。
            name_chunk = min(
                (first_chunk_of[(idx, name_key)] for idx in members if (idx, name_key) in first_chunk_of),
                default=first_chunk,
            )
            if not name:
                name = _raw_surface(raw_chunks[name_chunk], name_key) or name_key
            results.append(DictHit(
                category=self._terms[lead].category,
                name=name,
                standard_term=standard_term,
                codes=tuple(codes),
                surfaces=dict(sorted(surfaces.items(), key=lambda item: (-item[1], item[0]))),
                mentions=len(chunk_set),
                first_chunk=first_chunk,
                context=_context_around(raw_chunks[name_chunk], name_key)[:200],
                section=str(chunks[name_chunk].get("section_title") or "").strip()[:100],
                chunk_indexes=tuple(sorted(chunk_set)),
            ))
        results.sort(key=lambda hit: (-hit.mentions, hit.category, hit.name))
        return results


_shared_matchers: dict[str, DictMatcher] = {}
_shared_matchers_lock = threading.Lock()


def get_dict_matcher(db: Any) -> DictMatcher:
    """进程级共享 DictMatcher（按 db.path 缓存），抽取与 /api/dict/status 复用同一自动机。"""
    key = str(getattr(db, "path", "") or f"obj-{id(db)}")
    matcher = _shared_matchers.get(key)
    if matcher is not None and matcher._db is db:
        return matcher
    with _shared_matchers_lock:
        matcher = _shared_matchers.get(key)
        if matcher is None or matcher._db is not db:
            matcher = DictMatcher(db)
            _shared_matchers[key] = matcher
        return matcher


def invalidate_dict_matcher(db: Any | None = None) -> None:
    """失效指定数据库（或全部）的共享匹配器缓存。"""
    with _shared_matchers_lock:
        if db is None:
            for matcher in _shared_matchers.values():
                matcher.invalidate()
            return
        key = str(getattr(db, "path", "") or f"obj-{id(db)}")
        matcher = _shared_matchers.get(key)
        if matcher is not None:
            matcher.invalidate()
