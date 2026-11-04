"""从业务库同步图谱模板（以业务库为准，一类一模板）。

数据源：ZYCDSS.NEO4J_NODE_CLASS / NEO4J_NODE_RELATION
        默认 192.168.4.25:1521/ORCL（zysys）；可 --host/--port/--sid/--user/--password 覆盖。

产出：**与业务库组织方式一致**的模板 —— 每个类一个模板（模板内 = 该类属性 + 该类关系），
      `tpl_biz_<ClassCode>`。业务端的类树 / 类项（neo4j_node_relation type=1 关系、type=2 属性）
      与本项目模板一一对应。

"没用"的类不拷贝：用户点名的 KGNode / 药品分类 / 中医证型 / 中药处方 / NODE，以及
流程 / 表单 / 规则 / 质控 / 编码 / 归属等运维类（见 EXCLUDE_CLASSES）。

属性：保留业务侧定义，但剔除纯字典 / 机构治理字段（拼音码、机构与字典归属、审核状态、
      排序等）——这些抽取时填不了，留着只会把质量分分母摊薄。

注：抽取时选「疾病」即可 —— 运行时会按关系定义自动补齐关联类（类型闭包），
    效果等同于"疾病 + 症状/检查/检验/药品/手术/治疗/并发症/危险因素…"，无需另建合并模板。
    模板名直接用业务类名，不再追加「 图谱模型」后缀（2026-11 起，页面/抽取下拉
    只显示类名；历史数据由 scripts/trim_graph_template_name_suffix.py 迁移）。

用法：
    python scripts/sync_graph_templates_from_biz_db.py                  # 预演（只打印）
    python scripts/sync_graph_templates_from_biz_db.py --write           # 写入（只增/更新 tpl_biz_*）
    python scripts/sync_graph_templates_from_biz_db.py --write --replace # 先删掉现有图谱模板再写入
"""

import argparse
import json
import sys
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import oracledb  # noqa: E402

from app.db.database import get_db, utc_now  # noqa: E402

PER_CLASS_PREFIX = "tpl_biz_"

# 用户点名"没用"的类 + 流程 / 表单 / 规则 / 质控 / 编码 / 归属等非临床类 → 不拷贝
EXCLUDE_CLASSES = {
    "KGNode", "DrugClass", "TcmSyndrome", "TcmPrescription", "NODE",
    "PROCESS", "EVALUATION_FORM", "FILL_INDICATORS", "DIAGNOSIS_RULES",
    "QUALITY_CONTROL_RULES", "TREATMENT_MANAGEMENT", "CLINICAL_GUIDELINES",
    "ICD10", "ICD9", "Department", "Part", "Crowd", "RelatedDisease",
    "DIAGNOSTIC_CRITERIA",
}

# 纯字典 / 机构治理字段：抽取填不了，不进模板
DROP_ATTRS = {
    "spell", "spellShort", "registerOrgCode", "ownerDictCodes",
    "auditStatus", "sortNo", "validFlag", "status",
}


def fetch(host: str, port: str, sid: str, user: str, password: str):
    conn = oracledb.connect(user=user, password=password, dsn=f"{host}:{port}/{sid}")
    cur = conn.cursor()
    cur.execute("SELECT id, class_code, class_name FROM zycdss.neo4j_node_class WHERE valid_flag = 1")
    classes = {str(r[0]): (str(r[1]), str(r[2])) for r in cur.fetchall()}
    cur.execute(
        "SELECT class_id, type, code, name, node_code FROM zycdss.neo4j_node_relation "
        "WHERE valid_flag = 1 ORDER BY class_id, type, sort_no NULLS LAST, code"
    )
    attrs: dict[str, list[tuple[str, str]]] = {}
    rels: dict[str, list[tuple[str, str, str]]] = {}
    for cid, typ, code, name, node_code in cur.fetchall():
        cid = str(cid)
        if int(typ) == 1:
            rels.setdefault(cid, []).append((str(code), str(name), str(node_code)))
        else:
            attrs.setdefault(cid, []).append((str(code), str(name or code)))
    conn.close()
    return classes, attrs, rels


