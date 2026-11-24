"""从业务库同步图谱模板（以业务库为准，一类一模板）。

数据源：ZYCDSS.NEO4J_NODE_CLASS / NEO4J_NODE_RELATION
        默认取「系统设置 → 数据库配置」里的 sys_configs.oracle_*（当前
        192.168.5.200:1521/hiscdss，zycdss）；可 --host/--port/--sid/--user/
        --password 覆盖。

产出：**与业务库组织方式一致**的模板 —— 每个类一个模板（模板内 = 该类属性 + 该类关系），
      `tpl_biz_<ClassCode>`。业务端的类树 / 类项（neo4j_node_relation type=1 关系、type=2 属性）
      与本项目模板一一对应。

本脚本不做任何业务侧排除：`zycdss.neo4j_node_class` 里 `VALID_FLAG=1` 的类
全部同步为同级模板（含 NODE 根标签）；已置 `VALID_FLAG=-1` 的类（流程 /
诊断入组规则 / 质控任务规则）随业务库状态一起跳过。

属性：与业务库**逐条一致**（不增不减，含拼音码 / 机构归属 / 审核状态 / 排序等字典治理字段），
      只把这些治理字段排到列表末尾并标 `required=False`——抽取填不了它们，放前面会占掉
      提示词里前 15 个「可填属性」，放分母里会把节点质量分摊薄。
类本身的 SORT_NO / REMARK / PID 会映射到 node_classes[0].order / remark /
      parentClassCode+parentClassName，即页面「修改实体模型基本信息」里的「排序」「备注」
      「上级类别」，不会被同步丢掉。

注：抽取时选「疾病」即可 —— 运行时会按关系定义自动补齐关联类（类型闭包），
    效果等同于"疾病 + 症状/检查/检验/药品/手术/治疗/并发症/危险因素…"，无需另建合并模板。
    模板名直接用业务类名，不再追加「 图谱模型」后缀（2026-11 起，页面/抽取下拉
    只显示类名；历史数据由 scripts/trim_graph_template_name_suffix.py 迁移）。

用法：
    python scripts/sync_graph_templates_from_biz_db.py                  # 预演（只打印）
    python scripts/sync_graph_templates_from_biz_db.py --write           # 写入（只增/更新 tpl_biz_*）
    python scripts/sync_graph_templates_from_biz_db.py --write --replace # 先删现有图谱模板再按业务库重建
"""

import argparse
import json
import sys
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import oracledb  # noqa: E402

from app.db.database import get_db, utc_now  # noqa: E402
from app.templating.graph_relation_properties import (  # noqa: E402
    add_default_relation_properties,
    relation_template_key,
)

PER_CLASS_PREFIX = "tpl_biz_"

# 不做业务侧排除：5.200 里 VALID_FLAG=1 的类全部同步（含 NODE 根标签）。
# PROCESS / DIAGNOSIS_RULES / QUALITY_CONTROL_RULES 在业务库已置 VALID_FLAG=-1，
# fetch 只取有效行，天然跳过——这是业务库自己的状态，不是本地口径。
EXCLUDE_CLASSES: set[str] = set()

# 业务库里的字典 / 机构治理属性：保留（属性集合与 5.200 完全一致），但
#   1) 排在属性列表最后，不占抽取提示词前 15 个「可填属性」槽位；
#   2) 标 required=False，不进节点质量分的分母。
GOVERNANCE_ATTRS = {
    "spell", "spellShort", "registerOrgCode", "ownerDictCodes",
    "auditStatus", "sortNo", "validFlag", "status",
}


def fetch(host: str, port: str, sid: str, user: str, password: str):
    conn = oracledb.connect(user=user, password=password, dsn=f"{host}:{port}/{sid}")
    cur = conn.cursor()
    cur.execute(
        "SELECT id, class_code, class_name, sort_no, remark, pid "
        "FROM zycdss.neo4j_node_class WHERE valid_flag = 1"
    )
    classes = {
        str(r[0]): (str(r[1]), str(r[2]), int(r[3] or 0), str(r[4] or "").strip(), str(r[5] or ""))
        for r in cur.fetchall()
    }
    cur.execute(
        "SELECT class_id, type, code, name, node_code, sort_no FROM zycdss.neo4j_node_relation "
        "WHERE valid_flag = 1 ORDER BY class_id, type, sort_no NULLS LAST, code"
    )
    attrs: dict[str, list[tuple[str, str, int]]] = {}
    rels: dict[str, list[tuple[str, str, str]]] = {}
    for cid, typ, code, name, node_code, sort_no in cur.fetchall():
        cid = str(cid)
        if int(typ) == 1:
            rels.setdefault(cid, []).append((str(code), str(name), str(node_code)))
        else:
            attrs.setdefault(cid, []).append((str(code), str(name or code), int(sort_no or 0)))
    conn.close()
    return classes, attrs, rels

