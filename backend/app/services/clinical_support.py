"""Claim identity and evidence eligibility shared by extraction and downstream readers."""
from __future__ import annotations

import hashlib
import json
import re
import unicodedata

from app.services.clinical_conditions import BOUND, eligibility_text, normalize, restriction_flags, restrictions


PLAN_PREFIXES = ("TREATMENT_PALN_", "TREATMENT_PLAN_")
PLAN_ROOTS = {"DISEASE_HAS_TREATMENT_PALN", "DISEASE_HAS_TREATMENT_PLAN"}
DECISIONS = {
    "HAS_DRUG", "DISEASE_HAS_INDICATED_DRUG", "RECOMMEND_TREATMENT", "RECOMMEND_OPERATION",
    "DRUG_HAS_DOSAGE_REGIMEN", "DISEASE_HAS_DOSAGE_REGIMEN",
    "DOSAGE_REGIMEN_APPLIES_POPULATION_STRATUM", "DRUG_CONTRAINDICATED_FOR_POPULATION_STRATUM",
}


def therapeutic(kind: str) -> bool:
    return (kind in DECISIONS or kind in PLAN_ROOTS or kind.startswith(PLAN_PREFIXES)
            or kind.startswith("DISEASE_HAS_CONTRAINDICATED_"))


def preserve_claims(main: dict, incoming: dict) -> bool:
    """One canonical edge per triple. Never attach another claim's attributes to it."""
    kind = main.get("type") or ""
    if not therapeutic(kind) and kind not in {"RECOMMEND_CHECK", "RECOMMEND_LAB_CHECK"}:
        return False

    def claim(edge):
        props = dict(edge.get("properties") or {})
        return {"quote": edge.get("evidence") or props.get("evidence_text") or "", "properties": props,
                **({"_verification": edge["_verification"]} if "_verification" in edge else {})}

    primary = claim(main)
    for candidate in (claim(incoming), *incoming.get("other_claims", [])):
        if candidate == primary or candidate in main.get("other_claims", []):
            continue
        main.setdefault("other_claims", []).append(candidate)
    return True


def canonical_claims(edges):
    """Also cover names redirected late, during persistence."""
    result, seen = [], {}
    for edge in edges:
        key = tuple(edge.get(k) for k in ("start", "type", "end"))
        if key in seen and preserve_claims(seen[key], edge):
            continue
        seen[key] = edge
        result.append(edge)
    return result


def compact(value):
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", str(value or ""))).strip("。;,")


# Only explicit opposites may release a positive/negative pair automatically.
_OPPOSITES = (
    (r"成人|成年", r"儿童|小儿"),
    (r"(?<![非无])梗阻性|有(?:左心室流出道)?梗阻", r"非梗阻性|无(?:左心室流出道)?梗阻"),
    (r"非妊娠|未妊娠", r"(?<![非未])妊娠"),
    (r"无症状", r"有症状"),
    (r"术前", r"术后"),
)


def disjoint_conditions(left, right):
    a, b = compact(left), compact(right)
    if any(re.search(r"或|;|以及|包括|除外|除非", v) for v in (a, b)):
        return False
    for x, y in _OPPOSITES:
        def side(text):
            return int(bool(re.search(x, text))) - int(bool(re.search(y, text)))
        if side(a) * side(b) == -1:
            return True
    return False


def disjoint_scope_edges(
    left_props: dict | None,
    right_props: dict | None,
    *,
    target_name: str = "",
    left_quote: str = "",
    right_quote: str = "",
) -> bool:
    """Check whether positive/negative therapeutic edges apply to mutually exclusive
    clinical scopes (combining lexical opposites + 4D hemodynamic/stage/setting strata).
    """
    lp = dict(left_props or {})
    rp = dict(right_props or {})
    l_cond = str(lp.get("condition") or lp.get("usage_note") or "").strip()
    r_cond = str(rp.get("condition") or rp.get("usage_note") or "").strip()
    if disjoint_conditions(l_cond, r_cond):
        return True
    from app.services.clinical_scope import scopes_are_disjoint

    return scopes_are_disjoint(
        lp,
        rp,
        target_name=target_name,
        left_quote=left_quote or str(lp.get("evidence_text") or ""),
        right_quote=right_quote or str(rp.get("evidence_text") or ""),
    )


