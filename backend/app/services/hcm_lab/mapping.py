"""HCM 模板投影。只读取业务目录，所有版本与模拟回执存放在预研侧库。"""

import json
from pathlib import Path
from collections import Counter

from .workspace import Form, catalog, rows, save, now, simulate, read, assessed, outcome
from .catalog import LAYERS, RULES, TARGETS
from .release import digest, validate_receipt
from .graph_schema import documents, layer_for
from .profiles import attributes, templates, validate_template, role
from .coding import Lexicon, LEAF_TERMS

# 仅在语义匹配时生成正式关系形状，缺少模型时保留独立命名空间。
SPECIAL = {
    "遗传咨询": "Treatment",
    "经胸超声心动图": "Check",
    "心脏磁共振": "Check",
    "二尖瓣前叶 SAM 征": "Imageology",
    "心尖部肥厚": "Imageology",
    "运动负荷试验终止条件": "ExamBasis",
    "心肌肌球蛋白抑制剂监测": "EXAM_PLAN",
    "射血分数保留的心衰": "Complication",
    "儿童多学科评估": "Treatment",
    "孕产期联合管理": "Treatment",
    "术后残余梗阻": "EXAM_PLAN",
}
REL = {
    "Symptom": "HAS_SYMPTOM",
    "Drug": "HAS_DRUG",
    "Check": "RECOMMEND_CHECK",
    "Operation": "RECOMMEND_OPERATION",
    "Treatment": "RECOMMEND_TREATMENT",
    "Disease": "DISEASE_HAS_DIFFERENTIAL",
}
PROPS = {
    "ExamBasis": {"evidence_text": "quote", "source_name": "title"},
    "EXAM_PLAN": {"examPlanDesc": "claim"},
    "Imageology": {"description": "claim"},
}
EXT = sorted({x for x in TARGETS.values() if x.startswith("ext.")})


class MappingEdit(Form):
    version: str
    layers: dict[str, list[str]]
    targets: dict[str, str]
    categories: dict[str, str]
    simulate_release: bool = False


def directory(db, c):
    extra = {}
    models, relations, bindings = {}, {}, {}
    with db.connect() as conn:
        for r in documents(c, conn):
            d = r["payload"]
            for n in d["node_classes"]:
                code = n["classCode"]
                model = dict(
                    id=r["id"],
                    name=n["className"],
                    fields=[p.get("code") for p in n["properties"] if p.get("code")],
                    required=[
                        p.get("code") for p in n["properties"] if p.get("required")
                    ],
                    version=digest(n),
                )
                if r["research"]:
                    edge = d["relation_templates"][0]
                    model.pop("version")
                    model.update(
                        topic=r["topic"],
                        statementFields=[
                            x["code"] for x in edge["rel_properties"]
                            if x["code"] not in ("人群", "临床场景", "出处")
                        ],
                        relation=edge["relationCode"],
                        research=True,
                    )
                    model["version"] = digest(model)
                    extra[code] = model
                else:
                    models[code] = model
            for e in d.get("relation_templates", []):
                if e.get("sourceClassCode") == "Disease":
                    relations[e["relationCode"]] = e
        for r in conn.execute(
            "SELECT class_code,dict_code FROM dict_bindings WHERE enabled=1 AND dict_code<>'' ORDER BY dict_code"
        ):
            bindings.setdefault(r["class_code"], []).append(r["dict_code"])
        categories = {
            r["category"]: dict(r)
            for r in conn.execute("SELECT * FROM rule_category_configs")
        }
    return dict(
        profiles=templates(),
        extensionModels=extra,
        models=models,
        relations=relations,
        bindings=bindings,
        categories=categories,
    )


def defaults():
    return dict(
        layers={k: [] for k in LAYERS},
        targets=TARGETS,
        categories={x[0]: x[0] for x in RULES},
    )


