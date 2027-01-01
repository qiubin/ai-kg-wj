from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest
from app.api.knowledge import tag_rules as tags
from app.api.knowledge import clinical_lab as lab
from app.db.database import Database, get_db


@pytest.fixture
def api(tmp_path, monkeypatch):
    db = Database(tmp_path / "tag.db")
    app = FastAPI()
    app.include_router(tags.router)
    app.dependency_overrides[get_db] = lambda: db
    calls = []

    def upstream(endpoint, body):
        calls.append(endpoint)
        if endpoint == "getTagClassDictTree":
            return {"records": [dict(tagClassId="01", tagClassName="人群")]}
        if endpoint == "getTagList":
            n = body["page"]["pageNumber"]
            return dict(
                totalRow=2,
                totalPage=2,
                records=[
                    dict(
                        tagId=str(n),
                        tagName="分类" + str(n),
                        tagCode="t" + str(n),
                        tagClassCode="01",
                    )
                ],
            )
        if endpoint == "getTagDetail":
            k = body["tagId"]
            return dict(
                records=[
                    dict(
                        tagId=k,
                        tagValueInfoList=[
                            dict(
                                tagValueId="450166105098141696",
                                tagValueCode="A",
                                tagValueName="甲",
                            ),
                            dict(tagValueId="2", tagValueCode="B", tagValueName="乙"),
                        ]
                        if k == "1"
                        else [],
                    )
                ]
            )
        assert endpoint == "getPatientTagResultInfo"
        assert body == dict(
            patientId=body["patientId"],
            patientName="",
            tagValueCode="",
            tagValueName="",
            tagId=[],
            tagName="",
            keyWord="",
            page=dict(pageNumber=1, pageSize=10),
        )
        return dict(records=[dict(patientId="TEST", tagId="1", tagValueCode="A")])

    def invoke(payload, path):
        def evaluate(n):
            if "children" in n:
                return (all if n["gate"] == "and" else any)(
                    evaluate(i) for i in n["children"]
                )
            v = payload["facts"].get(n["field"])
            return v is not None and ((v == n["value"]) == (n["operator"] == "=="))

        return dict(version="v", drl="compiled", matched=evaluate(payload["tree"]))

    monkeypatch.setattr(tags, "CACHE", {})
    monkeypatch.setattr(tags, "post", upstream)
    monkeypatch.setattr(lab.engine, "invoke", invoke)
    client = TestClient(app, base_url="http://testserver/tag-rules/")
    return client, calls


def rule():
    return dict(
        code="DEMO",
        actor="author",
        title="test",
        action="show",
        tree=dict(
            gate="or",
            children=[
                dict(field="1", operator="==", value="450166105098141696"),
                dict(field="2", operator="==", value="__present__"),
            ],
        ),
    )


def test_tag_rules(api):
    c, calls = api
    remote_tags = [t for t in c.get("catalog").json()["tags"] if t.get("source") != "local"]
    assert len(remote_tags) == 2
    assert calls.count("getTagList") == 2
    seq = c.post("rules", json=rule()).json()["seq"]
    assert "getPatientTagResultInfo" not in calls
    assert c.post("rules", json=rule()).status_code == 409

    def run(mode, **kw):
        return c.post("execute", json=dict(seq=seq, mode=mode, **kw))

    assert run("manual", values={}).json()["status"] == "INSUFFICIENT_DATA"
    assert run("manual", values={"2": ["__present__"]}).json()["action"] == "show"
    assert run("manual", values={"1": ["invalid"]}).status_code == 422
    assert (
        run("payload", records=[dict(tagCode="t1", tagValueName="甲")]).json()["status"]
        == "HIT"
    )
    assert run("payload", records=[dict(tagId="1", tagValueId="3")]).status_code == 422
    assert (
        run("payload", records=[dict(patientId="1"), dict(patientId="2")]).status_code
        == 422
    )
    assert run("patient", patientId="").status_code == 422
    assert run("patient", patientId="OTHER").status_code == 502
    response = run("patient", patientId="TEST")
    assert response.json()["status"] == "HIT"
    assert response.headers["cache-control"] == "no-store"
    assert "TEST" not in c.get("rules").text
    assert run("patient", patientId="TEST", values={"1": ["2"]}).status_code == 422


