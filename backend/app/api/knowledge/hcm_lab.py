"""HCM 功能预研。没有业务库写入路由。"""

from typing import Literal

import httpx
from fastapi import APIRouter, Depends, HTTPException
from pydantic import Field

from app.api.knowledge.providers import get_publish_service
from app.clients.llm_client import LLMClient
from app.core.config import get_settings
from app.db.database import get_db
from app.services.hcm_lab.graph_schema import SchemaEdit, schema, update_schema
from app.services.hcm_lab.mapping import MappingEdit, run_mapping, mapped_snapshot
from app.services.hcm_lab.catalog import CODES, LAYERS, RULES, TOPICS
from app.services.hcm_lab.evidence import discover, local_candidates
from app.services.hcm_lab.release import (
    Event,
    Freeze,
    Scope,
    freeze,
    preview,
    research_plan,
    summary,
    transition,
)
from app.services.hcm_lab.workspace import (
    Draft,
    Form,
    LabStore,
    Paper,
    Review,
    Statement,
    TopicEdit,
    add_statement,
    assessed,
    build_draft,
    catalog,
    conflicts,
    group_key,
    now,
    outcome,
    read,
    rows,
    save,
    simulate,
)
from app.services.sys_config_service import SysConfigService

router = APIRouter(prefix="/hcm-lab", tags=["HCM 技术预研"])


def store():
    return LabStore(get_settings().data_dir)


def check(topic):
    if topic not in TOPICS:
        raise HTTPException(404, "未知知识问题")


def attempt(fn, *args):
    try:
        return fn(*args)
    except ValueError as e:
        raise HTTPException(422, str(e)) from e


@router.get("")
def overview(lab=Depends(store), db=Depends(get_db)):
    with db.connect() as src:
        docs = [
            dict(r)
            for r in src.execute("""SELECT d.id,d.title,count(c.id) chunks
            FROM documents d JOIN chunks c ON d.id=c.doc_id
            WHERE d.status='parsed' GROUP BY d.id ORDER BY d.created_at DESC""")
        ]
    with lab.transaction() as c:
        topics = catalog(c)
        statements = assessed(c)
        valid = {s["id"] for s in outcome(statements)}
        contested = conflicts(statements)
        for s in statements:
            s["blocked"] = group_key(s) in contested
            s["accepted"] = s["id"] in valid
        versions = {s["id"]: s["modified"] for s in statements}
        drafts = rows(c, "draft")
        for d in drafts:
            d["ready"] = (
                d["statement"] in valid
                and versions[d["statement"]] == d["evidenceVersion"]
            )
        return dict(
            topics=topics,
            layers=LAYERS,
            rules=RULES,
            codes=CODES,
            documents=docs,
            papers=rows(c, "paper"),
            statements=statements,
            drafts=drafts,
            batches=[summary(b) for b in rows(c, "release")],
        )


@router.put("/topics/{topic}")
def edit(topic: str, data: TopicEdit, lab=Depends(store)):
    check(topic)
    if any(not s.strip() or len(s) > 40 for s in data.terms + data.extra):
        raise HTTPException(422, "字段或关键词需在 1 至 40 字之间")
    with lab.transaction() as c:
        return save(c, "topic", dict(id=topic, **data.model_dump()))


class Local(Form):
    documents: list[str] = Field(min_length=1, max_length=30)


@router.post("/topics/{topic}/local")
def local(topic: str, data: Local, lab=Depends(store), db=Depends(get_db)):
    check(topic)
    with lab.transaction() as c:
        tpl = next(x for x in catalog(c) if x["id"] == topic)
    return local_candidates(db, tpl["terms"], data.documents)


class Search(Form):
    provider: Literal["Europe PMC", "Crossref", "both"] = "both"
    expand: bool = False


@router.post("/topics/{topic}/search")
async def search(topic: str, data: Search, db=Depends(get_db)):
    check(topic)
    llm = LLMClient(get_settings(), SysConfigService(db)) if data.expand else None
    async with httpx.AsyncClient(timeout=15) as client:
        return await discover(topic, data.provider, client, llm)


@router.post("/topics/{topic}/papers")
def pin(topic: str, data: Paper, lab=Depends(store)):
    check(topic)
    if data.url.scheme != "https" or data.url.username or data.url.password:
        raise HTTPException(422, "请填写不含凭据的 HTTPS 文献链接")
    with lab.transaction() as c:
        for p in rows(c, "paper"):
            if p["topic"] == topic and (
                p["url"] == str(data.url)
                or (data.doi and data.doi.lower() == p["doi"].lower())
            ):
                return p
        return save(c, "paper", dict(topic=topic, **data.model_dump(mode="json")))