def build(classes, attrs, rels) -> tuple[list[tuple[str, str, dict]], dict[str, list[str]]]:
    by_code = {code: cid for cid, (code, _) in classes.items()}
    kept = sorted(c for c in by_code if c not in EXCLUDE_CLASSES)
    kept_set = set(kept)
    dropped: dict[str, list[str]] = {}

    built: list[tuple[str, str, dict]] = []
    for code in kept:
        cid = by_code[code]
        picked = [(c, n) for c, n in attrs.get(cid, []) if c not in DROP_ATTRS]
        if not any(c == "name" for c, _ in picked):
            picked.insert(0, ("name", "名称"))
        relations = []
        for rel_code, rel_name, target in rels.get(cid, []):
            if target not in kept_set:
                dropped.setdefault(code, []).append(f"{rel_code} -> {target}")
                continue
            relations.append({
                "relationCode": rel_code, "relationName": rel_name,
                "sourceClassCode": code, "targetClassCode": target,
            })
        built.append((
            f"{PER_CLASS_PREFIX}{code}",
            f"{classes[cid][1]}",
            {
                "node_classes": [{
                    "classCode": code,
                    "className": classes[cid][1],
                    "properties": [
                        {"id": c, "code": c, "name": n, "label": n, "order": i + 1,
                         "field_type": "string", "type": "string", "display": "展示"}
                        for i, (c, n) in enumerate(picked)
                    ],
                }],
                "relation_templates": relations,
            },
        ))
    return built, dropped

def relation_wipe_guard(
    tpl_id: str,
    new_payload: dict,
    existing_payloads: dict[str, str],
) -> list[str] | None:
    """关系清空守卫：本地该类模板已有关系、而业务库本次读到 0 条时，返回将被
    清掉的关系码列表（调用方跳过覆盖）；其余情况返回 None（正常写）。

    业务库类定义编辑中（如先把出边置 VALID_FLAG=-1 再调整）跑同步，会把本地
    模板的关系整组清空——曾实际发生：TREATMENT_PALN 出边被写空，治疗方案
    下钻关系随闭包一起消失，且被抽取旧缓存掩盖。
    """
    old = existing_payloads.get(tpl_id)
    if not old:
        return None
    try:
        old_payload = json.loads(old)
    except (json.JSONDecodeError, TypeError):
        return None
    old_rels = old_payload.get("relation_templates") or []
    new_rels = new_payload.get("relation_templates") or []
    if old_rels and not new_rels:
        return [str(r.get("relationCode") or "?") for r in old_rels]
    return None

