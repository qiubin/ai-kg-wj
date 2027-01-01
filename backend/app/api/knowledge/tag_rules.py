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

from app.services import tag_dict_store as dict_store
from .clinical_lab import ConditionTree, Draft, compile_tree, events, journal, record

router = APIRouter(prefix="/tag-rules", tags=["接口规则"])
BASE = "http://192.168.5.143:7091/open/zyrjgfyxgs/sdms/specialistBusiness/"
CACHE = {}


def dict_db(db=Depends(journal)):
    dict_store.ensure_tables_and_seed(db, DICTS, LOCAL_CONDS)
    return db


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


# 本地内置条件字典（沙箱示例数据，不依赖 SDMS 接口）。
# 规则版本保存快照；执行时在 patient/payload 模式下通过 context 传入，在 manual 模式下通过 values 传入。
LOCAL_CATEGORY = dict(id="local:context", label="本地字典", parent="")
LOCAL_CONDS = {
    "local:dept": dict(
        id="local:dept",
        label="就诊科室",
        category="local:context",
        categoryName="本地字典",
        code="DEPT",
        source="local",
        description="本地内置科室字典（示例），用于限定规则仅在指定科室触发。",
        options=[
            dict(id="DEPT_CARDIO", code="CARDIO", name="心血管内科"),
            dict(id="DEPT_ER", code="ER", name="急诊科"),
            dict(id="DEPT_CT_SURG", code="CT_SURG", name="心胸外科"),
            dict(id="DEPT_RESP", code="RESP", name="呼吸内科"),
            dict(id="DEPT_ENDO", code="ENDO", name="内分泌科"),
            dict(id="DEPT_GEN_MED", code="GEN_MED", name="普通内科"),
            dict(id="DEPT_ICU", code="ICU", name="重症医学科"),
            dict(id="DEPT_OPD", code="OPD", name="门诊大厅"),
        ],
    ),
    "local:visit_type": dict(
        id="local:visit_type",
        label="就诊场景",
        category="local:context",
        categoryName="本地字典",
        code="VISIT_TYPE",
        source="local",
        description="本地内置就诊场景字典（示例）。",
        options=[
            dict(id="VISIT_OPD", code="OUTPATIENT", name="门诊"),
            dict(id="VISIT_ER", code="EMERGENCY", name="急诊"),
            dict(id="VISIT_IPD", code="INPATIENT", name="住院"),
            dict(id="VISIT_CHECKUP", code="CHECKUP", name="体检"),
        ],
    ),
    "local:role": dict(
        id="local:role",
        label="操作人角色",
        category="local:context",
        categoryName="本地字典",
        code="ROLE",
        source="local",
        description="本地内置操作人角色字典（示例）。",
        options=[
            dict(id="ROLE_DOCTOR", code="DOCTOR", name="医生"),
            dict(id="ROLE_NURSE", code="NURSE", name="护士"),
            dict(id="ROLE_PHARM", code="PHARMACIST", name="药师"),
            dict(id="ROLE_QC", code="QC", name="质控员"),
        ],
    ),
    "local:gender": dict(
        id="local:gender",
        label="患者性别",
        category="local:context",
        categoryName="本地字典",
        code="GENDER",
        source="local",
        description="本地内置患者性别字典（示例）。",
        options=[
            dict(id="GENDER_M", code="MALE", name="男"),
            dict(id="GENDER_F", code="FEMALE", name="女"),
        ],
    ),
}


@router.get("/catalog")
def catalog(refresh: bool = False, db=Depends(dict_db)):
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

    data = cached("catalog", load)
    local_tags = [
        {k: v for k, v in item.items() if k not in ("options", "description", "enabled", "sortOrder")}
        for item in dict_store.list_local_dicts(db, include_disabled=False)
    ]
    return {
        **data,
        "categories": [*data["categories"], LOCAL_CATEGORY],
        "tags": [*data["tags"], *local_tags],
    }