@router.post("/topics/{topic}/statements")
def capture(topic: str, data: Statement, lab=Depends(store), db=Depends(get_db)):
    check(topic)
    with lab.transaction() as c:
        return attempt(add_statement, c, db, topic, data)


@router.post("/review/{key}")
def review(key: str, data: Review, lab=Depends(store)):
    with lab.transaction() as c:
        s = attempt(read, c, "statement", key)
        s["history"].append(dict(**data.model_dump(), time=now()))
        s["verdict"] = data.verdict
        return save(c, "statement", s)


@router.post("/drafts")
def create_rule(data: Draft, lab=Depends(store)):
    with lab.transaction() as c:
        return attempt(build_draft, c, data)


class Inputs(Form):
    population: str
    scenario: str
    inputs: dict[str, dict[str, str]]


@router.post("/drafts/{key}/simulate")
def trial(key: str, data: Inputs, lab=Depends(store)):
    with lab.transaction() as c:
        d = attempt(read, c, "draft", key)
        if not any(
            s["id"] == d["statement"] and s["modified"] == d["evidenceVersion"]
            for s in outcome(assessed(c))
        ):
            raise HTTPException(409, "依据已变更或存在差异，请重新审查并创建草案")
        result = simulate(d, **data.model_dump())
        # 留存判定轨迹，不保存模拟输入原值。
        d.setdefault("trials", []).append(dict(time=now(), **result))
        save(c, "draft", d)
        return result


@router.post("/preview")
def plan(data: Scope, lab=Depends(store)):
    if data.mode == "research":
        with lab.transaction() as c:
            return research_plan(c)
    return attempt(preview, get_publish_service(), data)


@router.post("/batches")
def create(data: Freeze, lab=Depends(store)):
    snapshot = plan(data, lab)
    with lab.transaction() as c:
        if data.mode == "research":
            snapshot = research_plan(c)
        return attempt(freeze, c, data, snapshot)


@router.get("/batches/{key}")
def batch(key: str, lab=Depends(store)):
    with lab.transaction() as c:
        return attempt(read, c, "release", key)


@router.post("/batches/{key}")
def change(key: str, data: Event, lab=Depends(store)):
    with lab.transaction() as c:
        return attempt(transition, c, key, data)


@router.get("/mapping")
def mapping_overview(lab=Depends(store), db=Depends(get_db)):
    with lab.transaction() as c:
        return attempt(run_mapping, c, db, get_settings().data_dir)


@router.post("/mapping")
def mapping_preview(data: MappingEdit, lab=Depends(store), db=Depends(get_db)):
    with lab.transaction() as c:
        return attempt(run_mapping, c, db, get_settings().data_dir, data)


@router.put("/mapping")
def mapping_save(data: MappingEdit, lab=Depends(store), db=Depends(get_db)):
    with lab.transaction() as c:
        return attempt(run_mapping, c, db, get_settings().data_dir, data, True)


@router.get("/mapped-snapshot")
def mapping_data(lab=Depends(store), db=Depends(get_db)):
    with lab.transaction() as c:
        return attempt(mapped_snapshot, c, db, get_settings().data_dir)


@router.post("/profiles/{category}/drafts")
def create_profile_draft(category: str, data: Draft, lab=Depends(store)):
    from app.services.hcm_lab.profiles import templates, validate_template

    profile = templates().get(category)
    if not profile or data.category != category:
        raise HTTPException(422, "请使用当前预研模板对应的规则类别")
    with lab.transaction() as c:
        statement = attempt(read, c, "statement", data.statement)
        errors = validate_template(
            profile, dict(**data.model_dump(), topic=statement["topic"])
        )
        if errors:
            raise HTTPException(422, "、".join(errors))
        d = attempt(build_draft, c, data)
        return save(c, "draft", dict(**d, profile=profile, research=True))


@router.get("/graph-schema")
def graph_schema(lab=Depends(store), db=Depends(get_db)):
    with lab.transaction() as c:
        return attempt(schema, c, db)


@router.put("/graph-schema")
def edit_graph_schema(data: SchemaEdit, lab=Depends(store), db=Depends(get_db)):
    with lab.transaction() as c:
        return attempt(update_schema, c, db, data)
