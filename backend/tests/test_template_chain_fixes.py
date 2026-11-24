# -*- coding: utf-8 -*-
"""模板/整包链缺陷回归测试。

评审发现的 6 项缺陷：悬空 default_template_id、空 categories+非空 sources、
未知 dict_source 静默跳过、节点属性编码零校验、toPayload 重复键笔误、
PackSettings 死代码（前端项由 tsc --noEmit 兜底，不在后端测试范围）。
"""
import tempfile
import unittest
from pathlib import Path

from app.core.config import Settings
from app.db.database import Database
from app.services.graph_template_group_service import GraphTemplateGroupService
from app.services.knowledge_center_service import KnowledgeCenterService


def make_settings(root: Path) -> Settings:
    settings = Settings(
        data_dir=root,
        upload_dir=root / "uploads",
        parsed_dir=root / "parsed",
        sqlite_path=root / "sqlite" / "test.db",
        llm_api_url="http://fake-llm.test/v1/chat/completions",
        llm_model="fake-test-model",
    )
    settings.ensure_dirs()
    return settings


GRAPH_PAYLOAD = {
    "node_classes": [{"classCode": "Disease", "className": "疾病", "properties": []}],
    "relation_templates": [],
}


class TemplateChainFixesTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.settings = make_settings(Path(self._tmp.name))
        self.db = Database(self.settings.sqlite_path)
        self.knowledge = KnowledgeCenterService(self.db, self.settings)
        self.groups = GraphTemplateGroupService(self.db)

    def tearDown(self):
        self._tmp.cleanup()

    def test_dangling_default_template_rejected(self):
        with self.assertRaises(ValueError) as ctx:
            self.groups.update_group(
                "disease", config={"categories": ["disease"], "dict_sources": ["ICD10_DICT"],
                                   "default_template_id": "tpl_missing0000"},
            )
        self.assertIn("不存在", str(ctx.exception))
        # 未知模板创建时同样拒绝
        with self.assertRaises(ValueError):
            self.groups.create_group("悬空包", config={
                "categories": ["disease"], "dict_sources": ["ICD10_DICT"],
                "default_template_id": "tpl_missing0000"})

    def test_non_graph_default_template_rejected(self):
        knowledge_tpl = self.knowledge.save_template("知识模板", "knowledge", {"sections": []})
        with self.assertRaises(ValueError):
            self.groups.update_group(
                "disease", config={"categories": ["disease"], "dict_sources": ["ICD10_DICT"],
                                   "default_template_id": knowledge_tpl["id"]},
            )

    def test_valid_default_template_accepted(self):
        graph_tpl = self.knowledge.save_template("图谱模板", "graph", GRAPH_PAYLOAD)
        updated = self.groups.update_group(
            "disease", config={"categories": ["disease"], "dict_sources": ["ICD10_DICT"],
                               "default_template_id": graph_tpl["id"]},
        )
        self.assertEqual(updated["default_template_id"], graph_tpl["id"])

    def test_delete_template_clears_group_reference(self):
        graph_tpl = self.knowledge.save_template("图谱模板", "graph", GRAPH_PAYLOAD)
        self.groups.update_group(
            "disease", config={"categories": ["disease"], "dict_sources": ["ICD10_DICT"],
                               "default_template_id": graph_tpl["id"]},
        )
        self.knowledge.delete_template(graph_tpl["id"])
        self.assertEqual(self.groups.get_group("disease")["default_template_id"], "")

    def test_empty_categories_with_sources_rejected(self):
        with self.assertRaises(ValueError) as ctx:
            self.groups.create_group("坏包", config={"categories": [], "dict_sources": ["ICD10_DICT"]})
        self.assertIn("不能为空", str(ctx.exception))
        with self.assertRaises(ValueError):
            self.groups.update_group("shared", config={"categories": [], "dict_sources": ["ICD10_DICT"]})

    def test_unknown_dict_source_rejected_on_save(self):
        with self.assertRaises(ValueError) as ctx:
            self.groups.create_group("坏源包", config={"categories": ["disease"], "dict_sources": ["NOT_A_SOURCE"]})
        self.assertIn("未知字典源编码", str(ctx.exception))

    def test_readiness_warns_on_unknown_source(self):
        # 绕过保存校验直接落库，模拟历史脏数据：readiness 必须透传 warning。
        import json as _json
        with self.db.connect() as conn:
            conn.execute(
                "UPDATE graph_template_groups SET categories_json = ?, dict_sources_json = ? WHERE id = 'tcm'",
                (_json.dumps(["tcm"]), _json.dumps(["TCM_KNOWLEDGE", "NOT_A_SOURCE"])),
            )
        readiness = self.groups.pack_readiness("tcm")
        self.assertEqual(readiness["warnings"], ["未知字典源编码：NOT_A_SOURCE"])
        self.assertEqual([s["code"] for s in readiness["sources"]], ["TCM_KNOWLEDGE"])

    def test_node_property_code_validation(self):
        cases = [
            # (payload 属性列表, 期望报错片段)
            ([{"code": "a", "name": "甲"}, {"code": "a", "name": "乙"}], "重复"),
            ([{"code": "1bad", "name": "非法"}], "不符合"),
            ([{"code": "source", "name": "保留字"}], "保留"),
            ([{"code": "quote", "name": "保留字"}], "保留"),
        ]
        for props, fragment in cases:
            payload = {
                "node_classes": [{"classCode": "Disease", "className": "疾病", "properties": props}],
                "relation_templates": [],
            }
            with self.assertRaises(ValueError) as ctx:
                self.knowledge.save_template("坏属性模板", "graph", payload)
            self.assertIn(fragment, str(ctx.exception))

    def test_valid_node_properties_accepted(self):
        payload = {
            "node_classes": [{"classCode": "Disease", "className": "疾病", "properties": [
                {"code": "aliases", "name": "别名"}, {"code": "icd_code", "name": "ICD 编码"},
            ]}],
            "relation_templates": [],
        }
        tpl = self.knowledge.save_template("好属性模板", "graph", payload)
        self.assertTrue(tpl["id"].startswith("tpl_"))
        # 规范化双键同步：code == id、name == label
        props = tpl["payload"]["node_classes"][0]["properties"]
        self.assertEqual(props[0]["id"], "aliases")
        self.assertEqual(props[0]["code"], "aliases")
        self.assertEqual(props[0]["label"], "别名")
        self.assertEqual(props[0]["name"], "别名")

    def test_partial_update_group_sets_default_without_name_and_preserves_config(self):
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        from app.api.knowledge import get_knowledge_center_service, get_template_group_service, router

        graph_tpl = self.knowledge.save_template("中药处方", "graph", {
            "node_classes": [{"classCode": "TcmPrescription", "className": "中药处方", "properties": []}],
            "relation_templates": [],
        })
        app = FastAPI()
        app.include_router(router, prefix="/api")
        app.dependency_overrides[get_template_group_service] = lambda: self.groups
        app.dependency_overrides[get_knowledge_center_service] = lambda: self.knowledge

        with TestClient(app) as client:
            # 1) 仅传 default_template_id（不传 name）：此前必报 422，现在应 200 且保留 dict_sources
            r1 = client.put(
                "/api/knowledge/template-groups/tcm",
                json={"default_template_id": graph_tpl["id"]},
            )
            self.assertEqual(r1.status_code, 200, r1.text)
            body1 = r1.json()
            self.assertEqual(body1["default_template_id"], graph_tpl["id"])
            self.assertEqual(body1["dict_sources"], ["TCM_KNOWLEDGE"])
            self.assertEqual(body1["categories"], ["tcm"])

            # 2) 仅改名：不得清空 default_template_id 与 dict_sources
            r2 = client.put(
                "/api/knowledge/template-groups/tcm",
                json={"name": "中医方剂知识包"},
            )
            self.assertEqual(r2.status_code, 200, r2.text)
            body2 = r2.json()
            self.assertEqual(body2["name"], "中医方剂知识包")
            self.assertEqual(body2["default_template_id"], graph_tpl["id"])
            self.assertEqual(body2["dict_sources"], ["TCM_KNOWLEDGE"])

            # 3) 闭包预览接口返回节点类与字典绑定信息
            r3 = client.get(f"/api/knowledge/templates/{graph_tpl['id']}/closure")
            self.assertEqual(r3.status_code, 200, r3.text)
            closure = r3.json()
            self.assertEqual(closure["class_count"], 1)
            self.assertEqual(closure["classes"][0]["class_code"], "TcmPrescription")
            self.assertEqual(closure["classes"][0]["dict_code"], "TCM_KNOWLEDGE")

    def test_job_out_preserves_template_drift_fields(self):
        from app.schemas.knowledge import JobOut

        job = JobOut.model_validate({
            "id": "job1", "doc_id": "d1", "doc_ids": ["d1"],
            "graph_template_id": "tpl1", "status": "success",
            "template_schema_hash": "0123456789abcdef",
            "template_status": "outdated",
            "template_outdated": True,
            "created_at": "2026-11-23T00:00:00Z", "updated_at": "2026-11-23T00:00:00Z",
        })
        self.assertEqual(job.template_schema_hash, "0123456789abcdef")
        self.assertEqual(job.template_status, "outdated")
        self.assertTrue(job.template_outdated)

    def test_dict_api_imports_sys_config_service(self):
        from app.api import dict as dict_api

        self.assertTrue(hasattr(dict_api, "SysConfigService"))


if __name__ == "__main__":
    unittest.main()
