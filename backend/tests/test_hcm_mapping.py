"""使用临时库和人工构造的陈述，不依赖现场指南。"""

import json
import sqlite3
from contextlib import contextmanager
from copy import deepcopy
import pytest
from app.services.hcm_lab.mapping import MappingEdit, mapped_snapshot, run_mapping
from app.services.hcm_lab.release import digest
from app.services.hcm_lab.workspace import LabStore, save, catalog


class Source:
    @contextmanager
    def connect(self):
        yield self.conn


@pytest.fixture
def setup(tmp_path):
    db = Source()
    db.conn = sqlite3.connect(":memory:")
    db.conn.row_factory = sqlite3.Row
    db.conn.executescript("""
        CREATE TABLE knowledge_templates(id,template_type,payload_json);
        CREATE TABLE dict_bindings(class_code,dict_code,enabled,category);
        CREATE TABLE dict_synonyms(id,category,target_code,synonym,enabled);
        CREATE TABLE nlp_lexicon_terms(category,code,term,synonyms_json);
        CREATE TABLE rule_category_configs(category);
        CREATE TABLE chunks(id,doc_id,content);
        INSERT INTO chunks VALUES ('C','D','模拟引文');
        CREATE TABLE kg_nodes(label,name,dict_code,dict_term_code);
    """)
    from app.services.hcm_lab.mapping import TARGETS

    for code in {v for v in TARGETS.values() if not v.startswith("ext.")} | {
        "CLINICAL_GUIDELINES"
    }:
        p = dict(
            node_classes=[
                dict(
                    classCode=code,
                    className=code,
                    properties=[
                        {"code": v} for v in ["name", "source_name", "evidence_text"]
                    ],
                )
            ],
            relation_templates=[
                dict(
                    sourceClassCode="Disease",
                    targetClassCode=code,
                    relationCode="DISEASE_HAS_CLINICAL_GUIDELINES"
                    if code == "CLINICAL_GUIDELINES"
                    else "test_" + code,
                )
            ],
        )
        db.conn.execute(
            "INSERT INTO knowledge_templates VALUES (?,'graph',?)",
            (code, json.dumps(p)),
        )
    with LabStore(tmp_path).transaction() as c:
        fact = save(
            c,
            "statement",
            dict(
                id="s",
                topic="diagnosis",
                verdict="采纳",
                templateVersion="v1",
                chunk="C",
                doc_id="D",
                title="模拟来源",
                quote="模拟引文",
                attributes={"标准概念": "模拟概念"},
                population="成人",
                scenario="初评",
                grade="",
                claim="测试陈述",
            ),
        )
        item = dict(data=fact, id="s", version=digest(fact))
        payload = dict(mode="research", codes=["HCM"], items=[item])
        src = dict(
            statements=[dict(fact, included=True)],
            rules=[],
            graph={},
            batch=dict(
                **payload,
                id="test",
                environment="LOCAL_SIMULATION",
                version=digest(payload),
            ),
        )
        (tmp_path / "hcm-research.json").write_text(json.dumps(src))
        yield c, db, tmp_path
    db.conn.close()


def test_mapping_versions(setup):
    c, db, path = setup
    r = run_mapping(c, db, path, commit=True)
    assert r["facts"]["s"]["relation"] == "test_ExamBasis"
    assert r["batch"]["counts"] == {"facts": 1}
    assert len(run_mapping(c, db, path, commit=True)["history"]) == 1
    edit = MappingEdit(
        version=r["version"], **deepcopy(r["options"]), simulate_release=True
    )
    edit.layers["心血管"] = ["模拟专科字段"]
    preview = run_mapping(c, db, path, edit)
    assert preview["impact"]["facts"] == ["s"] and not preview["saved"]
    assert "模拟专科字段" not in preview["specs"]["symptom"]["fields"]
    run_mapping(c, db, path, edit, True)
    assert (
        "模拟专科字段"
        in next(x for x in catalog(c) if x["id"] == "diagnosis")["fields"]
    )
    with pytest.raises(ValueError, match="已变化"):
        run_mapping(c, db, path, edit, True)


