# -*- coding: utf-8 -*-
"""抽取提交/重试 API 契约测试。

回归背景（2026-11-21 评审发现，均为主链路 500）：
1. b6d3119 起 API 不再透传 knowledge_type，而 submit_extraction 签名必填
   → TypeError → 500，前端「抽取」按钮全量不可用。service 层单测用位置
   传参绕过了缺陷，API 层此前零覆盖。
2. retry_job 同步 def 在线程池里裸调 asyncio.create_task
   → RuntimeError(no running event loop) → 500。
3. graph_persist 依据码域闸分支不赋 status → 首个无码依据节点 NameError
   崩整次落库；非首个则继承上一节点状态（可能是 rejected）。
"""
import tempfile
import unittest
from pathlib import Path

from app.core.config import Settings
from app.db.database import Database
from app.db.database import utc_now
from app.services.document_service import DocumentService
from app.services.knowledge_center_service import KnowledgeCenterService
from app.services.task_service import TaskService, JOB_FAILED, JOB_RUNNING

BASIS_NODE_CLASSES = [
    {"classCode": "Disease", "className": "疾病", "properties": [
        {"code": "name", "name": "名称", "label": "名称"},
    ]},
    {"classCode": "LabBasis", "className": "检验依据", "properties": [
        {"code": "code", "name": "编码", "label": "编码"},
    ]},
    {"classCode": "Symptom", "className": "症状", "properties": [
        {"code": "symptom_desc", "name": "症状描述", "label": "症状描述"},
    ]},
]

BASIS_RELATION_TEMPLATES = [
    {"relationCode": "DISEASE_HAS_LAB_BASIS", "relationName": "检验依据",
     "sourceClassCode": "Disease", "targetClassCode": "LabBasis"},
    {"relationCode": "has_symptom", "relationName": "有症状",
     "sourceClassCode": "Disease", "targetClassCode": "Symptom"},
]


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


class ExtractApiContractTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.settings = make_settings(Path(self._tmp.name))
        self.db = Database(self.settings.sqlite_path)
        self.service = KnowledgeCenterService(self.db, self.settings)
        self.task_service = TaskService(
            self.db, self.settings,
            DocumentService(self.db, self.settings),
            KnowledgeCenterService(self.db, self.settings),
        )

    def tearDown(self):
        self._tmp.cleanup()

    def _client(self):
        from fastapi.testclient import TestClient

        import app.main as m
        from app.api.deps import get_task_service

        m.app.dependency_overrides[get_task_service] = lambda: self.task_service
        self.addCleanup(lambda: m.app.dependency_overrides.clear())
        return TestClient(m.app, raise_server_exceptions=False)

    def test_submit_extraction_is_not_500(self):
        with self._client() as c:
            r = c.post("/api/knowledge/extract", json={
                "doc_id": "doc_missing", "graph_template_id": "tpl_missing",
                "knowledge_type": "9999",
            })
            # 文档不存在 → KeyError → 404；修复前是 TypeError → 500
            self.assertEqual(r.status_code, 404, r.text)
            self.assertIn("not found", r.json()["detail"].lower())

    def test_submit_without_template_is_400(self):
        with self._client() as c:
            r = c.post("/api/knowledge/extract", json={"doc_id": "doc_missing"})
            self.assertEqual(r.status_code, 400, r.text)

    def _seed_job(self, job_id: str, status: str) -> None:
        with self.db.connect() as conn:
            conn.execute(
                "INSERT INTO knowledge_extraction_jobs (id, doc_id, doc_ids_json, "
                "knowledge_template_id, graph_template_id, pack_id, status, progress, "
                "message, created_at, updated_at) "
                "VALUES (?, 'doc1', '[\"doc1\"]', NULL, 'tpl_x', NULL, ?, 0, 'seed', ?, ?)",
                (job_id, status, utc_now(), utc_now()),
            )

    def test_retry_failed_job_is_not_500(self):
        self._seed_job("job_retry_me", JOB_FAILED)
        with self._client() as c:
            r = c.post("/api/knowledge/extract/jobs/job_retry_me/retry")
            # 修复前：RuntimeError(no running event loop) → 500
            self.assertEqual(r.status_code, 200, r.text)
            self.assertEqual(r.json()["job_id"], "job_retry_me")

    def test_retry_running_job_rejected(self):
        self._seed_job("job_running", JOB_RUNNING)
        with self._client() as c:
            r = c.post("/api/knowledge/extract/jobs/job_running/retry")
            self.assertEqual(r.status_code, 409, r.text)


