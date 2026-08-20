# -*- coding: utf-8 -*-
"""临时诊断：图谱抽取结果与模板分析"""
import sqlite3
import json

DB = r"e:\work\zoe-cdss-knowledge\backend\data\sqlite\zoe_cdss_knowledge.db"
conn = sqlite3.connect(DB)
conn.row_factory = sqlite3.Row

print("== kg_nodes 按 label 统计 ==")
for r in conn.execute(
    "SELECT label, count(*) n, "
    "sum(CASE WHEN properties_json IS NULL OR properties_json IN ('{}','[]','') THEN 1 ELSE 0 END) empty_props, "
    "round(avg(quality_score),3) avg_q FROM kg_nodes GROUP BY label"
):
    print(dict(r))

print("== kg_relationships 总数 ==")
print(conn.execute("SELECT count(*) c FROM kg_relationships").fetchone()["c"])

print("== quality_flags 分布 ==")
for r in conn.execute("SELECT quality_flags, count(*) n FROM kg_nodes GROUP BY quality_flags"):
    print(dict(r))

print("== kg_nodes 样例（含口干/嗜睡/腹泻） ==")
for r in conn.execute(
    "SELECT doc_id, label, name, properties_json, quality_score, quality_flags "
    "FROM kg_nodes WHERE name LIKE '%口干%' OR name LIKE '%嗜睡%' OR name LIKE '%腹泻%' LIMIT 6"
):
    print(dict(r))

print("== kg_nodes 前10 ==")
for r in conn.execute("SELECT doc_id, label, name, quality_score, substr(properties_json,1,80) props FROM kg_nodes LIMIT 10"):
    print(dict(r))

print("== 图谱模板 ==")
for r in conn.execute("SELECT id, name, template_type, payload_json FROM knowledge_templates WHERE template_type='graph'"):
    payload = json.loads(r["payload_json"])
    ncs = payload.get("node_classes") or payload.get("nodeClasses") or []
    rts = payload.get("relation_templates") or payload.get("relationTemplates") or []
    print(f"id={r['id']} name={r['name']} keys={list(payload.keys())}")
    print(f"  node_classes({len(ncs)}): {[ (nc.get('classCode') or nc.get('code'), nc.get('className') or nc.get('name'), len(nc.get('properties') or [])) for nc in ncs]}")
    print(f"  relation_templates({len(rts)}): {[(rt.get('relationCode'), rt.get('sourceClassCode'), rt.get('targetClassCode')) for rt in rts][:15]}")
    if not ncs and not rts:
        print("  RAW payload 前300字:", json.dumps(payload, ensure_ascii=False)[:300])

print("== kg_relationships 按 doc ==")
for r in conn.execute("SELECT doc_id, count(*) n FROM kg_relationships GROUP BY doc_id"):
    print(dict(r))

print("== extraction jobs 最近 ==")
for r in conn.execute("SELECT id, doc_id, status, substr(message,1,120) msg, created_at FROM knowledge_extraction_jobs ORDER BY created_at DESC LIMIT 5"):
    print(dict(r))
