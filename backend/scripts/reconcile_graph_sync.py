"""knowledge → zoe-cdss 图谱同步对账（只读优先，--apply 才写）。

为什么需要它：knowledge 删除实体时的"置失效"依赖 Oracle 可达且代码路径命中，
重抽替换/合并、Oracle 短暂不可用、有人直接改库等情况都会漏。本脚本以
business_sync_log 为唯一追踪线索，三方对账：

    knowledge 当前库  ——  Oracle（zycdss.neo4j_node / neo4j_relationship）——  Neo4j

输出三档：
  1) 待删：knowledge 已无（或非 active）但 Oracle 仍有效 / Neo4j 仍有
  2) 待补：knowledge 有且 active，但 Oracle 缺失/失效，或 Neo4j 没有
  3) 未同步：knowledge 有且 active，但从未同步（business_sync_log 无映射）

--apply 只执行"待删"（Oracle 置 VALID_FLAG=0，不动 SYNC_STATUS；Neo4j 删边，
孤立节点一并删），**从不**自动补数据。退出码：0=干净，1=有差异，2=执行出错。

用法：
  cd backend
  python scripts/reconcile_graph_sync.py                 # 只读报告
  python scripts/reconcile_graph_sync.py --apply         # 执行清理（待删）
  NEO4J_URI=bolt://host:7687 NEO4J_USER=neo4j NEO4J_PASSWORD=... \
      python scripts/reconcile_graph_sync.py             # 带 Neo4j 对账

Neo4j 未配置时跳过该侧，只对 Oracle 与 knowledge 对账。
"""
from __future__ import annotations

import argparse
import os
import sys

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from app.core.config import get_settings  # noqa: E402
from app.db.database import get_db  # noqa: E402
from app.db.oracle import config_from_mapping, connect as oracle_connect  # noqa: E402
from app.services.sys_config_service import SysConfigService  # noqa: E402

CHUNK = 500


def _chunks(items: list[int]):
    for i in range(0, len(items), CHUNK):
        yield items[i:i + CHUNK]


def _load_local(db) -> tuple[dict[str, dict], dict[str, dict], dict[str, tuple[str, str]]]:
    active_nodes: dict[str, dict] = {}
    active_rels: dict[str, dict] = {}
    mappings: dict[str, tuple[str, str]] = {}
    with db.connect() as conn:
        for r in conn.execute("SELECT id, status, name, label FROM kg_nodes"):
            if r["status"] == "active":
                active_nodes[r["id"]] = {"name": r["name"], "label": r["label"]}
        for r in conn.execute(
                "SELECT id, status, start_node_name, end_node_name, relation_type FROM kg_relationships"):
            if r["status"] == "active":
                active_rels[r["id"]] = {
                    "start": r["start_node_name"], "end": r["end_node_name"],
                    "type": r["relation_type"],
                }
        try:
            for r in conn.execute(
                    "SELECT local_id, business_table, business_id FROM business_sync_log "
                    "WHERE entity_type IN ('kg_node','kg_relationship')"):
                try:
                    mappings[r["local_id"]] = (str(r["business_table"]).lower(), str(int(r["business_id"])))
                except (TypeError, ValueError):
                    continue
        except Exception:
            pass
    return active_nodes, active_rels, mappings


def _load_oracle_by_ids(settings, wanted: dict[str, list[int]]) -> dict[str, dict[str, dict]]:
    sys_cfg = SysConfigService(get_db()).get_all_configs()
    conn = oracle_connect(config_from_mapping(sys_cfg))
    out: dict[str, dict[str, dict]] = {"zycdss.neo4j_node": {}, "zycdss.neo4j_relationship": {}}
    try:
        cur = conn.cursor()
        specs = {
            "zycdss.neo4j_node": ("ID, LABEL, NAME, VALID_FLAG, SYNC_STATUS", True),
            "zycdss.neo4j_relationship": ("ID, LABEL, START_NAME, END_NAME, VALID_FLAG, SYNC_STATUS", False),
        }
        for table, ids in wanted.items():
            if not ids:
                continue
            cols, is_node = specs[table]
            for chunk in _chunks(sorted(set(ids))):
                binds = {f"id{j}": v for j, v in enumerate(chunk)}
                cur.execute(
                    f"SELECT {cols} FROM {table} WHERE ID IN ({','.join(':' + k for k in binds)})",
                    binds,
                )
                for row in cur.fetchall():
                    out[table][str(row[0])] = {
                        "label": row[1],
                        "name": row[2] if is_node else None,
                        "start": row[2] if not is_node else None,
                        "end": row[3] if not is_node else None,
                        "valid": int(row[-2] or 0) == 1,
                        "sync_status": int(row[-1] or 0),
                    }
    finally:
        conn.close()
    return out


