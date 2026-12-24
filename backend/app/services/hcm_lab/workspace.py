"""HCM 预研侧库。应用正式表只读，实验记录不参与业务库同步。"""

import json
import sqlite3
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, HttpUrl

from .catalog import LAYERS, RULES, TOPICS, TARGETS


def now():
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


class LabStore:
    def __init__(self, data_dir):
        self.path = Path(data_dir) / "hcm-lab.sqlite3"

    @contextmanager
    def transaction(self):
        conn = sqlite3.connect(self.path, timeout=10)
        try:
            with conn:
                conn.execute(
                    "CREATE TABLE IF NOT EXISTS lab (id TEXT PRIMARY KEY, kind TEXT, value TEXT)"
                )
                conn.execute("BEGIN IMMEDIATE")
                yield conn
        finally:
            conn.close()


def rows(c, kind):
    return [
        json.loads(r[0])
        for r in c.execute(
            "SELECT value FROM lab WHERE kind=? ORDER BY rowid DESC", (kind,)
        )
    ]


def read(c, kind, key):
    row = c.execute(
        "SELECT value FROM lab WHERE kind=? AND id=?", (kind, key)
    ).fetchone()
    if not row:
        raise ValueError("未找到预研记录，请刷新后重试")
    return json.loads(row[0])


def save(c, kind, data):
    item = dict(data)
    item.setdefault("id", kind + "_" + uuid.uuid4().hex[:12])
    item["modified"] = now()
    c.execute(
        "INSERT INTO lab VALUES (?,?,?) ON CONFLICT(id) DO UPDATE SET value=excluded.value",
        (item["id"], kind, json.dumps(item, ensure_ascii=False)),
    )
    return item


def catalog(c, inherit=True):
    history = rows(c, "mapping_index") if inherit else []
    options = history[0]["options"] if history else {}
    topics = {k: dict(v) for k, v in TOPICS.items()}
    for edit in rows(c, "topic"):
        topics[edit["id"]].update(edit)
    for record in rows(c, "graph_schema"):
        doc = record["definition"]
        topic = topics[doc["topic"]]
        topic["schemaFields"] = record["fields"]
        topic["modified"] = max(record["modified"], topic.get("modified", ""))
    for topic in topics.values():
        topic["entity"] = options.get("targets", TARGETS)[topic["id"]]
        topic["fields"] = list(
            dict.fromkeys(
                [
                    f
                    for layer, fields in LAYERS.items()
                    if list(LAYERS).index(layer) <= list(LAYERS).index(topic["layer"])
                    for f in fields + options.get("layers", {}).get(layer, [])
                ]
                + topic.get("extra", []) + topic.get("schemaFields", [])
            )
        )
    return list(topics.values())


class Form(BaseModel):
    model_config = ConfigDict(
        str_strip_whitespace=True, extra="forbid", allow_inf_nan=False
    )


class TopicEdit(Form):
    question: str = Field(min_length=2, max_length=200)
    terms: list[str] = Field(min_length=1, max_length=15)
    extra: list[str] = Field(default_factory=list, max_length=12)


class Paper(Form):
    title: str = Field(min_length=1, max_length=500)
    year: str = Field(max_length=16)
    url: HttpUrl
    doi: str = Field(default="", max_length=300)
    provider: Literal["Europe PMC", "Crossref", "手工登记"]
    query: str = Field(default="", max_length=150)


class Statement(Form):
    paper: str = ""
    chunk: str
    quote: str = Field(min_length=6, max_length=600)
    claim: str = Field(min_length=2, max_length=400)
    population: str = Field(min_length=1, max_length=80)
    scenario: str = Field(min_length=1, max_length=120)
    grade: str = Field(default="", max_length=40)
    attributes: dict[str, str] = Field(default_factory=dict, max_length=30)


class Review(Form):
    verdict: Literal["一致", "互补", "差异待裁决", "不采纳", "采纳", "被替代"]
    note: str = Field(min_length=2, max_length=400)
    reviewer: str = Field(min_length=1, max_length=60)