@router.get("/detail/{tag_id}")
def detail(tag_id: str, db=Depends(dict_db)):
    if tag_id.startswith("local:"):
        ld = dict_store.get_local_dict(db, tag_id)
        if not ld:
            raise HTTPException(422, "所选本地字典不存在或已停用")
        return ld
    row = next((r for r in catalog(db=db)["tags"] if r["id"] == tag_id), None)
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
# 每项均带 actionType / execMode / requireReason 结构化动作契约，供业务系统直接消费；
# 规则版本保存所选条目快照，字典变更不改写历史版本。
DICTS = {
    "order": dict(
        label="推荐医嘱",
        actionType="order",
        items=[
            dict(id="ORD001", code="LAB-NTPROBNP", name="NT-proBNP 测定", category="检验", detail="静脉血 · 即刻", actionType="order", execMode="manual_confirm", requireReason=False),
            dict(id="ORD002", code="LAB-CTNT", name="高敏肌钙蛋白 T", category="检验", detail="静脉血 · 即刻", actionType="order", execMode="manual_confirm", requireReason=False),
            dict(id="ORD003", code="EXM-ECHO", name="经胸超声心动图", category="检查", detail="常规 · 含 LVOT 压差测定", actionType="order", execMode="manual_confirm", requireReason=False),
            dict(id="ORD004", code="EXM-HOLTER", name="24 小时动态心电图", category="检查", detail="门诊预约", actionType="order", execMode="manual_confirm", requireReason=False),
            dict(id="ORD005", code="EXM-CMR", name="心脏磁共振（含延迟强化）", category="检查", detail="预约", actionType="order", execMode="manual_confirm", requireReason=False),
            dict(id="ORD006", code="LAB-GENE", name="心肌病相关基因检测", category="检验", detail="需知情同意", actionType="order", execMode="manual_confirm", requireReason=False),
            dict(id="ORD007", code="DRG-METOPROLOL", name="美托洛尔缓释片", category="药品", detail="47.5 mg 口服 qd（沙箱示例）", actionType="order", execMode="manual_confirm", requireReason=False),
            dict(id="ORD008", code="CNS-CARDIO", name="心内科专科会诊", category="会诊", detail="普通", actionType="order", execMode="manual_confirm", requireReason=False),
        ],
    ),
    "archive_tag": dict(
        label="建档打标/回写",
        actionType="archive_tag",
        items=[
            dict(id="ARC001", code="TAG-APPLY", name="写入专病/风险标签", category="打标", detail="写入患者标签中心", actionType="archive_tag", execMode="manual_confirm", requireReason=False),
            dict(id="ARC002", code="ARC-CREATE", name="建立专病档案", category="建档", detail="自动关联在院/门诊记录", actionType="archive_tag", execMode="manual_confirm", requireReason=False),
            dict(id="ARC003", code="ARC-UPDATE", name="更新标签与档案状态", category="回写", detail="如诊断撤销/变更同步刷新", actionType="archive_tag", execMode="auto_reversible", requireReason=False),
            dict(id="ARC004", code="SCORE-WRITE", name="回写风险评分（可撤销）", category="回写", detail="输入项齐备时自动执行", actionType="archive_tag", execMode="auto_reversible", requireReason=False),
        ],
    ),
    "task": dict(
        label="工单与任务",
        actionType="task",
        items=[
            dict(id="TSK001", code="TASK-FOLLOWUP", name="生成随访工单", category="随访", detail="推送至随访工作台", actionType="task", execMode="manual_confirm", requireReason=False),
            dict(id="TSK002", code="TASK-REASSESS", name="生成复评任务", category="评估", detail="到期提醒复评", actionType="task", execMode="manual_confirm", requireReason=False),
            dict(id="TSK003", code="TASK-RECTIFY", name="生成质控整改单", category="质控", detail="闭环追踪", actionType="task", execMode="manual_confirm", requireReason=False),
            dict(id="TSK004", code="TASK-ISOLATE", name="生成院感隔离工单", category="院感", detail="同步护理与院感", actionType="task", execMode="manual_confirm", requireReason=False),
            dict(id="TSK005", code="TASK-EXEC", name="生成 MDT/会诊执行工单", category="执行", detail="关联会诊结论", actionType="task", execMode="manual_confirm", requireReason=False),
        ],
    ),
    "workflow_gate": dict(
        label="拦截审批/核对",
        actionType="workflow_gate",
        items=[
            dict(id="WFG001", code="GATE-BLOCK", name="拦截保存并要求说明", category="拦截", detail="保存前硬阻断", actionType="workflow_gate", execMode="manual_confirm", requireReason=True),
            dict(id="WFG002", code="GATE-DUAL-SIGN", name="上级医师与药师双签", category="审批", detail="高风险/绝对禁忌", actionType="workflow_gate", execMode="manual_confirm", requireReason=True),
            dict(id="WFG003", code="GATE-AUTH", name="越权审批申请", category="审批", detail="抗菌药物/手术分级", actionType="workflow_gate", execMode="manual_confirm", requireReason=True),
            dict(id="WFG004", code="GATE-DOUBLE-CHECK", name="双人核对放行", category="核对", detail="输血/给药安全", actionType="workflow_gate", execMode="manual_confirm", requireReason=False),
            dict(id="WFG005", code="GATE-HOLD", name="挂起申请待补齐资料", category="挂起", detail="前置条件不齐", actionType="workflow_gate", execMode="manual_confirm", requireReason=False),
        ],
    ),
    "adjust": dict(
        label="方案/处方调整",
        actionType="adjust",
        items=[
            dict(id="ADJ001", code="ADJ-SWITCH-DRUG", name="建议换药", category="用药", detail="存在禁忌或冲突", actionType="adjust", execMode="manual_confirm", requireReason=True),
            dict(id="ADJ002", code="ADJ-DOSE", name="调整剂量或频次", category="用药", detail="按肾功能/人群分层", actionType="adjust", execMode="manual_confirm", requireReason=True),
            dict(id="ADJ003", code="ADJ-DISCHARGE-MED", name="调整出院带药并生成清单", category="用药", detail="出院衔接", actionType="adjust", execMode="manual_confirm", requireReason=False),
            dict(id="ADJ004", code="ADJ-CODE", name="修正诊断/手术编码", category="编码", detail="病案医保合规", actionType="adjust", execMode="manual_confirm", requireReason=True),
        ],
    ),
    "notify": dict(
        label="通知与升级",
        actionType="notify",
        items=[
            dict(id="NTF001", code="NTF-SUPERIOR", name="通知上级医师/升级处理", category="升级", detail="超时未确认或危急值", actionType="notify", execMode="manual_confirm", requireReason=False),
            dict(id="NTF002", code="NTF-SURGEON", name="通知主刀医师", category="手术", detail="术中病理/变更", actionType="notify", execMode="manual_confirm", requireReason=False),
            dict(id="NTF003", code="NTF-PATIENT", name="联系患者/发送提醒", category="患者", detail="随访/自测异常", actionType="notify", execMode="manual_confirm", requireReason=False),
        ],
    ),
    "audit": dict(
        label="留痕与处置记录",
        actionType="audit",
        items=[
            dict(id="AUD001", code="AUD-REASON", name="记录处置理由", category="留痕", detail="不采纳/例外放行必填", actionType="audit", execMode="manual_confirm", requireReason=True),
            dict(id="AUD002", code="AUD-DISPOSITION", name="写入处置记录表", category="留痕", detail="采纳/不采纳/忽略无感记录", actionType="audit", execMode="silent", requireReason=False),
            dict(id="AUD003", code="AUD-PATHWAY", name="主路径确认与仲裁留痕", category="仲裁", detail="多病共存/冲突规则", actionType="audit", execMode="manual_confirm", requireReason=False),
        ],
    ),
    "education": dict(
        label="健康宣教",
        actionType="education",
        items=[
            dict(id="EDU001", code="EDU-HCM", name="肥厚型心肌病疾病知识", category="疾病", detail="图文", actionType="education", execMode="manual_confirm", requireReason=False),
            dict(id="EDU002", code="EDU-EXERCISE", name="运动强度与注意事项", category="生活方式", detail="图文", actionType="education", execMode="manual_confirm", requireReason=False),
            dict(id="EDU003", code="EDU-FAMILY", name="一级亲属筛查建议", category="家族", detail="图文", actionType="education", execMode="manual_confirm", requireReason=False),
        ],
    ),
    "referral": dict(
        label="转诊随访",
        actionType="referral",
        items=[
            dict(id="REF001", code="REF-HCM-CENTER", name="转诊 HCM 专病门诊", category="转诊", detail="本院", actionType="referral", execMode="manual_confirm", requireReason=False),
            dict(id="REF002", code="FUP-6M", name="6 个月后复查随访", category="随访", detail="门诊", actionType="referral", execMode="manual_confirm", requireReason=False),
            dict(id="REF003", code="FUP-12M", name="12 个月后复查随访", category="随访", detail="门诊", actionType="referral", execMode="manual_confirm", requireReason=False),
        ],
    ),
}


