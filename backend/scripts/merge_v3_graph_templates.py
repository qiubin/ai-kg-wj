# -*- coding: utf-8 -*-
"""合并 v3 单类图谱模板为一个满足类型闭包的多类模板。

背景：v3 模板族是"一类一模板"，单类模板（如 tpl_v3_disease）的
relation_templates 引用了大量未在 node_classes 中声明的类型，导致
抽取时关系端点永远输出不了（只产出孤立 Disease 节点）。

本脚本把全部 v3 图谱模板合并为 tpl_v3_merged_clinical：
- node_classes：所有类的并集（每类保留自身属性定义）
- relation_templates：所有关系的并集，且两端类型必须都在并集内（闭包）
幂等：重复运行只覆盖更新。
"""
import json
import os
import sqlite3
import sys
import uuid
from datetime import datetime, timezone

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from app.core.config import get_settings  # noqa: E402

MERGED_ID = "tpl_v3_merged_clinical"
MERGED_NAME = "CDSS 临床图谱模板（多类合并）"


def utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


# 走项目统一的配置解析（sqlite_path 基于 backend 目录解析为绝对路径，与运行目录无关）；
# 此前是写死的本机绝对路径，换机器会写到错的库。
conn = sqlite3.connect(get_settings().sqlite_path)
conn.row_factory = sqlite3.Row
now = utc_now()

rows = conn.execute(
    "SELECT id, payload_json FROM knowledge_templates "
    "WHERE template_type = 'graph' AND id LIKE 'tpl_v3_%' AND id != ?",
    (MERGED_ID,),
).fetchall()
if not rows:
    raise SystemExit("未找到任何 v3 图谱模板，请先同步 v3 模板")

node_classes: dict[str, dict] = {}
relations: dict[str, dict] = {}
for row in rows:
    payload = json.loads(row["payload_json"])
    for nc in payload.get("node_classes") or []:
        code = str(nc.get("classCode") or nc.get("code") or "").strip()
        if code and code not in node_classes:
            node_classes[code] = nc
    for rt in payload.get("relation_templates") or []:
        code = str(rt.get("relationCode") or "").strip()
        if code and code not in relations:
            relations[code] = rt

declared = set(node_classes)
kept_relations = []
dropped = []
for rt in relations.values():
    src = str(rt.get("sourceClassCode") or "").strip()
    tgt = str(rt.get("targetClassCode") or "").strip()
    if src in declared and tgt in declared:
        kept_relations.append(rt)
    else:
        dropped.append(f"{rt.get('relationCode')} ({src} -> {tgt})")

payload = {"node_classes": list(node_classes.values()), "relation_templates": kept_relations}

# 闭包自检：合并结果必须通过闭包校验
for rt in kept_relations:
    assert rt["sourceClassCode"] in declared and rt["targetClassCode"] in declared

conn.execute(
    "INSERT INTO knowledge_templates(id, name, template_type, payload_json, created_at, updated_at) "
    "VALUES (?, ?, 'graph', ?, ?, ?) "
    "ON CONFLICT(id) DO UPDATE SET name = excluded.name, payload_json = excluded.payload_json, updated_at = excluded.updated_at",
    (MERGED_ID, MERGED_NAME, json.dumps(payload, ensure_ascii=False), now, now),
)
conn.execute("DELETE FROM kg_node_classes WHERE template_id = ?", (MERGED_ID,))
conn.execute("DELETE FROM kg_relation_templates WHERE template_id = ?", (MERGED_ID,))
for nc in node_classes.values():
    conn.execute(
        "INSERT INTO kg_node_classes(id, template_id, class_code, class_name, payload_json, created_at) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        (f"nc_{uuid.uuid4().hex[:12]}", MERGED_ID, nc["classCode"], nc.get("className") or nc["classCode"],
         json.dumps(nc, ensure_ascii=False), now),
    )
for rt in kept_relations:
    conn.execute(
        "INSERT INTO kg_relation_templates(id, template_id, source_class_code, target_class_code, relation_code, relation_name, payload_json, created_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (f"rt_{uuid.uuid4().hex[:12]}", MERGED_ID, rt["sourceClassCode"], rt["targetClassCode"],
         rt["relationCode"], rt.get("relationName") or rt["relationCode"], json.dumps(rt, ensure_ascii=False), now),
    )
conn.commit()
conn.close()

print(f"合并完成：{MERGED_ID}")
print(f"  源模板数量: {len(rows)}")
print(f"  node_classes: {len(node_classes)} 类 -> {sorted(node_classes)}")
print(f"  relation_templates: 保留 {len(kept_relations)} 条（闭包内）")
if dropped:
    print(f"  剔除 {len(dropped)} 条端点类型缺失的关系: {dropped[:10]}")
