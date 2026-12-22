"""Differential diagnosis rule drafter (`DISEASE_HAS_DIFFERENTIAL` -> `generated_rules`).

Generates structured (`A -> B`) differential rules separated from suspected rules:
- Applies hard quality gates against empty, generic stop-word, and parent/self edges
- Anchors `SUPPORT_TARGET` / `RULE_OUT_TARGET` leaves to standardized dictionary/KG
  vocabularies (`nlp_lexicon_terms`, `dict_synonyms`, `kg_nodes`), preventing free-text clinical prose from becoming unmatchable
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
import unicodedata
from typing import Any

from app.services.judgment import infer_population_scope, judge_from_quote, judgment_text, unsafe_measure, validate_judgment
from app.services.explicit_diagnosis import statement
from app.services.rule_evidence import (
    differential_clauses, differential_finding_issue, differential_sentence, execution_flags, explicit_exclusion,
)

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
# Generic / non-diagnostic symptom terms in noisy hospital dictionaries that must never become
# standalone differential triggers (e.g. "收缩功能障碍" -> "功能障碍").
_GENERIC_SYMPTOM_STOPWORDS = frozenset({
    "功能障碍", "功能受损", "功能减退", "功能降低", "功能减低", "功能异常", "结构异常",
    "异常", "不适", "病变", "损害", "损伤", "改变", "表现", "症状", "体征",
    "劳累", "反流", "肥胖", "超重", "高龄", "低体重",
    "心电图异常", "超声心动图异常", "心肌肥厚", "心室肥厚", "室壁肥厚",
    "多系统受累", "系统性受累", "血压高",
})
# Symptom suffix fragments that must not be sliced out of a longer compound clinical term
# (e.g. "收缩功能障碍" -> "功能障碍", "左心室肥厚" -> "心室肥厚").
_SYMPTOM_COMPOUND_SUFFIX_RE = re.compile(r"(?:功能障碍|障碍|异常|病变|减退|降低|减低|受损|扩大|扩张|肥厚|增厚)$")
_SYMPTOM_COMPOUND_PREFIX_CHARS = frozenset("缩张心室房肝肾肺脑胃肠血凝神认运呼消泌代肌骨关瓣壁")
_LAB_COMPOUND_PREFIX_CHARS = frozenset("转免球脂糖载结合前")
_LAB_COMPOUND_SUFFIX_CHARS = frozenset("蛋白酶原受体基因")
_LAB_DERIVED_QUALIFIER_RE = re.compile(r"(?:饱和度|比值|指数|结合蛋白|抗体|受体|基因|清除率|负荷|显像|染色)")
_LAB_ABNORMAL_CUE_RE = re.compile(r"(?:升高|增高|高于|偏高|过多|过量|降低|减低|低于|偏低|缺乏|缺失|阳性|异常|检出|检测)")
_LAB_RESULT_ABNORMAL_RE = re.compile(r"(?:升高|增高|高于|偏高|分泌过多|过多|过量|降低|减低|低于|偏低|缺乏|缺失|阳性|异常|[>＞<＜≥≤]\s*\d)")
_LAB_TEST_ORDER_ONLY_RE = re.compile(r"(?:可检测|建议检测|行[^，。；]{0,12}检测|用以鉴别|用于鉴别|有助于鉴别)")
_ECG_LEAD_QUALIFIER_RE = re.compile(r"(?:aVL|aVR|aVF|V[1-6]R?|I|II|III|下壁|前壁|前侧壁|高侧壁|右胸前|肢体)\s*导联", re.I)
_SUPPORT_NEGATION_CONTEXT_RE = re.compile(r"(?:阴性预测值|可能性低)")
_QUANT_EXAM_THRESHOLD_ALLOW_RE = re.compile(
    r"(?:室壁增厚|室壁厚度|室间隔肥厚|室间隔厚度|流出道梗阻|压力阶差|射血分数|lvef|lvotg|r波电压|st段|qt间期|qrs时限)",
    re.I,
)
_GENERIC_UMBRELLA_DIFF_RE = re.compile(r"^代谢性疾病或系统性疾病[，,]?\s*在治疗上与.+存在本质区别$")
_CONJUNCTION_SPLIT_RE = re.compile(r"[，,；;。！？\n]|(?:以及|及|和|与|、)")
_EXAM_PROCEDURE_ONLY_RE = re.compile(r"(?:造影|心电图|超声心动图|超声|磁共振|CMR|CT|显像|活检|检测|监测|试验|筛查)$", re.I)
# Built-in concept families & specificity fallback so equivalent findings (e.g. 心电图低电压 + 肢体导联低电压)
# are deduplicated cleanly and low-specificity generic findings don't crowd out or masquerade as rules.
_BUILTIN_CONCEPT_FAMILIES: dict[str, tuple[str, str]] = {
    # norm_name -> (specificity, concept_family)
    "肢体导联低电压": ("high", "low_voltage"),
    "心电图低电压": ("low", "low_voltage"),
    "左心室收缩功能障碍": ("low", "systolic_dysfunction"),
    "左心室射血分数降低": ("low", "systolic_dysfunction"),
    "左心室舒张功能障碍": ("low", "diastolic_dysfunction"),
    "左心室对称性肥厚": ("high", "symmetric_hypertrophy"),
    "向心性肥厚": ("high", "symmetric_hypertrophy"),
    "向心性心肌肥厚": ("high", "symmetric_hypertrophy"),
    "左心室向心性肥厚": ("high", "symmetric_hypertrophy"),
    "短pr间期": ("high", "short_pr"),
    "心室预激": ("high", "preexcitation"),
    "预激综合征": ("high", "preexcitation"),
    "左心室增大": ("low", "chamber_enlargement"),
    "左心房增大": ("low", "chamber_enlargement"),
    "心包积液": ("low", "pericardial_effusion"),
    "心肌颗粒状回声": ("high", "amyloid_echo"),
    "主动脉瓣下隔膜": ("high", "subaortic_membrane"),
    "室壁运动异常": ("high", "wall_motion_abnormality"),
    "左心室高电压": ("low", "lv_high_voltage"),
    "右束支传导阻滞": ("low", "bundle_branch_block"),
    "右束支阻滞": ("low", "bundle_branch_block"),
    "左束支传导阻滞": ("low", "bundle_branch_block"),
    "左心室壁增厚": ("low", "cardiac_hypertrophy"),
}
_LOW_SPECIFICITY_GENERIC_EXAMS = frozenset({
    "左心室收缩功能障碍", "左心室射血分数降低", "左心室舒张功能障碍",
    "左心室增大", "左心房增大", "心包积液", "左心室高电压",
    "右束支阻滞", "右束支传导阻滞", "左束支传导阻滞",
})
_CAUSAL_SPLIT_RE = re.compile(r"(?:从而)?(?:导致|引起|诱发|所致|表现为)")
_TARGET_ALIAS_GROUPS: tuple[tuple[str, ...], ...] = (
    ("心脏淀粉样变性", "心脏淀粉样变", "心肌淀粉样变"),
    ("淀粉样变性", "淀粉样变"),
    ("法布里病", "法布雷病", "Fabry病"),
    ("运动员心脏综合征", "运动员心脏", "生理性心肌肥厚", "强化运动"),
    ("冠状动脉粥样硬化性心脏病", "冠心病"),
    ("高血压性心脏病", "高血压心脏病"),
    ("先天性主动脉瓣下隔膜", "主动脉瓣下隔膜"),
    ("糖尿病性心肌病", "糖尿病导致的心肌病"),
)
_ROMAN_NUMERAL_MAP: tuple[tuple[str, str], ...] = (
    ("-1", "i"), ("-2", "ii"), ("-3", "iii"),
    ("1", "i"), ("2", "ii"), ("3", "iii"),
    ("Ⅰ", "i"), ("Ⅱ", "ii"), ("Ⅲ", "iii"),
)
_NUMBER_IN_TEXT_RE = re.compile(r"(?<![0-9.])([0-9]+(?:\.[0-9]+)?)(?![0-9.])")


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
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", str(name or ""))).lower()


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
    term_meta: dict[tuple[str, str], tuple[str, str]] = {}
    if "nlp_lexicon_terms" in tables:
        lex_cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(nlp_lexicon_terms)").fetchall()}
        extra_sel = ", extra_json" if "extra_json" in lex_cols else ", '{}' AS extra_json"
        cat_rows = conn.execute(
            f"SELECT category, code, term, synonyms_json{extra_sel} FROM nlp_lexicon_terms "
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
            extra = _json_obj(r["extra_json"])
            spec = str(extra.get("specificity") or "").strip().lower()
            fam = str(extra.get("concept_family") or "").strip().lower()
            if cat == "exam_basis":
                if spec or fam:
                    term_meta[("exam", code.lower())] = (spec, fam)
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
                if _is_disease_like(_norm_code(term), disease_norms) or _norm_code(term) in _GENERIC_SYMPTOM_STOPWORDS:
                    continue
                for s in surfaces:
                    ns = _norm_code(s)
                    if _is_disease_like(ns, disease_norms) or ns in _GENERIC_SYMPTOM_STOPWORDS:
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
                nt, ns = _norm_code(target_term), _norm_code(syn)
                if (
                    _is_disease_like(nt, disease_norms)
                    or _is_disease_like(ns, disease_norms)
                    or nt in _GENERIC_SYMPTOM_STOPWORDS
                    or ns in _GENERIC_SYMPTOM_STOPWORDS
                ):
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
                if lbl == "Symptom":
                    nn = _norm_code(name)
                    if nn in _GENERIC_SYMPTOM_STOPWORDS or _is_disease_like(nn, disease_norms):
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
        "meta": term_meta,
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
    stripped_dir = re.sub(r"(?:阳性|阴性|异常|明显|分泌过多|水平升高|水平降低|升高|降低)$", "", stripped_dir).strip()
    if stripped_dir and stripped_dir != raw:
        candidates.append(stripped_dir)
    # Expand Roman/Arabic numeral variants (e.g. 胰岛素样生长因子-1 -> 胰岛素样生长因子I, IGF-1 -> 胰岛素样生长因子I)
    expanded: list[str] = []
    for cand in candidates:
        expanded.append(cand)
        nc = _norm_code(cand)
        if nc in ("igf-1", "igf1", "胰岛素样生长因子-1", "胰岛素样生长因子1"):
            expanded.append("胰岛素样生长因子i")
        for src_suf, dst_suf in _ROMAN_NUMERAL_MAP:
            if nc.endswith(src_suf) and len(nc) > len(src_suf) + 1:
                expanded.append(nc[:-len(src_suf)] + dst_suf)
    seen_cands: set[str] = set()
    for cand in expanded:
        nc = _norm_code(cand)
        if not nc or nc in seen_cands:
            continue
        seen_cands.add(nc)
        hit = basis_vocab.get(nc)
        if hit is not None:
            found_kind, found_code, canonical, _ = hit
            eff_kind = explicit_kind or found_kind
            if eff_kind == "symptom" and _norm_code(canonical) in _GENERIC_SYMPTOM_STOPWORDS:
                continue
            return (eff_kind, found_code, canonical)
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
            if kind == "symptom":
                if _norm_code(canonical) in _GENERIC_SYMPTOM_STOPWORDS:
                    continue
                if (
                    start > 0
                    and norm_clause[start - 1] in _SYMPTOM_COMPOUND_PREFIX_CHARS
                    and _SYMPTOM_COMPOUND_SUFFIX_RE.search(sub)
                ):
                    continue
            if kind == "lab":
                # Do not slice a lab analyte out of a longer protein/receptor name
                # (e.g. "免疫球蛋白" -> "球蛋白", "转甲状腺素蛋白" -> "甲状腺素")
                if start > 0 and norm_clause[start - 1] in _LAB_COMPOUND_PREFIX_CHARS:
                    continue
                if start + win < len(norm_clause) and norm_clause[start + win] in _LAB_COMPOUND_SUFFIX_CHARS:
                    continue
                if not _LAB_ABNORMAL_CUE_RE.search(clause):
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
    (e.g. overlap='左心室壁肥厚' vs canonical='左心室壁增厚') are never emitted as differential cues.

    When `overlap_points` contains a causal description (e.g. '生长激素分泌过多导致心肌肥厚'),
    only the shared phenotype AFTER the causal verb ('心肌肥厚') is treated as overlap, so
    target-specific etiologies/lab analytes ('生长激素') are NOT falsely excluded.
    """
    keys: set[str] = set()
    if not overlap_points:
        return keys
    for raw_clause in re.split(r"[，,；;。、\n]+", str(overlap_points)):
        clause = raw_clause.strip()
        if len(clause) < 2:
            continue
        causal_parts = _CAUSAL_SPLIT_RE.split(clause)
        has_causal = len(causal_parts) > 1
        eff_clause = causal_parts[-1].strip() if has_causal else clause
        if len(eff_clause) < 2:
            continue
        keys.add(_norm_code(eff_clause))
        if basis_vocab:
            anchored = _anchor_basis_term(eff_clause, None, basis_vocab)
            if anchored is not None:
                kind, code, canon = anchored
                if not (has_causal and kind == "lab"):
                    keys.add(_norm_code(code))
                    keys.add(_norm_code(canon))
            for kind, code, canon, _, _ in _scan_vocab_in_clause(eff_clause, basis_vocab, max_hits=4):
                if has_causal and kind == "lab":
                    continue
                keys.add(_norm_code(code))
                keys.add(_norm_code(canon))
    return {k for k in keys if len(k) >= 2}