class ActionDictInput(BaseModel):
    model_config = {"extra": "forbid", "str_strip_whitespace": True}
    key: str = Field(pattern=r"^[a-z][a-z0-9_]{1,39}$")
    label: str = Field(min_length=1, max_length=60)
    actionType: str = Field(min_length=1, max_length=40)
    enabled: bool = True
    sortOrder: int = 0


class ActionItemInput(BaseModel):
    model_config = {"extra": "forbid", "str_strip_whitespace": True}
    id: str = Field(pattern=r"^[A-Za-z][A-Za-z0-9_-]{1,59}$")
    code: str = Field(min_length=1, max_length=60)
    name: str = Field(min_length=1, max_length=100)
    category: str = Field("", max_length=40)
    detail: str = Field("", max_length=200)
    actionType: str = Field(min_length=1, max_length=40)
    execMode: Literal["manual_confirm", "auto_reversible", "silent"] = "manual_confirm"
    requireReason: bool = False
    enabled: bool = True
    sortOrder: int = 0


class LocalDictInput(BaseModel):
    model_config = {"extra": "forbid", "str_strip_whitespace": True}
    id: str = Field(pattern=r"^local:[a-z][a-z0-9_]{1,39}$")
    label: str = Field(min_length=1, max_length=60)
    code: str = Field(min_length=1, max_length=40)
    description: str = Field("", max_length=200)
    enabled: bool = True
    sortOrder: int = 0


