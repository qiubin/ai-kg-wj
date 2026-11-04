"""Dictionary AC matching — entity linking for extraction nodes.

Builds a process-wide Aho-Corasick automaton over the local dictionary
mirror (nlp_lexicon_terms + synonyms) and links extracted graph nodes to
standard dictionary terms. Zero LLM cost: one automaton pass per document
(~90ms/300k chars at 100k terms, measured).

Results flow into kg_nodes (dict_code / dict_term_code columns and
properties), so business sync no longer needs Oracle lookups for identity
resolution — matched nodes carry their standard codes end to end.
"""


import re


def _norm(surface: str) -> str:
    """Whitespace-stripped lookup key.

    PDF 解析残留的空格（“急性 ST 段抬高型心肌梗死”）曾让全称精确匹配
    全部落空——索引与查询两侧统一去空白，对干净名称是零开销的恒等变换。
    """
    return re.sub(r"\s+", "", surface or "")

import logging
import threading
import time
from dataclasses import dataclass, field
from typing import Any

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


@dataclass
class DictMatch:
    """A match between a node name and dictionary terms."""

    name: str
    matched: bool = False
    exact: bool = False            # 名称与标准名完全一致（唯一命中）
    dict_code: str = ""
    dict_name: str = ""
    term_code: str = ""
    standard_term: str = ""
    aliases: list[str] = field(default_factory=list)
    doc_frequency: int = 0         # 词在文档正文中的出现次数（证据强度）