def settings_for(edit, reg):
    opts = edit.model_dump(exclude={"version", "simulate_release"})
    if any(set(opts[k]) != set(v) for k, v in defaults().items()):
        raise ValueError("层级、主题或规则配置不完整")
    for values in edit.layers.values():
        if len(values) > 12 or any(not x.strip() or len(x) > 40 for x in values):
            raise ValueError("每层最多 12 个扩展字段，每个 1 至 40 字")
    if set(edit.targets.values()) - set(reg["models"]) - set(EXT):
        raise ValueError("目标模型不存在")
    for topic, code in edit.targets.items():
        if code in reg["extensionModels"]:
            origin = reg["extensionModels"][code]["topic"]
            if list(LAYERS).index(layer_for(origin)) > list(LAYERS).index(layer_for(topic)):
                raise ValueError("上层不能使用下层专属实体类型")
    if (
        set(edit.categories.values())
        - set(reg["categories"])
        - set(defaults()["categories"])
    ):
        raise ValueError("未知规则类别")
    return opts


def descriptors(c, reg, opts):
    specs = {}
    for t in catalog(c, inherit=False):
        k = t["id"]
        fields = list(
            dict.fromkeys(
                [
                    f
                    for layer, base in LAYERS.items()
                    if list(LAYERS).index(layer) <= list(LAYERS).index(t["layer"])
                    for f in base + opts["layers"][layer]
                ]
                + t.get("extra", []) + t.get("schemaFields", [])
            )
        )
        specs[k] = dict(**{**t, "fields": fields}, target=opts["targets"][k])
    return specs


def read_source(folder):
    path = Path(folder) / "hcm-research.json"
    if not path.is_file():
        raise ValueError("请将 HCM 预研快照保存至数据目录 hcm-research.json")
    x = json.loads(path.read_text())
    b = x["batch"]
    if (
        b["mode"] != "research"
        or b["environment"] != "LOCAL_SIMULATION"
        or digest({k: b[k] for k in ("codes", "mode", "items")}) != b["version"]
    ):
        raise ValueError("预研批次版本不匹配")
    frozen = {i["id"]: i for i in b["items"]}
    if any(digest(i["data"]) != i["version"] for i in b["items"]):
        raise ValueError("原批次条目损坏")
    for s in x["statements"]:
        if s["included"] != (s["id"] in frozen):
            raise ValueError("陈述与原批次范围不符")
        if s["included"] and any(
            s.get(k) != v for k, v in frozen[s["id"]]["data"].items() if k != "stale"
        ):
            raise ValueError("陈述内容变化")
    if any(r != frozen.get(r["id"], {}).get("data") for r in x["rules"]):
        raise ValueError("规则与原批次不符")
    return x


