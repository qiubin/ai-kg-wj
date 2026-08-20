# -*- coding: utf-8 -*-
"""轮询抽取任务状态"""
import sqlite3
import sys
import time

DB = r"e:\work\zoe-cdss-knowledge\backend\data\sqlite\zoe_cdss_knowledge.db"
JOB = sys.argv[1] if len(sys.argv) > 1 else "job_4fac47a7bf5a"
conn = sqlite3.connect(DB)
conn.row_factory = sqlite3.Row
r = conn.execute(
    "SELECT status, message, progress, stats_json FROM knowledge_extraction_jobs WHERE id = ?",
    (JOB,),
).fetchone()
print(dict(r) if r else "JOB NOT FOUND")
