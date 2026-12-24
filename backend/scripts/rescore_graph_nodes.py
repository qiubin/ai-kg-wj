# -*- coding: utf-8 -*-
"""一次性迁移：图谱节点质量分改口径 + 入图资格结算（只操作本地 SQLite）。

背景：旧口径把“关系条数/端点是否激活”混进节点分，导致 42 个零编码零证据
的 active 节点靠边保命，79 个高质量 pending 节点反而进不了图谱。新口径：

- 质量分 = 身份(名称 15 + 标准码 10) + 内容(模板必填属性 15) + 证据(原文引句 25)，
  按可用维度归一；边数是入库后的结果，不参与打分。只打标/排序，不决定状态。
- 状态 = 入图资格：根类由模板关系推导（只当起点、从不被指向的类，见
  `_graph_root_classes`），根有 active 出边才能入图；叶子经 active 关系挂到
  根（可跨叶子中转）才入图，其余 pending（页面叫“未挂接”）。
- 迁移策略：
  * 全部节点按新口径重算分（不改状态）；
  * 已 active 的低分节点保持 active，只补 no_evidence/no_code 标记；
  * pending 节点按关系规则重新评估，能挂上的升 active；
  * 删除 ddd 占位类节点（历史 Drug->ddd 脏模板的产物）。

用法：
    python scripts/rescore_graph_nodes.py            # 只打印将要发生的变化
    python scripts/rescore_graph_nodes.py --apply    # 落库（先做 WAL 安全备份）

注意：脚本以 run_schema=False 构造服务，dry-run 不会触发建表/模板迁移/启动清理。
"""
import argparse
import json
import sqlite3
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.core.config import get_settings  # noqa: E402
from app.db.database import get_db, utc_now  # noqa: E402
from app.services.knowledge_center_service import KnowledgeCenterService  # noqa: E402