def convert(c, db, src, opts, reg):
    specs = descriptors(c, reg, opts)
    models, relations = {**reg["models"], **reg["extensionModels"]}, reg["relations"]
    facts, converted = {}, {}
    live = {x["id"]: x["modified"] for x in outcome(assessed(c))}
    predicates = {r["statement"]: r["conditions"] for r in src["rules"]}
    nodes, edges = {}, {}

    def add(key, code, name, attributes, ref, rel=None):
        model = models.get(code, {})
        props = {"name": name, **attributes}
        issues = []
        coding = lexicon.resolve(code, name)
        match = coding["match"]
        if match and "code" in model.get("fields", []):
            props["code"] = match["code"]
        if not model:
            issues.append("未找到模型")
        else:
            for f in sorted(set(props) - set(model["fields"])):
                issues.append("未定义属性 " + f)
            for f in model["required"]:
                if not props.get(f):
                    issues.append("缺少必填属性 " + str(f))
        if rel and (
            not relations.get(rel) or relations[rel]["targetClassCode"] != code
        ):
            issues.append("关系待扩展")
        bindings = [d for cat, d in lexicon.domains[code]]
        candidates = [x["code"] for x in coding["candidates"]]
        if bindings and not match:
            issues.append(coding["status"])
        node = nodes.setdefault(
            key,
            dict(
                id=key,
                label=name,
                coding=coding,
                kind=code,
                template=model.get("id"),
                properties=props,
                bindings=bindings,
                candidates=candidates,
                issues=issues,
                research=True,
            ),
        )
        if rel:
            edges[ref + "-" + rel] = dict(
                source="HCM", target=key, relation=rel, evidence=ref, research=True
            )
        return node

    with db.connect() as conn:
        lexicon = Lexicon(
            conn,
            {"肥厚型心肌病"} | {x["attributes"]["标准概念"] for x in src["statements"]},
        )
        root = add("HCM", "Disease", "肥厚型心肌病", {}, None)
        for s in src["statements"]:
            sid = s["id"]
            topic = s["topic"]
            spec = specs[topic]
            name = s["attributes"]["标准概念"]
            code = spec["target"]
            if code == TARGETS[topic]:
                code = SPECIAL.get(name, code)
            base = topic == "definition" and code == "Disease"
            choices = [
                k for k, r in relations.items() if r.get("targetClassCode") == code
            ]
            rel = REL.get(code) or (choices[0] if len(choices) == 1 else "ext." + topic)
            if base:
                rel = None
            props = {k: s[v] for k, v in PROPS.get(code, {}).items()}
            ext = reg["extensionModels"].get(code)
            if ext:
                props["topic"] = topic
                props.update({k:s["attributes"][k] for k in ext["fields"]
                              if k not in ("name","topic","code") and s["attributes"].get(k)})
            key = "HCM" if base else "kg_" + digest([code, name, props])[:16]
            node = root if base else add(key, code, name, props, sid, rel)
            doc = add(
                s["doc_id"],
                "CLINICAL_GUIDELINES",
                s["title"],
                {},
                sid,
                "DISEASE_HAS_CLINICAL_GUIDELINES",
            )
            original = conn.execute(
                "SELECT content FROM chunks WHERE id=? AND doc_id=?",
                (s["chunk"], s["doc_id"]),
            ).fetchone()
            issues = list(dict.fromkeys(node["issues"] + doc["issues"]))
            detail = {}
            if ext:
                detail = {
                    k: v
                    for k, v in {**s["attributes"], **attributes(s)}.items()
                    if k in ext["statementFields"]
                }
                if not any(detail.values()) or ext["topic"] != topic:
                    issues.append("缺少必填扩展属性")
                edges[sid + "-" + rel]["properties"] = {
                    **detail,
                    "人群": s["population"],
                    "临床场景": s["scenario"],
                    "出处": s["chunk"],
                }
            if not original or s["quote"] not in original[0]:
                issues.append("原文失效")
            if spec.get("modified", "v1") != s["templateVersion"]:
                issues.append("主题已修订")
            if s["included"] and live.get(sid) != s["modified"]:
                issues.append("审核依据变化")
            if not s["included"]:
                issues.append("原批次未纳入")
            if spec["target"] != TARGETS[topic]:
                issues.append("映射变更待审")
            values = {
                **s["attributes"],
                "人群": s["population"],
                "临床场景": s["scenario"],
                "推荐等级": s["grade"],
                "表型": name if topic == "phenotype" else "",
                "检查方法": name if code == "Check" else "",
                "单位": "、".join(
                    dict.fromkeys(
                        v["unit"] for v in predicates.get(sid, []) if v["unit"]
                    )
                ),
                "适用条件": " 且 ".join(
                    v["field"] + v["op"] + v["value"] + v["unit"]
                    for v in predicates.get(sid, [])
                ),
                "测量状态": "、".join(x for x in ["静息", "激发后"] if x in s["claim"]),
            }
            facts[sid] = dict(
                topic=topic,
                node=key,
                model=code,
                relation=rel or "根节点",
                properties=node["properties"],
                extension=detail,
                coding=node["coding"],
                codedName=node["label"],
                name=name,
                scenario=s["scenario"],
                bindings=node["bindings"],
                candidates=node["candidates"],
                fields={f: values.get(f, "") for f in spec["fields"]},
                document=s["doc_id"],
                chunk=s["chunk"],
                issues=issues,
                eligible=s["included"]
                and not any(
                    i
                    in (
                        "原文失效",
                        "主题已修订",
                        "未找到模型",
                        "映射变更待审",
                        "审核依据变化",
                    )
                    or i == "关系待扩展"
                    or i.startswith(("未定义", "缺少必填"))
                    for i in issues
                ),
                version=digest(
                    [
                        spec,
                        models.get(code),
                        relations.get(rel),
                        issues,
                        node,
                        doc,
                        root,
                    ]
                ),
                research=True,
            )
    for r in src["rules"]:
        f = facts[r["statement"]]
        category = opts["categories"][r["category"]]
        cfg = reg["categories"].get(category)
        profile = reg["profiles"].get(category)
        errors = validate_template(profile, r)
        problems = [] if cfg else ["仅预研模板，正式引擎待接入"]
        if not cfg and not profile:
            errors.append("缺少规则模板")
        problems.extend(errors)
        if category != r["category"]:
            problems.append("类别变化待复核")
        leaves = []
        for cond in r["conditions"]:
            kind = "exam" if cond["unit"] in ("mm", "mmHg") else "context"
            target = LEAF_TERMS.get(cond["field"])
            linked = lexicon.resolve(*target)["match"] if target else None
            if target:
                kind = {
                    "ExamBasis": "exam",
                    "Symptom": "symptom",
                    "Complication": "disease",
                }[target[0]]
            leaves.append(
                dict(
                    item_kind=kind,
                    lab_name=cond["field"],
                    lab_code=linked["code"] if linked else None,
                    coding=linked,
                    role=role(cond),
                    judgment=dict(cond),
                    source_statement=r["statement"],
                )
            )
        if cfg:
            limits = json.loads(cfg["constraints_json"])
            kinds = json.loads(cfg["enabled_item_kinds_json"])
            if (
                not limits.get("min_leaves", 1)
                <= len(leaves)
                <= limits.get("max_leaves", 8)
            ):
                problems.append("条件数量超限")
            if any(l["item_kind"] not in kinds for l in leaves):
                problems.append("条件类型待扩展")
            if limits.get("require_objective_leaf") and not any(
                l["item_kind"] == "exam" for l in leaves
            ):
                problems.append("缺少客观指标")
        if any(not v["lab_code"] for v in leaves):
            problems.append("部分条件无指标码")
        problems.append("标准 ID 待绑定")
        condition = dict(
            logic_mode="k_of_n",
            min_hit=len(leaves) if r["mode"] == "all" else 1,
            leaves=leaves,
        )
        replay = dict(
            **{k: r[k] for k in ("population", "scenario")},
            mode="all" if condition["min_hit"] == len(leaves) else "any",
            conditions=[l["judgment"] for l in leaves],
        )
        cases = src["tests"][r["id"]]
        passed = sum(
            simulate(replay, x["population"], x["scenario"], x["inputs"])["result"]
            == x["expected"]
            for x in cases
        )
        converted[r["id"]] = dict(
            rule_category=category,
            profile=profile,
            sourceCategory=r["category"],
            templateErrors=errors,
            condition_json=condition,
            population_scope=r["population"],
            scenario=r["scenario"],
            action=r["action"],
            statement=r["statement"],
            node=f["node"],
            issues=problems,
            passed=passed,
            total=len(cases),
            research=True,
            eligible=bool(cases)
            and passed == len(cases)
            and not errors
            and f["eligible"]
            and category == r["category"],
            version=digest(
                [f["version"], category, cfg, profile, r, condition, passed]
            ),
        )
    return dict(
        specs=specs,
        graph=dict(nodes=list(nodes.values()), edges=list(edges.values())),
        facts=facts,
        rules=converted,
    )