def add_statement(c, db, topic, data):
    if data.paper and read(c, "paper", data.paper)["topic"] != topic:
        raise ValueError("题录与知识问题不符")
    with db.connect() as src:
        r = src.execute(
            """SELECT c.content,c.doc_id,c.page_no,c.section_title,d.title
          FROM chunks c JOIN documents d ON d.id=c.doc_id WHERE c.id=?""",
            (data.chunk,),
        ).fetchone()
    if not r or data.quote not in r["content"]:
        raise ValueError("引文须是该文档切片的连续原文，请重新选择")
    tpl = next(t for t in catalog(c) if t["id"] == topic)
    if any(k not in tpl["fields"] or len(v) > 300 for k, v in data.attributes.items()):
        raise ValueError("属性不在模板内或超过 300 字")
    obj = dict(
        **data.model_dump(),
        topic=topic,
        doc_id=r["doc_id"],
        title=r["title"],
        page=r["page_no"],
        section=r["section_title"],
        entity=tpl["entity"],
        question=tpl["question"],
        templateVersion=tpl.get("modified", "v1"),
    )
    if any(all(s.get(k) == v for k, v in obj.items()) for s in rows(c, "statement")):
        raise ValueError("已存在相同陈述")
    return save(c, "statement", dict(**obj, verdict="待审", history=[]))


def assessed(c):
    """模板修订须重新确认，缺失原文的记录不能自动成为新版本的证据。"""
    versions = {t["id"]: t.get("modified", "v1") for t in catalog(c)}
    items = rows(c, "statement")
    for item in items:
        item["stale"] = item["templateVersion"] != versions[item["topic"]]
    return items


def group_key(s):
    return (
        s["topic"],
        s["population"].strip().casefold(),
        s["scenario"].strip().casefold(),
    )


def conflicts(statements):
    groups = {}
    for s in statements:
        if not s.get("stale") and s["verdict"] not in ("不采纳", "被替代"):
            groups.setdefault(group_key(s), []).append(s)
    return {
        g
        for g, items in groups.items()
        if any(x["verdict"] == "差异待裁决" for x in items)
        or (
            len({x["claim"] for x in items}) > 1
            and any(x["verdict"] == "待审" for x in items)
        )
    }


def outcome(statements):
    blocked = conflicts(statements)
    return [
        s
        for s in statements
        if not s.get("stale")
        and s["verdict"] in ("采纳", "一致", "互补")
        and group_key(s) not in blocked
    ]


class Predicate(Form):
    field: str = Field(min_length=1, max_length=60)
    op: Literal["=", ">=", ">", "<=", "<"]
    value: str = Field(min_length=1, max_length=80)
    unit: str = Field(default="", max_length=30)


class Draft(Form):
    category: str
    statement: str
    mode: Literal["all", "any"]
    conditions: list[Predicate] = Field(min_length=1, max_length=8)
    action: str = Field(min_length=2, max_length=300)


def build_draft(c, data):
    if data.category not in {r[0] for r in RULES}:
        raise ValueError("未知规则模板")
    src = next((s for s in outcome(assessed(c)) if s["id"] == data.statement), None)
    if not src:
        raise ValueError("须先解决差异并采纳依据")
    if len({x.field for x in data.conditions}) != len(
        {(x.field, x.unit) for x in data.conditions}
    ):
        raise ValueError("同一指标的单位必须一致")
    for cond in data.conditions:
        if cond.op != "=" and number(cond.value) is None:
            raise ValueError("比较条件需要有限数值")
    return save(
        c,
        "draft",
        dict(
            **data.model_dump(),
            population=src["population"],
            scenario=src["scenario"],
            evidenceVersion=src["modified"],
            topic=src["topic"],
        ),
    )


def number(v):
    import math

    try:
        n = float(v)
        return n if math.isfinite(n) else None
    except (ValueError, TypeError):
        return None


def simulate(draft, population, scenario, inputs):
    if population != draft["population"] or scenario != draft["scenario"]:
        return {"result": "不适用", "details": []}
    details = []
    for cond in draft["conditions"]:
        item = inputs.get(cond["field"], {})
        val = str(item.get("value", "")).strip()
        if not val or item.get("unit", "") != cond["unit"]:
            details.append("缺失或单位不符")
            continue
        a, b = number(val), number(cond["value"])
        if cond["op"] == "=":
            hit = val == cond["value"]
        elif a is None or b is None:
            details.append("数值无效")
            continue
        else:
            hit = {">": a > b, "<": a < b, ">=": a >= b, "<=": a <= b}[cond["op"]]
        details.append("满足" if hit else "不满足")
    if any(d not in ("满足", "不满足") for d in details):
        result = "资料不足"
    else:
        combine = all if draft["mode"] == "all" else any
        result = "命中" if combine(d == "满足" for d in details) else "未命中"
    return dict(result=result, details=details)
