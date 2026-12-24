"""清理无主图谱节点 / 悬空关系（默认 dry-run）。

现象：删完文档，「知识资产库 → 图谱节点实例」还剩若干条。它们不是那篇文档
抽出来的——``doc_id`` 为空（或指向已删除的文档），通常是种子脚本直接写库
（scripts/import_exam_basis_seeds.py）或历史数据丢了 doc_id。按文档的级联
删除只认 ``WHERE doc_id = ?``，永远碰不到它们。

本脚本只删**没有被任何存活关系引用**的无主节点，仍挂在有效边上的概念节点
保留；悬空关系（端点节点已不存在）先删。删除前会把对应的业务库行置失效、
并从 Neo4j 删边/孤立节点（复用删除传播链路）。

用法：
    cd backend
    python scripts/purge_orphan_graph.py            # 只读统计
    python scripts/purge_orphan_graph.py --apply    # 真正执行

退出码：0 = 干净或已清理；1 = 只读模式发现残留；2 = 执行出错。
"""
from __future__ import annotations

import argparse
import os
import sys

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from app.core.config import get_settings  # noqa: E402
from app.db.database import get_db  # noqa: E402
from app.services.knowledge_center_service import KnowledgeCenterService  # noqa: E402


def main() -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass
    ap = argparse.ArgumentParser(description="清理无主图谱节点/悬空关系")
    ap.add_argument("--apply", action="store_true", help="真正执行（默认只读统计）")
    args = ap.parse_args()

    service = KnowledgeCenterService(get_db(), get_settings())
    out = service.purge_orphan_graph(apply=args.apply)
    print(f"无主节点：{out['orphan_nodes']} 可删 / {out['orphan_nodes_kept']} 仍被有效关系引用（保留）")
    print(f"悬空关系：{out['dangling_relationships']}")
    if not args.apply:
        print("只读模式：未写入。加 --apply 执行清理。")
        return 1 if (out["orphan_nodes"] or out["dangling_relationships"]) else 0
    print(f"已删除：节点 {out['deleted_nodes']} / 关系 {out['deleted_relationships']} / 向量 {out['deleted_vectors']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
