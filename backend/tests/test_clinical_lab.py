from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.knowledge import clinical_lab as lab
from app.db.database import Database, get_db
from app.services import clinical_drools, hcm_golden_rules
from app.services.clinical_facts import extract, group, templates


@pytest.fixture
def api(tmp_path):
    db = Database(tmp_path / "lab.db")
    app = FastAPI()
    app.dependency_overrides[get_db] = lambda: db
    app.include_router(lab.router)
    return TestClient(app, base_url="http://testserver/clinical-lab/")


@pytest.mark.parametrize(
    "text,key,expected",
    [
        ("父亲确诊肥厚型心肌病。", "hcm_family_history", True),
        ("母亲疑似HCM。", "hcm_family_history", None),
        ("父亲否认HCM，母亲病史不详。", "hcm_family_history", None),
        ("自述无晕厥。", "unexplained_syncope", False),
        ("不明原因晕厥。", "unexplained_syncope", True),
        ("曾有晕厥。", "unexplained_syncope", None),
        ("最大室壁厚度为 15 mm", "max_lv_wall_thickness_mm", 15),
        ("静息压差 25 mmHg，运动后压差 45 mmHg。", "exercise_lvotg_mmhg", 45),
        ("LVEF 50%", "lvef_percent", 50),
        ("既往确诊肥厚型心肌病。", "confirmed_hcm", True),
        ("不能排除房颤", "clinical_atrial_fibrillation", None),
    ],
)
def test_candidates(text, key, expected):
    data = group(extract(text, templates()), {})
    ev = data[key]["evidence"][0]
    assert text[ev["start"] : ev["end"]] == ev["quote"]
    assert ev["value"] == expected


def test_conflict_and_history(api):
    doc = dict(text="父亲确诊肥厚型心肌病。入院记录：确诊房颤。\n复查：否认房颤。")
    rows = api.post("extract", json=doc).json()
    assert "confirmed_hcm" not in rows
    assert rows["clinical_atrial_fibrillation"]["state"] == "CONFLICT"
    assert (
        api.post(
            "confirm",
            json=doc
            | dict(
                field="clinical_atrial_fibrillation",
                value=None,
                actor="A",
                reason="冲突",
            ),
        ).status_code
        == 200
    )
    history = api.get("catalog").json()["reviews"]
    assert len(history) == 1 and "房颤" not in str(history)
    assert api.post("extract", json=dict(text="未记录高血压。")).json() == {}
    assert (
        api.post(
            "extract",
            json=dict(text="房颤", inputs={"clinical_atrial_fibrillation": False}),
        ).json()["clinical_atrial_fibrillation"]["state"]
        == "CONFLICT"
    )


def test_template_version(api):
    value = dict(
        field="clinical_atrial_fibrillation", actor="A", terms=["AF"], section="病史"
    )
    assert api.post("templates", json=value).status_code == 200
    assert api.post("templates", json=value).status_code == 409
    assert not api.post("extract", json={"text": "检查：AF"}).json()
    assert api.post("extract", json={"text": "病史：AF"}).json()


def test_version_mismatch(monkeypatch):
    monkeypatch.setattr(
        clinical_drools, "invoke", lambda data: {"results": [], "version": "old"}
    )
    with pytest.raises(lab.HTTPException) as exc:
        clinical_drools.evaluate({})
    assert exc.value.status_code == 503
    assert not clinical_drools.evaluate({}, [])["results"]


def test_drafts_and_conflicts(api, monkeypatch):
    monkeypatch.setattr(
        clinical_drools, "invoke", lambda *args: dict(version="v1", matched=True)
    )
    monkeypatch.setattr(clinical_drools, "evaluate", lambda inputs: {})
    draft = dict(
        pack="AAA",
        code="CHECK",
        gate="and",
        items=[dict(field="age_years", operator=">=", value=18)],
        action="test",
        source="synthetic",
        target="review",
        direction="allow",
    )
    for pack, direction in (("AAA", "allow"), ("BBB", "avoid")):
        edit = dict(
            draft=draft | dict(pack=pack, direction=direction),
            save=True,
            actor="writer",
            inputs={"age_years": 18},
        )
        seq = api.post("canvas", json=edit).json()["seq"]
        assert api.post("canvas", json=edit).status_code == 409
        decision = dict(
            name=pack + "/CHECK", previous=seq, status="enabled", actor="writer"
        )
        assert api.post("packs", json=decision).status_code == 409
        enabled = api.post("packs", json=decision | dict(actor="QA")).json()
    assert api.post("simulate", json={"packs": ["AAA", "BBB"]}).json()["conflicts"] == [
        ["AAA/CHECK", "BBB/CHECK"]
    ]
    assert (
        api.post(
            "packs",
            json=decision | dict(actor="QA", previous=enabled, status="withdrawn"),
        ).status_code
        == 200
    )
    assert not api.post("simulate", json={"packs": ["AAA", "BBB"]}).json()["conflicts"]
    assert (
        api.post(
            "canvas",
            json={
                "draft": draft
                | dict(items=[dict(field="bad", operator="==", value=True)])
            },
        ).status_code
        == 422
    )