def main() -> None:
    parser = argparse.ArgumentParser(description="从业务库同步图谱模板（一类一模板）")
    parser.add_argument("--host", default="192.168.4.25")
    parser.add_argument("--port", default="1521")
    parser.add_argument("--sid", default="ORCL")
    parser.add_argument("--user", default="zysys")
    parser.add_argument("--password", default="1")
    parser.add_argument("--write", action="store_true", help="写入 SQLite（默认只打印）")
    parser.add_argument("--replace", action="store_true",
                        help="先删除现有**全部图谱模板**再写入（旧模板去掉，以业务库为准）")
    parser.add_argument("--force-empty-relations", action="store_true",
                        help="业务库确实清空了类出边时，强制覆盖（绕过关系清空守卫）")
    args = parser.parse_args()
    classes, attrs, rels = fetch(args.host, args.port, args.sid, args.user, args.password)
    built, dropped = build(classes, attrs, rels)

    print(f"数据源 {args.host}:{args.port}/{args.sid}  业务类 {len(classes)} 个 → 模板 {len(built)} 个")
    for tpl_id, name, payload in built:
        nc = payload["node_classes"][0]
        rel = payload["relation_templates"]
        print(f"  {tpl_id:26} {name:16} 属性 {len(nc['properties']):2} 关系 {len(rel):2}"
              + (f"  → {[r['targetClassCode'] for r in rel]}" if rel else ""))
    print(f"\n剔除的类（不拷贝）: {sorted(EXCLUDE_CLASSES)}")
    if dropped:
        print("剔除的关系（目标是未保留的类）:")
        for code, items in dropped.items():
            print(f"  {code}: {items}")

    db = get_db()
    with db.connect() as conn:
        existing = [r[0] for r in conn.execute(
            "SELECT id FROM knowledge_templates WHERE template_type = 'graph'"
        ).fetchall()]
        existing_payloads = {
            str(r["id"]): str(r["payload_json"] or "")
            for r in conn.execute(
                "SELECT id, payload_json FROM knowledge_templates WHERE template_type = 'graph'"
            ).fetchall()
        }

    guarded: dict[str, list[str]] = {}
    for tpl_id, _name, payload in built:
        if args.force_empty_relations:
            break
        wiped = relation_wipe_guard(tpl_id, payload, existing_payloads)
        if wiped:
            guarded[tpl_id] = wiped
    if guarded:
        print("\n⚠️ 关系清空守卫触发（本地已有关系、业务库本次读到 0 条，跳过覆盖；")
        print("   业务库确认已清空这些类出边后可加 --force-empty-relations 重跑）:")
        for tpl_id, codes in guarded.items():
            print(f"   {tpl_id}: 保留 {codes}")
    if args.replace:
        print(f"\n[--replace] 将删除现有图谱模板 {len(existing)} 个: {existing}")
    else:
        print(f"\n现有图谱模板 {len(existing)} 个（未加 --replace，只新增/更新 {PER_CLASS_PREFIX}* 模板）")

    if not args.write:
        print("\n（未加 --write，仅预演）")
        return

    now = utc_now()
    with db.connect() as conn:
        if args.replace:
            for tpl_id in existing:
                if tpl_id in guarded:
                    continue  # 守卫保留的模板不删（--replace 也不清空其关系）
                conn.execute("DELETE FROM kg_node_classes WHERE template_id = ?", (tpl_id,))
                conn.execute("DELETE FROM kg_relation_templates WHERE template_id = ?", (tpl_id,))
            if guarded:
                ph = ",".join("?" * len(guarded))
                conn.execute(
                    f"DELETE FROM knowledge_templates WHERE template_type = 'graph' AND id NOT IN ({ph})",
                    list(guarded.keys()),
                )
            else:
                conn.execute("DELETE FROM knowledge_templates WHERE template_type = 'graph'")

        for tpl_id, name, payload in built:
            if tpl_id in guarded:
                continue  # 守卫：保留本地现有关系，跳过本次覆盖
            body = json.dumps(payload, ensure_ascii=False)
            if conn.execute("SELECT id FROM knowledge_templates WHERE id = ?", (tpl_id,)).fetchone():
                conn.execute(
                    "UPDATE knowledge_templates SET name = ?, payload_json = ?, updated_at = ? WHERE id = ?",
                    (name, body, now, tpl_id),
                )
                conn.execute("DELETE FROM kg_node_classes WHERE template_id = ?", (tpl_id,))
                conn.execute("DELETE FROM kg_relation_templates WHERE template_id = ?", (tpl_id,))
            else:
                conn.execute(
                    "INSERT INTO knowledge_templates(id, name, template_type, payload_json, created_at, updated_at) "
                    "VALUES (?, ?, 'graph', ?, ?, ?)",
                    (tpl_id, name, body, now, now),
                )
            for nc in payload["node_classes"]:
                conn.execute(
                    "INSERT INTO kg_node_classes(id, template_id, class_code, class_name, payload_json, created_at) "
                    "VALUES (?, ?, ?, ?, ?, ?)",
                    (f"nc_{uuid.uuid4().hex[:12]}", tpl_id, nc["classCode"], nc["className"],
                     json.dumps(nc, ensure_ascii=False), now),
                )
            for rt in payload["relation_templates"]:
                conn.execute(
                    "INSERT INTO kg_relation_templates(id, template_id, source_class_code, target_class_code, "
                    "relation_code, relation_name, payload_json, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (f"rt_{uuid.uuid4().hex[:12]}", tpl_id, rt["sourceClassCode"], rt["targetClassCode"],
                     rt["relationCode"], rt["relationName"], json.dumps(rt, ensure_ascii=False), now),
                )
        total = conn.execute(
            "SELECT COUNT(*) FROM knowledge_templates WHERE template_type = 'graph'"
        ).fetchone()[0]
    print(f"\n✅ 已写入 {len(built)} 个模板；当前图谱模板总数 {total}")


if __name__ == "__main__":
    main()
