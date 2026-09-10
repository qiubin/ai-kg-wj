"""Inspect recent extraction jobs (stuck-job diagnosis)."""

import sqlite3

conn = sqlite3.connect("data/sqlite/zoe_cdss_knowledge.db")
conn.row_factory = sqlite3.Row
rows = conn.execute(
    "SELECT id, status, message, progress, doc_ids_json, knowledge_template_id, "
    "graph_template_id, created_at, updated_at "
    "FROM knowledge_extraction_jobs ORDER BY created_at DESC LIMIT 5"
).fetchall()
for row in rows:
    print(dict(row))
