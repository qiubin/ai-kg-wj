"""Offline binary gate evaluation. Labels describe textual support, not medical efficacy."""
import argparse
import csv
import json
import sys
import sqlite3
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from app.services.recommendation_evidence import relation_support_flags
from app.services.clinical_support import therapeutic


def classify(row):
    props = {key: row.get(key) or "" for key in (
        "condition", "population", "recommendation_class", "evidence_level")}
    return relation_support_flags(
        row.get("type") or "DISEASE_HAS_INDICATED_DRUG", row["quote"],
        row.get("start") or "甲病", row.get("end") or "甲药", props, heading=row.get("heading") or "")


def export_cases(database, output):
    """Read-only, blind adjudication queue. Never expose labels in the exported rows."""
    columns = ["case", "document", "page", "heading", "type", "start", "end", "quote", "condition",
               "population", "recommendation_class", "evidence_level", "expected", "notes"]
    db = sqlite3.connect(database.resolve().as_uri() + "?mode=ro", uri=True)
    db.row_factory = sqlite3.Row
    try:
        rows = db.execute("""
            SELECT r.id, d.title, r.relation_type, r.start_node_name, r.end_node_name,
                   r.properties_json, r.evidence_json
            FROM kg_relationships r LEFT JOIN documents d ON d.id=r.doc_id
            WHERE r.status='active' ORDER BY r.doc_id,r.id
        """).fetchall()
    finally:
        db.close()
    counts = Counter()
    total = flagged = 0
    with output.open("x", encoding="utf-8-sig", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=columns)
        writer.writeheader()
        for item in rows:
            if not therapeutic(item["relation_type"]):
                continue
            evidence = json.loads(item["evidence_json"] or "{}")
            if isinstance(evidence, list):
                evidence = {"quote": evidence[0] if evidence else ""}
            props = json.loads(item["properties_json"] or "{}")
            row = dict(case=item["id"], document=item["title"], page=evidence.get("page_no"),
                       heading=evidence.get("scope_heading") or evidence.get("section_title"),
                       type=item["relation_type"], start=item["start_node_name"], end=item["end_node_name"],
                       quote=evidence.get("quote") or "",
                       **{k: props.get(k) for k in columns[8:12]})
            flags = classify(row)
            counts.update(set(flags))
            total += 1
            flagged += bool(flags)
            writer.writerow({k: "'" + v if isinstance(v, str) and v.lstrip().startswith(("=", "+", "-", "@"))
                             else v for k, v in row.items()})
    return dict(total=total, flagged=flagged, flags=counts)


def evaluate(path):
    tp = fp = tn = fn = 0
    errors = []
    with path.open(encoding="utf-8-sig", newline="") as stream:
        for row in csv.DictReader(stream):
            if row["expected"] not in ("0", "1"):
                raise ValueError(f"Missing adjudication for {row['case']}")
            expected = row["expected"] == "1"
            flags = classify(row)
            allowed = not flags
            tp += allowed and expected
            fp += allowed and not expected
            tn += not allowed and not expected
            fn += not allowed and expected
            if allowed != expected:
                errors.append({"case": row["case"], "expected": expected, "flags": flags})
    return dict(tp=tp, fp=fp, tn=tn, fn=fn, precision=tp/(tp+fp) if tp+fp else None,
                recall=tp/(tp+fn) if tp+fn else None, errors=errors)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--cases", type=Path, default=ROOT/"tests/fixtures/clinical_scope.csv")
    parser.add_argument("--export", type=Path, help="New CSV path for a blind review queue")
    parser.add_argument("--database", type=Path, help="SQLite database to read when exporting")
    args = parser.parse_args()
    if bool(args.export) != bool(args.database):
        parser.error("Use --database and --export together")
    result = export_cases(args.database, args.export) if args.export else evaluate(args.cases)
    print(json.dumps(result, ensure_ascii=False, indent=2))
