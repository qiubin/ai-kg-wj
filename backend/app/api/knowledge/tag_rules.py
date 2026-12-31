"""H5 tag rules. Persist dictionary snapshots, never patient facts or query parameters."""

import hashlib
import json
import os
import time
import tempfile
from pathlib import Path
from typing import Literal

import httpx
from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel, Field

from .clinical_lab import ConditionTree, Draft, compile_tree, events, journal, record

router = APIRouter(prefix="/tag-rules", tags=["接口规则"])
BASE = "http://192.168.5.143:7091/open/zyrjgfyxgs/sdms/specialistBusiness/"
CACHE = {}


def post(endpoint, body):
    assert endpoint in (
        "getTagClassDictTree",
        "getTagList",
        "getTagDetail",
        "getPatientTagResultInfo",
    )
    key = os.getenv("SDMS_API_KEY", "").strip()
    if not key and os.getenv("SDMS_API_KEY_FILE"):
        try:
            key = Path(os.environ["SDMS_API_KEY_FILE"]).read_text().strip()
        except OSError:
            pass
    if not key:
        raise HTTPException(503, "请在服务端配置 SDMS_API_KEY 或 SDMS_API_KEY_FILE")
    try:
        resp = httpx.post(
            BASE + endpoint,
            json=body,
            headers={"Authorization": "ApiKey " + key, "x-zoe-inst-code": "H5"},
            timeout=10,
            trust_env=False,
            follow_redirects=False,
        )
        resp.raise_for_status()
        envelope = resp.json()
    except (httpx.HTTPError, ValueError):
        raise HTTPException(
            502, endpoint + " 请求失败，请核对内网连接、鉴权和参数"
        ) from None
    if (
        not isinstance(envelope, dict)
        or envelope.get("code") != "00000"
        or not isinstance(envelope.get("data"), dict)
    ):
        raise HTTPException(502, endpoint + " 未返回成功结果，请核对请求参数")
    return envelope["data"]


def pages(endpoint, params, page_size=100):
    rows = []
    for i in range(1, 51):
        data = post(
            endpoint, {**params, "page": {"pageNumber": i, "pageSize": page_size}}
        )
        batch = data.get("records", [] if str(data.get("totalRow")) == "0" else None)
        if not isinstance(batch, list) or any(not isinstance(r, dict) for r in batch):
            raise HTTPException(502, "上游记录结构异常")
        rows.extend(batch)
        if i >= int(data.get("totalPage", 1)):
            if len(rows) != int(data.get("totalRow", len(rows))):
                break
            return rows
    raise HTTPException(502, "分页结果不完整，已停止判定")


def cached(key, fn):
    now = time.monotonic()
    entry = CACHE.get(key)
    if entry and now - entry[0] < (30 if entry[1].get("offline") else 300):
        return entry[1]
    directory = os.getenv("SDMS_DICT_DIR")
    file = None
    if directory and (key == "catalog" or key.removeprefix("detail:").isdigit()):
        file = Path(directory) / (key.replace(":", "-") + ".json")
    try:
        fresh = fn()
    except HTTPException as exc:
        if exc.status_code != 502 or not file or not file.is_file():
            raise
        try:
            fresh = json.loads(file.read_text()) | {
                "offline": True,
                "snapshotTime": int(file.stat().st_mtime),
            }
        except (ValueError, OSError, TypeError):
            raise exc
    else:
        if file:
            file.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(
                mode="w", dir=file.parent, delete=False
            ) as f:
                json.dump(fresh, f)
            os.replace(f.name, file)
    CACHE[key] = (now, fresh)
    return fresh


def sid(x):
    return "" if x is None else str(x).strip()


@router.get("/catalog")
def catalog(refresh: bool = False):
    if refresh:
        CACHE.clear()

    def load():
        categories = post("getTagClassDictTree", {}).get("records") or []
        tags = pages("getTagList", {})
        return dict(
            categories=[
                dict(
                    id=sid(r["tagClassId"]),
                    label=r["tagClassName"],
                    parent=sid(r.get("parentTagClassId")),
                )
                for r in categories
            ],
            tags=[
                dict(
                    id=sid(r["tagId"]),
                    label=r["tagName"],
                    category=sid(r.get("tagClassCode")),
                    categoryName=r.get("tagClassName"),
                    code=sid(r.get("tagCode")),
                )
                for r in tags
                if r.get("dataStateCode") != "0"
            ],
        )

    return cached("catalog", load)


