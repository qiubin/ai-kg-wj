# -*- coding: utf-8 -*-
"""按文档清理图谱数据（含提取缓存），用于重抽前清场。"""
import sqlite3
import sys

DB = r"e:\work\zoe-cdss-knowledge\backend\data\sqlite\zoe_cdss_knowledge.db"
DOC = sys.argv[1] if len(sys.argv) > 1 else "doc_bea91e4a81cc"
conn = sqlite3.connect(DB)
n1 = conn.execute("DELETE FROM kg_relationships WHERE doc_id = ?", (DOC,)).rowcount
n2 = conn.execute("DELETE FROM kg_nodes WHERE doc_id = ?", (DOC,)).rowcount
n3 = conn.execute("DELETE FROM extraction_cache WHERE cache_key LIKE ?", (f"g:{DOC}:%",)).rowcount
conn.commit()
conn.close()
print(f"已清理 {DOC}: 关系 {n1} 条, 节点 {n2} 个, 图谱缓存 {n3} 条")
