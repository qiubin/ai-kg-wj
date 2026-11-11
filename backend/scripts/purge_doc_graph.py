"""按文档标题清理业务库 / Neo4j 的图谱残留（默认 dry-run）。

用途：文档已经在知识库里删掉了（本地实体、同步映射都没了），但当时只失效了
最后一批业务行，重抽/重传留下的旧批次仍是 ``VALID_FLAG=1``，CDSS 继续把它们
推在 Neo4j 里——表现就是"Oracle 里删了、Neo4j 图谱还在"。

本脚本按同步时写进属性的文档标题定位这些行，先删 Neo4j 边（节点仅在没有任何
剩余边时删），再把 Oracle 行置 ``VALID_FLAG=0``。仍被其它存活实体引用的共享
节点会跳过（不误删别的文档的图）。

用法：
    cd backend
    python scripts/purge_doc_graph.py --list-titles
    python scripts/purge_doc_graph.py --title "急性ST段抬高型心肌梗死溶栓治疗专家共识2024"
    python scripts/purge_doc_graph.py --title "..." --apply     # 真正执行

退出码：0 = 无需清理或已清理；1 = 只读模式发现残留；2 = 执行出错。
"""
from __future__ import annotations

import argparse
import os
import sys

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from app.core.config import get_settings  # noqa: E402
from app.db.database import get_db  # noqa: E402
from app.db.oracle import config_from_mapping, connect as oracle_connect  # noqa: E402
from app.services.business_sync_service import BusinessSyncService  # noqa: E402
from app.services.sys_config_service import SysConfigService  # noqa: E402


def _list_titles() -> None:
    db = get_db()
    conn = oracle_connect(config_from_mapping(SysConfigService(db).get_all_configs()))
    try:
        cur = conn.cursor()
        cur.execute(
            "SELECT JSON_VALUE(PROPERTIES, '$.source') AS src, COUNT(*) FROM zycdss.neo4j_node "
            "WHERE VALID_FLAG = 1 AND PROPERTIES IS JSON "
            "AND JSON_VALUE(PROPERTIES, '$.source') IS NOT NULL "
            "GROUP BY JSON_VALUE(PROPERTIES, '$.source') ORDER BY COUNT(*) DESC"
        )
        print("Oracle 中仍有效、带文档标题的节点（按条数）：")
        for src, cnt in cur.fetchall():
            print(f"  {cnt:>6}  {src}")
    finally:
        conn.close()


def main() -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass
    ap = argparse.ArgumentParser(description="按文档标题清理 Oracle / Neo4j 图谱残留")
    ap.add_argument("--title", help="文档标题（同步时写入 PROPERTIES.source）")
    ap.add_argument("--doc-id", help="文档 id（文档仍在本地时自动取标题）")
    ap.add_argument("--apply", action="store_true", help="真正执行（默认只读统计）")
    ap.add_argument("--list-titles", action="store_true", help="列出 Oracle 里带标题的有效节点")
    args = ap.parse_args()

    if args.list_titles:
        _list_titles()
        return 0

    title = (args.title or "").strip()
    if not title and args.doc_id:
        db = get_db()
        with db.connect() as conn:
            row = conn.execute("SELECT title FROM documents WHERE id = ?", (args.doc_id,)).fetchone()
        title = str(row["title"] or "") if row else ""
    if not title:
        print("需要 --title 或 --doc-id（或 --list-titles 查看候选标题）")
        return 2

    settings = get_settings()
    service = BusinessSyncService(get_db(), settings)
    out = service.purge_graph_by_doc_title(title, apply=args.apply)
    print(f"文档标题：{title}")
    print(f"命中业务行：节点 {out['node_rows']} / 关系 {out['relationship_rows']}")
    if not args.apply:
        print("只读模式：未写入。加 --apply 执行清理。")
        return 1 if (out["node_rows"] or out["relationship_rows"]) else 0
    print(f"Oracle 置失效：节点 {out['invalidated_nodes']} / 关系 {out['invalidated_relationships']}")
    print(f"Neo4j 删除：关系 {out['neo_deleted_relationships']} / 节点 {out['neo_deleted_nodes']}")
    print(f"Neo4j 残留：关系 {out['neo_left_relationships']} / 节点 {out['neo_left_nodes']}"
          f"（跳过 {out['neo_skipped']}、失败 {out['failed']}）")
    if out["neo_left_nodes"] or out["neo_left_relationships"]:
        print("残留节点仍被别的边挂着（共享概念节点），属预期；重复执行可再次收敛。")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