@router.get("/detail/{tag_id}")
def detail(tag_id: str):
    row = next((r for r in catalog()["tags"] if r["id"] == tag_id), None)
    if not row:
        raise HTTPException(422, "所选条件不在当前字典中")

    def load():
        records = post("getTagDetail", {"tagId": tag_id}).get("records", [])
        d = next((r for r in records if sid(r.get("tagId")) == tag_id), None)
        if d is None:
            raise HTTPException(502, "明细没有返回对应条件")
        options = [
            dict(
                id=sid(v["tagValueId"]),
                code=sid(v.get("tagValueCode")),
                name=v["tagValueName"],
            )
            for v in d.get("tagValueInfoList") or []
            if v.get("dataStateCode") != "0"
        ]
        return dict(**row, options=options, description=d.get("tagExplain") or "")

    return cached("detail:" + tag_id, load)


# 推荐动作配置字典（沙箱示例数据，仅供联调，不代表临床建议）。
# 接入业务系统时替换为真实字典接口；规则版本保存所选条目快照，字典变更不改写历史版本。
DICTS = {
    "order": dict(
        label="推荐医嘱",
        items=[
            dict(id="ORD001", code="LAB-NTPROBNP", name="NT-proBNP 测定", category="检验", detail="静脉血 · 即刻"),
            dict(id="ORD002", code="LAB-CTNT", name="高敏肌钙蛋白 T", category="检验", detail="静脉血 · 即刻"),
            dict(id="ORD003", code="EXM-ECHO", name="经胸超声心动图", category="检查", detail="常规 · 含 LVOT 压差测定"),
            dict(id="ORD004", code="EXM-HOLTER", name="24 小时动态心电图", category="检查", detail="门诊预约"),
            dict(id="ORD005", code="EXM-CMR", name="心脏磁共振（含延迟强化）", category="检查", detail="预约"),
            dict(id="ORD006", code="LAB-GENE", name="心肌病相关基因检测", category="检验", detail="需知情同意"),
            dict(id="ORD007", code="DRG-METOPROLOL", name="美托洛尔缓释片", category="药品", detail="47.5 mg 口服 qd（沙箱示例）"),
            dict(id="ORD008", code="CNS-CARDIO", name="心内科专科会诊", category="会诊", detail="普通"),
        ],
    ),
    "education": dict(
        label="健康宣教",
        items=[
            dict(id="EDU001", code="EDU-HCM", name="肥厚型心肌病疾病知识", category="疾病", detail="图文"),
            dict(id="EDU002", code="EDU-EXERCISE", name="运动强度与注意事项", category="生活方式", detail="图文"),
            dict(id="EDU003", code="EDU-FAMILY", name="一级亲属筛查建议", category="家族", detail="图文"),
        ],
    ),
    "referral": dict(
        label="转诊随访",
        items=[
            dict(id="REF001", code="REF-HCM-CENTER", name="转诊 HCM 专病门诊", category="转诊", detail="本院"),
            dict(id="REF002", code="FUP-6M", name="6 个月后复查随访", category="随访", detail="门诊"),
            dict(id="REF003", code="FUP-12M", name="12 个月后复查随访", category="随访", detail="门诊"),
        ],
    ),
}


@router.get("/dicts")
def dicts():
    return [dict(key=k, **v) for k, v in DICTS.items()]


class Recommend(BaseModel):
    model_config = {"extra": "forbid", "str_strip_whitespace": True}
    dict: str = Field(max_length=40)
    id: str = Field(max_length=60)
    note: str = Field("", max_length=200)


def resolve(recs):
    out = []
    for r in recs:
        item = next((i for i in DICTS.get(r.dict, {}).get("items", []) if i["id"] == r.id), None)
        if not item:
            raise HTTPException(422, "推荐动作引用了不存在的字典条目")
        out.append(dict(item, dict=r.dict, dictLabel=DICTS[r.dict]["label"], note=r.note))
    if len({(r["dict"], r["id"]) for r in out}) != len(out):
        raise HTTPException(422, "推荐动作不能重复")
    return out


