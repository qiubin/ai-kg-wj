"""去掉历史图谱模板名末尾的「 图谱模型」后缀（存量数据迁移）。

背景：`sync_graph_templates_from_biz_db.py` / `sync_oracle_to_sqlite.py` 曾把
模板名写成 `f"{类名} 图谱模型"`，于是页面左侧节点菜单、抽取模板下拉、
编辑弹窗里到处是「疾病 图谱模型」「症状 图谱模型」。后缀没有任何业务含义，
只是早期为了和知识模板区分；现在同步脚本已不再追加，这里把库里已有名字改掉。

只改 knowledge_templates.name（模板 id / payload / 抽取逻辑都不动），重复执行无副作用。

用法：
    python scripts/trim_graph_template_name_suffix.py          # 预演
    python scripts/trim_graph_template_name_suffix.py --write  # 写入（先自动备份库）
"""

from __future__ import annotations

import argparse
import re
import shutil
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.db.database import get_db, utc_now  # noqa: E402

SUFFIX_RE = re.compile(r"[\s\u3000·\-—]*图谱模型\s*$")


def clean_name(name: str) -> str:
    cleaned = SUFFIX_RE.sub("", name or "").strip()
    return cleaned or (name or "")


def main() -> None:
    parser = argparse.ArgumentParser(description="去掉图谱模板名末尾的「 图谱模型」")
    parser.add_argument("--write", action="store_true", help="写入数据库（默认只预演）")
    args = parser.parse_args()

    db = get_db()
    with db.connect() as conn:
        rows = conn.execute(
            "SELECT id, name FROM knowledge_templates WHERE template_type = 'graph' ORDER BY name"
        ).fetchall()

    changes = [(str(r["id"]), str(r["name"]), clean_name(str(r["name"]))) for r in rows]
    changes = [(tid, old, new) for tid, old, new in changes if new != old]

    print(f"图谱模板 {len(rows)} 个，需要改名 {len(changes)} 个")
    for tid, old, new in changes:
        print(f"  {tid:26} {old}  ->  {new}")

    if not args.write:
        print("\n（未加 --write，仅预演）")
        return
    if not changes:
        print("\n无需写入")
        return

    backup = db.path.with_name(
        f"{db.path.stem}.backup_{datetime.now().strftime('%Y%m%d_%H%M%S')}{db.path.suffix}"
    )
    shutil.copy2(db.path, backup)
    print(f"\n已备份数据库：{backup}")

    now = utc_now()
    with db.connect() as conn:
        for tid, _old, new in changes:
            conn.execute(
                "UPDATE knowledge_templates SET name = ?, updated_at = ? WHERE id = ?",
                (new, now, tid),
            )
    print(f"✅ 已更新 {len(changes)} 个模板名")


if __name__ == "__main__":
    main()