def _target_search_aliases(target_name: str) -> list[str]:
    """Return surface aliases of `target_name` for locating its subsection/sentences in guidelines."""
    clean = str(target_name or "").strip()
    if not clean:
        return []
    aliases: list[str] = [clean]
    norm_t = _norm_code(clean)
    for group in _TARGET_ALIAS_GROUPS:
        if any(_norm_code(g) == norm_t for g in group):
            for g in group:
                if g not in aliases:
                    aliases.append(g)
    if len(clean) >= 4 and clean.endswith("性"):
        stem = clean[:-1]
        if stem not in aliases:
            aliases.append(stem)
    return aliases


_SUBTYPE_HEADING = re.compile(
    r"(?:^|(?<=[。；;\n]))\s*[（(]\d+[）)]\s*([^\n：:，,。；;]{1,28}?(?:病|综合征))\s*[：:]",
    re.M,
)
_SECTION_HEADING = re.compile(r"(?m)^\s*\d+(?:\.\d+)+[ \t]+[^\n]{1,60}")


def _foreign_subtype(texts: list[str] | None, target: str, evidence: str, phrase: str) -> bool:
    """Only reject if all located occurrences belong to a different named subtype."""
    def compact(s: str) -> str:
        return _norm_code(unicodedata.normalize("NFKC", s))

    aliases = [compact(a) for a in _target_search_aliases(target)]
    if not aliases or not texts:
        return False
    # Prefer the full quote so an unrelated occurrence of a short term
    # elsewhere in the guideline does not rescue the wrong attribution.
    for needle in (compact(evidence), compact(phrase)):
        if len(needle) < 4:
            continue
        found = False
        for text in texts:
            if not text or needle not in compact(text):
                continue
            boundaries = sorted([*_SECTION_HEADING.finditer(text), *_SUBTYPE_HEADING.finditer(text)],
                                key=lambda m: m.start())
            owner = ""
            start = 0
            for heading in [*boundaries, None]:
                part = compact(text[start:heading.start() if heading else None])
                if needle in part:
                    found = True
                    if not owner or owner in aliases or any(a in needle for a in aliases):
                        return False
                if heading:
                    owner = compact(heading[1]) if heading.re is _SUBTYPE_HEADING else ""
                    start = heading.start()
        if found:
            return True
    return False


def _decision_issue(name, phrase, evidence, judgment, role, target, texts):
    if role == "RULE_OUT_TARGET" and not explicit_exclusion(evidence, name):
        return "diff_negative_direction"
    if unsafe_measure(evidence, name, judgment):
        return "rule_derived_measure"
    if role == "SUGGEST_TEST":
        return ""
    if _foreign_subtype(texts, target, evidence, phrase):
        return "diff_other_subtype"
    if name == "左心室增大" and re.search(r"心腔扩[大张]|心脏增大", _norm_code(phrase)):
        if not re.search(r"左(?:心)?室(?:腔)?(?:扩[大张]|增大)", _norm_code(evidence)):
            return "diff_location_unverified"
    if role == "SUPPORT_TARGET" and "阴性预测值" in evidence and name not in _norm_code(evidence):
        return "diff_test_performance"
    return ""