class Config(BaseModel):
    model_config = {"extra": "forbid", "str_strip_whitespace": True}
    code: str = Field(pattern=r"^[A-Za-z][A-Za-z_0-9]{0,39}$")
    title: str = Field(min_length=1, max_length=100)
    action: str = Field(min_length=1, max_length=300)
    tree: ConditionTree
    recommend: list[Recommend] = Field(default_factory=list, max_length=20)


class Save(Config):
    actor: str = Field(min_length=1, max_length=60)
    previous: int = 0


def leaves(node, depth=0):
    if not isinstance(node, ConditionTree):
        yield node
        return
    if depth >= 8:
        raise HTTPException(422, "条件组最多嵌套八层")
    for c in node.children:
        yield from leaves(c, depth + 1)


def safe_key(tag, value):
    return "ext_" + hashlib.sha256(json.dumps([tag, value]).encode()).hexdigest()[:32]


def execute(config, meta, values, recs=()):
    fields, inputs, trace = {}, {}, []

    def convert(node, path):
        if isinstance(node, ConditionTree):
            return dict(
                gate=node.gate,
                children=[
                    convert(child, path + "." + str(i))
                    for i, child in enumerate(node.children)
                ],
            )
        tag = node.field
        info = meta[tag]
        options = {v["id"]: v for v in info["options"]}
        op = node.operator
        actual = values.get(tag, [])
        k = safe_key(tag, node.value)
        if options:
            if node.value not in options or op not in ("==", "!="):
                raise HTTPException(422, info["label"] + " 请选择有效条件值")
            if any(x not in options for x in actual):
                raise HTTPException(422, info["label"] + " 的结果值不在字典中")
            expected = options[node.value]["name"]
            observed = [options[x]["name"] for x in actual]
            criterion = True
            if actual:
                inputs[k] = node.value in actual
        else:
            if node.value != "__present__" or op != "==":
                raise HTTPException(422, "未维护值域的条件仅支持判断已返回结果")
            expected = "已返回结果"
            observed = ["已返回"] if actual else []
            criterion = True
            if actual:
                inputs[k] = True
        fields[k] = {"type": "boolean"}
        trace.append(
            dict(
                path=path,
                tagId=tag,
                label=info["label"],
                operator=op,
                expected=expected,
                actual=observed,
            )
        )
        return dict(field=k, operator=op, value=criterion)

    tree = convert(config.tree, "0")
    draft = Draft(
        pack="SDMS",
        code="TAG_RULE",
        target="review",
        direction="allow",
        source="H5",
        action=config.action[:200],
        tree=tree,
    )
    out = compile_tree(draft, inputs, fields)
    for row in trace:
        row["status"] = out["branches"][row["path"]]
    return dict(
        status=out["status"],
        trace=trace,
        branches=out["branches"],
        action=config.action if out["matched"] else None,
        recommendations=list(recs) if out["matched"] else [],
        drl=out["drl"],
    )


@router.get("/rules")
def rules(db=Depends(journal)):
    return events(db, "sdms_rule")[::-1]


@router.delete("/rules/{seq}")
def delete_rule(seq: int, db=Depends(journal)):
    with db.connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute(
            "SELECT name FROM clinical_lab_events WHERE kind=? AND seq=?",
            ("sdms_rule", seq),
        ).fetchone()
        if not row:
            raise HTTPException(404, "未找到所选规则")
        latest = conn.execute(
            "SELECT max(seq) FROM clinical_lab_events WHERE kind=? AND name=?",
            ("sdms_rule", row["name"]),
        ).fetchone()[0]
        if latest != seq:
            raise HTTPException(409, "规则已有新版本，请刷新后再删除")
        count = conn.execute(
            "DELETE FROM clinical_lab_events WHERE kind=? AND name=?",
            ("sdms_rule", row["name"]),
        ).rowcount
    return dict(deleted=row["name"], versions=count)


@router.post("/rules")
def save(data: Save, db=Depends(journal)):
    config = Config(**data.model_dump(exclude={"actor", "previous"}))
    ids = list(dict.fromkeys(n.field for n in leaves(config.tree)))
    if len(ids) > 64:
        raise HTTPException(422, "单条规则最多使用 64 个不同标签")
    meta = {k: detail(k) for k in ids}
    recs = resolve(config.recommend)
    execute(config, meta, {}, recs)
    seq = record(
        db,
        "sdms_rule",
        data.code,
        data.actor,
        dict(config=config.model_dump(), meta=meta, recs=recs),
        data.previous,
    )
    return dict(seq=seq)