def test_invalid_draft_and_negative(api):
    c, _ = api
    data = rule()
    assert c.post("rules", json=data | {"patientId": "X"}).status_code == 422
    node = data["tree"]["children"][0]
    data["tree"]["children"] = [node]
    node["operator"] = ">"
    assert c.post("rules", json=data).status_code == 422
    node["operator"] = "!="
    seq = c.post("rules", json=data).json()["seq"]
    for xs, status in [
        ([], "INSUFFICIENT_DATA"),
        (["2"], "HIT"),
        (["2", node["value"]], "NO_MATCH"),
    ]:
        assert (
            c.post(
                "execute", json=dict(seq=seq, mode="manual", values={"1": xs})
            ).json()["status"]
            == status
        )


def test_dictionary_fallback_only(api, monkeypatch, tmp_path):
    c, _ = api
    monkeypatch.setenv("SDMS_DICT_DIR", str(tmp_path))
    assert c.get("detail/1").status_code == 200
    tags.CACHE.clear()

    def unavailable(*args):
        raise tags.HTTPException(502, "offline")

    monkeypatch.setattr(tags, "post", unavailable)
    assert c.get("catalog").json()["offline"]
    assert c.get("detail/1").json()["offline"]
    assert c.get("detail/2").status_code == 502


def test_patient_object_id_and_pagination(api, monkeypatch):
    c, _ = api
    seq = c.post("rules", json=rule()).json()["seq"]

    def upstream(endpoint, body):
        assert endpoint == "getPatientTagResultInfo"
        assert body["page"]["pageSize"] == 10
        row = dict(objectId="TEST", tagId="1", tagValueCode="A")
        batch = (
            [dict(row, deleteFlag=True)] * 9 + [dict(row, businessExpireFlag=True)]
            if body["page"]["pageNumber"] == 1
            else [row]
        )
        return dict(records=batch, totalRow=11, totalPage=2)

    monkeypatch.setattr(tags, "post", upstream)
    out = c.post("execute", json=dict(seq=seq, mode="patient", patientId="TEST")).json()
    assert (
        out["status"] == "HIT" and out["recordCount"] == 11 and out["mappedCount"] == 1
    )
    assert out["trace"][0]["actual"] == ["甲"]
    assert (
        c.post(
            "execute", json=dict(seq=seq, mode="patient", patientId="OTHER")
        ).status_code
        == 502
    )
    assert (
        c.post(
            "execute",
            json=dict(
                seq=seq,
                mode="payload",
                records=[dict(objectId="A"), dict(objectId="B")],
            ),
        ).status_code
        == 422
    )


def test_query_before_drools_no_stale_patient(api, monkeypatch):
    c, _ = api
    seq = c.post("rules", json=rule()).json()["seq"]
    order = []
    invoke = lab.engine.invoke

    def fetch(endpoint, body):
        order.append(("query", body["patientId"]))
        if body["patientId"] == "offline":
            raise tags.HTTPException(502, "offline")
        return dict(
            records=[dict(objectId=body["patientId"], tagId="1", tagValueCode="A")]
        )

    def evaluate(payload, path):
        order.append(("rules", len(payload["facts"])))
        return invoke(payload, path)

    monkeypatch.setattr(tags, "post", fetch)
    monkeypatch.setattr(lab.engine, "invoke", evaluate)

    def run(patient):
        return c.post(
            "execute", json={"mode": "patient", "seq": seq, "patientId": patient}
        )

    assert run(" 00123 ").json()["status"] == "HIT"
    assert run("offline").status_code == 502
    assert run("  ").status_code == 422
    assert order == [("query", "00123"), ("rules", 1), ("query", "offline")]


def test_saved_revision_switches_execution_without_changing_history(api):
    c, _ = api
    data = rule()
    data["tree"]["children"] = data["tree"]["children"][:1]
    original = c.post("rules", json=data).json()["seq"]
    data["tree"]["children"][0]["operator"] = "!="
    updated = c.post("rules", json=data | {"previous": original}).json()["seq"]
    assert [row["seq"] for row in c.get("rules").json()] == [updated, original]
    for seq, expected in [(updated, "NO_MATCH"), (original, "HIT")]:
        result = c.post(
            "execute", json=dict(seq=seq, mode="patient", patientId="TEST")
        ).json()
        assert result["seq"] == seq
        assert result["status"] == expected


