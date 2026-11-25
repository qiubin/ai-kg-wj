"""Dictionary AC matching — entity linking for extraction nodes.

Builds a process-wide Aho-Corasick automaton over the local dictionary
mirror (nlp_lexicon_terms + synonyms) and links extracted graph nodes to
standard dictionary terms. Zero LLM cost: one automaton pass per document
(~90ms/300k chars at 100k terms, measured).

Results flow into kg_nodes (dict_code / dict_term_code columns and
properties), so business sync no longer needs Oracle lookups for identity
resolution — matched nodes carry their standard codes end to end.
"""


import json
import logging
import re
import threading
import time
import unicodedata
from dataclasses import dataclass, field
from typing import Any

from app.services import dict_bindings, dict_local_synonyms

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
        with self._db.connect() as conn:
            # 缓存键带上 MAX(updated_at)：补同义词是 UPDATE，行数不变；
            # 只按行数判断会让常驻实例永远用旧词典。
            count, latest = conn.execute(
                "SELECT COUNT(*), COALESCE(MAX(updated_at), '') FROM nlp_lexicon_terms"
            ).fetchone()
        build_key = (
            int(count),
            str(latest or ""),
            dict_bindings.current_signature(self._db),
            dict_local_synonyms.fingerprint(self._db),
        )
        if self._automaton is not None and build_key == self._built_key:
            return True
        with self._lock:
            if self._automaton is not None and build_key == self._built_key:
                return True
            started = time.perf_counter()
            self._terms = self._load_terms()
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
        2. name is substring of a document hit in the same category →
           linked, exact=False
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
                if not match.matched and not match.conflict and built and surface_counts:
                    # 2) 名称是某标准词的子串且该词在文档中出现（变体→标准），
                    #    同类别内取最长标准词（去空白比对）。
                    best_indices, best_len = [], 0
                    for idx, count in surface_counts.items():
                        if not _accept(idx):
                            continue
                        standard = _norm(self._terms[idx].term)
                        if key and key in standard and len(standard) >= best_len and count > 0:
                            if len(standard) > best_len:
                                best_indices, best_len = [], len(standard)
                            best_indices.append(idx)
                    if len({self._terms[i].business_id or self._terms[i].code for i in best_indices}) > 1:
                        match.conflict = True
                    elif best_indices:
                        entry = self._terms[best_indices[0]]
                        match.matched = True
                        match.dict_code = entry.dict_code
                        match.term_code = entry.code
                        match.standard_term = entry.term
                        match.business_id = entry.business_id
                if match.matched:
                    match.doc_frequency = surface_counts.get(
                        self._name_to_idx.get(_norm(match.standard_term), -1), 0
                    )
            results[node["id"]] = match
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
