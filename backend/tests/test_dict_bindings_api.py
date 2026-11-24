# -*- coding: utf-8 -*-
"""字典绑定页面接口 + 节点改码联动回归。

覆盖：
1. GET /dict-bindings 载荷（行 / 类别汇总 / 未绑定类 / 下拉选项）；
2. PUT 新增类绑定、同类别字典身份一起改写；
3. 校验（非法 category、内置行不可删、自建行可删）；
4. 节点改码时 dict_code 跟着换（挂错码的修复路径）。
"""

from __future__ import annotations

import tempfile
import uuid
from pathlib import Path

import pytest

from app.core.config import Settings
from app.db.database import Database
from app.services import dict_bindings
from app.services.knowledge_center_service import KnowledgeCenterService


@pytest.fixture
def env():
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        settings = Settings(
            _env_file=None, data_dir=root, sqlite_path=root / "kb.db",
            upload_dir=root / "uploads", parsed_dir=root / "parsed",
        )
        db = Database(root / "kb.db")
        service = KnowledgeCenterService(db, settings)
        dict_bindings.invalidate_cache()
        # 生产默认 2s 节流；测试里关掉，改表立即可见。
        original = dict_bindings._REFRESH_SECONDS
        dict_bindings._REFRESH_SECONDS = 0
        yield db, service
        dict_bindings._REFRESH_SECONDS = original
        dict_bindings.invalidate_cache()


def _client(service):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from app.api.knowledge import get_knowledge_center_service, router

    app = FastAPI()
    app.include_router(router, prefix="/api")
    app.dependency_overrides[get_knowledge_center_service] = lambda: service
    return TestClient(app)


def test_list_payload_shape(env):
    db, service = env
    with db.connect() as conn:
        conn.executemany(
            "INSERT INTO kg_node_classes(id, template_id, class_code, class_name, payload_json, created_at) "
            "VALUES (?, 'tpl', ?, ?, '{}', 'x')",
            [
                ("nc1", "Disease", "疾病"),
                ("nc2", "Component", "组分"),
                ("nc3", "TREATMENT_PALN", "治疗方案"),
            ],
        )

    with _client(service) as client:
        data = client.get("/api/knowledge/dict-bindings").json()

    assert len(data["bindings"]) == len(dict_bindings.BUILTIN_BINDINGS)
    disease = next(b for b in data["bindings"] if b["class_code"] == "Disease")
    assert (disease["category"], disease["dict_code"]) == ("disease", "ICD10_DICT")
    assert disease["matchable"] is True and disease["source"] == "builtin"
    assert disease["in_graph"] is True
    # 历史别名（图谱元模型里没有这个类）
    assert next(b for b in data["bindings"] if b["class_code"] == "Medication")["in_graph"] is False

    categories = {c["category"]: c for c in data["categories"]}
    assert set(categories["disease"]["classes"]) == {"Disease", "StandardDiagnosis", "Complication"}
    assert categories["exam_basis"]["matchable"] is False
    assert categories["exam_basis"]["local_matchable"] is True
    assert categories["tcm"]["matchable"] is True
    assert categories["tcm"]["dict_code"] == "TCM_KNOWLEDGE"
    assert categories["tcm"]["source_kind"] == "oracle_knowledge"

    # 元模型里有、绑定表里没有的类 = 不挂码（缺码属正常）
    unbound_codes = {u["class_code"] for u in data["unbound"]}
    assert {"Component", "TREATMENT_PALN"} <= unbound_codes
    assert "Disease" not in unbound_codes

    assert data["options"]["categories"], "类别下拉不能为空"
    assert any(i["dict_code"] == "ICD10_DICT" for i in data["options"]["identities"])
    assert any(i["dict_code"] == "TCM_KNOWLEDGE" for i in data["options"]["identities"])
    # 统计口径自洽（干净库会自带内置依据类，不写死绝对数量）
    assert data["stats"]["graph_classes"] == len(unbound_codes) + data["stats"]["bound_classes"]
    assert data["stats"]["unbound_classes"] == len(unbound_codes)


def test_upsert_new_class_and_delete(env):
    _db, service = env
    with _client(service) as client:
        created = client.put(
            "/api/knowledge/dict-bindings/Component",
            json={"category": "tcm", "enabled": True},
        )
        assert created.status_code == 200, created.text
        row = created.json()
        assert row["source"] == "user" and row["category"] == "tcm"
        # 未显式传 dict_code 时自动继承 tcm 类别的 TCM_KNOWLEDGE（K_KNOWLEDGE TYPE=24）
        assert row["dict_code"] == "TCM_KNOWLEDGE" and row["matchable"] is True
        assert row["affected_siblings"] == 0

        listing = client.get("/api/knowledge/dict-bindings").json()
        assert "Component" in {b["class_code"] for b in listing["bindings"]}
        assert "Component" not in {u["class_code"] for u in listing["unbound"]}

        # 内置行不可删；自建行可删。
        assert client.delete("/api/knowledge/dict-bindings/Disease").status_code == 400
        assert client.delete("/api/knowledge/dict-bindings/Component").status_code == 200
        assert client.delete("/api/knowledge/dict-bindings/Component").status_code == 404


