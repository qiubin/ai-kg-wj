# -*- coding: utf-8 -*-
"""验收分析：新链路重抽结果"""
import sqlite3

DB = r"e:\work\zoe-cdss-knowledge\backend\data\sqlite\zoe_cdss_knowledge.db"
DOC = "doc_bea91e4a81cc"
conn = sqlite3.connect(DB)
conn.row_factory = sqlite3.Row

print("== 节点按 label x status ==")
for r in conn.execute(
    "SELECT label, status, count(*) n, round(avg(quality_score),3) avg_q "
    "FROM kg_nodes WHERE doc_id=? GROUP BY label, status ORDER BY n DESC", (DOC,)):
    print(dict(r))

print("\n== active 节点明细 ==")
for r in conn.execute(
    "SELECT label, name, round(quality_score,2) q, confidence, source_section "
    "FROM kg_nodes WHERE doc_id=? AND status='active' ORDER BY quality_score DESC", (DOC,)):
    print(dict(r))

print("\n== 关系按类型 ==")
for r in conn.execute(
    "SELECT relation_type, status, count(*) n FROM kg_relationships WHERE doc_id=? "
    "GROUP BY relation_type, status ORDER BY n DESC", (DOC,)):
    print(dict(r))

print("\n== active 关系样例(带质量分) ==")
for r in conn.execute(
    "SELECT start_node_name, relation_type, end_node_name, round(quality_score,2) q, quality_flags "
    "FROM kg_relationships WHERE doc_id=? AND status='active' LIMIT 15", (DOC,)):
    print(dict(r))

print("\n== 口干/嗜睡/腹泻 现状 ==")
for r in conn.execute(
    "SELECT label, name, status, round(quality_score,2) q, quality_flags FROM kg_nodes "
    "WHERE doc_id=? AND (name LIKE '%口干%' OR name LIKE '%嗜睡%' OR name LIKE '%腹泻%')", (DOC,)):
    print(dict(r))

print("\n== pending 样例(前8, 看是否值得人工复核) ==")
for r in conn.execute(
    "SELECT label, name, round(quality_score,2) q, quality_flags FROM kg_nodes "
    "WHERE doc_id=? AND status='pending' ORDER BY quality_score DESC LIMIT 8", (DOC,)):
    print(dict(r))

print("\n== 耗时 ==")
r = conn.execute("SELECT created_at, updated_at FROM knowledge_extraction_jobs WHERE id='job_a8f3d53d0923'").fetchone()
print(dict(r))