class DictMatcher:
    """AC-automaton entity linker built from the local dictionary mirror.

    The automaton is built once per process (thread-safe, lazy) and rebuilt
    only when the mirror row count changes. Falls back to exact-name lookup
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
        self._built_rows = -1

    # ----------------------------------------------------------- building

    def _load_terms(self) -> list[DictTerm]:
        from app.services.dict_identity import dict_identity_for

        category_to_label = {
            "disease": "StandardDiagnosis",
            "symptom": "Symptom",
            "procedure": "Operation",
            "drug": "Drug",
            "lab": "LabCheck",
            "lab_subitem": "LabBasis",
            "exam": "Check",
            "treatment": "Treatment",
        }
        import json as _json

        terms: list[DictTerm] = []
        alias_cache: dict[int, list[str]] = {}
        with self._db.connect() as conn:
            rows = conn.execute(
                "SELECT code, term, synonyms_json, category FROM nlp_lexicon_terms"
            ).fetchall()
        for row in rows:
            code, term, synonyms_json, category = row[0], row[1], row[2], row[3]
            label = category_to_label.get((category or "").strip(), "")
            identity = dict_identity_for(label) if label else None
            if identity is None:
                continue  # 无字典身份的词条不参与（避免误挂）
            terms.append(
                DictTerm(
                    code=code or "",
                    term=term,
                    category=category or "",
                    dict_code=identity.dict_code,
                )
            )
            try:
                synonyms = _json.loads(synonyms_json or "[]")
            except (TypeError, ValueError):
                synonyms = []
            aliases = [str(s).strip() for s in synonyms if str(s).strip() and str(s).strip() != term]
            if aliases:
                # key 用 terms 内的下标（无身份词条已被跳过，enumerate 会错位）。
                alias_cache[len(terms) - 1] = aliases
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
            rows = conn.execute("SELECT COUNT(*) FROM nlp_lexicon_terms").fetchone()[0]
        if self._automaton is not None and rows == self._built_rows:
            return True
        with self._lock:
            if self._automaton is not None and rows == self._built_rows:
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
                        # 自动机词条同样存去空白形态：文档文本在 iter 前
                        # 已整体归一，带空格的原词在这里永远匹配不到。
                        automaton.add_word(key, (key, idx))
                        self._alias_to_idx.setdefault(key, []).append(idx)
            if not len(automaton):
                self._automaton = None
                return False
            automaton.make_automaton()
            self._automaton = automaton
            self._built_rows = rows
            logger.info(
                "dict matcher built: %d terms, %d surfaces, %.2fs",
                len(self._terms), len(self._alias_to_idx), time.perf_counter() - started,
            )
            return True

    def _aliases_of(self, idx: int) -> list[str]:
        # 同义词在构建时从 DB 原始行读取；这里用缓存过的映射。
        return getattr(self, "_alias_cache", {}).get(idx, [])

    # ----------------------------------------------------------- matching

    # 节点 label → 期望字典 category（镜像表的 category 值）。
    # 类别硬约束：跨字典同名词条（"低血压"同时在 ICD10 和症状表）必须按
    # 节点本体类别取码——症状节点挂 ICD10 码、检查节点挂疾病码都是错配，
    # 宁可留空待人工补，不挂语义错误的编码。
    LABEL_TO_CATEGORY: dict[str, str] = {
        "Disease": "disease",
        "Complication": "disease",
        "StandardDiagnosis": "disease",
        "Symptom": "symptom",
        "Drug": "drug",
        "Medication": "drug",
        "LabCheck": "lab",
        "LabItem": "lab",
        "LabBasis": "lab_subitem",
        "LabSubitem": "lab_subitem",
        "Check": "exam",
        "ExamItem": "exam",
        "Treatment": "treatment",
        "TreatmentItem": "treatment",
        "Operation": "procedure",
        "Procedure": "procedure",
    }

    def match_nodes(
        self, nodes: list[dict[str, Any]], document_text: str
    ) -> dict[str, DictMatch]:
        """Link node names to dictionary terms.

        Matching tiers, each constrained to the node's expected dictionary
        category when the label maps to one (unmapped labels such as
        VITAL_SIGNS / Alias get no code rather than a cross-dictionary one):
        1. exact standard name / alias hit (unique) → high confidence
        2. name is substring of a document hit in the same category →
           linked, exact=False
        """
        results: dict[str, DictMatch] = {}
        if not nodes:
            return results
        built = self._ensure_built()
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
            want_category = self.LABEL_TO_CATEGORY.get(label)
            match = DictMatch(name=name)
            if name:
                key = _norm(name)

                def _accept(idx: int) -> bool:
                    """Category guard: entry must match the node's expected
                    dictionary. Nodes without a mapped label (None / empty /
                    unknown) keep the legacy cross-dictionary behaviour —
                    tests and ad-hoc callers pass bare names."""
                    if want_category is None:
                        return True
                    return self._terms[idx].category == want_category

                # 1) 名称本身就是标准名或别名（两侧去空白比对）
                idx = self._name_to_idx.get(key)
                if idx is not None and _accept(idx):
                    entry = self._terms[idx]
                    match.matched = True
                    match.exact = True
                    match.dict_code = entry.dict_code
                    match.term_code = entry.code
                    match.standard_term = entry.term
                else:
                    idxs = [
                        i
                        for i in (self._alias_to_idx.get(key) or [])
                        if _accept(i)
                    ] if built else []
                    if idxs:
                        entry = self._terms[idxs[0]]
                        match.matched = True
                        match.exact = True
                        match.dict_code = entry.dict_code
                        match.term_code = entry.code
                        match.standard_term = entry.term
                if not match.matched and built and surface_counts:
                    # 2) 名称是某标准词的子串且该词在文档中出现（变体→标准），
                    #    同类别内取最长标准词（去空白比对）。
                    best_idx, best_len = None, 0
                    for idx, count in surface_counts.items():
                        if not _accept(idx):
                            continue
                        standard = _norm(self._terms[idx].term)
                        if key and key in standard and len(standard) > best_len and count > 0:
                            best_idx, best_len = idx, len(standard)
                    if best_idx is not None:
                        entry = self._terms[best_idx]
                        match.matched = True
                        match.dict_code = entry.dict_code
                        match.term_code = entry.code
                        match.standard_term = entry.term
                if match.matched:
                    match.doc_frequency = surface_counts.get(
                        self._name_to_idx.get(_norm(match.standard_term), -1), 0
                    )
            results[node["id"]] = match
        return results