class LocalOptionInput(BaseModel):
    model_config = {"extra": "forbid", "str_strip_whitespace": True}
    id: str = Field(pattern=r"^[A-Za-z][A-Za-z0-9_-]{1,59}$")
    code: str = Field(min_length=1, max_length=60)
    name: str = Field(min_length=1, max_length=100)
    enabled: bool = True
    sortOrder: int = 0


@router.get("/dicts")
def dicts(include_disabled: bool = False, db=Depends(dict_db)):
    return dict_store.list_action_dicts(db, include_disabled=include_disabled)


@router.post("/dicts")
def save_dict(data: ActionDictInput, db=Depends(dict_db)):
    dict_store.upsert_action_dict(
        db, data.key, data.label, data.actionType, data.enabled, data.sortOrder
    )
    return dict(ok=True, key=data.key)


@router.post("/dicts/{dict_key}/items")
def save_dict_item(dict_key: str, data: ActionItemInput, db=Depends(dict_db)):
    if not dict_store.upsert_action_item(db, dict_key, data.model_dump()):
        raise HTTPException(404, "未找到对应的动作字典类别")
    return dict(ok=True, dict=dict_key, id=data.id)


@router.delete("/dicts/{dict_key}/items/{item_id}")
def remove_dict_item(dict_key: str, item_id: str, db=Depends(dict_db)):
    if not dict_store.delete_action_item(db, dict_key, item_id):
        raise HTTPException(404, "未找到对应的字典条目")
    return dict(ok=True)


@router.get("/local-dicts")
def local_dicts(include_disabled: bool = True, db=Depends(dict_db)):
    return dict_store.list_local_dicts(db, include_disabled=include_disabled)


@router.post("/local-dicts")
def save_local_dict(data: LocalDictInput, db=Depends(dict_db)):
    dict_store.upsert_local_dict(
        db, data.id, data.label, data.code, data.description, data.enabled, data.sortOrder
    )
    return dict(ok=True, id=data.id)


