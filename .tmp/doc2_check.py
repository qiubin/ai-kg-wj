# -*- coding: utf-8 -*-
"""doc_3ca230ad32d4 现状分析"""
import sqlite3

DB = r"e:\work\zoe-cdss-knowledge\backend\data\sqlite\zoe_cdss_knowledge.db"
DOC = "doc_3ca230ad32d4"
conn = sqlite3.connect(DB)
conn.row_factory = sqlite3.Row

print("== label x status ==")
for r in conn.execute(
    "SELECT label, status, COUNT(1) n FROM kg_nodes WHERE doc_id=? GROUP BY label, status ORDER BY n DESC LIMIT 12", (DOC,)):
    print(dict(r))

print("\n== 关系类型 ==")
for r in conn.execute(
    "SELECT relation_type, status, COUNT(1) n FROM kg_relationships WHERE doc_id=? GROUP BY relation_type, status ORDER BY n DESC LIMIT 10", (DOC,)):
    print(dict(r))

print("\n== 文档信息 ==")
for r in conn.execute("SELECT id, filename, title FROM documents WHERE id=?", (DOC,)):
    print(dict(r))