def _collect_target_context(
    texts: list[str] | None,
    target_name: str,
    evidence_text: str,
    diff_points: str,
    *,
    max_chars: int = 1200,
) -> str:
    """Recover guideline sentences strictly belonging to `target_name` (without crossing sections).

    Pulls:
    1. Numbered subsection whose heading names `target_name` (e.g. `4.4.7 淀粉样变`);
    2. Sentences in differential or diagnostic-comparison paragraphs explicitly mentioning `target_name`.
    """
    if not texts or not target_name:
        return ""
    aliases = _target_search_aliases(target_name)
    norm_aliases = [_norm_code(a) for a in aliases if len(_norm_code(a)) >= 2]
    if not norm_aliases:
        return ""
    base_norm = _norm_code(evidence_text)
    heading_re = _SECTION_HEADING
    diff_cue_re = re.compile(r"鉴别|提示|倾向|支持|常见于|多见于|表现为|可见|伴有|肥厚|心电图|超声|CMR|磁共振|确诊|排除|检测|升高|降低")
    collected: list[str] = []
    seen_norms: set[str] = set()
    total_len = 0

    def _push(snippet: str) -> bool:
        nonlocal total_len
        s = re.sub(r"\s+", " ", str(snippet or "").replace("\r", "")).strip()
        ns = _norm_code(s)
        if len(ns) < 8 or ns in seen_norms or (base_norm and ns in base_norm):
            return False
        if total_len + len(s) > max_chars:
            remaining = max_chars - total_len
            if remaining < 40:
                return False
            s = s[:remaining].rstrip("，,；; ")
        seen_norms.add(ns)
        collected.append(s)
        total_len += len(s) + 1
        return True

    # Pass 1: dedicated numbered subsection titled with target (e.g. "4.4.7 淀粉样变")
    for text in texts:
        matches = list(heading_re.finditer(text))
        for i, m in enumerate(matches):
            head_norm = _norm_code(m.group(0))
            if not any(a in head_norm for a in norm_aliases):
                continue
            sub_start = m.start()
            sub_end = matches[i + 1].start() if i + 1 < len(matches) else len(text)
            subsection = text[sub_start:sub_end].strip()
            # If the heading combines two diseases (e.g. "4.4.2 主动脉瓣狭窄和先天性主动脉瓣下隔膜"),
            # keep only sentences mentioning this target.
            head_body = re.sub(r"^\s*\d+(?:\.\d+)+\s+", "", m.group(0)).strip()
            if re.search(r"[和与及、]", head_body):
                for sent in re.split(r"(?<=[。！？])", subsection):
                    if any(a in _norm_code(sent) for a in norm_aliases):
                        _push(sent)
            else:
                # Take crisp sentences from the subsection up to max_chars; stop before a named sub-disease item
                # such as "(1) Danon病" inside "4.4.9 糖原贮积病" so subtype specifics don't bleed into the parent.
                body_only = subsection[len(m.group(0)):].strip()
                sub_disease_hit = _SUBTYPE_HEADING.search(body_only)
                if sub_disease_hit and not any(a in _norm_code(sub_disease_hit.group(0)) for a in norm_aliases):
                    body_only = body_only[:sub_disease_hit.start()].strip()
                for sent in re.split(r"(?<=[。！？])", body_only):
                    if sent.strip():
                        _push(sent)
                        if total_len >= max_chars:
                            break
            if total_len >= max_chars:
                break
        if total_len >= max_chars:
            break

    # Pass 2: target-mentioning sentences across chunks (e.g. 4.2.1 ECG / 4.2.4 Echo differential paragraphs)
    if total_len < max_chars - 80:
        for text in texts:
            if str(text or "").lstrip().startswith("[TABLE]"):
                continue
            nt = _norm_code(text)
            if not any(a in nt for a in norm_aliases):
                continue
            for sent in re.split(r"(?<=[。！？])", text):
                ns = _norm_code(sent)
                if len(ns) < 12 or not any(a in ns for a in norm_aliases):
                    continue
                if not diff_cue_re.search(sent):
                    continue
                # 避免把其他疾病段落里作为危险因素/合并症顺带提及的句子误收为目标病特征
                # （如「冠心病患者年龄多在40岁以上，有高血压、高脂血症等相关危险因素…」）
                subj_m = re.match(r"^\s*([\u4e00-\u9fffA-Za-z0-9]{2,12})患者", sent.strip())
                if subj_m:
                    subj_norm = _norm_code(subj_m.group(1))
                    if subj_norm and not any(a in subj_norm or subj_norm in a for a in norm_aliases):
                        continue
                # Split semicolon-delimited multi-disease comparison sentences so we keep only the target's clause
                if "；" in sent:
                    sub_clauses = [c.strip() for c in sent.split("；") if c.strip()]
                    matched_clauses = [c for c in sub_clauses if any(a in _norm_code(c) for a in norm_aliases)]
                    if matched_clauses:
                        for mc in matched_clauses:
                            _push(mc)
                        continue
                _push(sent)
                if total_len >= max_chars:
                    break
            if total_len >= max_chars:
                break

    return "\n".join(collected)


def _char_bigrams(text: str) -> set[str]:
    norm = re.sub(r"[^0-9a-z\u4e00-\u9fff]+", "", _norm_code(text))
    if len(norm) < 2:
        return set()
    return {norm[i:i + 2] for i in range(len(norm) - 1)}


def _retrieve_basis_candidates(
    context_text: str,
    basis_vocab: dict[str, tuple[str, str, str, int]],
    *,
    enabled_kinds: set[str],
    excluded_texts: tuple[str, ...] = (),
    overlap_keys: set[str] | None = None,
    limits: dict[str, int] | None = None,
) -> dict[str, list[tuple[str, str, str]]]:
    """Retrieve top standardized dictionary terms relevant to `context_text` for LLM grounding.

    Returns `{kind: [(kind, code, canonical_name), ...]}` with exact hits first, followed by
    high-overlap semantic/lexical candidates so the LLM can map guideline phrasing (e.g.
    '收缩功能障碍', '心腔扩张', '左心室壁均匀肥厚') to exact standardized codes.
    """
    if not basis_vocab or not context_text.strip():
        return {"exam": [], "lab": [], "symptom": []}
    norm_ctx = _norm_code(context_text)
    ctx_bigrams = _char_bigrams(context_text)
    excl_norms = [_norm_code(t) for t in excluded_texts if t]
    ov_keys = overlap_keys or set()
    lim = limits or {"exam": 18, "lab": 12, "symptom": 10}

    # Group surfaces by (kind, code, canonical)
    grouped: dict[tuple[str, str], tuple[str, str, str, int, list[str]]] = {}
    for surf, (kind, code, canon, min_len) in basis_vocab.items():
        if kind not in enabled_kinds:
            continue
        if kind == "symptom" and _norm_code(canon) in _GENERIC_SYMPTOM_STOPWORDS:
            continue
        nc = _norm_code(canon)
        if any(nc == ex for ex in excl_norms if ex):
            continue
        key = (kind, code)
        if key not in grouped:
            grouped[key] = (kind, code, canon, min_len, [surf])
        else:
            grouped[key][4].append(surf)

    # Extra semantic cue boosts for high-value clinical equivalents
    semantic_boosts: dict[str, float] = {}
    if any(k in norm_ctx for k in ("生长激素",)):
        semantic_boosts["生长激素"] = 90.0
    if any(k in norm_ctx for k in ("胰岛素样生长因子", "igf1", "igf-1", "生长因子")):
        semantic_boosts["胰岛素样生长因子i"] = 90.0
    if any(k in norm_ctx for k in ("肾上腺髓质激素", "儿茶酚胺")):
        semantic_boosts["肾上腺素"] = 60.0
        semantic_boosts["去甲肾上腺素"] = 60.0
    if any(k in norm_ctx for k in ("左心室扩张", "左心室扩大", "左室增大", "左心室腔内径增大")):
        semantic_boosts["左心室增大"] = 85.0
    if any(k in norm_ctx for k in ("左心室收缩功能", "左室收缩功能", "lvef")):
        semantic_boosts["左心室收缩功能障碍"] = 85.0
    if "lvef" in norm_ctx or "左心室射血分数" in norm_ctx:
        semantic_boosts["左心室射血分数降低"] = 70.0
    if any(k in norm_ctx for k in ("舒张功能障碍", "舒张功能受损", "舒张功能减低")):
        semantic_boosts["左心室舒张功能障碍"] = 85.0
    if any(k in norm_ctx for k in ("对称性", "均匀肥厚", "均匀性心肌肥厚", "均匀增厚", "向心性")):
        semantic_boosts["左心室对称性肥厚"] = 85.0
        semantic_boosts["向心性肥厚"] = 75.0
    if any(k in norm_ctx for k in ("室壁厚度", "左心室壁肥厚", "左心室壁增厚")) and re.search(r"[≤<]\s*15", context_text):
        semantic_boosts["左心室壁增厚"] = 85.0
    if any(k in norm_ctx for k in ("pr间期缩短", "短pr")):
        semantic_boosts["短pr间期"] = 85.0
    if any(k in norm_ctx for k in ("低电压",)):
        semantic_boosts["肢体导联低电压"] = 85.0
        semantic_boosts["心电图低电压"] = 75.0
    if any(k in norm_ctx for k in ("斑点", "颗粒状回声")):
        semantic_boosts["心肌颗粒状回声"] = 85.0
    if any(k in norm_ctx for k in ("心包积液",)):
        semantic_boosts["心包积液"] = 85.0
    if any(k in norm_ctx for k in ("瓣下隔膜",)):
        semantic_boosts["主动脉瓣下隔膜"] = 85.0
    if any(k in norm_ctx for k in ("心室预激", "预激波", "预激综合征")):
        semantic_boosts["心室预激"] = 85.0
        semantic_boosts["预激综合征"] = 75.0

    scored: dict[str, list[tuple[float, str, str, str]]] = {"exam": [], "lab": [], "symptom": []}
    for kind, code, canon, min_len, surfaces in grouped.values():
        nc = _norm_code(canon)
        best = semantic_boosts.get(nc, 0.0)
        # Skip overlap-only terms unless context has an explicit contrasting threshold (e.g. <=15 mm)
        is_overlap = nc in ov_keys or _norm_code(code) in ov_keys
        if is_overlap and best < 80.0:
            continue
        for surf in surfaces:
            if len(surf) >= min_len and surf in norm_ctx:
                if kind == "symptom" and _SYMPTOM_COMPOUND_SUFFIX_RE.search(surf):
                    pos = norm_ctx.find(surf)
                    if pos > 0 and norm_ctx[pos - 1] in _SYMPTOM_COMPOUND_PREFIX_CHARS:
                        continue
                if kind == "lab":
                    pos = norm_ctx.find(surf)
                    if pos > 0 and norm_ctx[pos - 1] in _LAB_COMPOUND_PREFIX_CHARS:
                        continue
                    if pos + len(surf) < len(norm_ctx) and norm_ctx[pos + len(surf)] in _LAB_COMPOUND_SUFFIX_CHARS:
                        continue
                if not any(surf == ex for ex in excl_norms if ex):
                    best = max(best, 100.0 + len(surf))
        if best < 100.0 and ctx_bigrams:
            for surf in surfaces[:4]:
                if len(surf) < 3 or len(surf) > 14:
                    continue
                tb = _char_bigrams(surf)
                if not tb:
                    continue
                overlap_n = len(tb & ctx_bigrams)
                if overlap_n < 2:
                    continue
                ratio = overlap_n / len(tb)
                if kind == "exam" and ratio >= 0.40:
                    best = max(best, 40.0 * ratio + overlap_n * 4.0)
                elif kind == "lab" and ratio >= 0.50:
                    best = max(best, 35.0 * ratio + overlap_n * 4.0)
                elif kind == "symptom" and ratio >= 0.60:
                    best = max(best, 25.0 * ratio + overlap_n * 3.0)
        if best >= 24.0:
            scored[kind].append((best, kind, code, canon))

    out: dict[str, list[tuple[str, str, str]]] = {}
    for kind in ("exam", "lab", "symptom"):
        items = sorted(scored[kind], key=lambda x: (-x[0], len(x[3]), x[3]))
        out[kind] = [(k, c, n) for _, k, c, n in items[: lim.get(kind, 10)]]
    return out