# management_group 回填口径与前端 graphTemplateGroups.ts 对齐：
# 同步后模板归属不再漂移（前端推断只作为无该字段时的兜底）。
_SHARED_CLASSES = {"Alias", "CLINICAL_GUIDELINES", "PopulationStratum", "FILL_INDICATORS"}
_TCM_CLASSES = {"TcmPrescription"}


def _management_group(class_code: str) -> str:
    if class_code in _SHARED_CLASSES:
        return "shared"
    if class_code in _TCM_CLASSES:
        return "tcm"
    return "disease"
def build(classes, attrs, rels) -> tuple[list[tuple[str, str, dict]], dict[str, list[str]]]:
    by_code = {code: cid for cid, (code, *_rest) in classes.items()}
    by_id = {cid: (code, name) for cid, (code, name, *_rest) in classes.items()}
    kept = sorted(c for c in by_code if c not in EXCLUDE_CLASSES)
    kept_set = set(kept)
    dropped: dict[str, list[str]] = {}

    built: list[tuple[str, str, dict]] = []
    for code in kept:
        cid = by_code[code]
        _code, class_name, sort_no, remark, pid = classes[cid]
        parent_code, parent_name = by_id.get(pid, ("NODE", "图谱节点标签"))
        # 属性集合与 5.200 完全一致（不增不减），只调顺序：临床属性在前、
        # 字典/治理属性在后，避免后者占掉提示词里前 15 个「可填属性」。
        picked = sorted(attrs.get(cid, []), key=lambda item: item[2] or 0)
        clinical = [item for item in picked if item[0] not in GOVERNANCE_ATTRS]
        governance = [item for item in picked if item[0] in GOVERNANCE_ATTRS]
        properties = []
        for i, (attr_code, attr_name, attr_sort) in enumerate(clinical + governance):
            prop = {
                "id": attr_code, "code": attr_code, "name": attr_name,
                "label": attr_name, "order": attr_sort or (i + 1),
                "field_type": "string", "type": "string", "display": "展示",
            }
            if attr_code in GOVERNANCE_ATTRS:
                prop["required"] = False
            properties.append(prop)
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
            f"{class_name}",
            {
                "node_classes": [{
                    "classCode": code,
                    "className": class_name,
                    "order": sort_no,
                    "remark": remark,
                    "parentClassCode": parent_code,
                    "parentClassName": parent_name,
                    "properties": properties,
                }],
                "relation_templates": relations,
                "management_group": _management_group(code),
            },
        ))
    return built, dropped

def preserve_relation_properties(payload: dict, prior_payload: str | None) -> None:
    """保留本地抽取增强元数据：关系属性（rel_properties）、提示词覆盖（prompt_config）、
    手工归属分组（management_group）与属性必填标记（required），避免重跑同步把本地配置冲掉。"""
    try:
        old = json.loads(prior_payload) if prior_payload else {}
    except (json.JSONDecodeError, TypeError):
        old = {}
    if not isinstance(old, dict):
        old = {}
    prior_fields = {
        relation_template_key(relation): relation["rel_properties"]
        for relation in (old.get("relation_templates") or old.get("relationTemplates") or [])
        if isinstance(relation, dict) and "rel_properties" in relation
    }
    for relation in payload["relation_templates"]:
        key = relation_template_key(relation)
        if key in prior_fields:
            relation["rel_properties"] = prior_fields[key]
        add_default_relation_properties(relation)

    if isinstance(old.get("prompt_config"), dict) and old["prompt_config"]:
        payload["prompt_config"] = old["prompt_config"]
    if isinstance(old.get("management_group"), str) and old["management_group"].strip():
        payload["management_group"] = old["management_group"].strip()

    old_classes = old.get("node_classes") or old.get("nodeClasses") or []
    old_required: dict[str, bool] = {}
    if old_classes and isinstance(old_classes[0], dict):
        for prop in old_classes[0].get("properties") or []:
            if isinstance(prop, dict) and "required" in prop:
                pcode = str(prop.get("code") or prop.get("id") or "").strip()
                if pcode:
                    old_required[pcode] = bool(prop["required"])
    new_classes = payload.get("node_classes") or []
    if old_required and new_classes and isinstance(new_classes[0], dict):
        for prop in new_classes[0].get("properties") or []:
            pcode = str(prop.get("code") or prop.get("id") or "").strip()
            if pcode in old_required:
                prop["required"] = old_required[pcode]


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

