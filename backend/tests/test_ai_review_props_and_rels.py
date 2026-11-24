"""Tests for structured node property AI review, relationship AI review,
and clear_review_flags cleanup on relationship update.
"""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.knowledge.review import router as review_router
from app.clients.llm_client import LLMClient
from app.core.config import Settings
from app.db.database import Database, utc_now
from app.services.ai_review_service import AiReviewService
from app.services.knowledge_center_service import KnowledgeCenterService


class _FakeLLM:
    def __init__(self, payload: dict):
        self._payload = payload
        self.last_prompt: str = ""

    async def _chat(self, prompt: str, *args, **kwargs):
        self.last_prompt = prompt
        return json.dumps(self._payload, ensure_ascii=False)

    @staticmethod
    def _extract_json(text: str) -> str:
        return text


class PropertyAndRelationsAiReviewTest(unittest.TestCase):
    def _make_env(self, tmp: str):
        settings = Settings(
            _env_file=None,
            data_dir=Path(tmp),
            upload_dir=Path(tmp) / "uploads",
            parsed_dir=Path(tmp) / "parsed",
            sqlite_path=Path(tmp) / "sqlite" / "test.db",
            neo4j_uri="",
            neo4j_user="",
            neo4j_password="",
        )
        settings.ensure_dirs()
        db = Database(settings.sqlite_path)
        kcs = KnowledgeCenterService(db, settings)
        kcs.ensure_tables()
        service = AiReviewService(db, LLMClient(settings, kcs.sys_config))
        now = utc_now()
        with db.connect() as conn:
            conn.execute(
                "INSERT INTO documents(id, filename, title, mime_type, status, file_path, created_at, updated_at) "
                "VALUES ('doc-1', 'stemi_2024.pdf', 'STEMI溶栓共识', 'application/pdf', 'parsed', '', ?, ?)",
                (now, now),
            )
            conn.execute(
                "INSERT INTO documents(id, filename, title, mime_type, status, file_path, created_at, updated_at) "
                "VALUES ('doc-2', 'stemi_2019.pdf', 'STEMI诊治指南', 'application/pdf', 'parsed', '', ?, ?)",
                (now, now),
            )
            conn.execute(
                "INSERT INTO chunks(id, doc_id, doc_title, content, page_no, section_title, chunk_index, metadata_json, created_at) "
                "VALUES ('c1', 'doc-1', 'STEMI溶栓共识', "
                "'STEMI心电图诊断标准为至少2个相邻导联新出现ST段弓背向上抬高≥0.1mV。心肌肌钙蛋白高于参考上限第99百分位。', "
                "2, '1 STEMI早期快速诊断', 0, '{}', ?)",
                (now,),
            )
            conn.execute(
                "INSERT INTO chunks(id, doc_id, doc_title, content, page_no, section_title, chunk_index, metadata_json, created_at) "
                "VALUES ('c2', 'doc-1', 'STEMI溶栓共识', "
                "'鉴别诊断：需与急性肺栓塞鉴别，必要时检测D-二聚体排除肺栓塞。', "
                "3, '2 STEMI重要鉴别诊断', 1, '{}', ?)",
                (now,),
            )
            conn.execute(
                "INSERT INTO chunks(id, doc_id, doc_title, content, page_no, section_title, chunk_index, metadata_json, created_at) "
                "VALUES ('c3', 'doc-2', 'STEMI诊治指南', "
                "'急性ST段抬高型心肌梗死应尽快行再灌注治疗（PCI或静脉溶栓）。', "
                "5, '治疗原则', 0, '{}', ?)",
                (now,),
            )
            conn.execute(
                "INSERT INTO kg_nodes(id, doc_id, label, name, code, dict_term_code, properties_json, evidence_json, "
                "source_doc_ids_json, status, created_at, updated_at) "
                "VALUES ('n-stemi', 'doc-1', 'Disease', '急性ST段抬高型心肌梗死', 'I21.300x004', 'I21.300x004', ?, ?, ?, 'active', ?, ?)",
                (
                    json.dumps(
                        {
                            "aliasSynonym": "STEMI",
                            "diagnosticCriteria": "至少2个相邻导联ST段抬高",
                            "code": "I21.300x004",
                        },
                        ensure_ascii=False,
                    ),
                    json.dumps(
                        {
                            "mention": {"quote": "STEMI心电图诊断标准", "chunk_index": 0, "page_no": 2},
                            "properties": {
                                "diagnosticCriteria": {"quote": "至少2个相邻导联新出现ST段弓背向上抬高≥0.1mV", "chunk_index": 0, "page_no": 2}
                            },
                        },
                        ensure_ascii=False,
                    ),
                    json.dumps(["doc-1", "doc-2"]),
                    now,
                    now,
                ),
            )
            conn.execute(
                "INSERT INTO kg_nodes(id, doc_id, label, name, code, dict_term_code, properties_json, status, created_at, updated_at) "
                "VALUES ('n-ctn', 'doc-1', 'LabBasis', '肌钙蛋白', 'S100423', 'S100423', '{}', 'active', ?, ?)",
                (now, now),
            )
            conn.execute(
                "INSERT INTO kg_nodes(id, doc_id, label, name, code, dict_term_code, properties_json, status, created_at, updated_at) "
                "VALUES ('n-dd', 'doc-1', 'LabBasis', 'D-二聚体', 'S100999', 'S100999', '{}', 'active', ?, ?)",
                (now, now),
            )
            conn.execute(
                "INSERT INTO kg_nodes(id, doc_id, label, name, code, dict_term_code, properties_json, status, created_at, updated_at) "
                "VALUES ('n-q', 'doc-1', 'ExamBasis', 'ST段抬高', '', '', '{}', 'pending', ?, ?)",
                (now, now),
            )
            # r-ctn: pending (误标原句未提该病名，且方向被误抽成 LOW -> 应建议 update direction=HIGH)
            conn.execute(
                "INSERT INTO kg_relationships(id, doc_id, start_node_id, start_node_name, end_node_id, end_node_name, "
                "relation_type, relation_name, properties_json, quality_flags, status, created_at, updated_at) "
                "VALUES ('r-ctn', 'doc-1', 'n-stemi', '急性ST段抬高型心肌梗死', 'n-ctn', '肌钙蛋白', "
                "'DISEASE_HAS_LAB_BASIS', '检验依据', ?, ?, 'pending', ?, ?)",
                (
                    json.dumps({"direction": "LOW", "role": "SUPPORT", "evidence_text": "心肌肌钙蛋白高于参考上限第99百分位"}, ensure_ascii=False),
                    json.dumps(["basis_evidence_mismatch", "basis_direction_contradicts_quote"]),
                    now,
                    now,
                ),
            )
            # r-dd: pending (鉴别诊断误挂 -> 应建议 delete)
            conn.execute(
                "INSERT INTO kg_relationships(id, doc_id, start_node_id, start_node_name, end_node_id, end_node_name, "
                "relation_type, relation_name, properties_json, quality_flags, status, created_at, updated_at) "
                "VALUES ('r-dd', 'doc-1', 'n-stemi', '急性ST段抬高型心肌梗死', 'n-dd', 'D-二聚体', "
                "'DISEASE_HAS_LAB_BASIS', '检验依据', ?, ?, 'pending', ?, ?)",
                (
                    json.dumps({"direction": "HIGH", "evidence_text": "必要时检测D-二聚体排除肺栓塞"}, ensure_ascii=False),
                    json.dumps(["basis_negation_context"]),
                    now,
                    now,
                ),
            )
            # r-q: active (无问题，scope='issues' 时默认不纳入)
            conn.execute(
                "INSERT INTO kg_relationships(id, doc_id, start_node_id, start_node_name, end_node_id, end_node_name, "
                "relation_type, relation_name, properties_json, quality_flags, status, created_at, updated_at) "
                "VALUES ('r-q', 'doc-1', 'n-stemi', '急性ST段抬高型心肌梗死', 'n-q', 'ST段抬高', "
                "'DISEASE_HAS_EXAM_BASIS', '检查依据', ?, '[]', 'active', ?, ?)",
                (
                    json.dumps({"polarity": "POS", "evidence_text": "至少2个相邻导联新出现ST段弓背向上抬高≥0.1mV"}, ensure_ascii=False),
                    now,
                    now,
                ),
            )
        return db, kcs, service

    def test_node_property_review_returns_validated_suggestions_and_blocks_code_clear(self):
        import asyncio

        with tempfile.TemporaryDirectory() as tmp:
            _db, _kcs, service = self._make_env(tmp)
            fake = _FakeLLM({
                "assessment": "needs_revision",
                "summary": "诊断标准建议补全幅度阈值，治疗原则可从指南补充。",
                "findings": [],
                "missing_information": [],
                "property_suggestions": [
                    {
                        "key": "diagnosticCriteria",
                        "action": "update",
                        "suggested_value": "至少2个相邻导联新出现ST段弓背向上抬高≥0.1mV",
                        "reason": "原文明确要求『新出现』『弓背向上』及『≥0.1mV』阈值",
                        "evidence": "至少2个相邻导联新出现ST段弓背向上抬高≥0.1mV",
                    },
                    {
                        "key": "treatment",
                        "action": "add",
                        "suggested_value": "尽快行再灌注治疗（PCI或静脉溶栓）",
                        "reason": "另一篇来源指南明确给出再灌注治疗原则",
                        "evidence": "急性ST段抬高型心肌梗死应尽快行再灌注治疗（PCI或静脉溶栓）",
                    },
                    {
                        "key": "code",
                        "action": "clear",
                        "suggested_value": "",
                        "reason": "指南未写ICD码",
                        "evidence": "",
                    },
                    {
                        "key": "aliasSynonym",
                        "action": "keep",
                        "suggested_value": "",
                        "reason": "与原文缩写一致",
                        "evidence": "编造的不存在引句",
                    },
                ],
                "source_assessments": [],
            })
            service.llm = fake

            report = asyncio.run(service.review_node("n-stemi"))
            # 多来源文档 doc-2 也被检索到（c3 的引句通过校验！）
            by_key = {s.key: s for s in report.property_suggestions}
            self.assertNotIn("code", by_key)  # 严禁建议清空/改写标准编码字段
            self.assertEqual(by_key["diagnosticCriteria"].action, "update")
            self.assertEqual(by_key["diagnosticCriteria"].label, "诊断标准")
            self.assertEqual(by_key["diagnosticCriteria"].current_value, "至少2个相邻导联ST段抬高")
            self.assertIn("≥0.1mV", by_key["diagnosticCriteria"].evidence)

            self.assertEqual(by_key["treatment"].action, "add")
            self.assertEqual(by_key["treatment"].label, "治疗原则 / 方案")
            self.assertIn("再灌注治疗", by_key["treatment"].evidence)

            # 编造引句被剥离为空
            self.assertEqual(by_key["aliasSynonym"].action, "keep")
            self.assertEqual(by_key["aliasSynonym"].evidence, "")

    def test_relation_ai_review_scopes_validation_and_http_contract(self):
        import asyncio

        with tempfile.TemporaryDirectory() as tmp:
            db, kcs, service = self._make_env(tmp)
            fake = _FakeLLM({
                "summary": "2 条问题关系中：1 条方向需修订，1 条属鉴别诊断误挂建议删除。",
                "items": [
                    {
                        "rel_id": "r-ctn",
                        "action": "update",
                        "suggested_properties": {
                            "direction": "high",          # 应归一为 HIGH
                            "role": "DIAGNOSTIC",
                            "strength": 1.5,              # 超界应截断到 1.0
                            "polarity": "POS",            # LAB_BASIS 不允许 polarity，应丢弃
                            "bogus_key": "xxx",           # 非法键应丢弃
                        },
                        "reason": "原文为高于参考上限第99百分位，方向应为 HIGH 且属诊断依据",
                        "evidence": "心肌肌钙蛋白高于参考上限第99百分位",
                    },
                    {
                        "rel_id": "r-dd",
                        "action": "delete",
                        "suggested_properties": {},
                        "reason": "原文为排除急性肺栓塞的鉴别诊断，不属于 STEMI 检验依据",
                        "evidence": "必要时检测D-二聚体排除肺栓塞",
                    },
                    {
                        "rel_id": "ghost-rel",           # 幻觉 ID 必须丢弃
                        "action": "delete",
                        "reason": "幻觉",
                        "evidence": "",
                    },
                ],
            })
            service.llm = fake

            # 1) 默认 scope='issues' 只审 2 条 pending 问题边，跳过 active 无问题的 r-q
            report = asyncio.run(service.review_node_relations("n-stemi", scope="issues"))
            self.assertEqual(report.total_in_scope, 2)
            self.assertEqual(report.reviewed_count, 2)
            self.assertFalse(report.has_more)
            # 排序：delete 在前，update 次之
            self.assertEqual([it.rel_id for it in report.items], ["r-dd", "r-ctn"])

            dd_item = report.items[0]
            self.assertEqual(dd_item.action, "delete")
            self.assertEqual(dd_item.page_no, 3)
            self.assertIn("排除肺栓塞", dd_item.evidence)

            ctn_item = report.items[1]
            self.assertEqual(ctn_item.action, "update")
            self.assertEqual(ctn_item.suggested_properties, {
                "direction": "HIGH",
                "role": "DIAGNOSTIC",
                "strength": 1.0,
            })

            # 2) 应用修订并开启 clear_review_flags=True：软标记被清理，状态变 active
            updated = kcs.update_kg_relationship(
                "r-ctn",
                properties={**ctn_item.current_properties, **ctn_item.suggested_properties},
                status="active",
                clear_review_flags=True,
            )
            self.assertEqual(updated["status"], "active")
            self.assertEqual(json.loads(updated["quality_flags"]), [])
            self.assertEqual(updated["properties"]["direction"], "HIGH")

            # 3) HTTP 路由契约校验
            app = FastAPI()
            app.include_router(review_router, prefix="/api/knowledge")
            with patch("app.api.knowledge.review.get_ai_review_service", return_value=service):
                app.dependency_overrides = {}
                from app.api.knowledge.providers import get_ai_review_service
                app.dependency_overrides[get_ai_review_service] = lambda: service
                client = TestClient(app)
                resp = client.post(
                    "/api/knowledge/kg/nodes/n-stemi/ai-review-relations",
                    json={"rel_ids": ["r-dd"], "scope": "selected"},
                )
            self.assertEqual(resp.status_code, 200)
            body = resp.json()
            self.assertEqual(body["reviewed_count"], 1)
            self.assertEqual(body["items"][0]["rel_id"], "r-dd")
            self.assertEqual(body["items"][0]["action"], "delete")

    def test_dictionary_standardization_hints_and_reconcile_merge(self):
        import asyncio
        from app.services import dict_local_synonyms

        with tempfile.TemporaryDirectory() as tmp:
            db, kcs, service = self._make_env(tmp)
            now = utc_now()
            with db.connect() as conn:
                conn.execute(
                    "CREATE TABLE IF NOT EXISTS nlp_lexicon_terms ("
                    "id TEXT PRIMARY KEY, code TEXT NOT NULL DEFAULT '', term TEXT NOT NULL, "
                    "synonyms_json TEXT NOT NULL DEFAULT '[]', category TEXT NOT NULL DEFAULT 'disease', "
                    "icd_category TEXT NOT NULL DEFAULT '', is_core INTEGER NOT NULL DEFAULT 0, "
                    "extra_json TEXT NOT NULL DEFAULT '{}', created_at TEXT NOT NULL, updated_at TEXT NOT NULL)"
                )
                conn.execute(
                    "INSERT INTO nlp_lexicon_terms(id, code, term, synonyms_json, category, created_at, updated_at) "
                    "VALUES ('lab-ctn', 'S100423', '肌钙蛋白', '[]', 'lab_subitem', ?, ?)",
                    (now, now),
                )
                # 删除预置的 n-ctn 改插两个旧同义词无码节点：cTn（active）和 心脏肌钙蛋白（pending）
                conn.execute("DELETE FROM kg_relationships WHERE id = 'r-ctn'")
                conn.execute("DELETE FROM kg_nodes WHERE id = 'n-ctn'")
                conn.execute(
                    "INSERT INTO kg_nodes(id, doc_id, label, name, code, dict_term_code, properties_json, "
                    "quality_flags, status, created_at, updated_at) "
                    "VALUES ('n-alias-1', 'doc-1', 'LabBasis', 'cTn', '', '', '{}', '[\"basis_no_dict_code\"]', 'active', ?, ?)",
                    (now, now),
                )
                conn.execute(
                    "INSERT INTO kg_nodes(id, doc_id, label, name, code, dict_term_code, properties_json, "
                    "quality_flags, status, created_at, updated_at) "
                    "VALUES ('n-alias-2', 'doc-1', 'LabBasis', '心脏肌钙蛋白', '', '', '{}', '[\"basis_no_dict_code\"]', 'pending', ?, ?)",
                    (now, now),
                )
                conn.execute(
                    "INSERT INTO kg_relationships(id, doc_id, start_node_id, start_node_name, end_node_id, end_node_name, "
                    "relation_type, relation_name, properties_json, quality_flags, status, created_at, updated_at) "
                    "VALUES ('r-alias-1', 'doc-1', 'n-stemi', '急性ST段抬高型心肌梗死', 'n-alias-1', 'cTn', "
                    "'DISEASE_HAS_LAB_BASIS', '检验依据', '{\"direction\":\"HIGH\",\"evidence_text\":\"心肌肌钙蛋白高于参考上限第99百分位\"}', "
                    "'[\"basis_endpoint_no_code\"]', 'pending', ?, ?)",
                    (now, now),
                )
                conn.execute(
                    "INSERT INTO kg_relationships(id, doc_id, start_node_id, start_node_name, end_node_id, end_node_name, "
                    "relation_type, relation_name, properties_json, quality_flags, status, created_at, updated_at) "
                    "VALUES ('r-alias-2', 'doc-2', 'n-stemi', '急性ST段抬高型心肌梗死', 'n-alias-2', '心脏肌钙蛋白', "
                    "'DISEASE_HAS_LAB_BASIS', '检验依据', '{\"direction\":\"HIGH\",\"evidence_text\":\"心肌肌钙蛋白高于参考上限第99百分位\"}', "
                    "'[\"basis_endpoint_no_code\"]', 'pending', ?, ?)",
                    (now, now),
                )

            dict_local_synonyms.add_synonyms(
                db,
                category="lab_subitem",
                target_code="S100423",
                target_term="肌钙蛋白",
                synonyms=["cTn", "心脏肌钙蛋白"],
                source="manual",
            )

            # 1) 关系 AI 审核必须检出 endpoint_standardization
            service.llm = _FakeLLM({
                "summary": "两条均指向肌钙蛋白标准项。",
                "items": [
                    {"rel_id": "r-alias-1", "action": "keep", "suggested_properties": {}, "reason": "成立", "evidence": ""},
                    {"rel_id": "r-alias-2", "action": "keep", "suggested_properties": {}, "reason": "成立", "evidence": ""},
                ],
            })
            rel_report = asyncio.run(
                service.review_node_relations("n-stemi", rel_ids=["r-alias-1", "r-alias-2"], scope="selected")
            )
            by_rid = {it.rel_id: it for it in rel_report.items}
            self.assertIsNotNone(by_rid["r-alias-1"].endpoint_standardization)
            self.assertEqual(by_rid["r-alias-1"].endpoint_standardization.target_name, "肌钙蛋白")
            self.assertEqual(by_rid["r-alias-1"].endpoint_standardization.target_code, "S100423")

            # 2) 调用 HTTP /kg/standardize-nodes 执行一键归并挂码 + 同码合并
            app = FastAPI()
            app.include_router(review_router, prefix="/api/knowledge")
            from app.api.knowledge.providers import get_knowledge_center_service
            app.dependency_overrides[get_knowledge_center_service] = lambda: kcs
            client = TestClient(app)
            resp = client.post(
                "/api/knowledge/kg/standardize-nodes",
                json={"node_ids": ["n-alias-1", "n-alias-2"]},
            )
            self.assertEqual(resp.status_code, 200)
            body = resp.json()
            self.assertEqual(body["updated_nodes"], 1)
            self.assertEqual(body["merged_nodes"], 1)

            with db.connect() as conn:
                n1 = conn.execute("SELECT name, dict_term_code, status, quality_flags, evidence_json FROM kg_nodes WHERE id = 'n-alias-1'").fetchone()
                n2 = conn.execute("SELECT status, merged_into FROM kg_nodes WHERE id = 'n-alias-2'").fetchone()
                rels = conn.execute("SELECT end_node_id, end_node_name, status, quality_flags FROM kg_relationships WHERE id IN ('r-alias-1', 'r-alias-2')").fetchall()

            self.assertEqual(n1["name"], "肌钙蛋白")
            self.assertEqual(n1["dict_term_code"], "S100423")
            self.assertEqual(n1["status"], "active")
            self.assertNotIn("basis_no_dict_code", json.loads(n1["quality_flags"]))
            self.assertIn("cTn", json.loads(n1["evidence_json"])["aliases"])
            self.assertIn("心脏肌钙蛋白", json.loads(n1["evidence_json"])["aliases"])

            self.assertEqual(n2["status"], "merged")
            self.assertEqual(n2["merged_into"], "n-alias-1")
            active_rels = [r for r in rels if r["status"] == "active"]
            self.assertEqual(len(active_rels), 1)
            self.assertEqual(active_rels[0]["end_node_id"], "n-alias-1")
            self.assertEqual(active_rels[0]["end_node_name"], "肌钙蛋白")
            self.assertNotIn("basis_endpoint_no_code", json.loads(active_rels[0]["quality_flags"]))


if __name__ == "__main__":
    unittest.main()