def test_model_contract(api, monkeypatch):
    monkeypatch.setattr(
        hcm_golden_rules,
        "bind_and_persist_hcm_golden_rules",
        lambda db: [
            dict(
                id="HCM-G01",
                bound_quotes=[dict(quote="合成依据", doc_id="document")],
                required_inputs=["confirmed_hcm"],
                bound_edges=[],
            )
        ],
    )

    class Local:
        def __init__(self, *args):
            pass

        def endpoint(self):
            return SimpleNamespace(base_url="http://127.0.0.1")

        async def chat_json(self, text, system):
            assert "合成依据" in text
            return dict(
                gate="and",
                items=[dict(field="confirmed_hcm", operator="==", value=False)],
                target="review",
                direction="allow",
                action="check",
            )

    monkeypatch.setattr(lab, "LLMClient", Local)
    monkeypatch.setattr(
        clinical_drools, "invoke", lambda *args: dict(version="v1", matched=False)
    )
    reply = api.post("suggest", json=dict(rule_id="HCM-G01", pack="AAA", code="CHECK"))
    assert reply.status_code == 200
    assert not api.get("catalog").json()["packs"]


def test_cross_pack_fields(api, monkeypatch):
    definition = dict(
        key="ext_sbp",
        label="收缩压",
        actor="test",
        source="生命体征",
        type="number",
        unit="mmHg",
    )
    assert api.post("definitions", json=definition).status_code == 200
    assert api.post("definitions", json=definition).status_code == 409
    assert api.get("catalog").json()["fields"]["ext_sbp"]["unit"] == "mmHg"
    assert api.post("simulate", json=dict(inputs=dict(ext_sbp=True))).status_code == 422
    assert (
        api.post(
            "simulate", json=dict(inputs=dict(ext_sbp=123), units=dict(ext_sbp="kPa"))
        ).status_code
        == 422
    )
    monkeypatch.setattr(
        clinical_drools, "evaluate", lambda inputs: dict(received=inputs)
    )
    assert (
        api.post("simulate", json=dict(inputs=dict(ext_sbp=123))).json()["received"]
        == {}
    )


def test_guideline_compiler():
    rows = lab.guideline_conditions(
        "静息时LVOTG\n>100 mmHg，低血压时，维拉帕米",
        ["active_verapamil_order", "resting_lvotg_mmhg"],
    )
    assert rows[1] == dict(field="resting_lvotg_mmhg", operator=">", value=100)


def test_local_model_quote_integrity(api, monkeypatch):
    class Model:
        address = "https://example.invalid"
        quote = "房颤"

        def __init__(self, *args):
            pass

        def endpoint(self):
            return SimpleNamespace(base_url=self.address)

        async def chat_json(self, text, system):
            return {"items": [dict(index=0, quote=self.quote, note="test")]}

    monkeypatch.setattr(lab, "LLMClient", Model)
    data = dict(text="房颤")
    assert api.post("semantic", json=data).status_code == 409
    Model.address = "http://127.0.0.1"
    assert api.post("semantic", json=data).json()[0]["start"] == 0
    Model.quote = "已确诊房颤"
    assert api.post("semantic", json=data).status_code == 422