def in_source(value, source):
    term, text = normalize(value), normalize(source)
    if not term:
        return False
    lead = r"(?<![\d.<>≤≥])" if term[0].isdigit() else r"(?<![非无未不])"
    tail = r"(?!\d|\.\d)" if term[-1].isdigit() else ""
    return bool(re.search(lead + re.escape(term) + tail, text))


def plan_scope_missing(subtype, text):
    subtype = compact(subtype)
    parts = re.split(r"合并|伴有|表现为|并发(?!症)", subtype)
    terms = [p for p in parts[1:] if p]
    # Include the primary stratum even when the secondary diagnosis matches.
    terms.extend(re.findall(r"非梗阻性|梗阻性|成人|成年|儿童|老年|妊娠期?|终末期|高危|无症状|有症状", parts[0]))
    if not terms and subtype and subtype not in {"通用", "全部", "所有患者"}:
        terms.append(subtype)
    return any(not in_source(term, text) for term in terms)


def source_heading(chunk, span):
    """Use only the nearest physical heading before the quote. Never use generated plan labels."""
    if not chunk or not span or span.get("status") not in {"exact", "exact_ws", "citation"}:
        return ""
    body = chunk.get("content") or ""
    prefix = body[:span["start"]]
    headings = re.findall(r"(?m)^[ \t]*(?:\d+(?:\.\d+)+[ \t]+|[（(]\d+[）)])([^\n。；]{2,48})$", prefix)
    if headings:
        return headings[-1].strip()
    return str(chunk.get("section_title") or "").strip()[:100]


def check_source_scope(aligner, span, props, evidence):
    """Check restrictions outside the model-selected substring on its physical line."""
    if not aligner or not span or span.get("status") not in {"exact", "exact_ws", "citation"}:
        return []
    chunk = aligner.chunk_at(span["chunk_index"]) or {}
    body = chunk.get("content") or ""
    flags = []
    if aligner.ambiguous_context(span["quote"]):
        flags.append("ambiguous_source_scope")
    if "[流程图" in body:
        flags.append("diagram_branch_unverified")
    start = span["start"]
    prefix = re.split(r"[。；！？\n]", body[max(0, start-160):start])[-1]
    declared = (str(props.get("condition") or ""), str(props.get("population") or ""))
    # A quote may start immediately after a negation or stop before an exception.
    # Do not cross a sentence, row or cell boundary to find such qualifiers.
    suffix = ("" if re.search(r"[。；！？]$", span["quote"].rstrip()) else
              re.split(r"[。；！？\n\t]", body[span["end"]:span["end"]+100])[0])
    if re.search(r"(?:不|未|尚无证据|不应|不可|禁止|避免)\s*$", prefix):
        evidence["source_prefix"] = prefix
        flags.append("truncated_source_scope")
    if suffix and re.search(r"除外|除非|例外|不适用|不推荐|禁用|仅限|但(?:不|需|应)|前提是", suffix):
        evidence["source_suffix"] = suffix
        flags.append("truncated_source_scope")
    if "[TABLE]" in body and "\t" in body:
        marker = evidence.get("grade_marker") or {}
        header = marker.get("header") or next((line for line in body.splitlines() if "\t" in line), "")
        if re.search(r"人群|条件|情形|类型|分型|场景|亚组|适用|分层", header.split("\t")[0]):
            line = body[body.rfind("\n", 0, start)+1:].split("\n", 1)[0]
            scope = line.split("\t")[0].strip()
            evidence["source_row"] = line[:1000]
            if (not scope or line.count("\t") != header.count("\t")
                    or not any(in_source(scope, field) for field in declared)):
                flags.append("table_row_scope_unverified")
    elif prefix and re.search(r"若|如果|仅限|除非|禁忌|合并|儿童|成人|老年|妊娠|[<>≥≤]|\d+(?:小时|天|周)内", prefix):
        evidence["source_prefix"] = prefix
        if not any(in_source(prefix, field) for field in declared):
            flags.append("truncated_source_scope")
    return list(dict.fromkeys(flags))