class Run(BaseModel):
    model_config = {"extra": "forbid"}
    seq: int
    mode: Literal["manual", "patient", "payload"]
    values: dict[str, list[str]] = Field(default_factory=dict)
    patientId: str = Field("", max_length=100)
    records: list[dict] = Field(default_factory=list, max_length=5000)


def map_records(records, meta, patient=""):
    result = {}
    seen = set()
    for r in records:
        ids = {sid(r.get(k)) for k in ("patientId", "objectId") if sid(r.get(k))}
        if patient and ids != {patient}:
            raise HTTPException(502, "返回记录缺少匹配的患者标识，已停止判定")
        seen.update(ids)
        if len(seen) > 1:
            raise HTTPException(422, "不能混用多位患者的结果")
        if any(
            sid(r.get(k)).lower() in ("1", "true", "yes", "y")
            for k in ("deleteFlag", "businessExpireFlag")
        ):
            continue
        tag = sid(r.get("tagId"))
        if not tag and r.get("tagCode"):
            matches = [k for k, m in meta.items() if m["code"] == sid(r["tagCode"])]
            if len(matches) == 1:
                tag = matches[0]
        if not tag and not r.get("tagCode"):
            raise HTTPException(422, "结果缺少 tagId 或 tagCode")
        if tag not in meta or sid(r.get("dataStateCode")) == "0":
            continue
        options = meta[tag]["options"]
        if not options:
            result[tag] = ["__present__"]
            continue
        for row in r.get("tagValueInfoList") or [r]:
            if not isinstance(row, dict):
                raise HTTPException(422, "标签值格式异常")
            for key, attr in [
                ("tagValueId", "id"),
                ("tagValueCode", "code"),
                ("tagValueName", "name"),
            ]:
                if sid(row.get(key)):
                    matches = [v for v in options if v[attr] == sid(row[key])]
                    if len(matches) != 1:
                        raise HTTPException(
                            422, meta[tag]["label"] + " 结果值未匹配到唯一字典项"
                        )
                    result.setdefault(tag, []).append(matches[0]["id"])
                    break
            else:
                # An empty enumerated result is unknown, never a negative match.
                continue
    return result


@router.post("/execute")
def run(data: Run, response: Response, db=Depends(journal)):
    response.headers["Cache-Control"] = "no-store"
    ev = next((e for e in rules(db) if e["seq"] == data.seq), None)
    if not ev:
        raise HTTPException(404, "未找到所选规则版本")
    meta = ev["payload"]["meta"]
    config = Config(**ev["payload"]["config"])
    if data.mode == "manual":
        if data.records or data.patientId or set(data.values) - set(meta):
            raise HTTPException(422, "模拟输入不匹配")
        values = data.values
        if any(
            not meta[k]["options"] and v not in ([], ["__present__"])
            for k, v in values.items()
        ):
            raise HTTPException(422, "无效的存在性输入")
    else:
        if data.values:
            raise HTTPException(422, "患者结果与模拟输入不能混用")
        patient = data.patientId.strip()
        if data.mode == "patient":
            if not patient or data.records:
                raise HTTPException(422, "请输入患者编号")
            rows = pages(
                "getPatientTagResultInfo",
                dict(
                    patientId=patient,
                    patientName="",
                    tagValueCode="",
                    tagValueName="",
                    tagId=[],
                    tagName="",
                    keyWord="",
                ),
                page_size=10,
            )
        else:
            if patient:
                raise HTTPException(422, "粘贴模式请勿传入查询参数")
            rows = data.records
            if len({sid(r.get("patientId")) for r in rows}) > 1:
                raise HTTPException(422, "不能混用多位患者的结果")
        values = map_records(rows, meta, patient)
    recs = ev["payload"].get("recs", [])
    output = dict(seq=data.seq, mode=data.mode, **execute(config, meta, values, recs))
    if data.mode != "manual":
        output.update(recordCount=len(rows), mappedCount=len(values))
    return output
