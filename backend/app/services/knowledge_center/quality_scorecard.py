"""Objective, deterministic 0-100 Disease Data Quality Scorecard.

Evaluates any disease's extracted knowledge graph, dictionary candidates,
basis standards, and combination rules using explicit, auditable formulas
(zero subjective heuristics) so regressions and upgrades can be measured
uniformly across all diseases and guidelines.
"""

from __future__ import annotations

import json
import re
from collections import defaultdict
from typing import Any, Sequence

from app.services.exam_basis_dict import ExamBasisDict
from app.services.knowledge_center.graph_basis import GraphBasisMixin
from app.services.knowledge_center.graph_plans import _negated_clause
from app.services.rule_generation_service import _LOW_SPECIFICITY_EXAM_NAMES, _normalize_term_code

CODABLE_LABELS = frozenset({
    "Disease", "Complication", "Symptom", "Drug", "Check", "LabCheck",
    "Operation", "Treatment", "ExamBasis", "LabBasis",
})

_NON_SURGICAL_ICD9_RE = re.compile(r"^(?:87|88|89|90|91|93|94|95)\.|^92\.[01]")
_FAKE_EXAM_OP_NAME_RE = re.compile(r"(?:心电图|超声心动图|心电监测|磁共振|核素显像)")
_LAB_ANALYTE_RE = re.compile(
    r"(?:^|\b)(?:NT-?proBNP|BNP|eGFR|GFR|cTn[IT]?|CK-?MB|LDL|HDL|HbA1c|INR|CRP|PCT|ALT|AST)(?:\b|$)"
    r"|(?:内皮素|尿酸|肌酐|胆红素|转氨酶|肌钙蛋白|钠尿肽|白蛋白|血糖|血钾|血钠|血脂|胆固醇|二聚体)$",
    re.IGNORECASE,
)
_BIB_SECTION_RE = re.compile(r"参考文献|references|致谢|编写委员会|写作组|专家组", re.IGNORECASE)
_BIB_QUOTE_RE = re.compile(r"(?:^\s*\[\s*\d{1,3}\s*\]|［\s*J\s*］|\[J\]|et\s+al\.)", re.IGNORECASE)


def _norm_ws(text: str) -> str:
    return re.sub(r"\s+", "", str(text or "")).lower()


