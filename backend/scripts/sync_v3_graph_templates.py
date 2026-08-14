"""Sync V3.0 standard graph templates into SQLite database.

This script updates ONLY graph templates (template_type = 'graph'),
leaving all knowledge templates (template_type = 'knowledge') completely intact.
Conforms strictly to 《专科知识图谱Schema标准.md》 V3.0 (CDSS落地稳定版).
"""

import json
import os
import sys
import uuid
from typing import Any

# Ensure backend directory is in path
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from app.db.database import get_db, utc_now
from app.templating import build_v3_graph_templates


def sync_v3_graph_templates() -> None:
    db = get_db()
    templates = build_v3_graph_templates()
    now = utc_now()

    print("Starting V3.0 Graph Templates Sync...")
    print(f"Total V3.0 graph templates to register: {len(templates)}")

    with db.connect() as conn:
        # 1. Count existing knowledge templates (which must not be changed)
        knowledge_count_before = conn.execute(
            "SELECT COUNT(*) FROM knowledge_templates WHERE template_type = 'knowledge'"
        ).fetchone()[0]

        # 2. Delete ONLY graph templates and their child rows
        graph_template_ids = [
            row[0] for row in conn.execute(
                "SELECT id FROM knowledge_templates WHERE template_type = 'graph'"
            ).fetchall()
        ]
        print(f"Deleting {len(graph_template_ids)} legacy/old graph templates...")
        for gid in graph_template_ids:
            conn.execute("DELETE FROM kg_node_classes WHERE template_id = ?", (gid,))
            conn.execute("DELETE FROM kg_relation_templates WHERE template_id = ?", (gid,))
        conn.execute("DELETE FROM knowledge_templates WHERE template_type = 'graph'")

        # 3. Insert V3.0 graph templates
        for tpl in templates:
            tpl_id = tpl["id"]
            name = tpl["name"]
            payload = {
                "node_classes": tpl["node_classes"],
                "relation_templates": tpl["relation_templates"],
            }
            conn.execute(
                "INSERT INTO knowledge_templates(id, name, template_type, payload_json, created_at, updated_at) "
                "VALUES (?, ?, 'graph', ?, ?, ?)",
                (tpl_id, name, json.dumps(payload, ensure_ascii=False), now, now),
            )

            # Insert into kg_node_classes
            for nc in tpl["node_classes"]:
                nc_id = f"nc_{uuid.uuid4().hex[:12]}"
                conn.execute(
                    "INSERT INTO kg_node_classes(id, template_id, class_code, class_name, payload_json, created_at) "
                    "VALUES (?, ?, ?, ?, ?, ?)",
                    (nc_id, tpl_id, nc["classCode"], nc["className"], json.dumps(nc, ensure_ascii=False), now),
                )

            # Insert into kg_relation_templates
            for rt in tpl["relation_templates"]:
                rt_id = f"rt_{uuid.uuid4().hex[:12]}"
                conn.execute(
                    "INSERT INTO kg_relation_templates(id, template_id, source_class_code, target_class_code, relation_code, relation_name, payload_json, created_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (rt_id, tpl_id, rt["sourceClassCode"], rt["targetClassCode"], rt["relationCode"], rt["relationName"], json.dumps(rt, ensure_ascii=False), now),
                )

        # 4. Verify integrity
        knowledge_count_after = conn.execute(
            "SELECT COUNT(*) FROM knowledge_templates WHERE template_type = 'knowledge'"
        ).fetchone()[0]
        graph_count_after = conn.execute(
            "SELECT COUNT(*) FROM knowledge_templates WHERE template_type = 'graph'"
        ).fetchone()[0]
        node_classes_count = conn.execute("SELECT COUNT(*) FROM kg_node_classes").fetchone()[0]
        relation_templates_count = conn.execute("SELECT COUNT(*) FROM kg_relation_templates").fetchone()[0]

    print("\n--- Sync Verification ---")
    print(f"Knowledge templates before: {knowledge_count_before} | after: {knowledge_count_after} (UNCHANGED: {knowledge_count_before == knowledge_count_after})")
    print(f"Graph templates registered: {graph_count_after}")
    print(f"kg_node_classes rows: {node_classes_count}")
    print(f"kg_relation_templates rows: {relation_templates_count}")
    print("V3.0 Graph Templates sync completed successfully!")


if __name__ == "__main__":
    sync_v3_graph_templates()
