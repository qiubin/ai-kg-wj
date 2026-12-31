"""HCM Specialist Clinical Knowledge Graph & Golden Rules Upgrade Script.

Executes the 3-pillar cardiology clinical refactoring on the knowledge database:
1. Merges split synonym Disease node `肥厚性心肌病 (I42.200x002)` into canonical
   `肥厚型心肌病 (I42.200)`, preserving adult + pediatric stratified criteria and
   cascading `basis_standards` / `generated_rules`.
2. Backfills 4D clinical scope attributes (`hemodynamic_subtype`,
   `heart_function_stage`, `care_setting`, `polarity`) across all HCM edges,
   isolates emergency interventions and reports polarity conflicts for review.
3. Retires clinically inverted LLM-inferred rules and binds the 15 HCM Golden
   Clinical Pathway Rules (`HCM-G01`..`HCM-G15`) to live graph evidence and codes.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
from typing import Any

BACKEND_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND_ROOT))

from app.core.config import Settings
from app.db.database import Database, register_evidence_checks, utc_now
from app.services.clinical_scope import enrich_clinical_scope
from app.services.clinical_support import disjoint_scope_edges, scope_details
from app.services.hcm_golden_rules import sync_specialist_pack_rules
from app.services.knowledge_center_service import KnowledgeCenterService
from app.services.recommendation_evidence import RELATION_REVIEW_FLAGS, live_context_flags

UNLOCKABLE_THERAPEUTIC_TYPES = frozenset({
    "DISEASE_HAS_INDICATED_DRUG",
    "DISEASE_HAS_CONTRAINDICATED_DRUG",
    "DISEASE_HAS_DOSAGE_REGIMEN",
    "RECOMMEND_OPERATION",
    "DISEASE_HAS_CONTRAINDICATED_OPERATION",
    "RECOMMEND_TREATMENT",
})

POLARITY_PAIRS = (
    ("DISEASE_HAS_INDICATED_DRUG", "DISEASE_HAS_CONTRAINDICATED_DRUG"),
    ("RECOMMEND_OPERATION", "DISEASE_HAS_CONTRAINDICATED_OPERATION"),
    ("RECOMMEND_TREATMENT", "DISEASE_HAS_CONTRAINDICATED_TREATMENT"),
)

STRATIFIED_HCM_CRITERIA = (
    "【成人标准（2023指南）】二维超声心动图或CMR测量左心室舒张末任意节段室壁厚度≥15 mm，且无其他已知可引起心肌肥厚的病因；"
    "室壁厚度13~14 mm伴HCM家族史或致病基因检测阳性亦可诊断。"
    "【儿童标准（2019共识）】左心室壁厚度超过同年龄、同性别、同体表面积均值+2SD（Z值>2），并除外先天性心脏病、高血压等负荷增加或全身代谢性疾病。"
)


def upgrade_database(db_path: Path) -> dict[str, Any]:
    data_dir = db_path.resolve().parents[1] if db_path.parent.name == "sqlite" else db_path.resolve().parent
    settings = Settings(
        data_dir=data_dir,
        upload_dir=data_dir / "uploads",
        parsed_dir=data_dir / "parsed",
        sqlite_path=db_path.resolve(),
    )
    db = Database(settings.sqlite_path)
    kcs = KnowledgeCenterService(db, settings)
    now = utc_now()
    report: dict[str, Any] = {
        "merged_disease": None,
        "enriched_edges": 0,
        "isolated_emergency_edges": 0,
        "downgraded_overbroad_edges": 0,
        "unlocked_therapeutic_edges": 0,
        "unlocked_items": [],
        "golden_pack": {},
    }

    # 1. Merge split synonym Disease node: 肥厚性心肌病 (I42.200x002) -> 肥厚型心肌病 (I42.200)
    with db.connect() as conn:
        canon = conn.execute(
            "SELECT id, name, dict_term_code, properties_json FROM kg_nodes "
            "WHERE label='Disease' AND name='肥厚型心肌病' AND status IN ('active','pending') "
            "AND COALESCE(merged_into,'')='' LIMIT 1"
        ).fetchone()
        dup = conn.execute(
            "SELECT id, name, dict_term_code FROM kg_nodes "
            "WHERE label='Disease' AND (name='肥厚性心肌病' OR dict_term_code='I42.200x002') "
            "AND status IN ('active','pending') AND COALESCE(merged_into,'')='' LIMIT 1"
        ).fetchone()

    if canon and dup and canon["id"] != dup["id"]:
        report["merged_disease"] = kcs.merge_graph_nodes(
            dup["id"],
            canon["id"],
            also_dict_synonym=True,
            invalidate_remote=False,
        )

    with db.connect() as conn:
        register_evidence_checks(conn)
        canon = conn.execute(
            "SELECT id, name, properties_json, evidence_json FROM kg_nodes "
            "WHERE label='Disease' AND name='肥厚型心肌病' AND status='active' LIMIT 1"
        ).fetchone()
        if not canon:
            raise RuntimeError("未找到主节点 肥厚型心肌病 (I42.200)")
        hcm_id = str(canon["id"])

        # Ensure clean stratified adult + pediatric diagnosticCriteria and synonym codes
        c_props = json.loads(canon["properties_json"] or "{}")
        c_props["icd10"] = "I42.200"
        c_props["synonymCodes"] = "I42.200x002"
        c_props["diagnosticCriteria"] = STRATIFIED_HCM_CRITERIA
        conn.execute(
            "UPDATE kg_nodes SET properties_json = ?, updated_at = ? WHERE id = ?",
            (json.dumps(c_props, ensure_ascii=False), now, hcm_id),
        )

        doc_titles = {
            str(r["id"]): str(r["title"] or r["filename"] or "")
            for r in conn.execute("SELECT id, title, filename FROM documents").fetchall()
        }

        # 2. Enrich all HCM outgoing edges with 4D clinical scope attributes
        rels = [
            dict(r)
            for r in conn.execute(
                "SELECT * FROM kg_relationships WHERE start_node_id = ? AND status IN ('active', 'pending')",
                (hcm_id,),
            ).fetchall()
        ]
        for rel in rels:
            rid = str(rel["id"])
            rtype = str(rel["relation_type"] or "")
            end_name = str(rel["end_node_name"] or "")
            props = json.loads(rel["properties_json"] or "{}")
            ev = json.loads(rel["evidence_json"] or "{}") if rel["evidence_json"] else {}
            if isinstance(ev, list):
                ev = {"quote": ev[0] if ev else ""}
            quote = str(ev.get("quote") or props.get("evidence_text") or "")
            dtitle = doc_titles.get(str(rel["doc_id"] or ""), "")

            enriched_props = enrich_clinical_scope(rtype, end_name, props, quote=quote, doc_title=dtitle)
            # Reclassify restrictive phenotype findings from generic HCM DIAGNOSTIC to SUPPORT
            if rtype == "DISEASE_HAS_EXAM_BASIS" and end_name in ("双心房明显扩大", "心室腔缩小或正常"):
                enriched_props["role"] = "SUPPORT"
                enriched_props["hemodynamic_subtype"] = "restrictive_phenotype"

            if isinstance(ev, dict) and (ev or rtype in UNLOCKABLE_THERAPEUTIC_TYPES):
                ev["scope"] = scope_details(
                    enriched_props,
                    relation_type=rtype,
                    target_name=end_name,
                    quote=quote,
                    doc_title=dtitle,
                )

            flags = json.loads(rel["quality_flags"] or "[]")
            if not isinstance(flags, list):
                flags = []
            new_status = str(rel["status"])

            # Isolate provocation-test CPR emergency interventions from routine outpatient therapy
            if (
                enriched_props.get("care_setting") == "provocation_test_emergency"
                and rtype in ("DISEASE_HAS_INDICATED_DRUG", "RECOMMEND_TREATMENT")
            ):
                new_status = "pending"
                if "provocation_emergency_isolated" not in flags:
                    flags.append("provocation_emergency_isolated")
                if isinstance(ev, dict):
                    ev["support_status"] = "PARTIALLY_SUPPORTED"
                report["isolated_emergency_edges"] += 1

            # Downgrade clinically overbroad active management entries identified in specialist review
            if end_name in ("轻度不良反应立即终止试验", "系列CMR检查行SCD危险分层") and new_status == "active":
                new_status = "pending"
                if "condition_unverified" not in flags:
                    flags.append("condition_unverified")
                if isinstance(ev, dict):
                    ev["support_status"] = "PARTIALLY_SUPPORTED"
                report["downgraded_overbroad_edges"] += 1

            conn.execute(
                "UPDATE kg_relationships SET properties_json = ?, evidence_json = ?, "
                "quality_flags = ?, status = ?, updated_at = ? WHERE id = ?",
                (
                    json.dumps(enriched_props, ensure_ascii=False),
                    json.dumps(ev, ensure_ascii=False) if ev else rel["evidence_json"],
                    json.dumps(flags, ensure_ascii=False),
                    new_status,
                    now,
                    rid,
                ),
            )
            conn.execute(
                "UPDATE kg_rel_sources SET properties_json = ?, status=CASE WHEN status='active' THEN ? ELSE status END, updated_at = ? WHERE rel_id = ? AND doc_id = ?",
                (json.dumps(enriched_props, ensure_ascii=False), new_status, now, rid, rel["doc_id"]),
            )
            report["enriched_edges"] += 1

        # Also downgrade restrictive-phenotype basis standards from generic active diagnostic pool
        conn.execute(
            "UPDATE basis_standards SET status = 'pending', "
            "quality_flags = '[\"attribution_uncertain\"]', updated_at = ? "
            "WHERE disease_code = 'I42.200' AND item_name IN ('双心房明显扩大', '心室腔缩小或正常') AND status = 'active'",
            (now,),
        )

        # 3. Re-evaluate polarity pairs on HCM with 4D scope disambiguation
        unresolved_conflict_ids: set[str] = set()
        disjoint_pair_ids: set[str] = set()
        for pos_type, neg_type in POLARITY_PAIRS:
            pos_map = {
                str(r["end_node_id"]): dict(r)
                for r in conn.execute(
                    "SELECT * FROM kg_relationships WHERE start_node_id = ? AND relation_type = ? AND status IN ('active','pending')",
                    (hcm_id, pos_type),
                ).fetchall()
            }
            neg_map = {
                str(r["end_node_id"]): dict(r)
                for r in conn.execute(
                    "SELECT * FROM kg_relationships WHERE start_node_id = ? AND relation_type = ? AND status IN ('active','pending')",
                    (hcm_id, neg_type),
                ).fetchall()
            }
            for end_id in set(pos_map) & set(neg_map):
                pr, nr = pos_map[end_id], neg_map[end_id]
                p_props = json.loads(pr["properties_json"] or "{}")
                n_props = json.loads(nr["properties_json"] or "{}")
                p_ev = json.loads(pr["evidence_json"] or "{}")
                n_ev = json.loads(nr["evidence_json"] or "{}")
                if disjoint_scope_edges(
                    p_props,
                    n_props,
                    target_name=str(pr["end_node_name"] or ""),
                    left_quote=str(p_ev.get("quote") or ""),
                    right_quote=str(n_ev.get("quote") or ""),
                ):
                    disjoint_pair_ids.update((str(pr["id"]), str(nr["id"])))
                else:
                    unresolved_conflict_ids.update((str(pr["id"]), str(nr["id"])))

        # Scope classification must never impersonate human review.
        report["unresolved_conflict_ids"] = sorted(unresolved_conflict_ids)
        report["disjoint_pair_ids"] = sorted(disjoint_pair_ids)

    # 5. Sync 15 HCM Golden Clinical Rules & retire inverted LLM-inferred suspected/acromegaly rules
    report["golden_pack"] = sync_specialist_pack_rules(db, disease_code="I42.200")
    return report


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--database",
        type=Path,
        default=BACKEND_ROOT / "data" / "sqlite" / "zoe_cdss_knowledge.db",
    )
    args = parser.parse_args()
    result = upgrade_database(args.database)
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
