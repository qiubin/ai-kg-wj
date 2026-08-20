# -*- coding: utf-8 -*-
"""检查 active 关系的端点节点状态分布"""
import sqlite3

DB = r"e:\work\zoe-cdss-knowledge\backend\data\sqlite\zoe_cdss_knowledge.db"
DOC = "doc_bea91e4a81cc"
conn = sqlite3.connect(DB)
conn.row_factory = sqlite3.Row

print("== active 关系的终点节点状态分布 ==")
for r in conn.execute(
    "SELECT COALESCE(n.status,'<无节点>') end_status, COUNT(1) n "
    "FROM kg_relationships r LEFT JOIN kg_nodes n "
    "ON n.doc_id=r.doc_id AND n.name=r.end_node_name "
    "WHERE r.doc_id=? AND r.status='active' GROUP BY n.status", (DOC,)):
    print(dict(r))

print("\n== active 关系的起点节点状态分布 ==")
for r in conn.execute(
    "SELECT COALESCE(n.status,'<无节点>') start_status, COUNT(1) n "
    "FROM kg_relationships r LEFT JOIN kg_nodes n "
    "ON n.doc_id=r.doc_id AND n.name=r.start_node_name "
    "WHERE r.doc_id=? AND r.status='active' GROUP BY n.status", (DOC,)):
    print(dict(r))

print("\n== 悬空样例：终点被拒/待审的 active 关系 ==")
for r in conn.execute(
    "SELECT r.start_node_name, r.relation_type, r.end_node_name, "
    "COALESCE(n.status,'<无节点>') end_status, COALESCE(n.label,'') end_label "
    "FROM kg_relationships r LEFT JOIN kg_nodes n "
    "ON n.doc_id=r.doc_id AND n.name=r.end_node_name "
    "WHERE r.doc_id=? AND r.status='active' AND COALESCE(n.status,'x') != 'active' LIMIT 12", (DOC,)):
    print(dict(r))
