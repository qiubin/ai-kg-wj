"""Differential diagnosis rule drafter (`DISEASE_HAS_DIFFERENTIAL` -> `generated_rules`).

Generates structured (`A -> B`) differential rules separated from suspected rules:
- Applies hard quality gates against empty, generic stop-word, and parent/self edges
- Anchors `SUPPORT_TARGET` / `RULE_OUT_TARGET` leaves to standardized dictionary/KG
  vocabularies (`nlp_lexicon_terms`, `dict_synonyms`, `kg_nodes`) and target disease
  `basis_standards`, preventing free-text clinical prose from becoming unmatchable
  pseudo-indicators in downstream CDSS execution
- Preserves full clinical differential prose in `diff_summary` for physician display
- Protects `SUGGEST_TEST` quota from `key_tests` so actionable workup checks are not
  crowded out; skips drafting when neither standardized indicators nor valid checks exist
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
from typing import Any

from app.services.judgment import judgment_text, unsafe_measure
from app.services.rule_evidence import explicit_exclusion

logger = logging.getLogger("zoe-cdss")

_LLM_TIMEOUT = 45
_NON_DISEASE_STOPWORDS = frozenset({
    "损伤", "创伤", "外伤", "感染", "炎症", "病变", "异常", "疾病", "症状", "并发症",
    "药物因素", "遗传因素", "环境因素", "其他因素", "继发因素",
})
_SUGGEST_TEST_TAIL_RE = re.compile(
    r"(?:等(?:影像学|辅助|实验室|相关)?检查|见[^，,；;。]*|可确诊|明确诊断|协助诊断|鉴别诊断|评估.*)$"
)
_PAREN_RE = re.compile(r"[（(][^）)]*[）)]")
_NEG_CUE_RE = re.compile(r"(?:^|(?<![不]))(?:阴性|正常|未见|无明显|无[^，,；;。]{0,4}(?:病变|梗阻|异常))")
_EXCLUDE_NOISE_RE = re.compile(r"(?:^不出现|演变规律|引起的胸痛|类似.*症状|其他|等)$")
_DIRECTION_SUFFIX_RE = re.compile(r"(?:明显升高|升高|增高|高于正常)$")
_LOW_DIRECTION_RE = re.compile(r"(?:明显降低|降低|减低|减少|下降|低于正常)")
_SYMPTOM_CUES = (
    "痛", "热", "咳", "喘", "悸", "晕", "汗", "呕", "吐", "泻", "黑便",
    "休克", "昏迷", "水肿", "紫绀", "发绀", "呼吸困难", "压痛", "触痛",
    "摩擦音", "呼吸音", "啰音", "杂音", "低氧", "低血压", "色素沉着",
)
_LAB_CUES = (
    "蛋白", "酶", "二聚体", "胆红素", "淀粉酶", "脂肪酶", "白细胞", "血红蛋白",
    "血小板", "肌酐", "尿素", "钠肽", "bnp", "nt-probnp", "pct", "crp", "血气", "氧分压",
    "转铁蛋白", "铁蛋白", "乳酸", "丙酮酸",
)
# Narrative/prose cues that indicate a descriptive sentence rather than a matchable clinical indicator
_NARRATIVE_CLAUSE_RE = re.compile(
    r"(?:可见|可以被|可以|常达|主要表现|多表现|多为|常为|通常|一般无|一般|患者|合并|累及|分布|"
    r"属于|引起|所致|逆转|进展|遗传|家族史|病史|染色|需除外|需行|可确诊|早期|晚期|特征性|"
    r"系统性|以上|以下|超过|左右|约\d|%|mm|cm|mV|为著|呈|但以|而不|相对较|多见|常见|为主|如)"
)
_NARRATIVE_TEST_RE = re.compile(
    r"(?:采集|观察|逆转|是否|染色|见[^，,；;。]{1,}|可确诊|详细|停药|评估|负荷|病史)"
)
_VALID_TEST_SUFFIX_RE = re.compile(
    r"(?:检查|造影|活检|超声|超声心动图|心电图|CT|MRI|CMR|CTPA|CTA|检测|显像|扫描|测序|监测|导管|试验|筛查|分析)$",
    re.IGNORECASE,
)
# Device / procedure names that occasionally leak into unreviewed ExamBasis nodes
_EXAM_DEVICE_NOISE_RE = re.compile(r"(?:^12导联心电图|超声心电图|心电图和|评估.*指标|测LVOTG)")
_ANCHOR_COMPARE_PREFIX_RE = re.compile(r"^(?:而|但|与)")
# Imaging / echocardiography metrics sometimes miscategorized under lab_subitem in hospital lexicons
_EXAM_METRIC_OVERRIDES = frozenset({
    "lvef", "lvotg", "lvot", "lvoto", "lge", "sam征", "e/e'", "室壁厚度", "室间隔厚度", "左心室射血分数",
})


def _is_disease_like(norm: str, disease_norms: set[str]) -> bool:
    if not norm:
        return False
    if norm in disease_norms:
        return True
    if len(norm) >= 3 and norm.endswith("病") and norm[:-1] in disease_norms:
        return True
    if len(norm) >= 2 and (norm + "病") in disease_norms:
        return True
    return False


def _same_disease_surface(name: str, target_name: str) -> bool:
    n_norm = _norm_code(name)
    t_norm = _norm_code(target_name)
    if not n_norm or not t_norm:
        return False
    if n_norm == t_norm:
        return True
    if len(n_norm) >= 3 and n_norm.endswith("病") and n_norm[:-1] == t_norm:
        return True
    if len(t_norm) >= 3 and t_norm.endswith("病") and t_norm[:-1] == n_norm:
        return True
    return False


def _norm_code(name: str) -> str:
    return re.sub(r"\s+", "", str(name or "")).lower()


def _json_obj(raw: Any) -> dict[str, Any]:
    if isinstance(raw, dict):
        return raw
    try:
        parsed = json.loads(raw or "{}")
        return parsed if isinstance(parsed, dict) else {}
    except (TypeError, ValueError):
        return {}


def _json_list(raw: Any) -> list[Any]:
    if isinstance(raw, list):
        return raw
    try:
        parsed = json.loads(raw or "[]")
        return parsed if isinstance(parsed, list) else []
    except (TypeError, ValueError):
        return []


def _resolve_node_code(code: Any, dict_code: Any, props: dict[str, Any]) -> str:
    return str(
        dict_code
        or code
        or props.get("code")
        or props.get("dictTermCode")
        or props.get("icd10")
        or ""
    ).strip()


def _is_parent_or_self_target(
    disease_name: str,
    target_name: str,
    disease_code: str,
    raw_target_code: str,
    overlap_points: str,
) -> bool:
    if target_name == disease_name:
        return True
    if raw_target_code and raw_target_code == disease_code:
        return True
    stripped_anchor = re.sub(r"(?:ST段抬高型|非ST段抬高型|梗阻性|非梗阻性)", "", disease_name)
    if target_name == stripped_anchor:
        return True
    if overlap_points == target_name:
        return True
    if len(target_name) >= 3 and target_name in disease_name:
        if raw_target_code and raw_target_code[:3] == disease_code[:3]:
            return True
    return False


def _looks_like_narrative_clause(name: str) -> bool:
    clean = str(name or "").strip()
    if not clean or len(clean) < 2 or len(clean) > 16:
        return True
    if _NARRATIVE_CLAUSE_RE.search(clean):
        return True
    return False


def _looks_like_narrative_test(name: str) -> bool:
    clean = str(name or "").strip()
    if not clean or len(clean) < 2 or len(clean) > 18:
        return True
    if _NARRATIVE_TEST_RE.search(clean):
        return True
    return False


def _load_vocabularies(conn: Any) -> dict[str, Any]:
    """Load standardized lookup tables for clinical findings (`basis`) and workup tests (`test`).

    Each map maps `norm_surface -> (item_kind, item_code, canonical_name, min_scan_len)`.
    - `basis`: `nlp_lexicon_terms` (`exam_basis`, `lab_subitem`, `symptom`, `lab`)
      + `dict_synonyms` + clean `kg_nodes` (`ExamBasis`, `LabBasis`, `Symptom`)
    - `test`: clean `kg_nodes` (`Check`, `LabCheck`) + `nlp_lexicon_terms` (`exam`, `lab`, `lab_subitem`)
      + `dict_synonyms`
    """
    basis: dict[str, tuple[str, str, str, int]] = {}
    test: dict[str, tuple[str, str, str, int]] = {}
    tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}

    def _put_basis(surface: str, kind: str, code: str, canonical: str, min_scan_len: int) -> None:
        norm = _norm_code(surface)
        if len(norm) < 2:
            return
        if norm not in basis:
            basis[norm] = (kind, code, canonical, min_scan_len)

    def _put_test(surface: str, kind: str, code: str, canonical: str, min_scan_len: int) -> None:
        norm = _norm_code(surface)
        if len(norm) < 2:
            return
        if norm not in test:
            test[norm] = (kind, code, canonical, min_scan_len)

    # 0. Collect standard disease names so disease comorbidities (e.g. 肝硬化/糖尿病)
    #    present in noisy hospital symptom dictionaries are not misclassified as symptoms.
    disease_norms: set[str] = set()
    if "nlp_lexicon_terms" in tables:
        for r in conn.execute("SELECT term FROM nlp_lexicon_terms WHERE category = 'disease'").fetchall():
            dn = _norm_code(r["term"])
            if len(dn) >= 2:
                disease_norms.add(dn)
    if "kg_nodes" in tables:
        for r in conn.execute("SELECT name FROM kg_nodes WHERE label = 'Disease' AND status != 'rejected'").fetchall():
            dn = _norm_code(r["name"])
            if len(dn) >= 2:
                disease_norms.add(dn)

    # 1. Standard dictionary terms (`nlp_lexicon_terms`)
    #    basis ONLY accepts pure evidence categories: exam_basis / lab_subitem / symptom
    #    (never raw `lab` order names like 基因检测/血常规, and never disease names disguised as symptom)
    if "nlp_lexicon_terms" in tables:
        cat_rows = conn.execute(
            "SELECT category, code, term, synonyms_json FROM nlp_lexicon_terms "
            "WHERE category IN ('exam_basis', 'lab_subitem', 'symptom', 'lab', 'exam') "
            "ORDER BY CASE category "
            "  WHEN 'exam_basis' THEN 1 WHEN 'lab_subitem' THEN 2 WHEN 'symptom' THEN 3 "
            "  WHEN 'exam' THEN 4 ELSE 5 END"
        ).fetchall()
        for r in cat_rows:
            cat = str(r["category"] or "").lower()
            term = str(r["term"] or "").strip()
            if not term or len(term) < 2:
                continue
            code = str(r["code"] or "").strip() or _norm_code(term)
            syns = [str(s).strip() for s in _json_list(r["synonyms_json"]) if str(s or "").strip()]
            surfaces = [term, *syns]
            if cat == "exam_basis":
                for s in surfaces:
                    _put_basis(s, "exam", code, term, 3)
            elif cat == "lab_subitem":
                eff_kind = "exam" if _norm_code(term) in _EXAM_METRIC_OVERRIDES else "lab"
                for s in surfaces:
                    _put_basis(s, eff_kind, code, term, 3)
                    if eff_kind == "lab":
                        _put_test(s, "lab", code, term, 4)
            elif cat == "lab":
                for s in surfaces:
                    _put_test(s, "lab", code, term, 4)
            elif cat == "symptom":
                if _is_disease_like(_norm_code(term), disease_norms):
                    continue
                for s in surfaces:
                    if _is_disease_like(_norm_code(s), disease_norms):
                        continue
                    _put_basis(s, "symptom", code, term, 4)
            elif cat == "exam":
                for s in surfaces:
                    _put_test(s, "exam", code, term, 4)

    # 2. Local curated synonyms (`dict_synonyms`)
    if "dict_synonyms" in tables:
        syn_rows = conn.execute(
            "SELECT category, target_code, target_term, synonym FROM dict_synonyms "
            "WHERE enabled = 1 AND category IN ('exam_basis', 'lab_subitem', 'symptom', 'lab', 'exam')"
        ).fetchall()
        for r in syn_rows:
            cat = str(r["category"] or "").lower()
            target_term = str(r["target_term"] or "").strip()
            syn = str(r["synonym"] or "").strip()
            code = str(r["target_code"] or "").strip() or _norm_code(target_term or syn)
            if not syn or not target_term:
                continue
            if cat == "exam_basis":
                _put_basis(syn, "exam", code, target_term, 3)
            elif cat == "lab_subitem":
                _put_basis(syn, "lab", code, target_term, 3)
                _put_test(syn, "lab", code, target_term, 4)
            elif cat == "lab":
                _put_test(syn, "lab", code, target_term, 4)
            elif cat == "symptom":
                if _is_disease_like(_norm_code(target_term), disease_norms) or _is_disease_like(_norm_code(syn), disease_norms):
                    continue
                _put_basis(syn, "symptom", code, target_term, 4)
            elif cat == "exam":
                _put_test(syn, "exam", code, target_term, 4)

    # 3. Clean graph nodes (`kg_nodes`) — fill terms not yet present in hospital dictionary
    if "kg_nodes" in tables:
        node_rows = conn.execute(
            "SELECT label, name, code, dict_term_code, properties_json "
            "FROM kg_nodes WHERE status != 'rejected' "
            "AND label IN ('ExamBasis', 'LabBasis', 'Symptom', 'Check', 'LabCheck')"
        ).fetchall()
        for r in node_rows:
            lbl = str(r["label"] or "")
            name = str(r["name"] or "").strip()
            if not name or len(name) < 2:
                continue
            explicit_code = _resolve_node_code(r["code"], r["dict_term_code"], _json_obj(r["properties_json"]))
            code = explicit_code or _norm_code(name)
            if lbl in ("ExamBasis", "LabBasis", "Symptom"):
                if not explicit_code and (_looks_like_narrative_clause(name) or _EXAM_DEVICE_NOISE_RE.search(name)):
                    continue
                kind = "symptom" if lbl == "Symptom" else ("lab" if lbl == "LabBasis" else "exam")
                min_len = 3 if lbl in ("ExamBasis", "LabBasis") else 4
                _put_basis(name, kind, code, name, min_len)
            elif lbl in ("Check", "LabCheck"):
                if not explicit_code and _looks_like_narrative_test(name):
                    continue
                kind = "lab" if lbl == "LabCheck" else "exam"
                _put_test(name, kind, code, name, 3)

    return {
        "basis": basis,
        "test": test,
        "has_basis_dict": bool(basis),
        "has_test_dict": bool(test),
    }


def _load_dict_lookup(conn: Any) -> dict[str, tuple[str, str]]:
    """Backward-compatible wrapper returning normalized-name -> (item_kind, item_code)."""
    vocab = _load_vocabularies(conn)
    out: dict[str, tuple[str, str]] = {}
    for norm, (kind, code, _canon, _min_len) in vocab["basis"].items():
        out[norm] = (kind, code)
    for norm, (kind, code, _canon, _min_len) in vocab["test"].items():
        out.setdefault(norm, (kind, code))
    return out


def _infer_kind_and_code(
    name: str,
    explicit_kind: str | None,
    dict_lookup: dict[str, tuple[str, str]],
) -> tuple[str, str]:
    norm = _norm_code(name)
    if norm in dict_lookup:
        found_kind, found_code = dict_lookup[norm]
        return (explicit_kind or found_kind, found_code)
    if explicit_kind in ("lab", "exam", "symptom"):
        return explicit_kind, norm
    lowered = name.lower()
    if any(cue in lowered for cue in _LAB_CUES):
        return "lab", norm
    if any(cue in lowered for cue in _SYMPTOM_CUES):
        return "symptom", norm
    return "exam", norm


def _anchor_basis_term(
    name: str,
    explicit_kind: str | None,
    basis_vocab: dict[str, tuple[str, str, str, int]],
) -> tuple[str, str, str] | None:
    """Resolve a candidate clinical finding name against standardized `basis_vocab`."""
    raw = _PAREN_RE.sub("", str(name or "")).strip()
    if not raw or len(raw) < 2:
        return None
    candidates = [raw]
    stripped_dir = _DIRECTION_SUFFIX_RE.sub("", raw).strip()
    stripped_dir = _LOW_DIRECTION_RE.sub("", stripped_dir).strip()
    stripped_dir = re.sub(r"(?:阳性|阴性|异常|明显)$", "", stripped_dir).strip()
    if stripped_dir and stripped_dir != raw:
        candidates.append(stripped_dir)
    for cand in candidates:
        hit = basis_vocab.get(_norm_code(cand))
        if hit is not None:
            found_kind, found_code, canonical, _ = hit
            return (explicit_kind or found_kind, found_code, canonical)
    return None


def _scan_vocab_in_clause(
    clause: str,
    vocab: dict[str, tuple[str, str, str, int]],
    *,
    excluded_texts: tuple[str, ...] = (),
    max_hits: int = 3,
) -> list[tuple[str, str, str, int, int]]:
    """Find non-overlapping standardized dictionary terms inside a clause (longest-first)."""
    norm_clause = _norm_code(clause)
    if len(norm_clause) < 3 or not vocab:
        return []
    excl_norms = [_norm_code(t) for t in excluded_texts if t]
    max_win = min(len(norm_clause), 16)
    occupied = [False] * len(norm_clause)
    hits: list[tuple[str, str, str, int, int]] = []
    for win in range(max_win, 2, -1):
        for start in range(0, len(norm_clause) - win + 1):
            if any(occupied[start:start + win]):
                continue
            sub = norm_clause[start:start + win]
            entry = vocab.get(sub)
            if entry is None:
                continue
            kind, code, canonical, min_scan_len = entry
            if win < min_scan_len:
                continue
            # Do not extract a term that is merely part of anchor/target disease name or overlap
            if any(sub in ex for ex in excl_norms if ex):
                continue
            for idx in range(start, start + win):
                occupied[idx] = True
            hits.append((kind, code, canonical, start, start + win))
            if len(hits) >= max_hits:
                return hits
    return hits


def _clean_key_tests(raw_tests: str, test_vocab: dict[str, tuple[str, str, str, int]] | None = None) -> list[tuple[str, str, str]]:
    """Clean `key_tests` into standardized `(item_kind, item_code, item_name)` tuples."""
    vocab = test_vocab or {}
    has_dict = bool(vocab)
    results: list[tuple[str, str, str]] = []
    seen: set[str] = set()

    def _add(kind: str, code: str, label: str) -> None:
        key = _norm_code(code or label)
        if not key or key in seen:
            return
        seen.add(key)
        results.append((kind, code or key, label))

    for raw_token in re.split(r"[、,，；;\n]+", str(raw_tests or "")):
        token = _PAREN_RE.sub("", raw_token).strip()
        if not token or len(token) < 2:
            continue

        # 1) Exact match before stripping (keeps canonical compound names like "心导管和造影检查")
        direct = vocab.get(_norm_code(token))
        if direct is not None:
            k, c, canon, _ = direct
            _add("lab" if k == "lab" else "exam", c, canon)
            continue

        cleaned = _SUGGEST_TEST_TAIL_RE.sub("", token).strip()
        cleaned = re.sub(r"^(?:必要时行|可行|行|首选|建议行|建议)", "", cleaned).strip()
        if not cleaned or len(cleaned) < 2:
            continue

        direct_clean = vocab.get(_norm_code(cleaned))
        if direct_clean is not None:
            k, c, canon, _ = direct_clean
            _add("lab" if k == "lab" else "exam", c, canon)
            continue

        # 2) Split compound conjunctions like "超声心动图和CMR检查" / "心肌或骨骼肌活检"
        sub_tokens = [s.strip() for s in re.split(r"(?:和|及|与|或|/)", cleaned) if s.strip()]
        if len(sub_tokens) > 1:
            matched_any = False
            for sub in sub_tokens:
                sub_clean = _SUGGEST_TEST_TAIL_RE.sub("", sub).strip()
                hit = vocab.get(_norm_code(sub_clean))
                if hit is not None:
                    k, c, canon, _ = hit
                    _add("lab" if k == "lab" else "exam", c, canon)
                    matched_any = True
                elif not has_dict and not _looks_like_narrative_test(sub_clean) and len(sub_clean) >= 2:
                    kind = "lab" if any(cue in sub_clean.lower() for cue in _LAB_CUES) else "exam"
                    _add(kind, _norm_code(sub_clean), sub_clean)
                    matched_any = True
            if matched_any:
                continue

        # 3) Substring scan against `test_vocab` for noisy phrases like "超声心动图和CMR检查见瓣下隔膜可确诊"
        # Skip pathology-staining clauses ("乙酰胆碱酯酶染色") so enzyme lab codes aren't falsely extracted from stains
        if has_dict:
            if "染色" not in token:
                scanned = _scan_vocab_in_clause(token, vocab, max_hits=3)
                if scanned:
                    for k, c, canon, _, _ in scanned:
                        _add("lab" if k == "lab" else "exam", c, canon)
                    continue
            # Unanchored: only keep concise standard-looking workup test names (no prose/staining)
            if not _looks_like_narrative_test(cleaned) and len(cleaned) <= 14 and _VALID_TEST_SUFFIX_RE.search(cleaned):
                kind = "lab" if any(cue in cleaned.lower() for cue in _LAB_CUES) else "exam"
                _add(kind, _norm_code(cleaned), cleaned)
        else:
            if not _looks_like_narrative_test(cleaned):
                kind = "lab" if any(cue in cleaned.lower() for cue in _LAB_CUES) else "exam"
                _add(kind, _norm_code(cleaned), cleaned)

    return results


def _clause_mentions_anchor(clause: str, disease_name: str) -> bool:
    """Detect clauses comparing back to anchor disease A (e.g. '而HCM多为非对称性肥厚')."""
    if not clause:
        return False
    if _ANCHOR_COMPARE_PREFIX_RE.search(clause):
        if disease_name and disease_name in clause:
            return True
        if re.search(r"(?:^而|^但).{0,6}(?:HCM|STEMI|NSTEMI|AMI|本病|前者)", clause, re.IGNORECASE):
            return True
    return False


def _collect_overlap_keys(
    overlap_points: str,
    basis_vocab: dict[str, tuple[str, str, str, int]],
) -> set[str]:
    """Resolve canonical codes/names mentioned in `overlap_points` so shared findings
    (e.g. overlap='左心室壁肥厚' vs canonical='左心室壁增厚') are never emitted as differential cues."""
    keys: set[str] = set()
    if not overlap_points:
        return keys
    for raw_clause in re.split(r"[，,；;。、\n]+", str(overlap_points)):
        clause = raw_clause.strip()
        if len(clause) < 2:
            continue
        keys.add(_norm_code(clause))
        if basis_vocab:
            anchored = _anchor_basis_term(clause, None, basis_vocab)
            if anchored is not None:
                _, code, canon = anchored
                keys.add(_norm_code(code))
                keys.add(_norm_code(canon))
            for _, code, canon, _, _ in _scan_vocab_in_clause(clause, basis_vocab, max_hits=4):
                keys.add(_norm_code(code))
                keys.add(_norm_code(canon))
    return {k for k in keys if len(k) >= 2}


def _extract_diff_leaves_deterministic(
    diff_points: str,
    dict_lookup: dict[str, tuple[str, str]] | dict[str, Any],
    *,
    disease_name: str = "",
    target_name: str = "",
    overlap_points: str = "",
) -> list[dict[str, Any]]:
    """Extract clinical finding leaves from `diff_points`.

    - When standardized vocabulary (`basis`) is available (real DB), ONLY emits terms
      anchored to the vocabulary so free-text prose never becomes unmatchable leaves.
    - When vocabulary is empty (isolated unit tests), falls back to concise non-narrative
      term extraction while rejecting long descriptive sentences.
    """
    if isinstance(dict_lookup, dict) and "basis" in dict_lookup:
        basis_vocab: dict[str, tuple[str, str, str, int]] = dict_lookup["basis"]
        has_dict = bool(dict_lookup.get("has_basis_dict"))
    else:
        basis_vocab = {
            k: (v[0], v[1], k, 3) for k, v in (dict_lookup or {}).items()
            if isinstance(v, tuple) and len(v) >= 2
        }
        has_dict = bool(basis_vocab)

    excluded_texts = (disease_name, target_name, overlap_points)
    overlap_keys = _collect_overlap_keys(overlap_points, basis_vocab)
    leaves: list[dict[str, Any]] = []
    for raw_clause in re.split(r"[，,；;。、\n]+", str(diff_points or "")):
        clause = raw_clause.strip()
        if not clause or len(clause) < 2 or _EXCLUDE_NOISE_RE.search(clause):
            continue
        if "前倾" in clause or "减轻" in clause or "对应导联镜像" in clause or "规律" in clause:
            continue
        if _clause_mentions_anchor(clause, disease_name):
            continue

        role = "SUPPORT_TARGET"
        direction = "POS"
        name = clause
        if _NEG_CUE_RE.search(clause) and not clause.startswith("低"):
            # Absence in a description does not imply exclusion of the target.
            if not re.search(r"(?:可|能|有助于|可辅助|可协助)(?:排除|除外)", clause):
                continue
            role = "RULE_OUT_TARGET"
            direction = "NEG"
            name = re.sub(r"(?:阴性|正常|未见异常|未见)$", "", clause).strip()
            if name.startswith("无明显"):
                name = name[3:].strip()
            elif name.startswith("无"):
                name = name[1:].strip()
        elif _DIRECTION_SUFFIX_RE.search(clause):
            direction = "HIGH"
            name = _DIRECTION_SUFFIX_RE.sub("", clause).strip()
        elif _LOW_DIRECTION_RE.search(clause):
            direction = "LOW"
            name = _LOW_DIRECTION_RE.sub("", clause).strip()
        name = re.sub(r"^(?:表现(?:为)?|可有|可伴|伴|合并|部分患者可闻及|心电图表现(?:为)?|心电图可有|心电图|有)", "", name).strip()
        name = re.sub(r"(?:明显|常见|多见)$", "", name).strip()
        name = _PAREN_RE.sub("", name).strip()
        if not name or len(name) < 2:
            continue

        if has_dict:
            anchored = _anchor_basis_term(name, None, basis_vocab)
            if anchored is not None:
                kind, code, canonical = anchored
                if _norm_code(canonical) in (_norm_code(target_name), _norm_code(disease_name)):
                    continue
                if overlap_points and (
                    _norm_code(canonical) in _norm_code(overlap_points)
                    or _norm_code(canonical) in overlap_keys
                    or _norm_code(code) in overlap_keys
                ):
                    continue
                leaf_dir = direction
                if kind != "lab" and leaf_dir in ("HIGH", "LOW"):
                    leaf_dir = "NEG" if role == "RULE_OUT_TARGET" else "POS"
                leaves.append(
                    {
                        "item_kind": kind,
                        "lab_code": code,
                        "lab_name": canonical,
                        "leaf_role": role,
                        "judgment": {"kind": "direction", "direction": leaf_dir},
                    }
                )
                continue

            # Clause itself wasn't an exact term: scan for embedded standard dictionary terms
            # (skip negated-context / pathology-staining clauses to avoid false substring hits like "乙酰胆碱酯酶染色" -> "胆碱酯酶")
            if "不累及" in clause or "不伴" in clause or "染色" in clause:
                continue
            for kind, code, canonical, _, _ in _scan_vocab_in_clause(
                clause, basis_vocab, excluded_texts=excluded_texts, max_hits=2
            ):
                if _norm_code(canonical) in overlap_keys or _norm_code(code) in overlap_keys:
                    continue
                leaf_dir = direction
                if kind != "lab" and leaf_dir in ("HIGH", "LOW"):
                    leaf_dir = "NEG" if role == "RULE_OUT_TARGET" else "POS"
                leaves.append(
                    {
                        "item_kind": kind,
                        "lab_code": code,
                        "lab_name": canonical,
                        "leaf_role": role,
                        "judgment": {"kind": "direction", "direction": leaf_dir},
                    }
                )
            continue

        # Fallback when no dictionary table is seeded (isolated tests): reject prose sentences
        if _looks_like_narrative_clause(name):
            continue
        kind, code = _infer_kind_and_code(name, None, {})
        if kind != "lab" and direction in ("HIGH", "LOW"):
            direction = "POS" if role != "RULE_OUT_TARGET" else "NEG"
        leaves.append(
            {
                "item_kind": kind,
                "lab_code": code,
                "lab_name": name,
                "leaf_role": role,
                "judgment": {"kind": "direction", "direction": direction},
            }
        )
    return leaves


async def _extract_diff_leaves_via_llm(
    llm: Any,
    disease_name: str,
    target_name: str,
    diff_points: str,
    evidence_text: str,
    vocab: dict[str, Any],
    *,
    overlap_points: str = "",
) -> list[dict[str, Any]]:
    if llm is None or not diff_points.strip():
        return []
    basis_vocab: dict[str, tuple[str, str, str, int]] = vocab.get("basis") or {}
    test_vocab: dict[str, tuple[str, str, str, int]] = vocab.get("test") or {}
    has_basis_dict = bool(vocab.get("has_basis_dict"))
    has_test_dict = bool(vocab.get("has_test_dict"))

    system = (
        "你是临床鉴别诊断规则专家。从鉴别要点和指南原文中拆解出可结构化、可与检验依据/检查依据/症状字典对码的证据项。\n"
        "只返回 JSON：{\"items\":[{\"item_name\":str,\"item_kind\":\"exam|lab|symptom\","
        "\"leaf_role\":\"SUPPORT_TARGET|RULE_OUT_TARGET\",\"direction\":\"POS|NEG|HIGH|LOW\"}]}\n"
        "严格约束：\n"
        "- SUPPORT_TARGET：患者出现该具体检查异常（检查依据）、检验指标异常（检验依据）或临床症状/体征时倾向考虑待鉴别疾病 B\n"
        "- RULE_OUT_TARGET：仅在原文明示该结果可排除 B 时使用。B 常不伴某表现不能用于排除 B\n"
        "- 严禁输出单纯的检查/检验项目名称（如 超声心动图、心电图、胸部CT、基因检测），也严禁输出其他疾病名（如 肝硬化、糖尿病）充当症状\n"
        "- item_name 必须是简短的标准临床术语（2-12字，如 PR段压低、左心室高电压、D-二聚体、心包摩擦音、皮肤色素沉着）\n"
        "- 严禁输出长句子、病理染色/电镜形态描述、遗传方式（如X连锁显性遗传）、流行病学比例或数值叙述句；"
        "若原文只有文字描述没有可结构化指标，返回空数组 items:[]。"
    )
    user = (
        f"当前疑似主病 A：{disease_name}\n"
        f"待鉴别疾病 B：{target_name}\n"
        f"鉴别要点：{diff_points}\n"
        f"原文依据：{evidence_text[:600]}"
    )
    try:
        data = await asyncio.wait_for(
            llm.chat_json(user, system=system, temperature=0.0, max_tokens=512),
            timeout=_LLM_TIMEOUT,
        )
    except Exception as exc:
        logger.warning("differential rule LLM extraction skipped %s->%s: %s", disease_name, target_name, exc)
        return []
    raw_items = data.get("items") if isinstance(data, dict) else None
    if not isinstance(raw_items, list):
        return []
    out: list[dict[str, Any]] = []
    overlap_norm = _norm_code(overlap_points)
    overlap_keys = _collect_overlap_keys(overlap_points, basis_vocab)
    source_norm = _norm_code(f"{diff_points} {evidence_text}")
    for entry in raw_items[:8]:
        if not isinstance(entry, dict):
            continue
        name = str(entry.get("item_name") or "").strip()
        if not name or len(name) < 2 or len(name) > 20:
            continue
        # Anti-hallucination grounding check: item must be mentioned in diff_points or evidence_text
        raw_clean = _PAREN_RE.sub("", name).strip()
        stripped_clean = re.sub(r"(?:升高|增高|降低|减低|阳性|阴性|正常|异常)$", "", raw_clean).strip()
        source_combined = f"{diff_points} {evidence_text}"
        if source_norm and not _finding_matches_sentence(source_combined, raw_clean, stripped_clean):
            continue
        role = str(entry.get("leaf_role") or "SUPPORT_TARGET").strip().upper()
        if role not in ("SUPPORT_TARGET", "RULE_OUT_TARGET", "SUGGEST_TEST"):
            role = "SUPPORT_TARGET"
        raw_kind = str(entry.get("item_kind") or "").strip().lower() or None
        valid_explicit_kind = raw_kind if raw_kind in ("lab", "exam", "symptom") else None

        if role == "SUGGEST_TEST":
            if _looks_like_narrative_test(name):
                continue
            anchored_test = test_vocab.get(_norm_code(_PAREN_RE.sub("", name).strip()))
            if anchored_test is not None:
                t_kind, t_code, t_canon, _ = anchored_test
                kind = "lab" if t_kind == "lab" else "exam"
                code, canon_name = t_code, t_canon
            elif has_test_dict:
                if not _VALID_TEST_SUFFIX_RE.search(name) or len(name) > 14:
                    continue
                kind = "lab" if valid_explicit_kind == "lab" else "exam"
                code, canon_name = _norm_code(name), name
            else:
                kind = "lab" if valid_explicit_kind == "lab" else "exam"
                code, canon_name = _norm_code(name), name
            direction = "POS"
        else:
            anchored = _anchor_basis_term(name, valid_explicit_kind, basis_vocab)
            if anchored is not None:
                kind, code, canon_name = anchored
            elif has_basis_dict:
                # Real dictionary exists: refuse unanchored free-text indicators that CDSS cannot match
                continue
            else:
                if _looks_like_narrative_clause(name):
                    continue
                kind, code = _infer_kind_and_code(name, valid_explicit_kind, {})
                canon_name = name
            if overlap_norm and (
                _norm_code(canon_name) in overlap_norm
                or _norm_code(canon_name) in overlap_keys
                or _norm_code(code) in overlap_keys
            ):
                continue
            direction = str(entry.get("direction") or ("NEG" if role == "RULE_OUT_TARGET" else "POS")).strip().upper()
            if direction not in ("POS", "NEG", "HIGH", "LOW"):
                direction = "NEG" if role == "RULE_OUT_TARGET" else "POS"
            if kind != "lab" and _norm_code(canon_name) not in _EXAM_METRIC_OVERRIDES and direction in ("HIGH", "LOW"):
                direction = "NEG" if role == "RULE_OUT_TARGET" else "POS"

        out.append(
            {
                "item_kind": kind,
                "lab_code": code,
                "lab_name": canon_name,
                "leaf_role": role,
                "judgment": {"kind": "direction", "direction": direction},
            }
        )
    return out


def _target_unique_basis_leaves(
    conn: Any,
    anchor_code: str,
    target_code: str,
    *,
    limit: int = 2,
) -> list[dict[str, Any]]:
    """Optionally borrow high-specificity basis standards unique to target disease B."""
    if not target_code:
        return []
    tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
    if "basis_standards" not in tables:
        return []
    anchor_items = {
        str(r["item_code"]).lower()
        for r in conn.execute(
            "SELECT item_code FROM basis_standards WHERE disease_code = ? AND status != 'rejected'",
            (anchor_code,),
        ).fetchall()
    }
    rows = conn.execute(
        "SELECT id, edge_id, item_kind, item_code, item_name, judgment_json, evidence_text, source_name "
        "FROM basis_standards WHERE disease_code = ? AND status != 'rejected' "
        "ORDER BY CASE WHEN status = 'active' THEN 0 ELSE 1 END, updated_at DESC",
        (target_code,),
    ).fetchall()
    out: list[dict[str, Any]] = []
    for r in rows:
        code = str(r["item_code"] or "").strip()
        if not code or code.lower() in anchor_items:
            continue
        judgment = _json_obj(r["judgment_json"])
        if not judgment.get("kind"):
            continue
        out.append(
            {
                "item_kind": str(r["item_kind"] or "lab"),
                "lab_code": code,
                "lab_name": str(r["item_name"] or code),
                "edge_id": str(r["edge_id"] or ""),
                "standard_id": str(r["id"]),
                "leaf_role": "SUPPORT_TARGET",
                "judgment": judgment,
                "evidence_text": str(r["evidence_text"] or "").strip(),
                "source_name": str(r["source_name"] or "").strip(),
            }
        )
        if len(out) >= limit:
            break
    return out


def _finding_matches_sentence(sentence: str, finding: str, alt_surface: str = "") -> bool:
    norm_sent = _norm_code(sentence)
    for cand in (finding, alt_surface):
        nf = _norm_code(cand)
        if not nf:
            continue
        if nf in norm_sent:
            return True
        # Allow modality-prefixed findings such as "心电图低电压" -> "心电图表现为低电压"
        for prefix in ("心电图", "超声心动图", "超声", "心脏磁共振", "cmr"):
            if nf.startswith(prefix) and len(nf) - len(prefix) >= 3:
                core = nf[len(prefix):]
                if prefix in norm_sent and core in norm_sent:
                    return True
    return False


def _target_subsection_quote(content: str, target: str, finding: str, *, alt_surface: str = "") -> str:
    """Locate a finding strictly inside a numbered/itemized subsection titled with `target`."""
    norm_target = _norm_code(target)
    if not norm_target or norm_target not in _norm_code(content):
        return ""
    heading_re = re.compile(r"(?m)(?:^\s*\d+(?:\.\d+)+[ \t]+[^\n]{2,48}|(?:^|\n)\s*[（(]\d+[）)][^\n：:]{1,36}[：:])")
    matches = list(heading_re.finditer(content))
    for i, m in enumerate(matches):
        if norm_target not in _norm_code(m.group(0)):
            continue
        sub_start = m.start()
        sub_end = matches[i + 1].start() if i + 1 < len(matches) else len(content)
        subsection = content[sub_start:sub_end]
        for sentence in re.split(r"(?<=[。！？；])", subsection):
            if _finding_matches_sentence(sentence, finding, alt_surface):
                return sentence.strip()
    return ""


def _local_finding_quote(
    content: str,
    anchor: str,
    target: str,
    finding: str,
    *,
    alt_surface: str = "",
) -> str:
    """Recover a nearby finding within the same disease subsection without crossing boundaries."""
    from app.services.evidence_aligner import align_in_text

    if not anchor or not finding or not target:
        return ""
    norm_target = _norm_code(target)
    if norm_target not in _norm_code(content):
        return ""
    match = align_in_text(content, anchor)
    if not match or match[3] == "fuzzy":
        return _target_subsection_quote(content, target, finding, alt_surface=alt_surface)
    start, end = match[:2]

    # Locate subsection boundaries around `anchor` (never cross numbered headings or `(2)` items).
    boundary_re = re.compile(r"(?:[（(]\d+[）)]|\n\s*\d+(?:\.\d+)+\s+)")
    pre_window_start = max(0, start - 360)
    pre_slice = content[pre_window_start:start]
    pre_hits = list(boundary_re.finditer(pre_slice))
    sub_start = pre_window_start + pre_hits[-1].start() if pre_hits else pre_window_start

    post_slice = content[end:end + 850]
    post_hit = boundary_re.search(post_slice)
    sub_end = end + post_hit.start() if post_hit else min(len(content), end + 850)

    # Target disease must anchor either `anchor` itself or the current subsection header/lead-in.
    if norm_target not in _norm_code(anchor) and norm_target not in _norm_code(content[sub_start:end]):
        return ""

    # 1) Prefer sentences following `anchor` within the same subsection (preserves original span shape).
    tail = content[end:sub_end]
    cursor = end
    for sentence in re.split(r"(?<=[。！？；])", tail):
        cursor += len(sentence)
        if _finding_matches_sentence(sentence, finding, alt_surface):
            return content[start:cursor].strip()

    # 2) Also check earlier sentences within the same target subsection.
    head = content[sub_start:start]
    for sentence in re.split(r"(?<=[。！？；])", head):
        if _finding_matches_sentence(sentence, finding, alt_surface):
            return sentence.strip()
    return ""


async def generate_differential_drafts(
    service: Any,
    *,
    doc_id: str | None = None,
    disease_code: str | None = None,
    edge_ids: set[str] | None = None,
    local_only: bool = False,
    diseases_out: set[str] | None = None,
) -> dict[str, int]:
    """Draft differential rules from active DISEASE_HAS_DIFFERENTIAL edges."""
    cfg = service.category_configs.get_config("differential")
    constraints = cfg.get("constraints") or {}
    enabled_kinds = {str(k).lower() for k in (cfg.get("enabled_item_kinds") or ["exam", "lab", "symptom"])}
    include_suggest_tests = bool(constraints.get("include_suggest_tests", False))
    min_leaves = max(1, int(constraints.get("min_leaves") or 1))
    max_leaves = max(min_leaves, int(constraints.get("max_leaves") or 8))
    max_per_disease = max(1, int(constraints.get("max_rules_per_disease") or 10))
    filter_dirty = bool(constraints.get("filter_empty_or_self_edges", True))
    require_human_must = bool(constraints.get("require_human_review_for_must_rule_out", True))

    stats = {"diseases": 0, "candidates": 0, "created": 0, "staled": 0, "skipped": 0}
    if edge_ids is not None and not edge_ids:
        return stats
    local_only = bool(doc_id and (local_only or edge_ids is not None))
    with service.db.connect() as conn:
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
        if "kg_relationships" not in tables or "kg_nodes" not in tables:
            return stats
        has_rel_sources = "kg_rel_sources" in tables
        sql = (
            "SELECT r.id AS edge_id, r.doc_id, r.properties_json, r.evidence_json, "
            "       s.name AS disease_name, s.code AS disease_code, s.dict_term_code AS disease_dict_code, "
            "       s.properties_json AS sprops, "
            "       t.name AS target_name, t.label AS target_label, t.code AS target_code, "
            "       t.dict_term_code AS target_dict_code, t.properties_json AS tprops "
            "FROM kg_relationships r "
            "JOIN kg_nodes s ON s.id = r.start_node_id "
            "JOIN kg_nodes t ON t.id = r.end_node_id "
            "WHERE r.status = 'active' AND kg_supported(r.evidence_json, r.relation_type, r.doc_id, r.start_node_name, r.end_node_name, r.properties_json) AND UPPER(r.relation_type) = 'DISEASE_HAS_DIFFERENTIAL' "
            "AND s.status != 'rejected' AND t.status != 'rejected'"
        )
        params: list[Any] = []
        if doc_id:
            if has_rel_sources:
                sql += " AND (r.doc_id = ? OR EXISTS (SELECT 1 FROM kg_rel_sources rs WHERE rs.rel_id = r.id AND rs.doc_id = ?))"
                params.extend([doc_id, doc_id])
            else:
                sql += " AND r.doc_id = ?"
                params.append(doc_id)
        if edge_ids is not None:
            sql += " AND r.id IN (SELECT value FROM json_each(?))"
            params.append(json.dumps(sorted(edge_ids)))
        raw_rows = conn.execute(sql, params).fetchall()
        if not raw_rows:
            return stats
        source_sql = (
            "SELECT properties_json, evidence_json, status, kg_supported(evidence_json, '') AS supported FROM kg_rel_sources "
            "WHERE rel_id = ? AND doc_id = ?"
        )
        vocab = _load_vocabularies(conn)
        grouped: dict[tuple[str, str], dict[str, Any]] = {}
        for r in raw_rows:
            rel_props_raw = r["properties_json"]
            rel_ev_raw = r["evidence_json"]
            row_doc_id = r["doc_id"]
            if local_only and doc_id and has_rel_sources:
                source = conn.execute(source_sql, (r["edge_id"], doc_id)).fetchone()
                if source is not None:
                    if str(source["status"] or "") != "active" or not source["supported"]:
                        continue
                    rel_props_raw = source["properties_json"] if source["properties_json"] is not None else rel_props_raw
                    rel_ev_raw = source["evidence_json"] if source["evidence_json"] is not None else rel_ev_raw
                elif r["doc_id"] != doc_id:
                    continue
                row_doc_id = doc_id
            props = _json_obj(rel_props_raw)
            sprops = _json_obj(r["sprops"])
            tprops = _json_obj(r["tprops"])
            d_code = _resolve_node_code(r["disease_code"], r["disease_dict_code"], sprops)
            d_name = str(r["disease_name"] or d_code).strip()
            t_name = str(r["target_name"] or "").strip()
            raw_t_code = _resolve_node_code(r["target_code"], r["target_dict_code"], tprops)
            if disease_code and d_code != disease_code:
                continue
            if not d_code or not t_name:
                continue
            overlap_points = str(props.get("overlap_points") or "").strip()
            if filter_dirty:
                if t_name in _NON_DISEASE_STOPWORDS or t_name.endswith("因素"):
                    continue
                if _is_parent_or_self_target(d_name, t_name, d_code, raw_t_code, overlap_points):
                    continue
            diff_points = str(props.get("diff_points") or "").strip()
            key_tests = str(props.get("key_tests") or "").strip()
            if filter_dirty and not diff_points and not (include_suggest_tests and key_tests):
                continue
            t_code = raw_t_code or _norm_code(t_name)
            pair_key = (d_code, t_code)
            prio = "MUST_RULE_OUT" if str(props.get("priority") or "").upper() == "MUST_RULE_OUT" else "COMMON"
            ev_obj = _json_obj(rel_ev_raw)
            ev_text = str(props.get("evidence_text") or ev_obj.get("quote") or "").strip()
            src_name = str(props.get("source_name") or "").strip()
            bucket = grouped.setdefault(
                pair_key,
                {
                    "doc_id": row_doc_id,
                    "disease_code": d_code,
                    "disease_name": d_name,
                    "target_disease_code": t_code,
                    "target_disease_name": t_name,
                    "priority": prio,
                    "overlap_points_list": [],
                    "diff_points_list": [],
                    "key_tests_list": [],
                    "evidence_texts": [],
                    "source_names": [],
                    "edge_ids": [],
                },
            )
            if prio == "MUST_RULE_OUT":
                bucket["priority"] = "MUST_RULE_OUT"
            if r["edge_id"] and r["edge_id"] not in bucket["edge_ids"]:
                bucket["edge_ids"].append(r["edge_id"])
            if overlap_points and overlap_points not in bucket["overlap_points_list"]:
                bucket["overlap_points_list"].append(overlap_points)
            if diff_points and diff_points not in bucket["diff_points_list"]:
                bucket["diff_points_list"].append(diff_points)
            if key_tests and key_tests not in bucket["key_tests_list"]:
                bucket["key_tests_list"].append(key_tests)
            if ev_text and ev_text not in bucket["evidence_texts"]:
                bucket["evidence_texts"].append(ev_text)
            if src_name and src_name not in bucket["source_names"]:
                bucket["source_names"].append(src_name)

        target_basis_cache: dict[tuple[str, str], list[dict[str, Any]]] = {}
        source_texts: dict[str, list[str]] = {}
        if conn.execute("SELECT 1 FROM sqlite_master WHERE name='extraction_chunks'").fetchone():
            for entry in grouped.values():
                did = entry["doc_id"]
                if did and did not in source_texts:
                    source_texts[did] = [row[0] for row in conn.execute(
                        "SELECT content FROM extraction_chunks WHERE doc_id=? ORDER BY chunk_index", (did,)
                    )]
        for pair_key in grouped:
            anchor_c, target_c = pair_key
            target_basis_cache[pair_key] = _target_unique_basis_leaves(conn, anchor_c, target_c)

    if not grouped:
        return stats

    count_by_disease: dict[str, int] = {}
    diseases_seen: set[str] = set()
    ordered_pairs = sorted(
        grouped.values(),
        key=lambda item: (item["disease_code"], 0 if item["priority"] == "MUST_RULE_OUT" else 1, item["target_disease_name"]),
    )
    for bucket in ordered_pairs:
        d_code = bucket["disease_code"]
        if count_by_disease.get(d_code, 0) >= max_per_disease:
            continue
        merged_overlap = "；".join(bucket["overlap_points_list"])
        merged_diff = "；".join(bucket["diff_points_list"])
        merged_ev = bucket["evidence_texts"][0] if bucket["evidence_texts"] else ""
        src_name = bucket["source_names"][0] if bucket["source_names"] else ""

        llm_leaves = await _extract_diff_leaves_via_llm(
            service.llm,
            bucket["disease_name"],
            bucket["target_disease_name"],
            merged_diff,
            merged_ev,
            vocab,
            overlap_points=merged_overlap,
        )
        # True fallback: only run deterministic extraction when LLM is disabled or yielded nothing
        det_leaves = (
            []
            if llm_leaves
            else _extract_diff_leaves_deterministic(
                merged_diff,
                vocab,
                disease_name=bucket["disease_name"],
                target_name=bucket["target_disease_name"],
                overlap_points=merged_overlap,
            )
        )
        suggest_leaves: list[dict[str, Any]] = []
        if include_suggest_tests:
            for kt in bucket["key_tests_list"]:
                for t_kind, t_code, test_name in _clean_key_tests(kt, vocab.get("test")):
                    suggest_leaves.append(
                        {
                            "item_kind": t_kind if t_kind in ("lab", "exam") else "exam",
                            "lab_code": t_code,
                            "lab_name": test_name,
                            "leaf_role": "SUGGEST_TEST",
                            "raw_surface": kt,
                            "judgment": {"kind": "direction", "direction": "POS"},
                        }
                    )
        target_basis = target_basis_cache.get((d_code, bucket["target_disease_code"]), [])

        # Separate decision leaves (SUPPORT/RULE_OUT) from SUGGEST_TEST so suggest tests keep a protected quota
        decision_raw = [*target_basis, *[l for l in [*llm_leaves, *det_leaves] if str(l.get("leaf_role") or "").upper() != "SUGGEST_TEST"]]
        suggest_raw = [*[l for l in llm_leaves if str(l.get("leaf_role") or "").upper() == "SUGGEST_TEST"], *suggest_leaves]

        def _normalize_leaf(raw_leaf: dict[str, Any]) -> dict[str, Any] | None:
            role = str(raw_leaf.get("leaf_role") or "SUPPORT_TARGET").upper()
            kind = str(raw_leaf.get("item_kind") or "exam").lower()
            if role == "SUGGEST_TEST":
                if not include_suggest_tests or kind not in enabled_kinds:
                    return None
            elif kind not in enabled_kinds:
                return None
            code = str(raw_leaf.get("lab_code") or _norm_code(raw_leaf.get("lab_name") or "")).strip()
            name = str(raw_leaf.get("lab_name") or code).strip()
            if not code or not name:
                return None
            # 同义反复叶子：「HCM → 高血压」的鉴别条件是"出现高血压/高血压病"，剔除。
            if _same_disease_surface(name, bucket["target_disease_name"]):
                return None
            judgment = raw_leaf.get("judgment") or {"kind": "direction", "direction": "POS"}
            evidence = str(raw_leaf.get("evidence_text") or merged_ev)
            alt_surface = ""
            if role == "SUGGEST_TEST":
                # Keep a short surface token from key_tests if the canonical dict name is longer.
                raw_kt = str(raw_leaf.get("raw_surface") or "")
                for tok in re.split(r"[、,，；;\n]+", raw_kt):
                    clean_tok = _SUGGEST_TEST_TAIL_RE.sub("", _PAREN_RE.sub("", tok)).strip()
                    if clean_tok and (
                        _norm_code(clean_tok) in _norm_code(name)
                        or _norm_code(name) in _norm_code(clean_tok)
                    ):
                        alt_surface = clean_tok
                        break
            texts = source_texts.get(bucket["doc_id"])
            if texts and not raw_leaf.get("standard_id") and not _finding_matches_sentence(evidence, name, alt_surface):
                evidence = next((quote for text in texts if (quote := _local_finding_quote(
                    text, evidence, bucket["target_disease_name"], name, alt_surface=alt_surface,
                ))), "")
                if not evidence and role == "SUGGEST_TEST":
                    # A SUGGEST_TEST derived from key_tests may sit in the adjacent chunk of the same
                    # differential section; require the exact target + test surface in one local sentence.
                    for text in texts:
                        if _norm_code(bucket["target_disease_name"]) not in _norm_code(text):
                            continue
                        for sent in re.split(r"(?<=[。！？；])", text):
                            if _finding_matches_sentence(sent, name, alt_surface):
                                evidence = sent.strip()
                                break
                        if evidence:
                            break
                if not evidence:
                    return None
            if role == "RULE_OUT_TARGET" and not explicit_exclusion(evidence, name):
                return None
            if unsafe_measure(evidence, name, judgment):
                return None
            return {
                "item_kind": kind,
                "lab_code": code,
                "lab_name": name,
                "edge_id": str(raw_leaf.get("edge_id") or (bucket["edge_ids"][0] if bucket["edge_ids"] else "")),
                "standard_id": raw_leaf.get("standard_id"),
                "leaf_role": role,
                "judgment": judgment,
                "evidence_text": evidence,
                "source_name": str(raw_leaf.get("source_name") or src_name),
                "judgment_text": judgment_text(judgment),
            }

        dedup_decisions: list[dict[str, Any]] = []
        dedup_suggests: list[dict[str, Any]] = []
        seen_leaf_keys: set[tuple[str, str]] = set()
        for raw_leaf in decision_raw:
            norm_leaf = _normalize_leaf(raw_leaf)
            if norm_leaf is None:
                continue
            dk = (norm_leaf["leaf_role"], norm_leaf["lab_code"].lower())
            if dk in seen_leaf_keys:
                continue
            seen_leaf_keys.add(dk)
            dedup_decisions.append(norm_leaf)
        for raw_leaf in suggest_raw:
            norm_leaf = _normalize_leaf(raw_leaf)
            if norm_leaf is None:
                continue
            dk = (norm_leaf["leaf_role"], norm_leaf["lab_code"].lower())
            if dk in seen_leaf_keys:
                continue
            seen_leaf_keys.add(dk)
            dedup_suggests.append(norm_leaf)

        # Protect up to 3 slots for SUGGEST_TEST so actionable workup checks are never crowded out
        suggest_reserve = min(len(dedup_suggests), 3, max_leaves)
        decision_budget = max(0, max_leaves - suggest_reserve)
        picked_decisions = dedup_decisions[:decision_budget]
        remaining_slots = max_leaves - len(picked_decisions)
        picked_suggests = dedup_suggests[:remaining_slots]
        # If there are still spare slots and more decisions, top up
        spare = max_leaves - len(picked_decisions) - len(picked_suggests)
        if spare > 0 and len(dedup_decisions) > len(picked_decisions):
            picked_decisions.extend(dedup_decisions[len(picked_decisions):len(picked_decisions) + spare])

        combined_leaves = [*picked_decisions, *picked_suggests]
        for idx, lf in enumerate(combined_leaves, start=1):
            lf["group_no"] = idx

        if len(combined_leaves) < min_leaves:
            continue

        quality_flags: list[str] = []
        if bucket["priority"] == "MUST_RULE_OUT" and require_human_must:
            quality_flags.append("must_rule_out_requires_human_review")

        has_explicit_rule_out = any(
            lf.get("leaf_role") == "RULE_OUT_TARGET" for lf in picked_decisions
        )
        diff_tier = "confirm" if (len(picked_decisions) >= 2 or has_explicit_rule_out) else "early"
        diff_boost = 25 if diff_tier == "confirm" else 15

        rule_payload = {
            "doc_id": bucket["doc_id"],
            "disease_code": d_code,
            "disease_name": bucket["disease_name"],
            "rule_type": "differential",
            "rule_category": "differential",
            "target_disease_code": bucket["target_disease_code"],
            "target_disease_name": bucket["target_disease_name"],
            "priority": bucket["priority"],
            "diff_summary": merged_diff[:1000],
            "logic_mode": "differential",
            "tier": diff_tier,
            "boost_score": diff_boost,
            "leaves": combined_leaves,
            "min_hit": 1,
            "source_edge_ids": bucket["edge_ids"],
            "evidence_texts": list(dict.fromkeys(bucket["evidence_texts"] + [
                lf["evidence_text"] for lf in combined_leaves if lf.get("evidence_text")
            ])),
            "llm_reason": f"围绕「{bucket['disease_name']}」鉴别「{bucket['target_disease_name']}」",
            "quality_flags": quality_flags,
            "test_case": service._build_test_case(
                {"disease_code": bucket["target_disease_code"], "disease_name": bucket["target_disease_name"]},
                combined_leaves,
            ),
        }
        action = service._persist(rule_payload)
        diseases_seen.add(d_code)
        stats["candidates"] += 1
        stats[action] = stats.get(action, 0) + 1
        count_by_disease[d_code] = count_by_disease.get(d_code, 0) + 1

    if diseases_out is not None:
        diseases_out.update(diseases_seen)
    stats["diseases"] = len(diseases_seen)
    return stats
