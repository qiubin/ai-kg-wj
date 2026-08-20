# -*- coding: utf-8 -*-
"""第二期最终验收：doc_3ca230ad32d4"""
import sqlite3

DB = r"e:\work\zoe-cdss-knowledge\backend\data\sqlite\zoe_cdss_knowledge.db"
DOC = "doc_3ca230ad32d4"
conn = sqlite3.connect(DB)
conn.row_factory = sqlite3.Row

print("== 库内状态分布（清场后应只剩 active） ==")
for r in conn.execute("SELECT status, COUNT(1) n FROM kg_nodes WHERE doc_id=? GROUP BY status", (DOC,)):
    print("nodes:", dict(r))
for r in conn.execute("SELECT status, COUNT(1) n FROM kg_relationships WHERE doc_id=? GROUP BY status", (DOC,)):
    print("rels:", dict(r))

print("\n== 节点类型分布 ==")
for r in conn.execute(
    "SELECT label, COUNT(1) n, ROUND(AVG(quality_score),2) avg_q FROM kg_nodes WHERE doc_id=? GROUP BY label ORDER BY n DESC", (DOC,)):
    print(dict(r))

print("\n== 悬空关系检查（端点不在库内） ==")
r = conn.execute(
    "SELECT COUNT(1) c FROM kg_relationships r WHERE r.doc_id=? AND r.status='active' AND ("
    "NOT EXISTS (SELECT 1 FROM kg_nodes n WHERE n.doc_id=r.doc_id AND n.name=r.start_node_name) OR "
    "NOT EXISTS (SELECT 1 FROM kg_nodes n WHERE n.doc_id=r.doc_id AND n.name=r.end_node_name))", (DOC,)).fetchone()
print("悬空 active 关系数:", r["c"])

print("\n== direction_mismatch 占比 ==")
r = conn.execute(
    "SELECT SUM(CASE WHEN quality_flags LIKE '%direction_mismatch%' THEN 1 ELSE 0 END) bad, COUNT(1) total "
    "FROM kg_relationships WHERE doc_id=? AND status='active'", (DOC,)).fetchone()
print(dict(r))

print("\n== connected_by_relation 提升的端点数 ==")
r = conn.execute(
    "SELECT COUNT(1) c FROM kg_nodes WHERE doc_id=? AND quality_flags LIKE '%connected_by_relation%'", (DOC,)).fetchone()
print(dict(r))

print("\n== active 节点样例 ==")
for r in conn.execute(
    "SELECT label, name, ROUND(quality_score,2) q FROM kg_nodes WHERE doc_id=? AND status='active' ORDER BY RANDOM() LIMIT 10", (DOC,)):
    print(dict(r))
