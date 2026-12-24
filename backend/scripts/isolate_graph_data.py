# -*- coding: utf-8 -*-
"""一次性隔离脚本：把修复前抽取的图谱数据全部置为待审核（pending）。

这些数据（如 40 个孤立 Disease 节点）由旧流程产出，质量不达标：
- pending 状态不会进入 list_generated / 业务同步（两者都只取 active）；
- 服务端已移除"启动时自动激活图谱 pending"逻辑，隔离不会被回滚；
- 续跑逻辑只跳过 active 节点，因此修复后重新抽取会重算并覆盖这些行。
"""
import json
import sqlite3
from datetime import datetime, timezone

DB = r"e:\work\zoe-cdss-knowledge\backend\data\sqlite\zoe_cdss_knowledge.db"


def utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


conn = sqlite3.connect(DB)
conn.row_factory = sqlite3.Row
now = utc_now()


def flag_with(row, new_flag: str) -> str:
    try:
        flags = json.loads(row["quality_flags"] or "[]")
        if not isinstance(flags, list):
            flags = []
    except (ValueError, TypeError):
        flags = []
    if new_flag not in flags:
        flags.append(new_flag)
    return json.dumps(flags, ensure_ascii=False)


nodes = conn.execute("SELECT id, quality_flags FROM kg_nodes WHERE status = 'active'").fetchall()
for row in nodes:
    conn.execute(
        "UPDATE kg_nodes SET status = 'pending', quality_flags = ?, updated_at = ? WHERE id = ?",
        (flag_with(row, "pre_fix_isolated"), now, row["id"]),
    )

rels = conn.execute("SELECT id, quality_flags FROM kg_relationships WHERE status = 'active'").fetchall()
for row in rels:
    conn.execute(
        "UPDATE kg_relationships SET status = 'pending', quality_flags = ?, updated_at = ? WHERE id = ?",
        (flag_with(row, "pre_fix_isolated"), now, row["id"]),
    )

conn.commit()
conn.close()
print(f"已隔离：kg_nodes {len(nodes)} 条、kg_relationships {len(rels)} 条 -> pending(pre_fix_isolated)")
print("重新抽取时这些行会被重算覆盖；如需彻底清除，请改用 scripts/cleanup_graphs.py")