def _load_neo4j(uri: str, user: str, password: str, edge_ids: list[int], node_ids: list[int]):
    from neo4j import GraphDatabase

    drv = GraphDatabase.driver(uri, auth=(user, password))
    edges: set[str] = set()
    nodes: set[str] = set()
    try:
        with drv.session() as s:
            for chunk in _chunks(sorted(set(edge_ids))):
                edges |= {str(r["rid"]) for r in s.run(
                    "MATCH ()-[r]->() WHERE r.id IN $ids RETURN r.id AS rid", ids=chunk)}
            for chunk in _chunks(sorted(set(node_ids))):
                nodes |= {str(r["nid"]) for r in s.run(
                    "MATCH (n) WHERE n.id IN $ids RETURN n.id AS nid", ids=chunk)}
    finally:
        drv.close()
    return edges, nodes


BASIS_LABELS = ("DISEASE_HAS_LAB_BASIS", "DISEASE_HAS_EXAM_BASIS")


def _load_basis_rows(settings) -> list[dict]:
    """Oracle 里全部有效依据边（小集合），用于发现"无映射的历史遗留"。"""
    sys_cfg = SysConfigService(get_db()).get_all_configs()
    conn = oracle_connect(config_from_mapping(sys_cfg))
    out: list[dict] = []
    try:
        cur = conn.cursor()
        labels_sql = ",".join(f"'{x}'" for x in BASIS_LABELS)
        cur.execute(
            "SELECT ID, LABEL, START_NAME, END_NAME FROM ZYCDSS.NEO4J_RELATIONSHIP "
            f"WHERE LABEL IN ({labels_sql}) AND VALID_FLAG = 1")
        for row in cur.fetchall():
            out.append({"id": str(row[0]), "label": row[1], "start": row[2], "end": row[3]})
    finally:
        conn.close()
    return out