def _find_local_sentence(source_text: str, *surfaces: str) -> str:
    """Return the first sentence in `source_text` mentioning any of `surfaces`."""
    for sent in re.split(r"(?<=[。！？；;])|\\n", str(source_text or "")):
        s = sent.strip()
        if not s:
            continue
        for surf in surfaces:
            if surf and _finding_matches_sentence(s, surf):
                return s
    return ""


def _number_in_text(text: str, value: float) -> bool:
    """Anti-hallucination check: numeric threshold must literally appear in the local sentence."""
    for m in _NUMBER_IN_TEXT_RE.finditer(str(text or "")):
        try:
            if abs(float(m.group(1)) - float(value)) < 1e-6:
                return True
        except ValueError:
            continue
    return False


def _subphrase_for_finding(sentence: str, *surfaces: str) -> str:
    """Narrow a compound sentence to the sub-phrase owning this specific finding so an adjacent
    finding's numeric threshold (e.g. 'R波电压≥1.1 mV 及 下壁导联ST段压低') never leaks across `及`."""
    sentence = re.sub(r"\s+", "", sentence or "")
    parts = [p.strip() for p in _CONJUNCTION_SPLIT_RE.split(sentence) if p.strip()]
    matched = [p for p in parts if any(s and _finding_matches_sentence(p, s) for s in surfaces)]
    return "，".join(matched)