def load_expected_map(conn, service: KnowledgeCenterService) -> dict[str, list[str]]:
    classes: list[dict] = []
    for row in conn.execute(
        "SELECT payload_json FROM knowledge_templates WHERE template_type = 'graph'"
    ).fetchall():
        payload = json.loads(row["payload_json"] or "{}")
        nc = payload.get("node_classes") or payload.get("nodeClasses") or []
        if isinstance(nc, list):
            classes.extend(nc)
    return service._class_expected_props(classes)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--apply", action="store_true", help="写入数据库（默认只预览）")
    parser.add_argument("--no-backup", action="store_true", help="跳过写前备份")
    args = parser.parse_args()

    settings = get_settings()
    db_path = Path(settings.sqlite_path)
    print(f"db: {db_path}")
    if args.apply and not args.no_backup:
        backup = db_path.with_suffix(db_path.suffix + ".bak_before_rescore")
        # WAL 模式下 shutil.copy2 只拷主库文件，可能漏掉还在 -wal 里的事务。
        # 用 SQLite 的 backup API 做一致性快照。
        _src = sqlite3.connect(db_path)
        _dst = sqlite3.connect(backup)
        try:
            _src.backup(_dst)
        finally:
            _dst.close()
            _src.close()
        print(f"backup: {backup}")

    # run_schema=False：dry-run 不应该顺带跑建表/迁移/清理（那会写库）。
    service = KnowledgeCenterService(get_db(), settings, run_schema=False)
    min_node_q = float(service._get_config("graph_min_node_quality", 0.6))
    reject_node_q = float(service._get_config("graph_reject_node_quality", 0.3))

    with service.db.connect() as conn:
        expected_map = load_expected_map(conn, service)
        rows = conn.execute(
            "SELECT id, doc_id, label, name, properties_json, status, quality_score, "
            "quality_flags, score_detail_json, dict_term_code, evidence_json, merged_into "
            "FROM kg_nodes WHERE status != 'merged' AND COALESCE(merged_into, '') = ''"
        ).fetchall()
        print(f"nodes: {len(rows)}  classes: {sorted(expected_map)}")

        # ── 1) ddd 占位节点清理 ──
        ddd_ids = [r["id"] for r in conn.execute(
            "SELECT id FROM kg_nodes WHERE LOWER(label) = 'ddd'"
        ).fetchall()]
        ddd_rels = 0
        if ddd_ids:
            ph = ",".join("?" * len(ddd_ids))
            ddd_rels = conn.execute(
                f"SELECT COUNT(1) FROM kg_relationships WHERE start_node_id IN ({ph}) "
                f"OR end_node_id IN ({ph})", (*ddd_ids, *ddd_ids),
            ).fetchone()[0]
        print(f"ddd nodes: {len(ddd_ids)}  ddd relationships: {ddd_rels}")
        if args.apply and ddd_ids:
            ph = ",".join("?" * len(ddd_ids))
            conn.execute(
                f"DELETE FROM kg_relationships WHERE start_node_id IN ({ph}) OR end_node_id IN ({ph})",
                (*ddd_ids, *ddd_ids),
            )
            conn.execute(f"DELETE FROM kg_nodes WHERE id IN ({ph})", ddd_ids)

        # ── 2) 全部节点按新口径重算分 ──
        status_before = Counter()
        status_after = Counter()
        score_buckets_before = Counter()
        score_buckets_after = Counter()
        upgraded = 0
        rescored = 0
        for row in rows:
            if row["id"] in ddd_ids:
                continue
            props = json.loads(row["properties_json"] or "{}")
            evidence = json.loads(row["evidence_json"] or "{}")
            mention = evidence.get("mention") if isinstance(evidence, dict) else None
            has_evidence = bool(str((mention or {}).get("quote") or "").strip())
            has_code = bool(
                str(row["dict_term_code"] or "").strip()
                or str((props or {}).get("code") or "").strip()
            )
            score, flags, detail = service._graph_node_quality(
                row["label"], props, expected_map,
                has_code=has_code, has_evidence=has_evidence,
                min_score=min_node_q, reject_score=reject_node_q,
            )
            status_before[row["status"]] += 1
            before = float(row["quality_score"] or 0)
            score_buckets_before[bucket(before)] += 1
            score_buckets_after[bucket(score)] += 1
            rescored += 1
            if args.apply:
                conn.execute(
                    "UPDATE kg_nodes SET quality_score = ?, quality_flags = ?, "
                    "score_detail_json = ? WHERE id = ?",
                    (score, service.db.json_dumps(flags), service.db.json_dumps(detail), row["id"]),
                )
            status_after[row["status"]] += 1

        # ── 3) pending 节点按挂靠规则重新评估（active 不降级） ──
        doc_ids = [r["doc_id"] for r in conn.execute(
            "SELECT DISTINCT doc_id FROM kg_nodes WHERE status = 'pending'"
        ).fetchall()]
        for doc_id in doc_ids:
            attached = service._graph_attached_ids(conn, doc_id)
            if not attached:
                continue
            pending_ids = [r["id"] for r in conn.execute(
                "SELECT id FROM kg_nodes WHERE doc_id = ? AND status = 'pending'", (doc_id,),
            ).fetchall()]
            promote = [nid for nid in pending_ids if nid in attached]
            if not promote:
                continue
            upgraded += len(promote)
            if args.apply:
                ph = ",".join("?" * len(promote))
                conn.execute(
                    f"UPDATE kg_nodes SET status = 'active', updated_at = ? "
                    f"WHERE id IN ({ph})", (utc_now(), *promote),
                )
                for nid in promote:
                    status_after["pending"] -= 1
                    status_after["active"] += 1
            else:
                for _ in promote:
                    status_after["pending"] -= 1
                    status_after["active"] += 1

    print(f"rescored: {rescored}  pending->active candidates: {upgraded}")
    print(f"status before: {dict(status_before)}")
    print(f"status after : {dict(status_after)}")
    print(f"score buckets before: {dict(sorted(score_buckets_before.items()))}")
    print(f"score buckets after : {dict(sorted(score_buckets_after.items()))}")
    if not args.apply:
        print("\n(dry-run) 加 --apply 落库")


def bucket(score: float) -> str:
    if score >= 0.6:
        return ">=0.6 可信"
    if score >= 0.3:
        return "0.3-0.6 待补"
    return "<0.3 缺依据"


if __name__ == "__main__":
    main()
