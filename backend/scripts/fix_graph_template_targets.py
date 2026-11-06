"""Repair graph templates whose relation targets are empty.

Root cause: templates synced from Oracle (e.g. "疾病 图谱模型") declare a single
node class and many relations whose ``targetClassCode`` is empty. Without a
target type the LLM has no constraint for related nodes and free-forms Chinese
labels (药品/检查/治疗项目 ...), which then split away from the canonical
classes (Drug/Check/Treatment ...).

This script fills the missing target class codes from a known relation map,
idempotently, for every graph template. Run with ``--dry-run`` to preview.
"""

import argparse
import json
import os
import sys

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from app.core.config import get_settings  # noqa: E402
from app.db.database import get_db  # noqa: E402
from app.services.knowledge_center_service import KnowledgeCenterService  # noqa: E402

# relationCode -> canonical targetClassCode used across the single-class
# "X 图谱模型" templates (see kg_node_classes for the class registry).
RELATION_TARGETS: dict[str, str] = {
    "ALIAS_IS": "Disease",
    "HAS_ICD10": "ICD10",
    "DISEASE_HAS_COMPLICATION": "Complication",
    "HAS_SYMPTOM": "Symptom",
    "DISEASE_HAS_VITAL_SIGNS": "VITAL_SIGNS",
    "RECOMMEND_CHECK": "Check",
    "RECOMMEND_LAB_CHECK": "LabCheck",
    "HAS_DRUG": "Drug",
    "RECOMMEND_TREATMENT": "Treatment",
    "RECOMMEND_OPERATION": "Operation",
    "DISEASE_HAS_TREATMENT_MANAGEMENT": "TREATMENT_MANAGEMENT",
    "TCM_PRESCRIPTION_IS": "TcmPrescription",
    "DISEASE_HAS_EXAM_PLAN": "EXAM_PLAN",
    "DISEASE_HAS_TREATMENT_PALN": "TREATMENT_PALN",
    "DISEASE_HAS_QUALITY_CONTROL_RULES": "QUALITY_CONTROL_RULES",
    "DISEASE_HAS_FILL_INDICATORS": "FILL_INDICATORS",
    "DISEASE_HAS_DIAGNOSIS_RULES": "DIAGNOSIS_RULES",
    "DISEASE_HAS_EVALUATION_FORM": "AssessmentScale",
    "DISEASE_HAS_CLINICAL_GUIDELINES": "CLINICAL_GUIDELINES",
    "DISEASE_HAS_IMAGEOLOGY": "Imageology",
}


def fix_templates(dry_run: bool = False) -> int:
    settings = get_settings()
    db = get_db()
    service = KnowledgeCenterService(db, settings)
    templates = [
        t for t in service.list_templates(template_type="graph")
        if (t.get("payload") or {}).get("relation_templates")
    ]
    fixed_count = 0
    for template in templates:
        payload = template["payload"]
        relations = payload.get("relation_templates") or []
        changed = 0
        for rel in relations:
            code = str(rel.get("relationCode") or rel.get("relation_code") or "").strip()
            target = str(rel.get("targetClassCode") or rel.get("target_class_code") or "").strip()
            if code in RELATION_TARGETS and not target:
                rel["targetClassCode"] = RELATION_TARGETS[code]
                changed += 1
        if not changed:
            continue
        fixed_count += changed
        print(
            f"[{'dry-run' if dry_run else 'fix'}] {template['id']} "
            f"{template['name']}: filled {changed} relation target(s)"
        )
        if not dry_run:
            service.update_template(template["id"], template["name"], payload)
            print(f"  saved payload: {json.dumps(payload, ensure_ascii=False)[:160]}...")
    print(f"total relations filled: {fixed_count} ({'preview only' if dry_run else 'applied'})")
    return fixed_count


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dry-run", action="store_true", help="preview without writing")
    args = parser.parse_args()
    fix_templates(dry_run=args.dry_run)