_STRATA = re.compile(
    r"非梗阻性|梗阻性|成人|儿童|老年|非妊娠|妊娠期?|终末期|无症状|有症状|"
    r"(?:合并|伴有)[^,。;时者的且或]{1,18}?(?=患者|时|者|的|且|或|,|;|$)"
)
_PREMISE = re.compile(
    r"(?:^|[,;。])(?:如果|如(?=[无有])|若|仅当|仅限于?|除非)([^,。;]{1,80})(?=[,。;]|$)"
)
_UNCERTAIN = re.compile(
    r"疗效.{0,5}(?:不确切|不明确|未证实|尚不清楚|不确定)|尚无证据支持|尚有争议|证据不足|缺乏证据|慎用|谨慎使用"
)
_NEGATED = re.compile(r"不推荐|不适用|不建议|不应(?:使用|应用|给予|行)|禁止使用|禁用|应避免(?:使用|应用)")


def scope_details(props, *, relation_type: str = "", target_name: str = "", quote: str = "", doc_title: str = ""):
    """Keep the original expression. Extract limits and 4D clinical strata, never infer AND/OR."""
    from app.services.clinical_scope import enrich_clinical_scope

    condition, population = (str(props.get(k) or "") for k in ("condition", "population"))
    expression = normalize(condition) + ";" + normalize(population)
    enriched = enrich_clinical_scope(relation_type, target_name, props, quote=quote, doc_title=doc_title)
    return {
        "condition": condition, "population": population,
        "strata": list(dict.fromkeys(_STRATA.findall(expression))),
        "bounds": [m.groupdict(default="") for m in BOUND.finditer(expression)],
        "constraints": restrictions(expression),
        "hemodynamic_subtype": enriched.get("hemodynamic_subtype", "all"),
        "heart_function_stage": enriched.get("heart_function_stage", "all"),
        "care_setting": enriched.get("care_setting", "routine_management"),
        "polarity": enriched.get("clinical_polarity") or enriched.get("polarity", "RECOMMEND"),
    }


def intervention_mentioned(name, aliases, quote):
    """Ground the intervention itself, including an attested alias or generic drug name."""
    names = [name, *(aliases if isinstance(aliases, list) else [])]
    text = compact(quote)
    for candidate in names:
        if not isinstance(candidate, str):
            continue
        term = compact(candidate)
        short = re.sub(r"^(?:盐酸|硫酸|磷酸|酒石酸|富马酸)|(?:片|胶囊|注射液)$", "", term)
        for value in {term, short}:
            if len(value) < 2:
                continue
            if value.isascii() and value.isalnum():
                if re.search(r"(?<![A-Za-z0-9])" + re.escape(value) + r"(?![A-Za-z0-9])", text):
                    return True
            elif value in text:
                return True
    return False


