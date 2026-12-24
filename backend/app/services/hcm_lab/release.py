"""隔离批次。只读取正式图谱与规则的候选范围，不调用任何同步或撤销写接口。"""

import hashlib
import json
from collections import Counter
from typing import Literal

from pydantic import Field

from .catalog import CODES
from .workspace import Form, assessed, now, outcome, read, rows, save


class Scope(Form):
    codes: list[str] = Field(min_length=1, max_length=2)
    mode: Literal["graph", "rules", "all", "research"]


class Freeze(Scope):
    version: str


class Event(Form):
    action: Literal["load", "retry", "verify", "activate", "rollback"]
    scenario: Literal["normal", "locked", "echo", "stale", "partial"] = "normal"


def digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def research_plan(c):
    statements = outcome(assessed(c))
    versions = {s["id"]: s["modified"] for s in statements}
    items = []
    for s in statements:
        items.append(
            dict(
                kind="statement",
                id=s["id"],
                name=s["claim"],
                origin="预研",
                version=digest(s),
                data=s,
                path=["HCM", s["entity"], s["id"], s["doc_id"]],
            )
        )
    for rule in rows(c, "draft"):
        if versions.get(rule["statement"]) == rule["evidenceVersion"] and rule.get("trials"):
            items.append(
                dict(
                    kind="draft",
                    id=rule["id"],
                    name=rule["action"],
                    origin="预研",
                    version=digest(rule),
                    data=rule,
                    path=[rule["id"], rule["statement"]],
                )
            )
    payload = dict(codes=["HCM"], mode="research", items=items)
    return dict(
        **payload,
        version=digest(payload),
        counts=dict(Counter(i["kind"] for i in items)),
        direct={},
        excluded=[],
        blockers=[] if items else ["请先采纳原文陈述"],
        warnings=["仅含当前版本采纳的陈述与已有试算记录的草案。试算次数不代表临床有效性。"],
    )


def preview(service, scope):
    codes = sorted(set(scope.codes))
    if not set(codes).issubset(CODES):
        raise ValueError("当前只支持 HCM 试点编码")
    pre = service.precheck(codes, include_dry_run=False)
    sync = service.sync_service
    ids = pre["scope_ids"]
    roots = ids["disease_node_ids"]
    blockers = [
        b["message"]
        for b in pre["blockers"]
        if scope.mode != "graph" or b.get("entity_type") not in ("generated_rule", "basis_standard")
    ]
    items = []
    counts = pre["counts"]
    missing = []

    def add(kind, row, label, op):
        items.append(dict(kind=kind, id=row["id"], name=label, version=digest(row), origin=op))

    if len(roots) < len(codes):
        blockers.append("所选病种缺少生效根节点，请分别核对编码")
    if roots and scope.mode != "rules":
        nodes, edges = sync._load_graph_data(roots, None, include_pending=False)
        direct_nodes, direct_edges = set(ids["node_ids"]), set(ids["rel_ids"])
        for n in nodes:
            add(
                "kg_node",
                n,
                n["name"],
                "引用" if n.get("_shallow_ref") else "直接" if n["id"] in direct_nodes else "下游",
            )
        for r in edges:
            add(
                "kg_relationship",
                r,
                f"{r['start_node_name']} → {r['relation_name']} → {r['end_node_name']}",
                "直接" if r["id"] in direct_edges else "下游",
            )
        missing = sorted(
            (direct_nodes - {x["id"] for x in nodes}) | (direct_edges - {x["id"] for x in edges})
        )
    if scope.mode != "graph":
        standards = (
            sync._load_active_standards(standard_ids=ids["standard_ids"]) if ids["standard_ids"] else []
        )
        rules = sync._load_active_rules(rule_ids=ids["rule_ids"]) if ids["rule_ids"] else []
        standard_ids = {s["id"] for s in standards}
        if len(standards) != len(ids["standard_ids"]) or len(rules) != len(ids["rule_ids"]):
            blockers.append("规则或标准存在被筛除项，请复核依赖及证据")
        for s in standards:
            add("kg_standard", s, s["item_name"], "标准")
        for r in rules:
            if any(
                x.get("standard_id") and x["standard_id"] not in standard_ids
                for x in r["condition"].get("leaves", [])
            ):
                blockers.append("缺少关联标准 " + r["id"])
            add(
                "kg_rule",
                r,
                r["disease_name"] + " · " + (r.get("target_disease_name") or r.get("rule_category", "")),
                "规则",
            )
        if scope.mode == "rules" and not rules and not standards:
            blockers.append("该编码没有可演练的规则或标准")
    items.sort(key=lambda i: (i["kind"], i["id"]))
    if not items:
        blockers.append("清单为空")
    result = dict(codes=codes, mode=scope.mode, items=items)
    return dict(
        **result,
        version=digest(result),
        counts=dict(Counter(i["kind"] for i in items)),
        direct=counts,
        excluded=missing,
        blockers=blockers,
        warnings=[w["message"] for w in pre["warnings"]],
    )


