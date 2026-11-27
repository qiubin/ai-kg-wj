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
# LabBasis 抽取时常把方向/状态词粘在指标名末尾（如"血清肌钙蛋白增高"、"肌钙蛋白升高"），
# 匹配检验字典时剥离这些方向后缀，避免误判为无码或污染同义词表。
_LAB_DIRECTION_SUFFIX_RE = re.compile(
    r"(?:水平)?(?:显著|明显|持续|进行性|轻度|中度|重度)?(?:增高|升高|上升|偏高|降低|下降|减低|偏低|阳性|阴性|异常)$"
)


def _norm(surface: str) -> str:
    """归一化查询键：NFKC 折叠 + 去噪声字符 + 小写。

    PDF 解析残留的空格（"急性 ST 段抬高型心肌梗死"）曾让全称精确匹配
    全部落空；连字符/全角/大小写差异（D-二聚体 vs D二聚体、STEMI vs
    stemi）同样会让同一个概念对不上。索引与查询两侧统一走这里，
    对干净名称是恒等变换。
    """
    s = unicodedata.normalize("NFKC", surface or "")
    return _NOISE_RE.sub("", s).lower()


def _strip_lab_direction_suffix(surface: str) -> str:
    """剥离检验依据名称末尾的方向/状态修饰词（保留至少 2 个字符的主指标名）。"""
    cleaned = _LAB_DIRECTION_SUFFIX_RE.sub("", (surface or "").strip()).strip()
    return cleaned if len(_norm(cleaned)) >= 2 else ""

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


def _surface_pattern(key: str) -> str:
    """匹配原文里该写法的正则：字符之间允许夹空白与 _norm 会去掉的噪声符（"ST 段抬高"、"D-二聚体"）。"""
    return r"[\s\u3000\-_·'\"“”‘’]*".join(re.escape(ch) for ch in key)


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
            idx = len(terms)
            norm_code = str(code or "").strip()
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

        self._alias_cache = alias_cache
        return terms

    def signature(self) -> tuple[int, str, Any, Any]:
        """字典内容指纹（不构建自动机）：词条数、最近更新时间、类绑定与同义词指纹。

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
                if category_whitelist is None or self._terms[idx].category in category_whitelist:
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
            best = min(_scan_category_rank(self._terms[hit[2]].category) for hit in group)
            spans.extend(hit for hit in group if _scan_category_rank(self._terms[hit[2]].category) == best)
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
                code = self._terms[idx].code
                if code and code not in codes:
                    codes.append(code)
            lead = min(members, key=lambda i: (min(per_term[i]["chunks"]), self._term_norms[i]))
            # 节点名：标准名在文中出现就用出现最多的标准名，否则用出现最多的写法（保持原文形式）
            present = [i for i in members if self._term_norms[i] in surfaces]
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
