"""Inspect doc_45d134fe3c6d and its recent jobs to locate the truncation."""

import json
import sqlite3

conn = sqlite3.connect("data/sqlite/zoe_cdss_knowledge.db")
conn.row_factory = sqlite3.Row

doc = conn.execute(
    "SELECT id, title, status, mime_type FROM documents WHERE id=?",
    ("doc_45d134fe3c6d",),
).fetchone()
print("doc:", dict(doc) if doc else None)

for row in conn.execute(
    "SELECT id, status, message, progress, doc_ids_json, knowledge_template_id, "
    "graph_template_id, created_at FROM knowledge_extraction_jobs "
    "WHERE doc_ids_json LIKE ? ORDER BY created_at DESC LIMIT 3",
    ("%doc_45d134fe3c6d%",),
):
    print(dict(row))

chunks = conn.execute(
    "SELECT COUNT(*), SUM(length(content)) FROM chunks WHERE doc_id=?",
    ("doc_45d134fe3c6d",),
).fetchone()
print(f"chunks={chunks[0]} chars={chunks[1]}")

if doc:
    tpl = conn.execute(
        "SELECT payload_json FROM knowledge_templates WHERE template_type='knowledge'"
    ).fetchall()
    for t in tpl:
        payload = json.loads(t["payload_json"])
        n_props = len(payload.get("properties") or [])
        n_cat = len(payload.get("catalog") or [])
        print(f"{t['id'][:8]} props={n_props} catalog={n_cat}")
