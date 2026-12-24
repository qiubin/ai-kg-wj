"""预研所有写操作只针对临时侧库，禁止 Oracle 连接。"""

import httpx
import pytest
from app.api.knowledge import hcm_lab as api
from app.db.database import Database
from app.services.business_sync_service import BusinessSyncService
from app.services.hcm_lab.evidence import discover
from app.services.hcm_lab.release import Scope, preview
from app.services.hcm_lab.workspace import LabStore
from fastapi import FastAPI
from fastapi.testclient import TestClient


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(BusinessSyncService, "_connect", lambda *_: pytest.fail("Oracle write path"))
    db = Database(tmp_path / "fixture.db")
    with db.connect() as c:
        c.execute("""INSERT INTO documents(id,filename,title,status,file_path,created_at,updated_at)
          VALUES ('D','D.pdf','模拟指南','parsed','','','')""")
        c.execute("""INSERT INTO chunks(id,doc_id,doc_title,content,page_no,chunk_index,metadata_json,created_at)
          VALUES ('C','D','模拟指南','这是原文的诊断标准示例。',2,1,'{}','')""")
    app = FastAPI()
    app.include_router(api.router)
    app.dependency_overrides[api.get_db] = lambda: db
    app.dependency_overrides[api.store] = lambda: LabStore(tmp_path)
    with TestClient(app) as http:
        yield http
    with db.connect() as c:
        assert c.execute("SELECT count(*) FROM documents").fetchone()[0] == 1
        assert not c.execute("SELECT name FROM sqlite_master WHERE name='lab'").fetchone()


BASE = "/hcm-lab"
DOC = dict(
    chunk="C", quote="原文的诊断标准示例", claim="原文陈述", population="模拟人群", scenario="演示"
)
REVIEW = dict(verdict="采纳", note="一致，限测试", reviewer="测试者")
SCOPE = dict(codes=["I42.200"], mode="research")


def post(client, path, body):
    r = client.post(BASE + path, json=body)
    assert r.status_code == 200, r.text
    return r.json()


def seed(client):
    s = post(client, "/topics/diagnosis/statements", DOC)
    post(client, "/review/" + s["id"], REVIEW)
    d = post(
        client,
        "/drafts",
        dict(
            statement=s["id"],
            category="diagnosis",
            conditions=[dict(field="样例", op=">=", value="10", unit="u")],
            mode="all",
            action="仅供预研",
        ),
    )
    return s["id"], "/drafts/" + d["id"] + "/simulate"


def test_original_and_conflict(client):
    overview = client.get(BASE).json()
    assert len(overview["topics"]) == 18 and len(overview["rules"]) == 12
    found = post(client, "/topics/diagnosis/local", dict(documents=["D"]))
    assert found[0]["page_no"] == 2
    path = BASE + "/topics/diagnosis/statements"
    assert client.post(path, json=dict(DOC, quote="原文并未出现的内容")).status_code == 422
    sid, trial = seed(client)
    s2 = post(client, "/topics/diagnosis/statements", dict(DOC, claim="存在差异"))
    assert all(s["blocked"] for s in client.get(BASE).json()["statements"])
    assert client.post(BASE + trial, json=dict(population="", scenario="", inputs={})).status_code == 409
    post(client, "/review/" + s2["id"], dict(REVIEW, verdict="不采纳"))
    assert client.get(BASE).json()["drafts"][0]["ready"]
    post(client, "/review/" + sid, REVIEW)
    assert not client.get(BASE).json()["drafts"][0]["ready"]


@pytest.mark.parametrize(
    "value,unit,pop,expected",
    [
        ("10", "u", "模拟人群", "命中"),
        ("9", "u", "模拟人群", "未命中"),
        ("10", "x", "模拟人群", "资料不足"),
        ("", "u", "模拟人群", "资料不足"),
        ("10", "u", "其他", "不适用"),
        ("NaN", "u", "模拟人群", "资料不足"),
    ],
)
def test_trial(client, value, unit, pop, expected):
    _, trial = seed(client)
    assert (
        post(
            client,
            trial,
            dict(population=pop, scenario="演示", inputs={"样例": dict(value=value, unit=unit)}),
        )["result"]
        == expected
    )


def test_batch(client):
    _, trial = seed(client)
    plan = post(client, "/preview", SCOPE)
    post(client, trial, dict(population="模拟人群", scenario="演示", inputs={}))
    assert client.post(BASE + "/batches", json=dict(SCOPE, version=plan["version"])).status_code == 422
    plan = post(client, "/preview", SCOPE)
    assert plan["counts"] == dict(statement=1, draft=1)
    b = post(client, "/batches", dict(SCOPE, version=plan["version"]))
    assert b["id"] == post(client, "/batches", dict(SCOPE, version=plan["version"]))["id"]
    path = "/batches/" + b["id"]

    def act(a, scene="normal"):
        return post(client, path, dict(action=a, scenario=scene))

    assert act("load", "locked")["status"] == "部分失败"
    assert client.post(BASE + path, json={"action": "activate"}).status_code == 422
    assert act("retry")["status"] == "已装载"
    for scene in ["echo", "stale", "partial"]:
        assert act("verify", scene)["status"] == "验证失败"
    assert act("verify")["status"] == "已验证"
    assert act("activate")["status"] == "已启用"
    assert set(act("rollback")["receipts"].values()) == {"已撤回"}


def test_stale_template(client):
    seed(client)
    patch = client.put(BASE + "/topics/diagnosis", json={"question": "修订问题", "terms": ["诊断"]})
    assert patch.status_code == 200
    assert not client.get(BASE).json()["drafts"][0]["ready"]
    assert post(client, "/preview", SCOPE)["blockers"]


def test_no_unbounded_load():
    class Fake:
        def precheck(self, *a, **k):
            return dict(
                scope_ids={"disease_node_ids": [], "standard_ids": [], "rule_ids": []},
                blockers=[],
                warnings=[],
                counts={},
            )

        sync_service = None

    assert preview(Fake(), Scope(mode="all", codes=["I42.200"]))["blockers"]
    with pytest.raises(ValueError):
        Scope(mode="all", codes=[])


@pytest.mark.asyncio
async def test_search():
    def handle(r):
        assert "hypertrophic" in str(r.url)
        if r.url.host == "api.crossref.org":
            return httpx.Response(
                200, json={"message": {"items": [{"title": ["sample"], "DOI": "10.test/X"}]}}
            )
        return httpx.Response(
            200,
            json={
                "resultList": {
                    "result": [{"title": "sample", "id": "1", "source": "MED", "doi": "10.test/x"}]
                }
            },
        )

    class Llm:
        async def chat_json(self, q, **kw):
            assert q == "Hypertrophic cardiomyopathy: diagnosis"
            return {"keywords": "screening"}

    async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
        r = await discover("diagnosis", "both", client, Llm())
        assert len(r["results"]) == 1 and "screening" in r["query"] and not r["warnings"]