def evaluate_disease_quality(
    db: Any,
    *,
    doc_ids: Sequence[str],
    disease_code: str = "",
) -> dict[str, Any]:
    """Compute a transparent 0-100 quality scorecard for a disease's documents."""
    docs = [str(d).strip() for d in doc_ids if str(d or "").strip()]
    if not docs:
        raise ValueError("doc_ids must not be empty")
    doc_set = set(docs)
    ph = ",".join("?" * len(docs))

    with db.connect() as conn:
        tables = {
            r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        }
        has_node_sources = "kg_node_sources" in tables
        has_rel_sources = "kg_rel_sources" in tables

        if has_node_sources:
            nodes = [
                dict(r)
                for r in conn.execute(
                    f"SELECT n.id, n.label, n.name, n.dict_code, n.dict_term_code, n.status, "
                    f"       n.quality_flags, n.source_doc_ids_json, n.source_section, n.evidence_json "
                    f"FROM kg_nodes n "
                    f"WHERE n.doc_id IN ({ph}) "
                    f"   OR EXISTS (SELECT 1 FROM kg_node_sources s WHERE s.node_id = n.id AND s.doc_id IN ({ph}))",
                    (*docs, *docs),
                ).fetchall()
            ]
        else:
            nodes = [
                dict(r)
                for r in conn.execute(
                    f"SELECT id, label, name, dict_code, dict_term_code, status, "
                    f"       quality_flags, '[]' AS source_doc_ids_json, source_section, evidence_json "
                    f"FROM kg_nodes WHERE doc_id IN ({ph})",
                    docs,
                ).fetchall()
            ]

        active_nodes = [n for n in nodes if n["status"] == "active"]
        codable_active = [n for n in active_nodes if n["label"] in CODABLE_LABELS]
        coded_active = [n for n in codable_active if str(n.get("dict_term_code") or "").strip()]
        conflict_nodes = [
            n["name"]
            for n in active_nodes
            if "dict_conflict" in str(n.get("quality_flags") or "")
        ]

        # ── Dimension 1: Coding Completeness (25 pts) ──
        coding_ratio = len(coded_active) / max(1, len(codable_active))
        coding_score = round(min(20.0, 20.0 * coding_ratio) + max(0.0, 5.0 - 1.5 * len(conflict_nodes)), 1)

        # ── Dimension 2: Ontology & Structural Purity (25 pts) ──
        issues: list[str] = []
        polluted_plans: list[str] = []
        for n in active_nodes:
            if n["label"] == "TREATMENT_PALN":
                src_docs = json.loads(n.get("source_doc_ids_json") or "[]")
                if any(d not in doc_set for d in src_docs):
                    polluted_plans.append(n["name"])

        fake_ops = [
            n["name"]
            for n in active_nodes
            if n["label"] == "Operation"
            and (
                _NON_SURGICAL_ICD9_RE.match(str(n.get("dict_term_code") or ""))
                or _FAKE_EXAM_OP_NAME_RE.search(str(n.get("name") or ""))
            )
        ]
        bad_dosage = [
            n["name"]
            for n in active_nodes
            if n["label"] == "DosageRegimen"
            and GraphBasisMixin._DOSAGE_SURGERY_NAME_RE.search(str(n.get("name") or ""))
        ]
        bad_exam_plans = [
            n["name"]
            for n in active_nodes
            if n["label"] == "EXAM_PLAN"
            and GraphBasisMixin._EXAM_PLAN_SURGERY_RE.search(str(n.get("name") or ""))
        ]

        followup_bad_rows = conn.execute(
            f"SELECT p.name AS plan_name, e.label AS end_label, e.name AS end_name "
            f"FROM kg_relationships r "
            f"JOIN kg_nodes p ON p.id = r.start_node_id "
            f"JOIN kg_nodes e ON e.id = r.end_node_id "
            f"WHERE p.label = 'TREATMENT_PALN' AND (p.name LIKE '%随访%' OR p.name LIKE '%复查%') "
            f"  AND e.label IN ('Operation', 'Treatment') AND r.status = 'active' "
            f"  AND (p.doc_id IN ({ph})"
            + (
                f" OR EXISTS (SELECT 1 FROM kg_node_sources s WHERE s.node_id = p.id AND s.doc_id IN ({ph}))"
                if has_node_sources
                else ""
            )
            + ")",
            (*docs, *docs) if has_node_sources else docs,
        ).fetchall()
        followup_surgeries = [f"{r['plan_name']}->{r['end_name']}" for r in followup_bad_rows]

        bib_nodes: list[str] = []
        multi_en_ghosts: list[str] = []
        for n in active_nodes:
            sec = str(n.get("source_section") or "")
            ev_raw = str(n.get("evidence_json") or "")
            quote = ""
            if ev_raw:
                try:
                    ev = json.loads(ev_raw)
                    if isinstance(ev, dict):
                        quote = str((ev.get("mention") or {}).get("quote") or "")
                except (TypeError, ValueError):
                    pass
            if _BIB_SECTION_RE.search(sec) or _BIB_QUOTE_RE.search(quote):
                bib_nodes.append(f"{n['label']}:{n['name']}")
            if (
                n["label"] in {"Disease", "Imageology", "EXAM_PLAN", "TREATMENT_MANAGEMENT"}
                and not str(n.get("dict_term_code") or "").strip()
                and GraphBasisMixin._MULTI_WORD_ENGLISH_RE.match(str(n.get("name") or "").strip())
            ):
                multi_en_ghosts.append(f"{n['label']}:{n['name']}")

        seen_norm: dict[tuple[str, str], list[str]] = defaultdict(list)
        for n in active_nodes:
            seen_norm[(n["label"], _norm_ws(n["name"]))].append(n["name"])
        ws_dups = [
            f"{lbl}:{sorted(set(names))}"
            for (lbl, _k), names in seen_norm.items()
            if len(set(names)) > 1
        ]

        purity_deduct = (
            min(10.0, 8.0 * len(polluted_plans))
            + min(10.0, 2.5 * len(fake_ops))
            + min(8.0, 2.0 * (len(bad_dosage) + len(bad_exam_plans)))
            + min(6.0, 2.0 * len(followup_surgeries))
            + min(6.0, 2.0 * len(bib_nodes))
            + min(6.0, 1.5 * len(multi_en_ghosts))
            + min(4.0, 1.0 * len(ws_dups))
        )
        purity_score = round(max(0.0, 25.0 - purity_deduct), 1)
        if polluted_plans:
            issues.append(f"跨病种方案污染({len(polluted_plans)}): {polluted_plans[:3]}")
        if fake_ops:
            issues.append(f"假检查手术({len(fake_ops)}): {fake_ops[:5]}")
        if bad_dosage:
            issues.append(f"用药方案含手术({len(bad_dosage)}): {bad_dosage[:3]}")
        if bad_exam_plans:
            issues.append(f"检查方案含手术/操作({len(bad_exam_plans)}): {bad_exam_plans[:5]}")
        if followup_surgeries:
            issues.append(f"随访方案误挂手术/治疗({len(followup_surgeries)}): {followup_surgeries[:4]}")
        if bib_nodes:
            issues.append(f"参考文献噪音节点({len(bib_nodes)}): {bib_nodes[:4]}")
        if multi_en_ghosts:
            issues.append(f"无码多词英文孤点({len(multi_en_ghosts)}): {multi_en_ghosts[:4]}")
        if ws_dups:
            issues.append(f"空格重复节点({len(ws_dups)}): {ws_dups[:4]}")

        # ── Dimension 3: Evidence & Polarity Safety (20 pts) ──
        with_evidence = 0
        for n in active_nodes:
            ev_raw = str(n.get("evidence_json") or "")
            if not ev_raw:
                continue
            try:
                ev = json.loads(ev_raw)
                if isinstance(ev, dict) and (ev.get("mention") or ev.get("properties")):
                    with_evidence += 1
            except (TypeError, ValueError):
                pass
        evidence_ratio = with_evidence / max(1, len(active_nodes))

        plan_edges = conn.execute(
            f"SELECT p.name AS plan_name, r.relation_type, r.end_node_name, r.evidence_json "
            f"FROM kg_relationships r JOIN kg_nodes p ON p.id = r.start_node_id "
            f"WHERE p.label = 'TREATMENT_PALN' AND r.status = 'active' "
            f"  AND r.relation_type IN ('TREATMENT_PALN_HAS_DRUG','TREATMENT_PALN_HAS_OPERATION','TREATMENT_PALN_HAS_TREATMENT') "
            f"  AND (r.doc_id IN ({ph})"
            + (
                f" OR EXISTS (SELECT 1 FROM kg_rel_sources s WHERE s.rel_id = r.id AND s.doc_id IN ({ph}))"
                if has_rel_sources
                else ""
            )
            + ")",
            (*docs, *docs) if has_rel_sources else docs,
        ).fetchall()
        contra_plan_edges: list[str] = []
        for pe in plan_edges:
            q = ""
            if pe["evidence_json"]:
                try:
                    q = str(json.loads(pe["evidence_json"]).get("quote") or "")
                except (TypeError, ValueError):
                    pass
            if q and _negated_clause(q, str(pe["end_node_name"] or "")):
                contra_plan_edges.append(f"{pe['plan_name']}->{pe['end_node_name']}")
        if contra_plan_edges:
            issues.append(f"治疗方案疑似误挂禁忌/Ⅲ类推荐项({len(contra_plan_edges)}): {contra_plan_edges[:5]}")
        evidence_polarity_score = round(
            10.0 * evidence_ratio + max(0.0, 10.0 - 2.5 * len(contra_plan_edges)), 1
        )

        # ── Dimension 4: Dictionary Candidate Hygiene (15 pts) ──
        lab_sample_analytes: list[str] = []
        vjc_exam_ambig: list[str] = []
        exam_basis_missing: list[str] = []
        if {"dict_candidates", "dict_candidate_sources"} <= tables:
            cands = conn.execute(
                f"SELECT DISTINCT c.category, c.kind, c.raw, c.options_json "
                f"FROM dict_candidates c JOIN dict_candidate_sources s ON s.candidate_id = c.id "
                f"WHERE s.doc_id IN ({ph}) AND c.review_status = 'pending'",
                docs,
            ).fetchall()
            for c in cands:
                if c["category"] == "lab_sample" and _LAB_ANALYTE_RE.search(str(c["raw"] or "")):
                    lab_sample_analytes.append(c["raw"])
                elif c["category"] == "exam" and c["kind"] == "ambiguous":
                    try:
                        opts = json.loads(c["options_json"] or "[]")
                    except (TypeError, ValueError):
                        opts = []
                    codes = [str(o.get("code") or "") for o in opts if isinstance(o, dict)]
                    has_vjc = any(cd.upper().startswith("VJC") for cd in codes)
                    has_e = any(re.match(r"^E\d", cd, re.IGNORECASE) for cd in codes)
                    if has_vjc and has_e:
                        vjc_exam_ambig.append(c["raw"])
                elif c["category"] == "exam_basis" and c["kind"] == "missing":
                    exam_basis_missing.append(c["raw"])
        cand_deduct = (
            min(6.0, 2.0 * len(lab_sample_analytes))
            + min(6.0, 1.5 * len(vjc_exam_ambig))
            + min(3.0, 0.5 * len(exam_basis_missing))
        )
        candidate_score = round(max(0.0, 15.0 - cand_deduct), 1)
        if lab_sample_analytes:
            issues.append(f"标本候选混入检验指标({len(lab_sample_analytes)}): {lab_sample_analytes[:4]}")
        if vjc_exam_ambig:
            issues.append(f"检查候选存在VJC伪冲突({len(vjc_exam_ambig)}): {vjc_exam_ambig[:4]}")

        # ── Dimension 5: Basis Standards & Combination Rule Rigor (15 pts) ──
        stds: list[dict[str, Any]] = []
        rules: list[dict[str, Any]] = []
        if "basis_standards" in tables:
            where = f"doc_id IN ({ph})"
            params: list[Any] = list(docs)
            if disease_code:
                where = f"({where} OR disease_code = ?)"
                params.append(disease_code)
            stds = [
                dict(r)
                for r in conn.execute(
                    f"SELECT item_kind, item_code, item_name, judgment_json, status FROM basis_standards WHERE {where}",
                    params,
                ).fetchall()
            ]
        if "generated_rules" in tables:
            where = f"doc_id IN ({ph})"
            params = list(docs)
            if disease_code:
                where = f"({where} OR disease_code = ?)"
                params.append(disease_code)
            rules = [
                dict(r)
                for r in conn.execute(
                    f"SELECT condition_json, status FROM generated_rules WHERE {where}",
                    params,
                ).fetchall()
            ]

    truncated_units: list[str] = []
    for s in stds:
        try:
            j = json.loads(s.get("judgment_json") or "{}")
        except (TypeError, ValueError):
            j = {}
        unit = str(j.get("unit") or "").strip()
        if unit.endswith("/"):
            truncated_units.append(f"{s['item_name']}:{unit}")

    false_confirm_rules: list[str] = []
    ungrouped_same_family_rules: list[str] = []
    for r in rules:
        try:
            cond = json.loads(r.get("condition_json") or "{}")
        except (TypeError, ValueError):
            cond = {}
        leaves = cond.get("leaves") or []
        tier = str(cond.get("tier") or "confirm").lower()
        non_sym = [lf for lf in leaves if lf.get("item_kind") != "symptom"]
        non_sym_groups = {lf.get("group_no") for lf in non_sym}
        if tier == "confirm" and len(non_sym_groups) == 1 and non_sym:
            all_low = True
            for lf in non_sym:
                if lf.get("item_kind") != "exam":
                    all_low = False
                    break
                meta = ExamBasisDict.metadata(db, str(lf.get("lab_code") or ""))
                if not any(meta.values()):
                    meta = ExamBasisDict.metadata(db, str(lf.get("lab_name") or ""))
                spec = meta.get("specificity") or ""
                if spec == "high":
                    all_low = False
                    break
                if spec != "low" and (
                    _normalize_term_code(str(lf.get("lab_name") or "")) not in _LOW_SPECIFICITY_EXAM_NAMES
                    and _normalize_term_code(str(lf.get("lab_code") or "")) not in _LOW_SPECIFICITY_EXAM_NAMES
                ):
                    all_low = False
                    break
            if all_low:
                false_confirm_rules.append("+".join(str(lf.get("lab_name")) for lf in leaves))
        # Check if two leaves share the same exam concept_family yet sit in different groups
        fam_groups: dict[str, set[Any]] = defaultdict(set)
        for lf in non_sym:
            if lf.get("item_kind") != "exam":
                continue
            meta = ExamBasisDict.metadata(db, str(lf.get("lab_code") or ""))
            if not any(meta.values()):
                meta = ExamBasisDict.metadata(db, str(lf.get("lab_name") or ""))
            fam = meta.get("concept_family") or ""
            if fam:
                fam_groups[fam].add(lf.get("group_no"))
        for fam, grps in fam_groups.items():
            if len(grps) > 1:
                ungrouped_same_family_rules.append(f"{fam}:{'+'.join(str(lf.get('lab_name')) for lf in leaves)}")

    basis_pts = min(5.0, len(stds) * 0.5) + max(0.0, 2.0 - 1.0 * len(truncated_units))
    if not rules:
        rule_pts = 4.0 if len(stds) < 2 else 0.0
    else:
        rule_pts = max(
            0.0,
            8.0 - 4.0 * len(false_confirm_rules) - 2.0 * len(ungrouped_same_family_rules),
        )
    basis_rule_score = round(basis_pts + rule_pts, 1)
    if truncated_units:
        issues.append(f"依据标准单位截断({len(truncated_units)}): {truncated_units[:3]}")
    if false_confirm_rules:
        issues.append(f"低特异性伪确诊规则({len(false_confirm_rules)}): {false_confirm_rules[:3]}")
    if ungrouped_same_family_rules:
        issues.append(f"同概念族未合并OR组({len(ungrouped_same_family_rules)}): {ungrouped_same_family_rules[:3]}")

    total_score = round(
        coding_score + purity_score + evidence_polarity_score + candidate_score + basis_rule_score,
        1,
    )
    return {
        "total_score": total_score,
        "dimensions": {
            "coding_completeness": {
                "score": coding_score,
                "max": 25.0,
                "coded": len(coded_active),
                "codable": len(codable_active),
                "coding_rate": round(coding_ratio * 100.0, 1),
                "conflict_nodes": len(conflict_nodes),
            },
            "ontology_purity": {
                "score": purity_score,
                "max": 25.0,
                "polluted_plans": len(polluted_plans),
                "fake_exam_operations": len(fake_ops),
                "bad_dosage_regimens": len(bad_dosage),
                "bad_exam_plans": len(bad_exam_plans),
                "followup_surgeries": len(followup_surgeries),
                "bibliography_nodes": len(bib_nodes),
                "multi_word_english_ghosts": len(multi_en_ghosts),
                "whitespace_duplicates": len(ws_dups),
            },
            "evidence_and_polarity": {
                "score": evidence_polarity_score,
                "max": 20.0,
                "evidence_rate": round(evidence_ratio * 100.0, 1),
                "contraindicated_plan_edges": len(contra_plan_edges),
            },
            "candidate_hygiene": {
                "score": candidate_score,
                "max": 15.0,
                "lab_sample_analytes": len(lab_sample_analytes),
                "vjc_exam_ambiguous": len(vjc_exam_ambig),
                "exam_basis_missing": len(exam_basis_missing),
            },
            "basis_and_rule_rigor": {
                "score": basis_rule_score,
                "max": 15.0,
                "basis_standards": len(stds),
                "generated_rules": len(rules),
                "truncated_units": len(truncated_units),
                "false_confirm_rules": len(false_confirm_rules),
                "ungrouped_same_family_rules": len(ungrouped_same_family_rules),
            },
        },
        "summary": {
            "total_nodes": len(nodes),
            "active_nodes": len(active_nodes),
            "codable_active": len(codable_active),
            "coded_active": len(coded_active),
            "basis_standards": len(stds),
            "generated_rules": len(rules),
        },
        "issues": issues,
    }
