import sqlite3
import json
import os

db_path = os.path.join(os.path.dirname(__file__), "..", "data", "sqlite", "zoe_cdss_knowledge.db")
conn = sqlite3.connect(db_path)
rows = conn.execute("SELECT id, name, template_type, payload_json FROM knowledge_templates WHERE template_type='graph'").fetchall()
print(f"Total graph templates: {len(rows)}")
for r in rows:
    tpl_id, name, ttype, payload_json = r
    payload = json.loads(payload_json)
    ncs = payload.get("node_classes", [])
    rels = payload.get("relation_templates", [])
    nc_info = []
    for nc in ncs:
        props = nc.get("properties", [])
        nc_info.append(f"{nc.get('classCode')}({nc.get('className')}, {len(props)} props)")
    rel_info = []
    for rel in rels:
        rel_info.append(f"{rel.get('relationCode')}({rel.get('sourceClassCode')}->{rel.get('targetClassCode')})")
    print(f"ID: {tpl_id} | Name: {name} | Nodes: {nc_info} | Relations: {rel_info}")