def _oracle_defaults() -> dict[str, str]:
    """sys_configs 里的 Oracle 连接（系统设置 → 数据库配置）。"""
    with get_db().connect() as conn:
        rows = conn.execute(
            "SELECT key, value FROM sys_configs WHERE key IN "
            "('oracle_host', 'oracle_port', 'oracle_service', 'oracle_user', 'oracle_password')"
        ).fetchall()
    return {str(r["key"]): str(r["value"] or "") for r in rows}


def main() -> None:
    parser = argparse.ArgumentParser(description="从业务库同步图谱模板（一类一模板）")
    parser.add_argument("--host", default=None, help="默认取 sys_configs.oracle_host")
    parser.add_argument("--port", default=None, help="默认取 sys_configs.oracle_port")
    parser.add_argument("--sid", default=None, help="服务名，默认取 sys_configs.oracle_service")
    parser.add_argument("--user", default=None, help="默认取 sys_configs.oracle_user")
    parser.add_argument("--password", default=None, help="默认取 sys_configs.oracle_password")
    parser.add_argument("--write", action="store_true", help="写入 SQLite（默认只打印）")
    parser.add_argument("--replace", action="store_true",
                        help="先删除现有**全部图谱模板**再按业务库重建（关系清空守卫保护的除外）")
    parser.add_argument("--force-empty-relations", action="store_true",
                        help="业务库确实清空了类出边时，强制覆盖（绕过关系清空守卫）")
    args = parser.parse_args()
    defaults = _oracle_defaults()
    host = args.host or defaults.get("oracle_host") or "192.168.5.200"
    port = args.port or defaults.get("oracle_port") or "1521"
    sid = args.sid or defaults.get("oracle_service") or "hiscdss"
    user = args.user or defaults.get("oracle_user") or "zycdss"
    password = args.password if args.password is not None else defaults.get("oracle_password", "")

    classes, attrs, rels = fetch(host, port, sid, user, password)
    built, dropped = build(classes, attrs, rels)

    print(f"数据源 {host}:{port}/{sid}  业务类 {len(classes)} 个 → 模板 {len(built)} 个")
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
        preserve_relation_properties(payload, existing_payloads.get(tpl_id))
        wiped = None if args.force_empty_relations else relation_wipe_guard(tpl_id, payload, existing_payloads)
        if wiped:
            guarded[tpl_id] = wiped
    if guarded:
        print("\n[警告] 关系清空守卫触发（本地已有关系、业务库本次读到 0 条，跳过覆盖；")
        print("   业务库确认已清空这些类出边后可加 --force-empty-relations 重跑）:")
        for tpl_id, codes in guarded.items():
            print(f"   {tpl_id}: 保留 {codes}")
    if args.replace:
        doomed = [t for t in existing if t not in guarded]
        print(f"\n[--replace] 将删除现有图谱模板 {len(doomed)} 个: {doomed}"
              + (f"（关系守卫保留 {sorted(guarded)}）" if guarded else ""))
    else:
        print(f"\n现有图谱模板 {len(existing)} 个（未加 --replace，只新增/更新 {PER_CLASS_PREFIX}* 模板）")

    if not args.write:
        print("\n（未加 --write，仅预演）")
        return

    now = utc_now()
    with db.connect() as conn:
        if args.replace:
            doomed = [t for t in existing if t not in guarded]
            rebuilt_ids = {tpl_id for tpl_id, _, _ in built}
            removed_permanently = [t for t in doomed if t not in rebuilt_ids]
            for tpl_id in doomed:
                conn.execute("DELETE FROM kg_node_classes WHERE template_id = ?", (tpl_id,))
                conn.execute("DELETE FROM kg_relation_templates WHERE template_id = ?", (tpl_id,))
            if doomed:
                ph = ",".join("?" * len(doomed))
                conn.execute(
                    f"DELETE FROM knowledge_templates WHERE template_type = 'graph' AND id IN ({ph})",
                    doomed,
                )
            if removed_permanently:
                has_groups = conn.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='graph_template_groups'"
                ).fetchone()
                if has_groups:
                    ph_rm = ",".join("?" * len(removed_permanently))
                    conn.execute(
                        f"UPDATE graph_template_groups SET default_template_id = NULL "
                        f"WHERE default_template_id IN ({ph_rm})",
                        removed_permanently,
                    )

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
    print(f"\n[完成] 已写入 {len(built)} 个模板；当前图谱模板总数 {total}")


if __name__ == "__main__":
    main()