@router.post("/local-dicts/{dict_id}/options")
def save_local_option(dict_id: str, data: LocalOptionInput, db=Depends(dict_db)):
    if not dict_store.upsert_local_option(db, dict_id, data.model_dump()):
        raise HTTPException(404, "未找到对应的本地条件字典")
    return dict(ok=True, dict=dict_id, id=data.id)


@router.delete("/local-dicts/{dict_id}/options/{option_id}")
def remove_local_option(dict_id: str, option_id: str, db=Depends(dict_db)):
    if not dict_store.delete_local_option(db, dict_id, option_id):
        raise HTTPException(404, "未找到对应的字典选项")
    return dict(ok=True)


class Recommend(BaseModel):
    model_config = {"extra": "forbid", "str_strip_whitespace": True}
    dict: str = Field(max_length=40)
    id: str = Field(max_length=60)
    note: str = Field("", max_length=200)


def resolve(recs, db):
    active_dicts = {
        d["key"]: d for d in dict_store.list_action_dicts(db, include_disabled=False)
    }
    out = []
    for r in recs:
        d = active_dicts.get(r.dict)
        item = next((i for i in (d["items"] if d else []) if i["id"] == r.id), None)
        if not item:
            raise HTTPException(422, "推荐动作引用了不存在或已停用的字典条目")
        out.append(
            dict(
                {k: v for k, v in item.items() if k not in ("enabled", "sortOrder")},
                dict=r.dict,
                dictLabel=d["label"],
                note=r.note,
            )
        )
    if len({(r["dict"], r["id"]) for r in out}) != len(out):
        raise HTTPException(422, "推荐动作不能重复")
    return out


DisplayPosition = Literal[
    "top_right", "bottom_right", "center", "top_banner"
]
ActionForm = Literal[
    "block",
    "modal",
    "execute",
    "backfill",
    "badge",
    "highlight",
    "alert",
    "inline_bubble",
    "arbitration",
    "batch_list",
    "silent",
]
Severity = Literal["info", "low", "medium", "high", "escalate"]


class Config(BaseModel):
    model_config = {"extra": "forbid", "str_strip_whitespace": True}
    code: str = Field(pattern=r"^[A-Za-z][A-Za-z_0-9]{0,39}$")
    title: str = Field(min_length=1, max_length=100)
    action: str = Field(min_length=1, max_length=300)
    tree: ConditionTree
    recommend: list[Recommend] = Field(default_factory=list, max_length=20)
    displayPosition: DisplayPosition = "top_right"
    actionForm: ActionForm = "alert"
    secondaryActionForm: ActionForm | None = None
    severity: Severity = "medium"
    uiNode: str = Field("", max_length=60)
    triggerTiming: str = Field("", max_length=60)
    mutePolicy: str = Field("", max_length=100)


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
                source=info.get("source", "remote"),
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
        displayPosition=config.displayPosition if out["matched"] else None,
        actionForm=config.actionForm if out["matched"] else None,
        secondaryActionForm=config.secondaryActionForm if out["matched"] else None,
        severity=config.severity if out["matched"] else None,
        uiNode=config.uiNode or None,
        triggerTiming=config.triggerTiming or None,
        mutePolicy=config.mutePolicy or None,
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
def save(data: Save, db=Depends(dict_db)):
    config = Config(**data.model_dump(exclude={"actor", "previous"}))
    ids = list(dict.fromkeys(n.field for n in leaves(config.tree)))
    if len(ids) > 64:
        raise HTTPException(422, "单条规则最多使用 64 个不同标签")
    meta = {k: detail(k, db=db) for k in ids}
    recs = resolve(config.recommend, db)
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
    context: dict[str, list[str]] = Field(default_factory=dict)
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
        if data.context:
            local_keys = {k for k, m in meta.items() if m.get("source") == "local"}
            if set(data.context) - local_keys:
                raise HTTPException(422, "context 仅支持当前规则引用的本地字典条件")
            values = {**values, **data.context}
    recs = ev["payload"].get("recs", [])
    output = dict(seq=data.seq, mode=data.mode, **execute(config, meta, values, recs))
    if data.mode != "manual":
        output.update(recordCount=len(rows), mappedCount=len(values))
    return output