def decision_flags(kind, quote, props, heading="", target="", aliases=None):
    if not therapeutic(kind) or not quote:
        return []
    flags = []
    text = compact(quote)
    condition, population = (compact(props.get(k)) for k in ("condition", "population"))
    if kind.startswith(PLAN_PREFIXES) and "_HAS_" not in kind:
        return flags
    if "CONTRAINDICATED" not in kind and kind not in PLAN_ROOTS:
        if (compact(props.get("recommendation_class")).upper().removesuffix("类") == "III"
                or re.search(r"既往使用|既往服用|曾使用|曾接受|病史中|仅供研究|尚无明确证据", text)
                or _UNCERTAIN.search(text)):
            flags.append("recommendation_uncertain")
        clauses = [c for c in re.split(r"[,。;]", text)
                   if (compact(target) and compact(target) in c) or intervention_mentioned(target, aliases, c)]
        if _NEGATED.search("。".join(clauses) if clauses else text):
            flags.append("positive_recommendation_negated")
    if population and not any(in_source(population, s) for s in (quote, heading)):
        flags.append("population_unverified")
    # Check both added and omitted restrictions. Do not combine separate pieces
    # of a number, or accept a match inside a different comparator.
    source = normalize(quote)
    claimed = normalize(condition) + ";" + normalize(population)
    if any(not any(in_source(term, s) for s in (quote, heading))
           for term in _STRATA.findall(normalize(condition))):
        flags.append("condition_unverified")
    if any(not in_source(m[0], source) for m in BOUND.finditer(claimed)):
        flags.append("condition_unverified")
    if ";" in condition and not all(in_source(part, quote) for part in condition.split(";") if part):
        flags.append("multiple_condition_scopes")
    if (any(not in_source(m[1], condition) for m in _PREMISE.finditer(text))
            or any(not in_source(term, claimed) for term in re.findall(
                r"无禁忌证?|不能耐受|不耐受|治疗无效|血流动力学不稳定|血流动力学稳定", source))
            or any(not in_source(m[0], claimed) for m in BOUND.finditer(eligibility_text(source)))
            or any(not in_source(term, claimed) for term in re.findall(
                r"成人|儿童|老年|妊娠期?|终末期|非梗阻性|梗阻性", source))):
        flags.append("recommendation_condition_missing")
    if kind not in PLAN_ROOTS:
        flags.extend(restriction_flags(quote, condition, population))
    return flags


CONFLICTS = {"verifier_conflict", "scope_interval_mismatch", "scope_bound_mismatch", "scope_logic_mismatch",
             "positive_recommendation_negated", "polarity_conflict", "grade_conflicts_with_quote",
             "polarity_reversed_in_quote", "drug_edge_negated_in_quote", "plan_strategy_mismatch"}
MISSING = {"relation_source_missing", "relation_source_fuzzy", "quote_not_sentence", "no_relation_evidence"}


def assessment(flags, evidence):
    if CONFLICTS.intersection(flags):
        return "CONFLICTED"
    if MISSING.intersection(flags) or not evidence.get("quote"):
        return "INSUFFICIENT"
    if flags or evidence.get("unreviewed_claims"):
        return "PARTIALLY_SUPPORTED"
    if evidence.get("status") not in {"exact", "exact_ws", "citation"}:
        return "UNVERIFIED"
    return "SUPPORTED"


def support_status(raw, kind):
    """A missing result on older treatment extracts never means verified."""
    if isinstance(raw, str):
        try:
            raw = json.loads(raw or "{}")
        except ValueError:
            return "UNVERIFIED"
    if isinstance(raw, list) and all(isinstance(q, str) for q in raw):
        # Historical source snapshots stored quotes as a JSON array.
        raw = {"quote": raw[0] if raw else ""}
    if not isinstance(raw, dict):
        return "UNVERIFIED"
    status = raw.get("support_status")
    if status == "SUPPORTED" and not str(raw.get("quote") or "").strip():
        return "INSUFFICIENT"
    if raw.get("unreviewed_claims") and status in (None, "SUPPORTED"):
        return "PARTIALLY_SUPPORTED"
    if status is not None:
        return status if status in ("SUPPORTED", "CONFLICTED", "INSUFFICIENT", "PARTIALLY_SUPPORTED") else "UNVERIFIED"
    if therapeutic(kind or ""):
        return "UNVERIFIED"
    # Unassessed historical non-treatment edges keep the existing review policy.
    return "LEGACY"


def eligible(raw, kind):
    return support_status(raw, kind) in {"SUPPORTED", "LEGACY"}


def review_token(row):
    """Bind a human decision to the exact claim list and properties shown."""
    fields = ("id", "doc_id", "start_node_id", "end_node_id", "relation_type",
              "properties_json", "evidence_json", "quality_flags", "status")
    return hashlib.sha256(json.dumps([row[key] for key in fields]).encode()).hexdigest()