def main() -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass
    ap = argparse.ArgumentParser(description="knowledge → zoe-cdss 图谱同步对账")
    ap.add_argument("--apply", action="store_true", help="执行'待删'清理（默认只读）")
    ap.add_argument("--limit", type=int, default=20, help="每档最多打印条数")
    ap.add_argument("--all-labels", action="store_true",
                    help="默认只对账依据类（Neo4j 是部分投影，非依据类缺失属正常）")
    args = ap.parse_args()

    db = get_db()
    settings = get_settings()
    active_nodes, active_rels, mappings = _load_local(db)

    wanted: dict[str, list[int]] = {"zycdss.neo4j_node": [], "zycdss.neo4j_relationship": []}
    for lid, (table, bid) in mappings.items():
        if table in wanted:
            wanted[table].append(int(bid))
    ora = _load_oracle_by_ids(settings, wanted)

    uri = (os.getenv("NEO4J_URI") or os.getenv("ZOE_NEO4J_URI")
           or str(getattr(settings, "neo4j_uri", "") or ""))
    user = (os.getenv("NEO4J_USER") or os.getenv("ZOE_NEO4J_USER")
            or str(getattr(settings, "neo4j_user", "") or "neo4j"))
    pwd = (os.getenv("NEO4J_PASSWORD") or os.getenv("ZOE_NEO4J_PASSWORD")
           or str(getattr(settings, "neo4j_password", "") or ""))
    neo_ok = bool(uri and pwd)
    neo_edges, neo_nodes = (set(), set())
    if neo_ok:
        edge_ids = [int(b) for t, b in mappings.values() if t == "zycdss.neo4j_relationship"]
        node_ids = [int(b) for t, b in mappings.values() if t == "zycdss.neo4j_node"]
        neo_edges, neo_nodes = _load_neo4j(uri, user, pwd, edge_ids, node_ids)

    stale_ora: list[tuple[str, str, str]] = []   # (local_id, table, business_id)
    stale_neo_e: list[tuple[str, str, str]] = []
    stale_neo_n: list[tuple[str, str, str]] = []
    missing_ora: list[tuple[str, str, str]] = []
    missing_neo: list[tuple[str, str, str]] = []
    never_synced: list[str] = []

    def _neo_scope(table: str, lid: str, row: dict | None) -> bool:
        """Neo4j 是部分投影（演示/按需推送），默认只对账依据类，避免全图噪音。

        实体已从 knowledge 删除时，本地查不到类型，要回落到 Oracle 行的 LABEL，
        否则"待删"会被误判为非依据类跳过。
        """
        if args.all_labels:
            return True
        label = str((row or {}).get("label") or "").strip()
        if not label:
            if table == "zycdss.neo4j_relationship":
                label = str((active_rels.get(lid) or {}).get("type") or "")
            else:
                label = str((active_nodes.get(lid) or {}).get("label") or "")
        if table == "zycdss.neo4j_relationship":
            return label in BASIS_LABELS
        return label in ("ExamBasis", "LabBasis")

    for lid, (table, bid) in mappings.items():
        local = active_nodes.get(lid) if table == "zycdss.neo4j_node" else active_rels.get(lid)
        exists_local = local is not None
        row = ora[table].get(bid)
        ora_valid = bool(row and row["valid"])
        if not exists_local:
            if ora_valid:
                stale_ora.append((lid, table, bid))
            if neo_ok and _neo_scope(table, lid, row):
                pool = neo_nodes if table == "zycdss.neo4j_node" else neo_edges
                if bid in pool:
                    (stale_neo_n if table == "zycdss.neo4j_node" else stale_neo_e).append((lid, table, bid))
            continue
        if not ora_valid:
            missing_ora.append((lid, table, bid))
        if neo_ok and _neo_scope(table, lid, row):
            pool = neo_nodes if table == "zycdss.neo4j_node" else neo_edges
            if bid not in pool:
                missing_neo.append((lid, table, bid))

    for lid in list(active_rels) + list(active_nodes):
        if lid in mappings:
            continue
        if args.all_labels or str((active_rels.get(lid) or {}).get("type")) in BASIS_LABELS:
            never_synced.append(lid)

    # 历史遗留：Oracle 依据边既无同步映射、knowledge 里也没有同名依据
    # （映射被旧版本删除逻辑清掉的老批次，只能按名称粗对，人工确认）。
    mapped_rel_ids = {b for t, b in mappings.values() if t == "zycdss.neo4j_relationship"}
    local_pairs = {(r["start"], r["end"]) for r in active_rels.values()
                   if str(r["type"]).startswith("DISEASE_HAS_") and str(r["type"]).endswith("_BASIS")}
    try:
        basis_rows = _load_basis_rows(settings)
        leftovers = [r for r in basis_rows
                     if r["id"] not in mapped_rel_ids and (r["start"], r["end"]) not in local_pairs]
    except Exception as exc:
        leftovers = []
        print(f"（依据边遗留检查跳过：{exc}）")

    def _describe(table: str, lid: str, row: dict | None = None) -> str:
        row = row or {}
        if table == "zycdss.neo4j_node":
            name = active_nodes.get(lid, {}).get("name") or row.get("name") or "?"
            return f"[节点] {name}"
        info = active_rels.get(lid) or {}
        start = info.get("start") or row.get("start") or "?"
        end = info.get("end") or row.get("end") or "?"
        return f"[边] {start} -> {end}"

    def _dump(title: str, items: list, limit: int) -> None:
        print(f"\n{title}（{len(items)}）")
        for it in items[:limit]:
            if isinstance(it, tuple):
                row = (ora.get(it[1]) or {}).get(it[2])
                print(f"  - {_describe(it[1], it[0], row)}  business_id={it[2]}  local_id={it[0]}")
            else:
                print(f"  - {_describe('', it)}  local_id={it}")

    print("=" * 78)
    print(f"knowledge active: 节点 {len(active_nodes)} / 关系 {len(active_rels)}；"
          f"已同步映射 {len(mappings)} 条；Neo4j 对账：{'开' if neo_ok else '关（未配 NEO4J_* 环境变量）'}")
    _dump("1) 待删 · Oracle 仍有效（knowledge 已无）", stale_ora, args.limit)
    _dump("1) 待删 · Neo4j 边仍在（knowledge 已无）", stale_neo_e, args.limit)
    _dump("1) 待删 · Neo4j 节点仍在（knowledge 已无）", stale_neo_n, args.limit)
    _dump("2) 待补 · Oracle 缺失/失效（knowledge 仍在）", missing_ora, args.limit)
    _dump("2) 待补 · Neo4j 缺失（knowledge 仍在）", missing_neo, args.limit)
    _dump("3) 未同步 · knowledge active 但无同步映射", never_synced, args.limit)
    print(f"\n4) 疑似遗留 · Oracle 依据边无映射且 knowledge 无同名依据（{len(leftovers)}，需人工确认）")
    for r in leftovers[:args.limit]:
        print(f"  - {r['id']}  {r['start']} -> {r['end']}  ({r['label']})")

    diffs = len(stale_ora) + len(stale_neo_e) + len(stale_neo_n) + len(missing_ora) + len(missing_neo)
    if args.apply and diffs:
        if stale_ora:
            sys_cfg = SysConfigService(db).get_all_configs()
            conn = oracle_connect(config_from_mapping(sys_cfg))
            try:
                cur = conn.cursor()
                for table, ids in (
                    ("zycdss.neo4j_node", [int(b) for _, t, b in stale_ora if t == "zycdss.neo4j_node"]),
                    ("zycdss.neo4j_relationship",
                     [int(b) for _, t, b in stale_ora if t == "zycdss.neo4j_relationship"]),
                ):
                    for chunk in _chunks(ids):
                        binds = {f"id{j}": v for j, v in enumerate(chunk)}
                        cur.execute(
                            # 只置 VALID_FLAG：SYNC_STATUS=0 在 CDSS 语义里是"待同步"，
                            # 写给已删除的行等于让消费端把它重新推回 Neo4j。
                            f"UPDATE {table} SET VALID_FLAG = 0, MODIFY_TIME = SYSDATE "
                            f"WHERE ID IN ({','.join(':' + k for k in binds)}) AND VALID_FLAG = 1",
                            binds,
                        )
                conn.commit()
                print(f"\n[apply] Oracle 置失效 {len(stale_ora)} 条")
            finally:
                conn.close()
        if neo_ok and (stale_neo_e or stale_neo_n):
            from neo4j import GraphDatabase

            drv = GraphDatabase.driver(uri, auth=(user, pwd))
            try:
                with drv.session() as s:
                    for _, _, b in stale_neo_e:
                        s.run("MATCH ()-[r]->() WHERE r.id = $rid DELETE r", rid=int(b))
                    for _, _, b in stale_neo_n:
                        s.run("MATCH (n) WHERE n.id = $nid AND NOT (n)-[]-() DELETE n", nid=int(b))
                print(f"[apply] Neo4j 删边 {len({b for _, _, b in stale_neo_e})} 条、"
                      f"孤立节点 {len({b for _, _, b in stale_neo_n})} 个")
            finally:
                drv.close()

    if not diffs and not leftovers:
        print("\n对账干净：knowledge / Oracle / Neo4j 无差异")
        return 0
    print(f"\n合计差异 {diffs} 条"
          + (f"、疑似遗留 {len(leftovers)} 条" if leftovers else "")
          + ("（已执行待删清理）" if args.apply else "（只读，加 --apply 清理'待删'）"))
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