def test_stale_evidence(setup):
    c, db, path = setup
    run_mapping(c, db, path, commit=True)
    assert not mapped_snapshot(c, db, path)["mapping"]["stale"]
    db.conn.execute("DELETE FROM chunks")
    assert mapped_snapshot(c, db, path)["mapping"]["stale"]
    assert not run_mapping(c, db, path)["facts"]["s"]["eligible"]
    with pytest.raises(ValueError, match="无可演练"):
        run_mapping(c, db, path, commit=True)


def test_bindings_stay_in_domain_and_reject_duplicates(setup):
    from app.services.hcm_lab.coding import Lexicon

    c, db, path = setup
    db.conn.execute("insert into dict_bindings values ('Check','EXAM',1,'exam')")
    db.conn.executemany(
        "insert into nlp_lexicon_terms values (?,?,?,?)",
        [
            ("exam", "A", "甲检查", '["简称"]'),
            ("disease", "X", "简称", "[]"),
            ("exam", "B", "乙检查", "[]"),
        ],
    )
    assert Lexicon(db.conn, {"简称"}).resolve("Check", "简称")["match"]["code"] == "A"
    db.conn.execute("insert into dict_synonyms values (1,'exam','B','简称',1)")
    hit = Lexicon(db.conn, {"简称"}).resolve("Check", "简称")
    assert not hit["match"] and len(hit["candidates"]) == 2
    db.conn.execute("update dict_bindings set enabled=0")
    assert Lexicon(db.conn, {"简称"}).resolve("Check", "简称")["status"] == "无绑定字典"


def test_profile_and_extension_contracts(setup):
    from app.services.hcm_lab.mapping import directory
    from app.services.hcm_lab.profiles import templates, validate_template

    c, db, _ = setup
    reg = directory(db, c)
    models, relations = reg["extensionModels"], reg["relations"]
    assert len(models) == 9
    for code, schema in models.items():
        assert relations[schema["relation"]]["targetClassCode"] == code
        assert schema["statementFields"] and schema["research"]
    p = templates()
    assert len(p) == 10
    rule = dict(
        mode="all",
        topic="phenotype",
        conditions=[dict(field="静息 LVOTG 峰值", unit="mmHg", op=">=", value="30")],
    )
    assert not validate_template(p["subtype"], rule)
    assert validate_template(p["diagnosis"], rule)
    rule["conditions"][0]["field"] = "激发后 LVOTG 峰值"
    assert validate_template(p["subtype"], rule)
    rule["conditions"][0].update(field="静息 LVOTG 峰值", unit="kg")
    assert validate_template(p["subtype"], rule)


def test_graph_schema_inheritance(setup):
    from app.services.hcm_lab.graph_schema import SchemaEdit, schema, update_schema

    c, db, path = setup
    before = run_mapping(c, db, path, commit=True)
    original = schema(c, db)
    edit = SchemaEdit(version=original["version"], code="ext.Subtype",
                      name="表型分型", relation="临床分型",
                      entityFields=["简称"], relationFields=["评估方式"])
    changed = update_schema(c, db, edit)
    assert changed["version"] != original["version"]
    with pytest.raises(ValueError):
        update_schema(c, db, edit)
    after = run_mapping(c, db, path)
    assert before["version"] != after["version"]
    assert "简称" in after["registry"]["extensionModels"]["ext.Subtype"]["fields"]
    assert "评估方式" in after["specs"]["phenotype"]["fields"]
    assert after["registry"]["relations"]["HCM_HAS_SUBTYPE"]["relationName"] == "临床分型"
    assert mapped_snapshot(c, db, path)["mapping"]["stale"]
    invalid = MappingEdit(version=after["version"], **deepcopy(after["options"]))
    invalid.targets["epi"] = "ext.Subtype"
    with pytest.raises(ValueError, match="上层"):
        run_mapping(c, db, path, invalid)
