# -*- coding: utf-8 -*-
"""查询某文档最近任务的模板配置，并用于重抽"""
import sqlite3

DB = r"e:\work\zoe-cdss-knowledge\backend\data\sqlite\zoe_cdss_knowledge.db"
conn = sqlite3.connect(DB)
conn.row_factory = sqlite3.Row
for r in conn.execute(
    "SELECT id, doc_id, knowledge_template_id, graph_template_id, status, created_at "
    "FROM knowledge_extraction_jobs ORDER BY created_at DESC LIMIT 4"
):
    print(dict(r))