def test_recommendations_and_dicts(api):
    c, _ = api
    dicts = c.get("dicts").json()
    assert {d["key"] for d in dicts} >= {"order", "education", "referral"}
    order_item = next(d for d in dicts if d["key"] == "order")["items"][0]

    data = rule()
    data["tree"]["children"] = data["tree"]["children"][:1]
    data["recommend"] = [
        dict(dict="order", id=order_item["id"], note="首次筛查建议")
    ]
    seq = c.post("rules", json=data).json()["seq"]

    hit = c.post("execute", json=dict(seq=seq, mode="patient", patientId="TEST")).json()
    assert hit["status"] == "HIT"
    assert len(hit["recommendations"]) == 1
    assert hit["recommendations"][0]["id"] == order_item["id"]
    assert hit["recommendations"][0]["dictLabel"] == "推荐医嘱"
    assert hit["recommendations"][0]["note"] == "首次筛查建议"

    miss = c.post(
        "execute", json=dict(seq=seq, mode="manual", values={"1": ["2"]})
    ).json()
    assert miss["status"] == "NO_MATCH"
    assert miss["recommendations"] == []

    bad = rule()
    bad["code"] = "BAD_REC"
    bad["recommend"] = [dict(dict="order", id="NOT_EXIST")]
    assert c.post("rules", json=bad).status_code == 422

    dup = rule()
    dup["code"] = "DUP_REC"
    dup["recommend"] = [
        dict(dict="order", id=order_item["id"]),
        dict(dict="order", id=order_item["id"]),
    ]
    assert c.post("rules", json=dup).status_code == 422


def test_display_position_and_action_form_contract(api):
    c, _ = api
    data = rule()
    data["code"] = "CONTRACT_DEMO"
    data["tree"]["children"] = data["tree"]["children"][:1]
    data["displayPosition"] = "top_banner"
    data["actionForm"] = "block"
    data["secondaryActionForm"] = "inline_bubble"
    data["severity"] = "escalate"
    data["uiNode"] = "住院医嘱"
    data["triggerTiming"] = "保存或提交前"
    data["mutePolicy"] = "忽略 3 次后自动降级"
    seq = c.post("rules", json=data).json()["seq"]

    hit = c.post("execute", json=dict(seq=seq, mode="patient", patientId="TEST")).json()
    assert hit["status"] == "HIT"
    assert hit["displayPosition"] == "top_banner"
    assert hit["actionForm"] == "block"
    assert hit["secondaryActionForm"] == "inline_bubble"
    assert hit["severity"] == "escalate"
    assert hit["uiNode"] == "住院医嘱"
    assert hit["triggerTiming"] == "保存或提交前"
    assert hit["mutePolicy"] == "忽略 3 次后自动降级"

    miss = c.post(
        "execute", json=dict(seq=seq, mode="manual", values={"1": ["2"]})
    ).json()
    assert miss["status"] == "NO_MATCH"
    assert miss["displayPosition"] is None
    assert miss["actionForm"] is None

    bad_pos = dict(data, code="BAD_POS", displayPosition="left_side")
    assert c.post("rules", json=bad_pos).status_code == 422
    bad_form = dict(data, code="BAD_FORM", actionForm="unknown")
    assert c.post("rules", json=bad_form).status_code == 422


