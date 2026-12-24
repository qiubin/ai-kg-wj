# -*- coding: utf-8 -*-
"""一次性迁移：为检查/检验知识模板补 item_key（条目主键），使其走实体级多条目抽取；
并把既有抽取产物回置为待审核（pending），补齐质量标记。只操作本地 SQLite。"""
import json
import sqlite3
from datetime import datetime, timezone

DB = r"e:\work\zoe-cdss-knowledge\backend\data\sqlite\zoe_cdss_knowledge.db"


def utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


TEMPLATE_FIXES = [
    # (template_id, item_key 字段 id, 字段 label)
    ("c5b60c15-c123-4c8b-ae0b-5ad88c6ab17f", "examName", "检查名称"),  # 检验检查说明书-检查
    ("695557cc-a812-4177-815d-c6178408dbe4", "itemName", "检验项目名称"),  # 检验检查说明书-检验
]

conn = sqlite3.connect(DB)
conn.row_factory = sqlite3.Row
now = utc_now()

# 幂等补齐审核字段（与服务端 ensure_tables 迁移保持一致）
ki_cols = {r["name"] for r in conn.execute("PRAGMA table_info(knowledge_items)").fetchall()}
if "status" not in ki_cols:
    conn.execute("ALTER TABLE knowledge_items ADD COLUMN status TEXT NOT NULL DEFAULT 'active'")
if "quality_score" not in ki_cols:
    conn.execute("ALTER TABLE knowledge_items ADD COLUMN quality_score REAL NOT NULL DEFAULT 1.0")
if "quality_flags" not in ki_cols:
    conn.execute("ALTER TABLE knowledge_items ADD COLUMN quality_flags TEXT NOT NULL DEFAULT '[]'")
for table in ("kg_nodes", "kg_relationships"):
    cols = {r["name"] for r in conn.execute(f"PRAGMA table_info({table})").fetchall()}
    if "quality_score" not in cols:
        conn.execute(f"ALTER TABLE {table} ADD COLUMN quality_score REAL NOT NULL DEFAULT 1.0")
    if "quality_flags" not in cols:
        conn.execute(f"ALTER TABLE {table} ADD COLUMN quality_flags TEXT NOT NULL DEFAULT '[]'")

for tpl_id, key_id, key_label in TEMPLATE_FIXES:
    row = conn.execute(
        "SELECT payload_json FROM knowledge_templates WHERE id = ?", (tpl_id,)
    ).fetchone()
    if not row:
        print(f"skip: template {tpl_id} not found")
        continue
    payload = json.loads(row["payload_json"])
    # payload 可能是顶层 spec，也可能按 knowledge_type 分组
    specs = []
    if isinstance(payload.get("properties"), list):
        specs.append(payload)
    for v in (payload.get("knowledge_types") or {}).values():
        if isinstance(v, dict) and isinstance(v.get("properties"), list):
            specs.append(v)
    changed = False
    for spec in specs:
        if spec.get("item_key"):
            continue
        props = spec["properties"]
        if not any(str(p.get("id")) == key_id for p in props):
            props.insert(0, {"id": key_id, "label": key_label})
        spec["item_key"] = key_id
        changed = True
    if changed:
        conn.execute(
            "UPDATE knowledge_templates SET payload_json = ?, updated_at = ? WHERE id = ?",
            (json.dumps(payload, ensure_ascii=False), now, tpl_id),
        )
        print(f"updated template {tpl_id}: item_key={key_id}")
    else:
        print(f"template {tpl_id} already has item_key")

# 既有抽取产物回置待审核（已知含脏数据，需人工复核后再放行）
n_items = conn.execute(
    "UPDATE knowledge_items SET status = 'pending', updated_at = ? WHERE status = 'active'",
    (now,),
).rowcount
# 给既有知识条目补 doc_level_fallback 标记（唯一一条标题即文档名）
rows = conn.execute("SELECT id, title, doc_id FROM knowledge_items").fetchall()
for r in rows:
    doc = conn.execute("SELECT title FROM documents WHERE id = ?", (r["doc_id"],)).fetchone()
    if doc and r["title"].strip() == doc["title"].strip():
        conn.execute(
            "UPDATE knowledge_items SET quality_flags = ?, quality_score = 0.25 WHERE id = ?",
            (json.dumps(["doc_level_fallback", "low_fill"], ensure_ascii=False), r["id"]),
        )
print(f"knowledge items moved to pending: {n_items}")

conn.commit()
conn.close()
print("migration done")
