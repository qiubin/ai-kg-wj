from sqlite3 import Connection
from typing import Any

from app.db.database import Database
from app.services.judgment import judgment_text
from app.services.rule_generation_service import format_condition_text


def document_extraction_results(db: Database, conn: Connection, doc_id: str) -> dict[str, Any]:
    tables = {row["name"] for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    queries = {
        "nodes": ("kg_nodes", """
            SELECT id, name, label, status, properties_json, evidence_json
            FROM kg_nodes WHERE doc_id = ? ORDER BY label, name, id
        """),
        "relations": ("kg_relationships", """
            SELECT id, start_node_name, end_node_name, relation_type, relation_name, status,
                   properties_json, evidence_json
            FROM kg_relationships WHERE doc_id = ? ORDER BY start_node_name, relation_type, end_node_name, id
        """),
        "standards": ("basis_standards", """
            SELECT id, disease_name, item_name, status, judgment_json, evidence_text, source_name
            FROM basis_standards WHERE doc_id = ? ORDER BY disease_name, item_name, id
        """),
        "rules": ("generated_rules", """
            SELECT id, disease_name, status, condition_json, evidence_texts
            FROM generated_rules WHERE doc_id = ?
            ORDER BY disease_name, id
        """),
    }
    results = {
        key: [dict(row) for row in conn.execute(sql, (doc_id,))] if table in tables else []
        for key, (table, sql) in queries.items()
    }
    for item in results["nodes"] + results["relations"]:
        item["properties"] = db.json_loads(item.pop("properties_json"), {}) or {}
        item["evidence"] = db.json_loads(item.pop("evidence_json"), {}) or {}
    for item in results["standards"]:
        item["judgment_text"] = judgment_text(db.json_loads(item.pop("judgment_json"), {}) or {})
    for item in results["rules"]:
        item["condition_text"] = format_condition_text(db.json_loads(item.pop("condition_json"), {}) or {})
        item["evidence_texts"] = db.json_loads(item["evidence_texts"], []) or []
    return results
