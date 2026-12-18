"""Read-only inventory of clinical context risks. No source text, network or schema writes."""
import argparse
import json
from pathlib import Path
import sqlite3
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.db.database import register_evidence_checks
from app.services.basis_standard_service import invalid_standard_ids
from app.services.clinical_support import eligible
from app.services.judgment import FLAG_DERIVED_MEASURE, standard_requires_context
from app.services.recommendation_evidence import live_context_flags
from app.services.rule_evidence import execution_flags, standard_link_flags


def audit(database: Path):
    conn = sqlite3.connect(database.resolve().as_uri() + "?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    register_evidence_checks(conn)
    findings = []
    counts = {}

    def record(table, row, flags):
        counts[table] = counts.get(table, 0) + 1
        if flags:
            findings.append(dict(table=table, id=row["id"], status=row["status"], flags=sorted(set(flags))))

    try:
        conn.execute("PRAGMA query_only=ON")
        conn.execute("BEGIN")
        usable_edges = set()
        for row in conn.execute("SELECT * FROM kg_relationships WHERE status='active' ORDER BY id"):
            flags = live_context_flags(conn, row["relation_type"], row["doc_id"], row["start_node_name"],
                                       row["end_node_name"], row["evidence_json"], row["properties_json"])
            if not eligible(row["evidence_json"], row["relation_type"]):
                flags.append("unsupported_evidence")
            if not flags:
                usable_edges.add(row["id"])
            record("kg_relationships", row, flags)
        usable_standards = set()
        standards = {r["id"]: r for r in conn.execute(
            "SELECT * FROM basis_standards WHERE status!='rejected' ORDER BY id")}
        invalid = invalid_standard_ids(conn, standards)
        for row in standards.values():
            flags = [FLAG_DERIVED_MEASURE] if standard_requires_context(dict(row)) else []
            if row["id"] in invalid:
                flags.append("standard_source_invalid")
            if row["edge_id"] not in usable_edges:
                flags.append("upstream_edge_inactive")
            if row["status"] == "active" and not flags:
                usable_standards.add(row["id"])
            record("basis_standards", row, flags)
        for row in conn.execute("SELECT * FROM generated_rules WHERE status!='rejected' ORDER BY id"):
            condition = json.loads(row["condition_json"])
            flags = execution_flags(dict(row), condition) + standard_link_flags(dict(row), condition, standards, invalid)
            edges = set(json.loads(row["source_edge_ids"] or "[]"))
            for leaf in condition.get("leaves", []):
                if leaf.get("edge_id"):
                    edges.add(leaf["edge_id"])
                if leaf.get("standard_id") and leaf["standard_id"] not in usable_standards:
                    flags.append("leaf_standard_blocked")
            if edges - usable_edges:
                flags.append("upstream_edge_inactive")
            record("generated_rules", row, flags)
        return dict(checked=counts, active_risks=sum(f["status"] == "active" for f in findings),
                    findings=findings)
    finally:
        conn.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", type=Path, required=True)
    result = audit(parser.parse_args().database)
    print(json.dumps(result, indent=2))
    sys.exit(1 if result["active_risks"] else 0)