def rehearsal(report, src, version):
    nodes = {n["id"]: n for n in report["graph"]["nodes"]}
    statements = {s["id"]: s for s in src["statements"]}
    items = []
    for group in ("facts", "rules"):
        for k, item in report[group].items():
            if not item["eligible"]:
                continue
            payload = dict(item)
            if group == "facts":
                payload.update(
                    nodeData=nodes[item["node"]],
                    root=nodes["HCM"],
                    source=nodes[item["document"]],
                    evidence=statements[k],
                    relations=[
                        e for e in report["graph"]["edges"] if e["evidence"] == k
                    ],
                )
            items.append(dict(id=k, kind=group, version=digest(payload), data=payload))
    if not items:
        raise ValueError("无可演练内容")
    batch = dict(
        id="map_" + version[:14],
        version=version,
        codes=["HCM"],
        mode="mapping",
        environment="LOCAL_SIMULATION",
        status="已冻结",
        items=items,
        receipts={},
        events=[],
        counts=dict(Counter(i["kind"] for i in items)),
    )
    # 模拟接收端序列化后重新计算每个条目版本。
    received = json.loads(json.dumps(items))
    ack = dict(
        batch=batch["id"],
        codes=["HCM"],
        version=version,
        items={i["id"]: digest(i["data"]) for i in received},
    )
    if not validate_receipt(batch, ack):
        raise ValueError("模拟回执校验失败")
    batch.update(receipts=ack["items"], status="模拟已验证")
    batch["events"] = [
        dict(status=status, time=now(), action=action, scenario="normal", detail=detail)
        for status, action, detail in [
            ("已冻结", "freeze", "独立预研批次"),
            ("已装载", "load", "本地序列化接收"),
            ("模拟已验证", "verify", "逐项版本核对通过，未连接正式 CDSS"),
        ]
    ]
    return batch


