"""End-to-end sandbox smoke tests using the live JVM and an ephemeral database."""
import sys
import tempfile
from pathlib import Path

from fastapi import FastAPI
from fastapi.testclient import TestClient

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"backend"))
from app.api.knowledge.clinical_lab import router
from app.db.database import Database, get_db

def main(path):
    db=Database(path)
    app=FastAPI()
    app.include_router(router)
    app.dependency_overrides[get_db]=lambda:db
    client=TestClient(app,base_url="http://testserver/clinical-lab/")

    def post(route,**data):
        res=client.post(route,json=data)
        assert res.status_code==200,res.text[:350]
        return res.json()

    doc=dict(text="患者父亲确诊肥厚型心肌病。本人否认晕厥。",inputs={"confirmed_hcm":False})
    assert post("extract",**doc)["hcm_family_history"]["suggestion"]
    confirmed=post("confirm",**doc,field="hcm_family_history",value=True,actor="QA",reason="合成样例")
    assert post("simulate",inputs={**doc["inputs"],confirmed["field"]:confirmed["value"]})["results"][0]["status"]=="HIT"
    post("definitions",key="ext_pressure",type="number",unit="mmHg",label="合成压力",source="测试",actor="QA")
    items=[dict(field="ext_pressure",operator=">=",value=90),dict(field="confirmed_hcm",operator="==",value=True)]
    for pack,direction in (("DEMO1","allow"),("DEMO2","avoid")):
        draft=dict(pack=pack,code="CHECK",direction=direction,target="audit",action="测试",gate="and",source="示例",items=items)
        for p,status in [({}, "INSUFFICIENT_DATA"),({"ext_pressure":88},"NO_MATCH"),({"ext_pressure":91,"confirmed_hcm":True},"HIT")]:
            assert post("canvas",draft=draft,inputs=p)["status"]==status
        seq=post("canvas",draft=draft,save=True,actor="A")["seq"]
        latest=post("packs",name=pack+"/CHECK",previous=seq,status="enabled",actor="B")
    data=dict(inputs={"confirmed_hcm":True,"ext_pressure":91},packs=["DEMO1","DEMO2"])
    assert post("simulate",**data)["conflicts"]==[["DEMO1/CHECK","DEMO2/CHECK"]]
    post("packs",name="DEMO2/CHECK",previous=latest,status="withdrawn",actor="QA")
    assert not post("simulate",**data)["conflicts"]
    print("PASS: chart, extraction, review, custom fact, canvas, activation, conflict, withdrawal")

if __name__=="__main__":
    with tempfile.TemporaryDirectory() as tmp:
        main(Path(tmp)/"sandbox.db")