def test_group_rule_lifecycle(api, monkeypatch):
    def invoke(payload, path):
        assert path == "/canvas"
        hit = all(
            payload["facts"].get(i["field"]) == i["value"] for i in payload["items"]
        )
        return dict(version="v", matched=hit, canvas={}, drl="test")

    monkeypatch.setattr(clinical_drools, "invoke", invoke)

    def group(key, scope=False):
        return dict(
            scope=scope, gate="and", items=[dict(field=key, operator="==", value=True)]
        )

    draft = dict(
        pack="HCM",
        code="G12",
        gate="or",
        groups=[
            group("confirmed_hcm", True),
            group("active_verapamil_order"),
            group("clinical_atrial_fibrillation"),
        ],
        action="test",
        source="sandbox",
        direction="allow",
        target="test",
    )

    def run(inputs, **kw):
        return api.post("canvas", json=dict(draft=draft, inputs=inputs, **kw))

    assert run({}).json()["missing_fields"] == ["confirmed_hcm"]
    assert run(dict(confirmed_hcm=False)).json()["status"] == "NOT_APPLICABLE"
    inputs = dict(confirmed_hcm=True, active_verapamil_order=True)
    assert run(inputs).json()["matched"]
    draft["gate"] = "and"
    assert run(inputs).json()["status"] == "INSUFFICIENT_DATA"
    seq = run(inputs, save=True, actor="editor").json()["seq"]
    assert run(inputs, save=True, actor="editor").status_code == 409
    assert (
        api.get("catalog").json()["packs"][0]["payload"]["draft"]["groups"]
        == draft["groups"]
    )
    assert (
        api.post(
            "packs",
            json=dict(name="HCM/G12", actor="QA", status="enabled", previous=seq),
        ).status_code
        == 200
    )
    draft["groups"] = []
    assert run(inputs).status_code == 422


def test_configuration_templates(api, monkeypatch):
    monkeypatch.setattr(
        clinical_drools,
        "invoke",
        lambda payload, path: dict(
            version="test", matched=False, canvas={}, drl="test"
        ),
    )
    monkeypatch.setattr(
        clinical_drools, "evaluate", lambda *args: {"scd_calculator": {}}
    )
    data = api.get("condition-editor").json()
    assert set(data["templates"]) == {f"HCM-G{i:02}" for i in range(1, 16)}
    for origin, template in data["templates"].items():
        draft = dict(
            pack="HCM",
            code=origin[4:],
            origin=origin,
            target="review",
            direction="allow",
            source=origin,
            action=origin,
            **template,
        )
        response = api.post("canvas", json=dict(draft=draft, inputs={}))
        assert response.status_code == 200, (origin, response.text)
        assert "0" in response.json()["branches"]


def test_nested_history_and_missing(api, monkeypatch):
    def invoke(payload, path):
        assert path == "/canvas"
        facts = payload["facts"]
        return dict(
            version="nested",
            canvas={},
            drl="test",
            matched=bool(
                facts.get("confirmed_hcm")
                and (facts.get("hcm_family_history") or facts.get("scd_family_history"))
            ),
        )

    monkeypatch.setattr(clinical_drools, "invoke", invoke)

    def leaf(k):
        return dict(field=k, operator="==", value=True)

    inner = dict(
        gate="or", children=[leaf("hcm_family_history"), leaf("scd_family_history")]
    )
    tree = dict(gate="and", children=[leaf("confirmed_hcm"), inner])
    draft = dict(
        tree=tree,
        pack="HCM",
        code="TEST",
        action="test",
        source="test",
        target="review",
        direction="allow",
    )

    def run(**kwargs):
        return api.post("canvas", json=dict(draft=draft, **kwargs))

    assert run(inputs={"confirmed_hcm": False}).json()["status"] == "NO_MATCH"
    assert run(inputs={"confirmed_hcm": True}).json()["missing_fields"] == [
        "hcm_family_history",
        "scd_family_history",
    ]
    inputs = dict(confirmed_hcm=True, scd_family_history=True)
    saved = run(inputs=inputs, actor="editor", save=True).json()
    assert saved["status"] == "HIT"
    assert (
        api.get("condition-editor").json()["history"][-1]["payload"]["draft"]["tree"]
        == tree
    )
    assert run(inputs=inputs, actor="editor", save=True).status_code == 409
    assert (
        api.post(
            "packs",
            json=dict(
                name="HCM/TEST", actor="qa", status="enabled", previous=saved["seq"]
            ),
        ).status_code
        == 200
    )
    inner["children"] = []
    assert run(inputs={}).status_code == 422
    inner["children"] = [leaf("unknown")]
    assert run(inputs={}).status_code == 422
    inner["children"] = [leaf("confirmed_hcm")]
    for _ in range(8):
        draft["tree"] = dict(gate="and", children=[draft["tree"]])
    assert run(inputs={}).status_code == 422