def test_local_condition_dicts(api):
    c, calls = api
    cat = c.get("catalog").json()
    assert any(x["id"] == "local:context" for x in cat["categories"])
    dept_tag = next(t for t in cat["tags"] if t["id"] == "local:dept")
    assert dept_tag["source"] == "local"

    before = len(calls)
    dept_detail = c.get("detail/local:dept").json()
    assert len(calls) == before
    assert dept_detail["options"][0]["id"] == "DEPT_CARDIO"

    data = rule()
    data["code"] = "DEPT_DEMO"
    data["tree"] = dict(
        gate="and",
        children=[
            dict(field="1", operator="==", value="450166105098141696"),
            dict(field="local:dept", operator="==", value="DEPT_CARDIO"),
        ],
    )
    seq = c.post("rules", json=data).json()["seq"]

    hit = c.post(
        "execute",
        json=dict(
            seq=seq,
            mode="patient",
            patientId="TEST",
            context={"local:dept": ["DEPT_CARDIO"]},
        ),
    ).json()
    assert hit["status"] == "HIT"
    assert hit["trace"][1]["source"] == "local"

    wrong_dept = c.post(
        "execute",
        json=dict(
            seq=seq,
            mode="patient",
            patientId="TEST",
            context={"local:dept": ["DEPT_RESP"]},
        ),
    ).json()
    assert wrong_dept["status"] == "NO_MATCH"

    missing_dept = c.post(
        "execute", json=dict(seq=seq, mode="patient", patientId="TEST")
    ).json()
    assert missing_dept["status"] == "INSUFFICIENT_DATA"

    bad_ctx = c.post(
        "execute",
        json=dict(
            seq=seq,
            mode="patient",
            patientId="TEST",
            context={"1": ["450166105098141696"]},
        ),
    )
    assert bad_ctx.status_code == 422


def test_delete_rule_removes_all_versions(api):
    c, _ = api
    first = c.post("rules", json=rule()).json()["seq"]
    second = c.post("rules", json=rule() | {"previous": first}).json()["seq"]
    other = c.post("rules", json=rule() | {"code": "OTHER"}).json()["seq"]
    assert c.delete("rules/999").status_code == 404
    assert c.delete(f"rules/{first}").status_code == 409
    assert c.delete(f"rules/{other}").status_code == 200
    assert [row["seq"] for row in c.get("rules").json()] == [second, first]
    removed = c.delete(f"rules/{second}")
    assert removed.json()["versions"] == 2
    assert c.get("rules").json() == []
    assert (
        c.post("execute", json=dict(seq=second, mode="manual", values={})).status_code
        == 404
    )
    reused = c.post("rules", json=rule()).json()["seq"]
    assert reused > other


def test_dict_management_crud_and_snapshot(api):
    c, _ = api
    # Create a new action dict category and item
    assert (
        c.post(
            "dicts",
            json=dict(key="nursing_plan", label="护理计划", actionType="task"),
        ).status_code
        == 200
    )
    assert (
        c.post(
            "dicts/nursing_plan/items",
            json=dict(
                id="NUR001",
                code="NUR-FALL",
                name="防跌倒护理措施",
                category="护理",
                detail="床头悬挂标识",
                actionType="task",
                execMode="manual_confirm",
                requireReason=False,
            ),
        ).status_code
        == 200
    )
    data = rule()
    data["code"] = "NUR_DEMO"
    data["tree"]["children"] = data["tree"]["children"][:1]
    data["recommend"] = [dict(dict="nursing_plan", id="NUR001", note="入院评估")]
    seq = c.post("rules", json=data).json()["seq"]

    # Disable the item -> new rule fails with 422, old saved rule still hits with snapshot
    assert (
        c.post(
            "dicts/nursing_plan/items",
            json=dict(
                id="NUR001",
                code="NUR-FALL",
                name="防跌倒护理措施",
                category="护理",
                detail="床头悬挂标识",
                actionType="task",
                execMode="manual_confirm",
                requireReason=False,
                enabled=False,
            ),
        ).status_code
        == 200
    )
    bad = dict(data, code="NUR_DEMO_2")
    assert c.post("rules", json=bad).status_code == 422
    hit = c.post("execute", json=dict(seq=seq, mode="patient", patientId="TEST")).json()
    assert hit["status"] == "HIT"
    assert hit["recommendations"][0]["id"] == "NUR001"

    assert c.delete("dicts/nursing_plan/items/NUR001").status_code == 200
    assert c.delete("dicts/nursing_plan/items/NUR001").status_code == 404

    assert (
        c.post(
            "local-dicts",
            json=dict(id="local:ward", label="病区", code="WARD", description="测试病区"),
        ).status_code
        == 200
    )
    assert (
        c.post(
            "local-dicts/local:ward/options",
            json=dict(id="WARD_01", code="W01", name="心内一病区"),
        ).status_code
        == 200
    )
    assert c.get("detail/local:ward").json()["options"][0]["name"] == "心内一病区"
    assert c.delete("local-dicts/local:ward/options/WARD_01").status_code == 200
