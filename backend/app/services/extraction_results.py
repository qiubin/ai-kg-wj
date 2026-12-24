from sqlite3 import Connection
from typing import Any

from app.db.database import Database
from app.services.criteria_review import document_criteria_review
from app.services.judgment import judgment_text
from app.services.rule_generation_service import format_condition_text


def document_extraction_results(
    db: Database,
    conn: Connection,
    doc_id: str,
    *,
    graph_ids: tuple[set[str], set[str]] | None = None,
    batch_edges: set[str] | None = None,
    include_graph_sources: bool = False,
) -> dict[str, Any]:
    tables = {row["name"] for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    rule_cols = (
        {row["name"] for row in conn.execute("PRAGMA table_info(generated_rules)")}
        if "generated_rules" in tables
        else set()
    )
    extra_rule_cols = [
        col
        for col in ("rule_category", "target_disease_code", "target_disease_name", "priority", "diff_summary")
        if col in rule_cols
    ]
    rule_select = ", ".join(["id", "disease_name", "status", "condition_json", "evidence_texts", *extra_rule_cols])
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
        "rules": ("generated_rules", f"""
            SELECT {rule_select}
            FROM generated_rules WHERE doc_id = ?
            ORDER BY disease_name, id
        """),
    }
    params = {key: (doc_id,) for key in queries}
    if include_graph_sources or graph_ids is not None:
        if "kg_node_sources" in tables:
            queries["nodes"] = ("kg_nodes", """
                SELECT n.id, COALESCE(s.name,n.name) AS name, COALESCE(s.label,n.label) AS label,
                       COALESCE(s.status,n.status) AS status, COALESCE(s.properties_json,n.properties_json) AS properties_json,
                       COALESCE(s.evidence_json,n.evidence_json) AS evidence_json
                FROM kg_nodes n LEFT JOIN kg_node_sources s ON s.node_id=n.id AND s.doc_id=?
                WHERE s.doc_id IS NOT NULL OR n.doc_id=?
                ORDER BY label, name, n.id
            """)
            params["nodes"] = (doc_id, doc_id)
        if "kg_rel_sources" in tables:
            queries["relations"] = ("kg_relationships", """
                SELECT r.id, r.start_node_name, r.end_node_name, r.relation_type,
                       COALESCE(s.relation_name,r.relation_name) AS relation_name, COALESCE(s.status,r.status) AS status,
                       COALESCE(s.properties_json,r.properties_json) AS properties_json,
                       COALESCE(s.evidence_json,r.evidence_json) AS evidence_json
                FROM kg_relationships r LEFT JOIN kg_rel_sources s ON s.rel_id=r.id AND s.doc_id=?
                WHERE s.doc_id IS NOT NULL OR r.doc_id=?
                ORDER BY r.start_node_name, r.relation_type, r.end_node_name, r.id
            """)
            params["relations"] = (doc_id, doc_id)
    if graph_ids is not None:
        node_ids, edge_ids = graph_ids
        edge_json = db.json_dumps(sorted(edge_ids))
        queries["standards"] = ("basis_standards", """
            SELECT id, disease_name, item_name, status, judgment_json, evidence_text, source_name
            FROM basis_standards WHERE doc_id = ? AND edge_id IN (SELECT value FROM json_each(?))
            ORDER BY disease_name, item_name, id
        """)
        params["standards"] = (doc_id, edge_json)
        queries["rules"] = ("generated_rules", f"""
            SELECT {rule_select} FROM generated_rules
            WHERE EXISTS (SELECT 1 FROM json_each(source_edge_ids) WHERE value IN (SELECT value FROM json_each(?)))
              AND NOT EXISTS (SELECT 1 FROM json_each(source_edge_ids) WHERE value NOT IN (SELECT value FROM json_each(?)))
            ORDER BY disease_name, id
        """)
        params["rules"] = (edge_json, db.json_dumps(sorted(batch_edges if batch_edges is not None else edge_ids)))

    results = {
        key: [dict(row) for row in conn.execute(sql, params[key])] if table in tables else []
        for key, (table, sql) in queries.items()
    }
    if graph_ids is not None:
        results["nodes"] = [node for node in results["nodes"] if node["id"] in node_ids]
        results["relations"] = [rel for rel in results["relations"] if rel["id"] in edge_ids]
    for item in results["nodes"] + results["relations"]:
        item["properties"] = db.json_loads(item.pop("properties_json"), {}) or {}
        item["evidence"] = db.json_loads(item.pop("evidence_json"), {}) or {}
    for item in results["standards"]:
        item["judgment_text"] = judgment_text(db.json_loads(item.pop("judgment_json"), {}) or {})
    for item in results["rules"]:
        cond = db.json_loads(item.pop("condition_json"), {}) or {}
        if "rule_category" in item:
            item["rule_category"] = (
                str(
                    item.get("rule_category")
                    or ("differential" if cond.get("logic_mode") == "differential" else "suspected")
                )
                .strip()
                .lower()
                or "suspected"
            )
        item["condition_text"] = format_condition_text(cond, item)
        item["evidence_texts"] = db.json_loads(item["evidence_texts"], []) or []
    review = document_criteria_review(conn, doc_id)
    if review:
        results["criteria_review"] = review
    return results