def run_mapping(c, db, folder, edit=None, commit=False):
    src = read_source(folder)
    reg = directory(db, c)
    history = rows(c, "mapping_index")
    old = read(c, "mapping", history[0]["run"]) if history else None
    opts = old["options"] if old else defaults()

    result = convert(c, db, src, opts, reg)

    def token(o, projection):
        return digest([reg, o, src, projection, "hcm-map-v2"])

    current = token(opts, result)
    if edit and edit.version != current:
        raise ValueError("模板或快照已变化，请刷新")
    if edit:
        opts = settings_for(edit, reg)
        result = convert(c, db, src, opts, reg)
    version = token(opts, result)
    result.update(
        version=version,
        options=opts,
        research=True,
        environment="LOCAL_SIMULATION",
        source=src["batch"]["id"],
        registry=reg,
        layers=LAYERS,
        extensions=EXT,
        ruleTemplates=RULES,
        sourceDigest=digest(src),
        sourceGraph=src["graph"],
    )
    affected = {}
    for group in ("facts", "rules"):
        prev = old[group] if old else {}
        affected[group] = [
            k
            for k in sorted(set(prev) | set(result[group]))
            if result[group].get(k) != prev.get(k)
        ]
    result["impact"] = affected
    if commit and (not old or old["version"] != version):
        if edit and not edit.simulate_release:
            raise ValueError("请确认仅本地模拟")
        result["batch"] = rehearsal(result, src, version)
        run = save(c, "mapping", result)
        save(
            c,
            "mapping_index",
            dict(
                run=run["id"],
                version=version,
                options=opts,
                impact=affected,
                batch=run["batch"]["id"],
            ),
        )
        history = rows(c, "mapping_index")
        old = run
    result["history"] = history
    result["saved"] = bool(old and old["version"] == version)
    if result["saved"]:
        result["batch"] = old["batch"]
    return result


def mapped_snapshot(c, db, folder):
    source = read_source(folder)
    history = rows(c, "mapping_index")
    if not history:
        return source
    report = read(c, "mapping", history[0]["run"])
    if report["sourceDigest"] != digest(source):
        raise ValueError("源快照已变化，须重新转换")
    reg = directory(db, c)
    projection = convert(c, db, source, report["options"], reg)
    source["mapping"] = dict(
        version=report["version"],
        facts=report["facts"],
        rules=report["rules"],
        graph=report["graph"],
        batch=report["batch"],
        stale=report["version"]
        != digest(
            [
                reg,
                report["options"],
                source,
                projection,
                "hcm-map-v2",
            ]
        ),
    )
    return source