def _build_leaf_judgment(
    local_sentence: str,
    canon_name: str,
    item_kind: str,
    direction: str,
    *,
    source_phrase: str = "",
    raw_entry: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Resolve structured `judgment` (direction or grounded absolute/percentile/uln threshold)."""
    default_j = {"kind": "direction", "direction": direction}
    if item_kind == "symptom":
        return default_j
    # Only quantitative measurement findings may carry an absolute numeric threshold;
    # morphology descriptors like "左心室对称性肥厚" stay direction=POS (never ">= 30.0 mm").
    allow_numeric = item_kind == "lab" or bool(_QUANT_EXAM_THRESHOLD_ALLOW_RE.search(canon_name))
    if not allow_numeric:
        return default_j
    narrow_scope = _subphrase_for_finding(local_sentence, source_phrase, canon_name)
    # The text owns operator, value AND unit. A matching number alone
    # cannot authorize a model-provided comparator or a neighbouring unit.
    narrow_scope = unicodedata.normalize("NFKC", narrow_scope)
    aliases = [source_phrase] if source_phrase and source_phrase != canon_name else []
    parsed = judge_from_quote(
        narrow_scope,
        direction,
        item_name=canon_name,
        item_kind=item_kind,
        aliases=aliases,
    )
    if parsed.get("kind") in ("absolute", "percentile", "uln_multiplier") and not unsafe_measure(narrow_scope, canon_name, parsed):
        if item_kind == "exam" and parsed.get("kind") == "absolute":
            val = parsed.get("value")
            if val is not None and not _number_in_text(narrow_scope, float(val)):
                return default_j
        if validate_judgment(parsed, item_kind=item_kind) is None:
            return parsed
    return default_j


def _phrases_semantically_linked(
    source_phrase: str,
    canon_name: str,
    item_kind: str,
    basis_vocab: dict[str, tuple[str, str, str, int]],
) -> bool:
    """Strictly verify LLM canonical mapping is genuinely equivalent to `source_phrase`.

    Prevents cross-concept hallucinations such as:
    - lab: '血乳酸' -> '乳酸脱氢酶' (completely different analyte!)
    - symptom: '主动脉瓣狭窄程度常为中度以上' -> '主动脉瓣杂音' (unmentioned physical sign!)
    - exam: '冠状动脉造影' (procedure name) -> '冠状动脉狭窄' (finding!)
    """
    nc = _norm_code(canon_name)
    ns = _norm_code(source_phrase)
    if not nc or not ns:
        return False
    # Lab derived-qualifier guard: '转铁蛋白饱和度' MUST NEVER map to '转铁蛋白' (clinically opposite!)
    if item_kind == "lab":
        src_qual = _LAB_DERIVED_QUALIFIER_RE.search(source_phrase)
        if src_qual and src_qual.group(0) not in canon_name:
            return False
    # ECG lead-qualifier guard: 'aVL导联R波电压≥1.1 mV' MUST NEVER lose its lead qualifier into generic 'R波电压≥1.1 mV'
    if item_kind == "exam":
        lead_m = _ECG_LEAD_QUALIFIER_RE.search(source_phrase)
        if lead_m and not _ECG_LEAD_QUALIFIER_RE.search(canon_name) and re.search(r"电压|振幅|[≥≤><]\s*\d", canon_name):
            return False
    # Exact or direct containment (e.g. '智力发育迟缓' -> '发育迟缓', '继发血压升高' -> '血压升高')
    if nc in ns or ns in nc:
        # Guard lab substring collisions ('血乳酸' must not match '乳酸脱氢酶', '球蛋白' != '免疫球蛋白')
        if item_kind == "lab" and nc != ns:
            if nc in ns:
                pos = ns.find(nc)
                if pos > 0 and ns[pos - 1] in _LAB_COMPOUND_PREFIX_CHARS:
                    return False
                if pos + len(nc) < len(ns) and ns[pos + len(nc)] in _LAB_COMPOUND_SUFFIX_CHARS:
                    return False
                return True
            return False
        return True
    # Registered alias / Roman-numeral match in `basis_vocab` (covers all curated exam_basis & lab_subitem synonyms)
    anchored_src = _anchor_basis_term(source_phrase, None, basis_vocab)
    if anchored_src is not None and _norm_code(anchored_src[2]) == nc:
        return True
    # Also scan substrings of `source_phrase` against `basis_vocab` (e.g. '心肌肥厚主要表现为对称性' / '可发展为收缩功能降低和心衰')
    for _k, _c, hit_canon, _, _ in _scan_vocab_in_clause(source_phrase, basis_vocab, max_hits=3):
        if _norm_code(hit_canon) == nc:
            return True
    if item_kind == "lab":
        # Labs must NEVER cross-map to a different analyte without an exact alias match
        return False
    if item_kind == "symptom":
        # Symptoms require direct containment or registered synonym; never invent unmentioned signs
        return False
    # For `exam`, reject pure procedure phrases ('冠状动脉造影') pretending to be an abnormal finding
    if _EXAM_PROCEDURE_ONLY_RE.search(source_phrase.strip()):
        return False
    # Allow exam finding mapping if the core finding head noun (last 2 chars) matches OR high bigram overlap
    # e.g. '心肌肥厚主要表现为对称性' <-> '左心室对称性肥厚' ('对称性' + '肥厚')
    if len(nc) >= 4 and nc[-2:] in ns and len(_char_bigrams(source_phrase) & _char_bigrams(canon_name)) >= 2:
        return True
    if "对称" in ns and "对称" in nc and ("肥厚" in ns or "增厚" in ns):
        return True
    if any(k in ns for k in ("肥厚", "室壁厚度", "室壁增厚")) and nc == "左心室壁增厚":
        return True
    if any(k in ns for k in ("lvef", "射血分数", "收缩功能")) and nc in ("左心室射血分数降低", "左心室收缩功能障碍"):
        return True
    if "左心室扩大" in ns and nc == "左心室增大":
        return True
    return False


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
                if overlap_keys and (
                    _norm_code(canonical) in overlap_keys
                    or _norm_code(code) in overlap_keys
                ):
                    continue
                leaf_dir = direction
                if kind != "lab" and leaf_dir in ("HIGH", "LOW"):
                    leaf_dir = "NEG" if role == "RULE_OUT_TARGET" else "POS"
                leaf_judgment = _build_leaf_judgment(
                    clause, canonical, kind, leaf_dir, source_phrase=name,
                )
                leaves.append(
                    {
                        "item_kind": kind,
                        "lab_code": code,
                        "lab_name": canonical,
                        "source_phrase": name,
                        "leaf_role": role,
                        "judgment": leaf_judgment,
                    }
                )
                continue

            # Clause itself wasn't an exact term: scan for embedded standard dictionary terms
            # (skip negated-context / pathology-staining clauses to avoid false substring hits like "乙酰胆碱酯酶染色" -> "胆碱酯酶")
            if "不累及" in clause or "不伴" in clause or "染色" in clause:
                continue
            norm_cl = _norm_code(clause)
            for kind, code, canonical, start_i, end_i in _scan_vocab_in_clause(
                clause, basis_vocab, excluded_texts=excluded_texts, max_hits=3
            ):
                if _norm_code(canonical) in overlap_keys or _norm_code(code) in overlap_keys:
                    continue
                matched_surf = norm_cl[start_i:end_i]
                leaf_dir = direction
                if kind == "lab" and leaf_dir == "POS":
                    # Infer HIGH/LOW if lab analyte is followed by excess/deficiency cue in clause
                    if re.search(r"分泌过多|升高|增高|高于|过量", clause):
                        leaf_dir = "HIGH"
                    elif re.search(r"降低|减低|缺乏|缺失|低于", clause):
                        leaf_dir = "LOW"
                if kind != "lab" and leaf_dir in ("HIGH", "LOW"):
                    leaf_dir = "NEG" if role == "RULE_OUT_TARGET" else "POS"
                leaf_judgment = _build_leaf_judgment(
                    clause, canonical, kind, leaf_dir, source_phrase=matched_surf,
                )
                leaves.append(
                    {
                        "item_kind": kind,
                        "lab_code": code,
                        "lab_name": canonical,
                        "source_phrase": matched_surf,
                        "leaf_role": role,
                        "judgment": leaf_judgment,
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
    target_context: str = "",
    anchor_standards: str = "",
    enabled_kinds: set[str] | None = None,
) -> list[dict[str, Any]] | None:
    if llm is None or not (evidence_text.strip() or target_context.strip()):
        return []
    basis_vocab: dict[str, tuple[str, str, str, int]] = vocab.get("basis") or {}
    test_vocab: dict[str, tuple[str, str, str, int]] = vocab.get("test") or {}
    has_basis_dict = bool(vocab.get("has_basis_dict"))
    has_test_dict = bool(vocab.get("has_test_dict"))
    eff_kinds = enabled_kinds or {"exam", "lab", "symptom"}
    overlap_keys = _collect_overlap_keys(overlap_points, basis_vocab)
    source_combined = "\n".join(p for p in (diff_points, evidence_text, target_context) if p and p.strip())
    source_norm = _norm_code(source_combined)

    candidates = _retrieve_basis_candidates(
        source_combined,
        basis_vocab,
        enabled_kinds=eff_kinds,
        excluded_texts=(disease_name, target_name),
        overlap_keys=overlap_keys,
    )
    cand_lines: list[str] = []
    if candidates.get("exam"):
        cand_lines.append("检查依据(exam)：" + "、".join(n for _, _, n in candidates["exam"]))
    if candidates.get("lab"):
        cand_lines.append("检验依据(lab)：" + "、".join(n for _, _, n in candidates["lab"]))
    if candidates.get("symptom"):
        cand_lines.append("症状(symptom)：" + "、".join(n for _, _, n in candidates["symptom"]))
    cand_block = "\n".join(cand_lines)

    system = (
        "你是临床鉴别诊断规则专家。任务：围绕疑似主病 A，从鉴别要点和指南原文中精选 **2~4 条最具区分度的核心鉴别依据**（检验依据 / 检查依据 / 症状），达到与疑似疾病规则同等的精炼与严谨度（宁缺毋滥）。\n"
        "只返回 JSON：\n"
        '{"reason": "20-60字临床鉴别逻辑说明", "items": [{"item_name": str, "source_phrase": str, '
        '"item_kind": "exam|lab|symptom", "leaf_role": "SUPPORT_TARGET|RULE_OUT_TARGET", '
        '"direction": "POS|NEG|HIGH|LOW", "operator": ">=|<=|>|<（仅原文有明确数值阈值时填）", '
        '"value": number（可选）, "unit": str（可选）}]}\n'
        "严格约束：\n"
        "- 仅从同一原句中选取针对目标 B 的一组区分依据。不得跨句拼接、把共同表现或合并疾病当作区分点。枚举多个疾病时不要将其中一项所见分给所有疾病。\n"
        "- 有条件、例外、否定或联合判定时必须完整保留。若只有孤立描述、检查效能、检查建议或无法表达组合逻辑，返回 items:[]。不得为凑够两项拆分一个所见。\n"
        "- 精炼高特异度（最重要）：每条鉴别规则最多输出 4 项最具区分力的核心依据；严禁同义堆砌（如不要同时输出「心电图低电压」和「肢体导联低电压」，不要同时输出「左心室收缩功能障碍」和「左心室射血分数降低」），严禁把「左心室舒张功能障碍/心包积液/左心室增大」等非特异常见表现凑数。\n"
        "- SUPPORT_TARGET：患者出现该具体检查异常（检查依据）、检验指标异常（检验依据）或特异性临床症状/体征时，倾向考虑待鉴别疾病 B。若原文在讲「阴性预测值」或「排除 B」，不得抽成 SUPPORT_TARGET。\n"
        "- RULE_OUT_TARGET：仅在原文明示该结果可排除/除外 B 时使用；B「常不伴/一般无」某表现不能用于排除 B。\n"
        "- 严禁概念偷换：严禁把「转铁蛋白饱和度」简化成「转铁蛋白」、严禁把「血乳酸」错配成「乳酸脱氢酶」、严禁把「aVL导联R波电压≥1.1 mV」丢掉导联限定、严禁把「可检测某指标以鉴别」的检查建议当作「该指标阳性」。\n"
        "- 词表对码：若下方提供了【标准词表候选】，item_name 优先原样选用等价的标准名（如「左心室壁均匀肥厚」→「左心室对称性肥厚」、「左室增大」→「左心室增大」），并在 source_phrase 中逐字填原文短语。心腔扩张不能指定为左心室增大。子标题开始后仅归属该亚型，不得回填上位疾病。\n"
        "- 数值阈值：仅在原文明确给出该量化指标的鉴别阈值时填 operator/value/unit（如「室壁厚度≤15 mm」→ 左心室壁增厚 <= 15 mm）；形态描述词（如左心室对称性肥厚）不得挂长度阈值；严禁编造数字或把比值/Z值当普通绝对值。\n"
        "- 严禁输出泛化脏词（功能障碍、异常、病变、不适、改变、表现、血压高）、纯检查/检验项目名（超声心动图、心电图、CMR、胸部CT、基因检测、心肌活检）、其他疾病名充当症状（肝硬化、糖尿病、高血压），也严禁输出与待鉴别疾病 B 同名的词。\n"
        "- 若原文缺乏针对 B 的特异性可结构化依据，宁可返回空数组 items:[]。"
    )
    user_parts = [
        f"当前疑似主病 A：{disease_name}",
        f"待鉴别疾病 B：{target_name}",
    ]
    if anchor_standards:
        user_parts.append(f"主病 A 已有核心诊断标准（供对比）：{anchor_standards}")
    if overlap_points:
        user_parts.append(f"两者重叠/相似表现（勿重复作为鉴别条件，除非有明确区分阈值）：{overlap_points}")
    if diff_points:
        user_parts.append(f"鉴别要点：{diff_points}")
    if evidence_text:
        user_parts.append(f"原文主依据：{evidence_text[:800]}")
    if target_context:
        user_parts.append(f"指南中关于「{target_name}」的完整鉴别原文：\n{target_context[:1200]}")
    if cand_block:
        user_parts.append(f"标准词表候选（优先原样选用）：\n{cand_block}")
    user = "\n".join(user_parts)
    try:
        data = await asyncio.wait_for(
            llm.chat_json(user, system=system, temperature=0.0, max_tokens=1536),
            timeout=_LLM_TIMEOUT,
        )
    except Exception as exc:
        logger.warning("differential rule LLM extraction skipped %s->%s: %s", disease_name, target_name, exc)
        return None
    raw_items = data.get("items") if isinstance(data, dict) else None
    if not isinstance(raw_items, list):
        return None
    out: list[dict[str, Any]] = []
    # Summaries help retrieve terms, but cannot substantiate a finding.
    evidence_source = "\n".join(p for p in (re.sub(r"\s+", " ", evidence_text), target_context) if p and p.strip())
    for entry in raw_items[:10]:
        if not isinstance(entry, dict):
            continue
        name = str(entry.get("item_name") or "").strip()
        if not name or len(name) < 2 or len(name) > 24:
            continue
        source_phrase = str(entry.get("source_phrase") or "").strip()
        raw_clean = _PAREN_RE.sub("", name).strip()
        stripped_clean = re.sub(r"(?:升高|增高|降低|减低|阳性|阴性|正常|异常)$", "", raw_clean).strip()
        phrase_clean = _PAREN_RE.sub("", source_phrase).strip()
        phrase_stripped = re.sub(r"(?:升高|增高|降低|减低|阳性|阴性|正常|异常|分泌过多)$", "", phrase_clean).strip()

        # Anti-hallucination grounding check: either item_name OR source_phrase must appear in source text
        name_in_source = bool(source_norm and _finding_matches_sentence(source_combined, raw_clean, stripped_clean))
        phrase_in_source = bool(source_norm and phrase_clean and _finding_matches_sentence(source_combined, phrase_clean, phrase_stripped))
        if source_norm and not name_in_source and not phrase_in_source:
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
            leaf_judgment = {"kind": "direction", "direction": "POS"}
            local_sent = _find_local_sentence(evidence_source, canon_name, phrase_clean)
        else:
            anchored = _anchor_basis_term(name, valid_explicit_kind, basis_vocab)
            if anchored is None and phrase_clean:
                anchored = _anchor_basis_term(phrase_clean, valid_explicit_kind, basis_vocab)
            if anchored is not None:
                kind, code, canon_name = anchored
                # Always run semantic-fidelity guard when source_phrase is given (catches '转铁蛋白饱和度'->'转铁蛋白'
                # and 'aVL导联R波电压≥1.1 mV'->'R波电压≥1.1 mV' even when canon_name is a substring of source)
                if phrase_clean and not _phrases_semantically_linked(phrase_clean, canon_name, kind, basis_vocab):
                    continue
                if source_norm and not name_in_source and not phrase_in_source:
                    continue
            elif has_basis_dict:
                # Real dictionary exists: refuse unanchored free-text indicators that CDSS cannot match
                continue
            else:
                if _looks_like_narrative_clause(name):
                    continue
                kind, code = _infer_kind_and_code(name, valid_explicit_kind, {})
                canon_name = name
            if kind == "symptom" and _norm_code(canon_name) in _GENERIC_SYMPTOM_STOPWORDS:
                continue
            direction = str(entry.get("direction") or ("NEG" if role == "RULE_OUT_TARGET" else "POS")).strip().upper()
            if direction not in ("POS", "NEG", "HIGH", "LOW"):
                direction = "NEG" if role == "RULE_OUT_TARGET" else "POS"
            if kind != "lab" and _norm_code(canon_name) not in _EXAM_METRIC_OVERRIDES and direction in ("HIGH", "LOW"):
                direction = "NEG" if role == "RULE_OUT_TARGET" else "POS"

            local_sent = _find_local_sentence(evidence_source, phrase_clean, canon_name, raw_clean)
            # Guard against inverting negative-predictive-value / rule-out sentences into SUPPORT_TARGET
            if role == "SUPPORT_TARGET" and _SUPPORT_NEGATION_CONTEXT_RE.search(local_sent):
                continue
            # Guard against turning a lab test-order recommendation ('可检测...KAPPA轻链用以鉴别') into 'POS'
            if kind == "lab" and role == "SUPPORT_TARGET":
                if _LAB_TEST_ORDER_ONLY_RE.search(local_sent) and not _LAB_RESULT_ABNORMAL_RE.search(local_sent):
                    continue
                # Also guard derived qualifier in the local sentence itself (e.g. '转铁蛋白饱和度（＞60%）')
                if canon_name and re.search(re.escape(canon_name) + r"\s*(?:饱和度|比值|指数|结合蛋白|抗体|受体|基因)", local_sent):
                    if not re.search(r"(?:饱和度|比值|指数|结合蛋白|抗体|受体|基因)", canon_name):
                        continue
            # Guard ECG lead-qualifier loss in the local sentence itself (e.g. 'aVL 导联R 波电压≥1.1 mV')
            if kind == "exam" and re.search(r"电压|振幅|[≥≤><]\s*\d", canon_name) and not _ECG_LEAD_QUALIFIER_RE.search(canon_name):
                if _ECG_LEAD_QUALIFIER_RE.search(local_sent):
                    continue
            leaf_judgment = _build_leaf_judgment(
                local_sent,
                canon_name,
                kind,
                direction,
                source_phrase=phrase_clean or raw_clean,
                raw_entry=entry,
            )
            # Overlap check: drop shared phenotype UNLESS this leaf carries a contrasting numeric threshold (e.g. <= 15 mm)
            if overlap_keys and (
                _norm_code(canon_name) in overlap_keys
                or _norm_code(code) in overlap_keys
            ):
                if leaf_judgment.get("kind") != "absolute":
                    continue

        out.append(
            {
                "item_kind": kind,
                "lab_code": code,
                "lab_name": canon_name,
                "source_phrase": phrase_clean or raw_clean,
                "evidence_text": local_sent if local_sent and _finding_matches_sentence(local_sent, canon_name, phrase_clean) else "",
                "leaf_role": role,
                "judgment": leaf_judgment,
            }
        )
    return out


def _explicit_pair(quote: str, target: str, vocab: dict[str, Any]) -> list[dict[str, Any]]:
    """Keep both halves of an explicit conjunction, including the shared phenotype."""
    parsed = statement(quote)
    if not parsed or parsed.operator != "and" or parsed.target not in _target_search_aliases(target):
        return []
    out = []
    for phrase in (parsed.left, parsed.right):
        hit = (vocab.get("basis") or {}).get(_norm_code(phrase))
        if not hit or hit[0] != "exam" or _norm_code(hit[2]) != _norm_code(phrase):
            return []
        out.append(dict(item_kind="exam", lab_code=hit[1], lab_name=hit[2],
                        leaf_role="SUPPORT_TARGET", evidence_text=quote, source_phrase=phrase,
                        judgment={"kind": "direction", "direction": "POS"}))
    return out if out[0]["lab_code"] != out[1]["lab_code"] else []


def _local_symptom_exam_pair(quote: str, target: str, vocab: dict[str, Any]) -> list[dict[str, Any]]:
    """Resolve a symptom synonym inside the target statement, never in a complication section."""
    # The guideline lists manifestations, not mandatory criteria. Keep the
    # original phrase and require individual combination review downstream.
    if target != "急性心包炎":
        return []
    sentence = re.sub(r"\s+", "", unicodedata.normalize("NFKC", quote))
    # Parse only affirmative lists from one named subject. Do not search
    # the surrounding document for the canonical synonym (e.g. post-MI cases).
    clauses = [part for part in differential_clauses(sentence) if part]
    if len(clauses) != 1:
        return []
    head, *parts = clauses[0].split(",")
    onset = re.fullmatch(re.escape(target) + r"(?:患者)?(?:常)?表现为(.+)", head)
    if not onset or re.search(r"未|无|不|或|可|否|疑|若|伴|除", head):
        return []
    pain = next((term for term in onset[1].split("、") if term in {"胸膜刺激性疼痛", "胸膜性胸痛"}), "")
    ecg = next((i for i, part in enumerate(parts) if re.match(
        r"心电图(?:表现为?|显示|示)PR段压低(?:、|$)", part)), None)
    if not pain or ecg is None or any(not re.fullmatch(
            r"向肩部放射|前倾坐位时减轻|部分患者可闻及心包摩擦音", part) for part in parts[:ecg]):
        return []
    leaves = []
    for kind, name, phrase in (("symptom", "胸膜性胸痛", pain), ("exam", "PR段压低", "PR段压低")):
        hit = vocab.get("basis", {}).get(_norm_code(name))
        if not hit or hit[0] != kind or not hit[1] or _norm_code(hit[2]) != _norm_code(name):
            return []
        leaves.append(dict(item_kind=kind, lab_code=hit[1], lab_name=hit[2], source_phrase=phrase,
                           leaf_role="SUPPORT_TARGET", evidence_text=quote,
                           judgment={"kind": "direction", "direction": "POS"}))
    return leaves


def _coherent_decisions(leaves: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Choose one locally evidenced set. Keep exclusions separate from positive evidence."""
    exclusions = [lf for lf in leaves if lf["leaf_role"] == "RULE_OUT_TARGET"]
    supports = [lf for lf in leaves if lf["leaf_role"] == "SUPPORT_TARGET"]
    groups: dict[str, list[dict[str, Any]]] = {}
    for leaf in supports:
        # PDF line wraps do not delimit statements.
        for sentence in differential_clauses(leaf["evidence_text"]):
            if differential_sentence([{**leaf, "evidence_text": sentence}]):
                key = re.sub(r"\s+", "", unicodedata.normalize("NFKC", sentence))
                if leaf not in groups.setdefault(key, []):
                    groups[key].append(leaf)
    choices = [block for block in groups.values()
               if 2 <= len(block) <= 4 and differential_sentence(block)]
    if not choices:
        return exclusions
    # Deterministic tie break uses prior specificity order, not list length.
    best = max(choices, key=lambda block: bool(re.search(
        r"提示|鉴别|倾向|支持|考虑", differential_sentence(block)
    )))
    return [*exclusions, *best]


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
    from app.services.pack_rule_policy import PackRulePolicy
    pack_policy = PackRulePolicy(service.db)
    if doc_id and not pack_policy.allows(doc_id, 'differential'):
        return stats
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
            if not pack_policy.allows(row_doc_id, 'differential'):
                continue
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

        anchor_standards_summary: dict[str, str] = {}
        doc_titles = {}
        if "documents" in tables and any(r[1] == "title" for r in conn.execute("PRAGMA table_info(documents)")):
            doc_titles = dict(conn.execute(
                "SELECT id, title FROM documents WHERE id IN (SELECT value FROM json_each(?))",
                (json.dumps(sorted({entry["doc_id"] for entry in grouped.values() if entry["doc_id"]})),),
            ))
        source_texts: dict[str, list[str]] = {}
        if conn.execute("SELECT 1 FROM sqlite_master WHERE name='extraction_chunks'").fetchone():
            for entry in grouped.values():
                did = entry["doc_id"]
                if did and did not in source_texts:
                    source_texts[did] = [row[0] for row in conn.execute(
                        "SELECT content FROM extraction_chunks WHERE doc_id=? ORDER BY chunk_index", (did,)
                    )]
        if "basis_standards" in tables:
            anchor_codes = {pair_key[0] for pair_key in grouped}
            for ac in anchor_codes:
                std_rows = conn.execute(
                    "SELECT item_name, judgment_json FROM basis_standards "
                    "WHERE disease_code = ? AND status != 'rejected' "
                    "ORDER BY CASE WHEN status = 'active' THEN 0 ELSE 1 END, updated_at DESC LIMIT 8",
                    (ac,),
                ).fetchall()
                parts = []
                for sr in std_rows:
                    j = _json_obj(sr["judgment_json"])
                    if j.get("kind") and j.get("kind") != "review":
                        parts.append(f"{sr['item_name']}({judgment_text(j)})")
                if parts:
                    anchor_standards_summary[ac] = "、".join(parts)

    if not grouped:
        return stats

    # Aliases help locate text, but cannot pool evidence across distinct target
    # codes. Identical anchor/target code pairs were already grouped above.
    term_meta: dict[tuple[str, str], tuple[str, str]] = vocab.get("meta") or {}

    def _leaf_meta(lf: dict[str, Any]) -> tuple[str, str]:
        kind = str(lf.get("item_kind") or "exam").lower()
        code_k = str(lf.get("lab_code") or "").lower()
        name_k = _norm_code(lf.get("lab_name") or "")
        spec, fam = term_meta.get((kind, code_k), ("", ""))
        b_spec, b_fam = _BUILTIN_CONCEPT_FAMILIES.get(name_k, ("", ""))
        return (spec or b_spec, b_fam or fam)

    def _leaf_priority(lf: dict[str, Any]) -> tuple[int, int, str]:
        role = str(lf.get("leaf_role") or "SUPPORT_TARGET").upper()
        kind = str(lf.get("item_kind") or "exam").lower()
        spec, _ = _leaf_meta(lf)
        name_k = _norm_code(lf.get("lab_name") or "")
        is_abs = (lf.get("judgment") or {}).get("kind") == "absolute"
        if role == "RULE_OUT_TARGET":
            tier_rank = 0
        elif kind == "lab":
            tier_rank = 1
        elif kind == "exam" and (spec == "high" or is_abs):
            tier_rank = 2
        elif kind == "symptom":
            tier_rank = 3
        elif name_k in _LOW_SPECIFICITY_GENERIC_EXAMS or spec == "low":
            tier_rank = 5
        else:
            tier_rank = 4
        return (tier_rank, -len(str(lf.get("lab_name") or "")), str(lf.get("lab_name") or ""))

    count_by_disease: dict[str, int] = {}
    diseases_seen: set[str] = set()
    incomplete_diseases: set[str] = set()
    persisted_pairs: set[tuple[str, str]] = set()
    ordered_pairs = sorted(
        grouped.values(),
        key=lambda item: (item["disease_code"], 0 if item["priority"] == "MUST_RULE_OUT" else 1, item["target_disease_name"]),
    )
    for bucket in ordered_pairs:
        d_code = bucket["disease_code"]
        if count_by_disease.get(d_code, 0) >= max_per_disease:
            incomplete_diseases.add(d_code)
            continue
        merged_overlap = "；".join(bucket["overlap_points_list"])
        merged_diff = "；".join(bucket["diff_points_list"])
        merged_ev = bucket["evidence_texts"][0] if bucket["evidence_texts"] else ""
        src_name = bucket["source_names"][0] if bucket["source_names"] else ""
        doc_texts = source_texts.get(bucket["doc_id"])
        target_context = _collect_target_context(
            doc_texts,
            bucket["target_disease_name"],
            merged_ev,
            merged_diff,
        )

        # A complete statement with two exact dictionary hits has its own
        # extraction path. It never depends on an empty or failed model call.
        explicit = _explicit_pair(merged_ev, bucket["target_disease_name"], vocab)
        local_pair = _local_symptom_exam_pair(merged_ev, bucket["target_disease_name"], vocab) if doc_texts else []
        llm_leaves = explicit or local_pair or await _extract_diff_leaves_via_llm(
            service.llm,
            bucket["disease_name"],
            bucket["target_disease_name"],
            merged_diff,
            merged_ev,
            vocab,
            overlap_points=merged_overlap,
            target_context=target_context,
            anchor_standards=anchor_standards_summary.get(d_code, ""),
            enabled_kinds=enabled_kinds,
        )
        # A valid empty response (including all rejected items) is an abstention.
        # On transport failure retain previous drafts instead of pruning the disease.
        if llm_leaves is None:
            incomplete_diseases.add(d_code)
            stats["skipped"] += 1
            continue
        if service.llm is not None and not llm_leaves:
            stats["skipped"] += 1
            continue
        det_leaves: list[dict[str, Any]] = []
        if service.llm is None and not explicit and not local_pair:
            det_leaves = _extract_diff_leaves_deterministic(
                merged_diff,
                vocab,
                disease_name=bucket["disease_name"],
                target_name=bucket["target_disease_name"],
                overlap_points=merged_overlap,
            )
            if len(det_leaves) < 2 and vocab.get("has_basis_dict"):
                extra_text = "\n".join(p for p in (merged_ev, target_context) if p and p.strip())
                if extra_text:
                    extra_det = _extract_diff_leaves_deterministic(
                        extra_text,
                        vocab,
                        disease_name=bucket["disease_name"],
                        target_name=bucket["target_disease_name"],
                        overlap_points=merged_overlap,
                    )
                    det_leaves.extend(extra_det)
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

        # Separate decision leaves (SUPPORT/RULE_OUT) from SUGGEST_TEST so suggest tests keep a protected quota
        # A target-only standard is not evidence that distinguishes this pair.
        decision_raw = [l for l in [*llm_leaves, *det_leaves] if l.get("leaf_role") != "SUGGEST_TEST"]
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
            if kind == "symptom" and _norm_code(name) in _GENERIC_SYMPTOM_STOPWORDS:
                return None
            # 同义反复叶子：「HCM → 高血压」的鉴别条件是"出现高血压/高血压病"，剔除。
            if _same_disease_surface(name, bucket["target_disease_name"]):
                return None
            judgment = raw_leaf.get("judgment") or {"kind": "direction", "direction": "POS"}
            evidence = str(raw_leaf.get("evidence_text") or merged_ev)
            alt_surface = str(raw_leaf.get("source_phrase") or "").strip()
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
            texts = doc_texts
            if texts and not _finding_matches_sentence(evidence, name, alt_surface):
                found_ev = ""
                for alias in _target_search_aliases(bucket["target_disease_name"]):
                    found_ev = next((quote for text in texts if (quote := _local_finding_quote(
                        text, evidence, alias, name, alt_surface=alt_surface,
                    ))), "")
                    if found_ev:
                        break
                if not found_ev and target_context:
                    cand_sent = _find_local_sentence(target_context, alt_surface, name)
                    if cand_sent and _finding_matches_sentence(cand_sent, name, alt_surface):
                        found_ev = cand_sent
                if not found_ev and role == "SUGGEST_TEST":
                    # A SUGGEST_TEST derived from key_tests may sit in the adjacent chunk of the same
                    # differential section; require the exact target + test surface in one local sentence.
                    for text in texts:
                        if not any(_norm_code(a) in _norm_code(text) for a in _target_search_aliases(bucket["target_disease_name"])):
                            continue
                        for sent in re.split(r"(?<=[。！？；])", text):
                            if _finding_matches_sentence(sent, name, alt_surface):
                                found_ev = sent.strip()
                                break
                        if found_ev:
                            break
                if not found_ev:
                    return None
                evidence = found_ev
            if texts and not any(_norm_code(evidence) in _norm_code(t) for t in texts):
                return None
            if _decision_issue(name, alt_surface, evidence, judgment, role, bucket["target_disease_name"], texts):
                return None
            leaf_out = {
                "item_kind": kind,
                "lab_code": code,
                "lab_name": name,
                "edge_id": str(raw_leaf.get("edge_id") or (bucket["edge_ids"][0] if bucket["edge_ids"] else "")),
                "source_doc_id": bucket["doc_id"],
                "standard_id": raw_leaf.get("standard_id"),
                "leaf_role": role,
                "judgment": judgment,
                "evidence_text": evidence,
                "source_name": str(raw_leaf.get("source_name") or src_name),
                "judgment_text": judgment_text(judgment),
            }
            if alt_surface and _norm_code(alt_surface) != _norm_code(name):
                leaf_out["source_phrase"] = alt_surface
            if role != "SUGGEST_TEST":
                # 剔除单条缺少部位限定的泛化叶子（如「心腔扩大」→「左心室增大」），
                # 避免因这一条瑕疵叶子把同句内其余合法鉴别所见整条作废。
                compact_phrase = re.sub(r"\s+", "", alt_surface or "")
                if name == "左心室增大" and compact_phrase in {"心腔扩大", "心腔扩张", "心脏增大"}:
                    return None
                if (texts or llm_leaves) and differential_finding_issue(leaf_out):
                    return None
            return leaf_out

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

        # Contradiction guard: if another leaf's evidence explicitly negates preexcitation ('不伴预激'),
        # drop any preexcitation SUPPORT_TARGET leaf in the same rule (e.g. Fabry disease).
        all_ev_joined = " ".join(str(lf.get("evidence_text") or "") for lf in dedup_decisions)
        if re.search(r"不伴(?:心室)?预激", all_ev_joined):
            dedup_decisions = [
                lf for lf in dedup_decisions
                if not (lf.get("leaf_role") == "SUPPORT_TARGET" and _leaf_meta(lf)[1] == "preexcitation")
            ]

        # Rank by specificity and deduplicate concept families and source spans.
        dedup_decisions.sort(key=_leaf_priority)
        refined_decisions: list[dict[str, Any]] = []
        seen_families: set[tuple[str, str]] = set()
        seen_phrases: set[tuple[str, str]] = set()
        for lf in dedup_decisions:
            role = str(lf.get("leaf_role") or "SUPPORT_TARGET").upper()
            _, fam = _leaf_meta(lf)
            if fam:
                fk = (role, fam)
                if fk in seen_families:
                    continue
                seen_families.add(fk)
            sp = _norm_code(lf.get("source_phrase") or "")
            if sp:
                pk = (role, sp)
                if pk in seen_phrases:
                    continue
                seen_phrases.add(pk)
            refined_decisions.append(lf)
        dedup_decisions = refined_decisions
        if (explicit or local_pair) and len(refined_decisions) != 2:
            stats["skipped"] += 1
            continue
        if doc_texts or llm_leaves:
            dedup_decisions = _coherent_decisions(refined_decisions)
            if not dedup_decisions and bucket["priority"] == "MUST_RULE_OUT":
                # Preserve the workup reminder without inventing a positive set.
                dedup_decisions = refined_decisions[:1]
            if not dedup_decisions or len(dedup_decisions) > max_leaves:
                stats["skipped"] += 1
                continue

        # Never drop a decision condition to fit an optional test.
        if not dedup_decisions or len(dedup_decisions) > max_leaves:
            continue
        picked_decisions = dedup_decisions
        picked_suggests = dedup_suggests[:min(3, max_leaves - len(picked_decisions))]

        # Clinical precision gate (宁缺毋滥) when standardized vocab is active:
        # 1) Never emit a rule whose ONLY findings are generic low-specificity heart-failure/hypertrophy signs
        #    with zero disease-specific lab/high-spec exam/symptom cue (e.g. 糖尿病性心肌病 with only LVEF↓).
        # 2) Never emit a rule whose ONLY finding is an upper-bound wall thickness (<=15 mm) without another cue.
        if vocab.get("has_basis_dict") and picked_decisions and bucket["priority"] != "MUST_RULE_OUT":
            has_specific_cue = any(
                lf.get("leaf_role") == "RULE_OUT_TARGET"
                or lf.get("item_kind") in ("lab", "symptom")
                or (
                    lf.get("item_kind") == "exam"
                    and _norm_code(lf.get("lab_name") or "") not in _LOW_SPECIFICITY_GENERIC_EXAMS
                    and not (
                        _norm_code(lf.get("lab_name") or "") == "左心室壁增厚"
                        and (lf.get("judgment") or {}).get("operator") in ("<", "<=")
                    )
                )
                for lf in picked_decisions
            )
            if not has_specific_cue:
                continue

        combined_leaves = [*picked_decisions, *picked_suggests]
        scopes = {infer_population_scope(lf["evidence_text"], doc_titles.get(lf["source_doc_id"], ""),
                                         lf["source_name"]) for lf in picked_decisions}
        if len(scopes) > 1:
            stats["skipped"] += 1
            continue
        scope = next(iter(scopes), "")
        for idx, lf in enumerate(combined_leaves, start=1):
            lf["group_no"] = idx
            if scope:
                lf["population_scope"] = scope

        if len(combined_leaves) < min_leaves:
            continue

        quality_flags: list[str] = []
        if ((doc_texts or llm_leaves) and bucket["priority"] != "MUST_RULE_OUT"
                and execution_flags({}, {"logic_mode": "differential", "leaves": combined_leaves})):
            stats["skipped"] += 1
            continue
        if bucket["priority"] == "MUST_RULE_OUT" and require_human_must:
            quality_flags.append("must_rule_out_requires_human_review")

        has_explicit_rule_out = any(
            lf.get("leaf_role") == "RULE_OUT_TARGET" for lf in picked_decisions
        )
        diff_tier = "confirm" if not local_pair and (len(picked_decisions) >= 2 or has_explicit_rule_out) else "early"
        diff_boost = 25 if diff_tier == "confirm" else 15

        # Derive the explanation from the selected items. A model rationale
        # may still refer to discarded cues, thresholds or unsupported conclusions.
        support_leaves = [lf for lf in picked_decisions if lf["leaf_role"] == "SUPPORT_TARGET"]
        common_quote = differential_sentence(support_leaves) if len(support_leaves) > 1 else ""
        final_reason = f"围绕「{bucket['disease_name']}」鉴别「{bucket['target_disease_name']}」"
        if common_quote:
            final_reason += f"。请核对联合判定依据：{common_quote[:300]}"
        clean_diff_parts = [
            p for p in bucket["diff_points_list"]
            if p and not _GENERIC_UMBRELLA_DIFF_RE.match(p.strip())
        ]
        eff_diff_summary = common_quote or "；".join(clean_diff_parts) or final_reason or merged_diff

        rule_payload = {
            "doc_id": bucket["doc_id"],
            "disease_code": d_code,
            "disease_name": bucket["disease_name"],
            "rule_type": "differential",
            "rule_category": "differential",
            "target_disease_code": bucket["target_disease_code"],
            "target_disease_name": bucket["target_disease_name"],
            "priority": bucket["priority"],
            "diff_summary": eff_diff_summary[:1000],
            "population_scope": scope,
            "logic_mode": "differential",
            "tier": diff_tier,
            "boost_score": diff_boost,
            "leaves": combined_leaves,
            "min_hit": max(1, len(support_leaves)),
            "source_edge_ids": bucket["edge_ids"],
            "evidence_texts": list(dict.fromkeys(bucket["evidence_texts"] + [
                lf["evidence_text"] for lf in combined_leaves if lf.get("evidence_text")
            ])),
            "llm_reason": final_reason,
            "quality_flags": quality_flags,
            "test_case": service._build_test_case(
                {"disease_code": bucket["target_disease_code"], "disease_name": bucket["target_disease_name"]},
                combined_leaves,
            ),
        }
        action = service._persist(rule_payload)
        diseases_seen.add(d_code)
        persisted_pairs.add((d_code, bucket["target_disease_code"]))
        stats["candidates"] += 1
        stats[action] = stats.get(action, 0) + 1
        count_by_disease[d_code] = count_by_disease.get(d_code, 0) + 1

    # Full regeneration preserves the old draft and its evidence for comparison.
    # Never invalidate other documents during a partial or failed run.
    if not local_only and edge_ids is None and not doc_id:
        missing = {pair for pair in grouped if pair[0] not in incomplete_diseases} - persisted_pairs
        if missing:
            with service.db.connect() as conn:
                for anchor, target in missing:
                    changed = conn.execute(
                        "UPDATE generated_rules SET status='stale', "
                        "quality_flags=json_insert(COALESCE(NULLIF(quality_flags,''),'[]'),'$[#]','diff_not_reproduced'), "
                        "updated_at=strftime('%Y-%m-%dT%H:%M:%SZ','now') "
                        "WHERE disease_code=? AND target_disease_code=? AND rule_category='differential' "
                        "AND status='pending' AND COALESCE(human_locked,0)=0",
                        (anchor, target),
                    )
                    stats["staled"] += changed.rowcount

    if diseases_out is not None:
        diseases_out.update(diseases_seen)
    stats["diseases"] = len(diseases_seen)
    return stats