def test_update_category_identity_endpoint_and_disabled_category_stats(env):
    _db, service = env
    with _client(service) as client:
        res = client.put(
            "/api/knowledge/dict-bindings/categories/disease",
            json={"dict_code": "KNOWLEDGE_DISEASE"},
        )
        assert res.status_code == 200, res.text
        body = res.json()
        assert body["dict_table"] == "K_DISEASE_DICT"
        assert set(body["affected_classes"]) == {"Disease", "StandardDiagnosis", "Complication"}

        # 停用 symptom 类别下唯一类后，categories 汇总中 matchable 必须变为 False
        client.put("/api/knowledge/dict-bindings/Symptom", json={"category": "symptom", "enabled": False})
        listing = client.get("/api/knowledge/dict-bindings").json()
        symptom_cat = next(c for c in listing["categories"] if c["category"] == "symptom")
        assert symptom_cat["matchable"] is False
        assert symptom_cat["enabled_classes"] == []
        assert symptom_cat["disabled_classes"] == ["Symptom"]


def test_invalid_category_rejected(env):
    _db, service = env
    with _client(service) as client:
        bad = client.put(
            "/api/knowledge/dict-bindings/Component",
            json={"category": "中医 方剂"},
        )
        assert bad.status_code == 400
        bad_code = client.put(
            "/api/knowledge/dict-bindings/中 文类",
            json={"category": "tcm"},
        )
        assert bad_code.status_code == 400


def test_identity_change_propagates_within_category(env):
    _db, service = env
    with _client(service) as client:
        response = client.put(
            "/api/knowledge/dict-bindings/Complication",
            json={
                "category": "disease",
                "dict_code": "KNOWLEDGE_DISEASE",
                "dict_table": "K_DISEASE_DICT",
                "dict_name": "疾病分类",
                "dict_seq": "2",
                "enabled": True,
            },
        )
        assert response.status_code == 200, response.text
        assert response.json()["affected_siblings"] == 2  # Disease + StandardDiagnosis

        listing = client.get("/api/knowledge/dict-bindings").json()
        disease_rows = [b for b in listing["bindings"] if b["category"] == "disease"]
        assert {b["dict_code"] for b in disease_rows} == {"KNOWLEDGE_DISEASE"}
        # 运行时取数口径随之改变
        assert dict_bindings.category_dict_code(service.db)["disease"] == "KNOWLEDGE_DISEASE"


def test_disabled_binding_stops_matching(env):
    _db, service = env
    with _client(service) as client:
        client.put(
            "/api/knowledge/dict-bindings/Drug",
            json={"category": "drug", "dict_code": "KNOWLEDGE_DRUG", "enabled": False},
        )
    assert dict_bindings.binding_for(service.db, "Drug") is None
    # 类别里还有 Medication 启用的行，所以 drug 词条仍参与匹配
    assert dict_bindings.category_dict_code(service.db)["drug"] == "KNOWLEDGE_DRUG"


# ── 节点改码：dict_code 跟着换 ──────────────────────────────────────────

def _insert_node(db, label: str, name: str, code: str, dict_code: str = "", dict_term: str = "") -> str:
    node_id = f"n-{uuid.uuid4().hex[:8]}"
    with db.connect() as conn:
        conn.execute(
            "INSERT INTO kg_nodes(id, doc_id, label, name, code, properties_json, created_at, "
            "updated_at, status, dict_code, dict_term_code) "
            "VALUES (?, 'doc1', ?, ?, ?, '{}', 'x', 'x', 'pending', ?, ?)",
            (node_id, label, name, code, dict_code, dict_term),
        )
    return node_id


def _read_node(db, node_id: str):
    with db.connect() as conn:
        return dict(conn.execute("SELECT * FROM kg_nodes WHERE id = ?", (node_id,)).fetchone())


def test_node_code_edit_resyncs_dict_code(env):
    db, service = env

    # 1) 有绑定的类：旧码来自错误字典 → 改码后归位到该类绑定的字典。
    node_id = _insert_node(db, "LabBasis", "肌钙蛋白I", "BAD-001", dict_code="ICD10_DICT", dict_term="BAD-001")
    service.update_kg_node(node_id=node_id, code="S100423", status="active")
    row = _read_node(db, node_id)
    assert row["dict_term_code"] == "S100423"
    assert row["dict_code"] == "KNOWLEDGE_LAB_SUBITEM"

    # 2) 清空编码 → 字典身份一并清空（不留"有身份没码"的脏数据）。
    service.update_kg_node(node_id=node_id, code="", status="active")
    row = _read_node(db, node_id)
    assert row["dict_term_code"] == "" and row["dict_code"] == ""

    # 3) 未绑定的类：不会凭空挂上字典身份。
    unbound_id = _insert_node(db, "Component", "甘草", "C1", dict_code="")
    service.update_kg_node(node_id=unbound_id, code="H001", status="active")
    row = _read_node(db, unbound_id)
    assert row["dict_term_code"] == "H001" and row["dict_code"] == ""


def test_node_label_edit_follows_new_binding(env):
    """改类别（label）时按新类别重算字典身份。"""
    db, service = env
    node_id = _insert_node(db, "Component", "肌钙蛋白I", "S100423", dict_term="S100423")
    service.update_kg_node(node_id=node_id, label="LabBasis", status="active")
    row = _read_node(db, node_id)
    assert row["label"] == "LabBasis"
    assert row["dict_code"] == "KNOWLEDGE_LAB_SUBITEM"