def summary(batch):
    return {k: v for k, v in batch.items() if k not in ("items", "receipts")}


def freeze(c, data, plan):
    if data.version != plan["version"] or plan["blockers"]:
        raise ValueError("清单已变化或存在阻断，请重新预检")
    for old in rows(c, "release"):
        if old["version"] == plan["version"] and old["status"] not in ("已撤回", "已启用"):
            return old
    return save(
        c,
        "release",
        dict(
            **plan, status="已冻结", events=[], receipts={}, created=now(), environment="LOCAL_SIMULATION"
        ),
    )


def validate_receipt(batch, receipt):
    return (
        receipt.get("batch") == batch["id"]
        and receipt.get("version") == batch["version"]
        and set(receipt.get("codes", [])) == set(batch["codes"])
        and receipt.get("items") == {x["id"]: x["version"] for x in batch["items"]}
        and bool(receipt.get("items"))
    )


def transition(c, key, event):
    b = read(c, "release", key)
    status, action, scene = b["status"], event.action, event.scenario
    if action != "rollback" and b["mode"] == "research" and b["version"] != research_plan(c)["version"]:
        raise ValueError("预研依据或试算记录已变化，请重新预检")
    if scene != "normal" and not (
        scene == "locked"
        and action in ("load", "retry")
        or action == "verify"
        and scene in ("echo", "stale", "partial")
    ):
        raise ValueError("故障场景与动作不匹配")
    allowed = {
        "load": ("已冻结",),
        "retry": ("部分失败",),
        "verify": ("已装载", "验证失败", "已验证"),
        "activate": ("已验证",),
        "rollback": ("已装载", "部分失败", "已验证", "验证失败", "已启用", "已冻结"),
    }
    if status not in allowed[action]:
        raise ValueError("批次状态已变化，请刷新")
    detail = ""
    if action in ("load", "retry"):
        pending = [x for x in b["items"] if b["receipts"].get(x["id"]) != "已装载"]
        for x in pending:
            b["receipts"][x["id"]] = "已装载"
        if scene == "locked":
            locked = next((x for x in pending if x["kind"] in ("kg_rule", "draft")), pending[0])
            b["receipts"][locked["id"]] = "业务接管"
        b["status"] = "部分失败" if "业务接管" in b["receipts"].values() else "已装载"
        detail = f"本次处理 {len(pending)} 项"
    elif action == "verify":
        ack = dict(
            batch=b["id"],
            codes=b["codes"],
            version=b["version"],
            items={x["id"]: x["version"] for x in b["items"] if b["receipts"].get(x["id"]) == "已装载"},
        )
        if scene == "echo":
            ack = {"echo": b["codes"], "hits": []}
        if scene == "stale":
            ack["version"] = "old"
        if scene == "partial":
            ack["items"].popitem()
        b["status"] = "已验证" if validate_receipt(b, ack) else "验证失败"
        detail = "仅核对模拟版本、编码及逐项回执，不代表临床试算通过"
    elif action == "activate":
        for other in rows(c, "release"):
            if other["status"] == "已启用" and set(other["codes"]) & set(b["codes"]):
                if other["mode"] == b["mode"] and other["codes"] == b["codes"]:
                    other["status"] = "已替代"
                    save(c, "release", other)
                    b["previous"] = other["id"]
                elif "all" in (other["mode"], b["mode"]) or other["mode"] == b["mode"]:
                    raise ValueError("请先撤回范围重叠的已启用演练批次")
        b["status"] = "已启用"
    else:
        for x in b["items"]:
            if b["receipts"].get(x["id"]) == "已装载":
                b["receipts"][x["id"]] = "已撤回"
        if b.get("previous"):
            old = read(c, "release", b["previous"])
            old["status"] = "已启用"
            save(c, "release", old)
            detail = "恢复演练批次 " + old["id"]
        b["status"] = "已撤回"
    b["events"].append(dict(time=now(), action=action, scenario=scene, status=b["status"], detail=detail))
    return save(c, "release", b)