class PersistBasisGateTest(unittest.TestCase):
    """依据码域闸：无码依据节点必须落 pending（等人工补字典），不得 NameError/串档。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.settings = make_settings(Path(self._tmp.name))
        self.db = Database(self.settings.sqlite_path)
        self.service = KnowledgeCenterService(self.db, self.settings)

    def tearDown(self):
        self._tmp.cleanup()

    def test_first_no_code_basis_node_lands_pending(self):
        # LabBasis 放在列表首位：修复前首个命中即 NameError
        parsed = {
            "nodes": [
                {"label": "LabBasis", "name": "肌钙蛋白I",
                 "properties": {"code": ""}},
                {"label": "Disease", "name": "急性心肌梗死",
                 "properties": {"name": "急性心肌梗死"}},
                {"label": "Symptom", "name": "胸痛",
                 "properties": {"symptom_desc": "胸骨后压榨性疼痛"}},
            ],
            "relationships": [
                # 激活主干：Disease 有 active 出边，Symptom 经 active 边挂靠
                {"start": "急性心肌梗死", "type": "has_symptom", "end": "胸痛"},
                # 依据边：终点无字典码 → 边/节点双双 pending 等人工
                {"start": "急性心肌梗死", "type": "DISEASE_HAS_LAB_BASIS", "end": "肌钙蛋白I"},
            ],
        }
        entity_info = {
            ("LabBasis", "肌钙蛋白I"): {
                "evidence": "肌钙蛋白I升高支持心肌损伤", "section": "诊断标准",
                "candidate_score": 0.9,
            },
        }
        nodes, relationships = self.service._persist_graph(
            "doc_basis_gate", parsed, BASIS_NODE_CLASSES, BASIS_RELATION_TEMPLATES,
            entity_info=entity_info,
        )
        by_name = {n["name"]: n for n in nodes}
        self.assertEqual(by_name["急性心肌梗死"]["status"], "active")
        self.assertEqual(by_name["胸痛"]["status"], "active")
        # 无码依据节点：落 pending + 打标，不被 unattached 清算误杀
        self.assertEqual(by_name["肌钙蛋白I"]["status"], "pending")
        self.assertIn("basis_no_dict_code", by_name["肌钙蛋白I"]["quality_flags"])
        # 对应依据边同样 pending 可见
        basis_rel = next(
            r for r in relationships if r["relation_type"] == "DISEASE_HAS_LAB_BASIS"
        )
        self.assertEqual(basis_rel["status"], "pending")
        self.assertIn("basis_endpoint_no_code", basis_rel["quality_flags"])

    def test_reextract_invalidates_stale_ai_verdict(self):
        backbone = {
            "nodes": [
                {"label": "Disease", "name": "急性心肌梗死", "properties": {"name": "v1"}},
                {"label": "Symptom", "name": "胸痛", "properties": {"symptom_desc": "v1"}},
            ],
            "relationships": [
                {"start": "急性心肌梗死", "type": "has_symptom", "end": "胸痛"},
            ],
        }
        self.service._persist_graph(
            "doc_stale_ai", backbone, BASIS_NODE_CLASSES, BASIS_RELATION_TEMPLATES,
        )
        # 模拟 AI 预审已给建议（未采纳）
        with self.db.connect() as conn:
            conn.execute(
                "UPDATE kg_nodes SET ai_verdict = 'approve', ai_reason = 'v1 看起来没问题', "
                "ai_confidence = 0.9, ai_reviewed_at = ?, reviewed_by = NULL "
                "WHERE doc_id = 'doc_stale_ai' AND label = 'Disease'",
                (utc_now(),),
            )
        # 文档重抽（内容变化）：陈旧建议必须作废
        backbone_v2 = {
            "nodes": [
                {"label": "Disease", "name": "急性心肌梗死", "properties": {"name": "v2 完全不同"}},
                {"label": "Symptom", "name": "胸痛", "properties": {"symptom_desc": "v2"}},
            ],
            "relationships": [
                {"start": "急性心肌梗死", "type": "has_symptom", "end": "胸痛"},
            ],
        }
        self.service._persist_graph(
            "doc_stale_ai", backbone_v2, BASIS_NODE_CLASSES, BASIS_RELATION_TEMPLATES,
        )
        with self.db.connect() as conn:
            row = conn.execute(
                "SELECT ai_verdict, ai_reason FROM kg_nodes "
                "WHERE doc_id = 'doc_stale_ai' AND label = 'Disease'"
            ).fetchone()
        self.assertIsNotNone(row)
        self.assertIsNone(row["ai_verdict"])
        self.assertIsNone(row["ai_reason"])


if __name__ == "__main__":
    unittest.main()
