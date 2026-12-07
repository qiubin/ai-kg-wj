"""Tests for AI multi-document property conflict arbitration & lifecycle safety."""

from __future__ import annotations

import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.knowledge.assets import router as assets_router
from app.api.knowledge.providers import get_knowledge_center_service
from app.api.knowledge.review import router as review_router
from app.core.config import Settings
from app.db.database import Database, utc_now
from app.services.knowledge_center.graph_conflict_resolver import (
    resolve_node_conflicts_with_llm,
)
from app.services.knowledge_center.graph_consolidation import (
    reduce_node,
    upsert_node_source,
)
from app.services.knowledge_center_service import KnowledgeCenterService


def _make_env(root: Path) -> tuple[Database, Settings, KnowledgeCenterService]:
    settings = Settings(
        _env_file=None,
        data_dir=root,
        upload_dir=root / "uploads",
        parsed_dir=root / "parsed",
        sqlite_path=root / "sqlite" / "test.db",
        llm_api_url="http://mock-llm.local/v1",
        llm_api_key="test-key",
        llm_model="mock-model",
    )
    settings.ensure_dirs()
    db = Database(settings.sqlite_path)
    svc = KnowledgeCenterService(db, settings)
    svc.ensure_tables()
    with db.connect() as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS documents (
                id TEXT PRIMARY KEY,
                filename TEXT NOT NULL,
                title TEXT NOT NULL,
                mime_type TEXT,
                status TEXT NOT NULL DEFAULT 'parsed',
                file_path TEXT,
                parsed_path TEXT,
                error TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            """
        )
    return db, settings, svc


def _insert_doc(db: Database, doc_id: str, title: str, filename: str) -> None:
    now = utc_now()
    with db.connect() as conn:
        conn.execute(
            "INSERT INTO documents(id, filename, title, status, file_path, created_at, updated_at) "
            "VALUES (?, ?, ?, 'parsed', ?, ?, ?)",
            (doc_id, filename, title, f"/tmp/{filename}", now, now),
        )


def _seed_stemi_three_docs(db: Database) -> str:
    """Seed the real-world 3-doc STEMI conflict (2024 narrow + 2019 full + 2001 obsolete)."""
    _insert_doc(db, "doc_2024", "急性ST段抬高型心肌梗死溶栓治疗专家共识（2024）", "2024_thrombolysis.pdf")
    _insert_doc(db, "doc_2019", "急性ST段抬高型心肌梗死诊断和治疗指南（2019）", "2019_stemi.pdf")
    _insert_doc(db, "doc_2001", "急性心肌梗死诊断和治疗指南（2001）", "2001_ami.pdf")

    now = utc_now()
    nid = "node_stemi"
    with db.connect() as conn:
        conn.execute(
            "INSERT INTO kg_nodes(id, doc_id, label, name, code, dict_code, dict_term_code, "
            "properties_json, status, quality_score, created_at, updated_at) "
            "VALUES (?, 'doc_2024', 'Disease', '急性ST段抬高型心肌梗死', 'I21.300x004', 'ICD10_DICT', "
            "'I21.300x004', '{}', 'active', 0.95, ?, ?)",
            (nid, now, now),
        )
        upsert_node_source(
            conn,
            node_id=nid, doc_id="doc_2024", name="急性ST段抬高型心肌梗死", label="Disease",
            dict_term_code="I21.300x004",
            properties={"diagnosticCriteria": "典型的 STEMI 心电图诊断标准为至少 2 个相邻导联新出现 ST 段抬高"},
            evidence={"properties": {"diagnosticCriteria": {"quote": "2024 溶栓共识心电图原句", "page_no": 3}}},
            source_section="心电图评估", doc_year=2024, now=now,
        )
        upsert_node_source(
            conn,
            node_id=nid, doc_id="doc_2019", name="急性ST段抬高型心肌梗死", label="Disease",
            dict_term_code="I21.300x004",
            properties={
                "diagnosticCriteria": "心肌梗死是指急性心肌损伤（血清 cTn 增高和/或回落且至少1次高于99百分位值），"
                "同时有急性心肌缺血的临床证据（缺血症状、新缺血性心电图改变、新病理性Q波、影像学证据或冠脉血栓）。",
            },
            evidence={"properties": {"diagnosticCriteria": {"quote": "2019 综合指南诊断标准原句", "page_no": 5}}},
            source_section="诊断与危险分层", doc_year=2019, now=now,
        )
        upsert_node_source(
            conn,
            node_id=nid, doc_id="doc_2001", name="急性ST段抬高型心肌梗死", label="Disease",
            dict_term_code="I21.300x004",
            properties={"diagnosticCriteria": "必须至少具备以下3条标准中的2条：①缺血性胸痛；②心电图动态演变；③血清标志物动态改变。"},
            evidence={"properties": {"diagnosticCriteria": {"quote": "2001 旧指南原句", "page_no": 2}}},
            source_section="诊断标准", doc_year=2001, now=now,
        )
        reduce_node(conn, nid, now=now)
    return nid


class GraphConflictResolverTests(unittest.TestCase):
    def test_merge_decision_fuses_comprehensive_and_specific_docs_and_persists_across_reduce(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db, _settings, svc = _make_env(Path(tmp))
            nid = _seed_stemi_three_docs(db)

            # Before AI resolution, 2024 narrow doc defaulted on top and 3-doc conflict exists.
            with db.connect() as conn:
                before = dict(conn.execute("SELECT * FROM kg_nodes WHERE id = ?", (nid,)).fetchone())
            self.assertIn("diagnosticCriteria", json.loads(before["conflicts_json"]))
            self.assertIn("multi_doc_conflict", json.loads(before["quality_flags"]))

            merged_text = (
                "心肌梗死需具备急性心肌损伤（血清 cTn 增高/回落且至少1次>第99百分位上限）合并急性心肌缺血证据；"
                "STEMI 典型心电图表现为至少 2 个相邻导联新出现 ST 段抬高。"
            )
            seen_payloads: list[dict] = []

            async def fake_chat(user: str, **_kwargs) -> str:
                seen_payloads.append(json.loads(user))
                return json.dumps({
                    "resolutions": [{
                        "prop_key": "diagnosticCriteria",
                        "decision": "merge",
                        "adopted_doc_ids": ["doc_2019", "doc_2024"],
                        "final_value": merged_text,
                        "reason": "以2019综合指南完整定义为主干，补充2024溶栓共识的STEMI特异心电图标准，淘汰2001过时3选2旧标准。",
                    }]
                }, ensure_ascii=False)

            with mock.patch.object(svc.llm, "_chat", side_effect=fake_chat):
                summary = asyncio.run(svc.resolve_graph_conflicts(node_ids=[nid]))

            self.assertEqual(summary["processed_nodes"], 1)
            self.assertEqual(summary["merged_properties"], 1)
            self.assertEqual(summary["resolved_properties"], 1)
            self.assertEqual(len(seen_payloads), 1)
            sent_cands = seen_payloads[0]["conflicts"][0]["candidates"]
            self.assertEqual(len(sent_cands), 3)
            self.assertTrue(any(c["evidence_quote"] == "2019 综合指南诊断标准原句" for c in sent_cands))

            with db.connect() as conn:
                after = dict(conn.execute("SELECT * FROM kg_nodes WHERE id = ?", (nid,)).fetchone())
            self.assertEqual(json.loads(after["properties_json"])["diagnosticCriteria"], merged_text)
            self.assertEqual(json.loads(after["conflicts_json"]), {})
            self.assertNotIn("multi_doc_conflict", json.loads(after["quality_flags"]))
            self.assertIsNone(after["reviewed_by"])  # Must NOT human-lock automatically
            ev = json.loads(after["evidence_json"])
            self.assertEqual(ev["properties"]["diagnosticCriteria"]["doc_id"], "doc_2019")
            resolutions = json.loads(after["conflict_resolutions_json"])
            self.assertEqual(resolutions["diagnosticCriteria"]["decision"], "merge")
            self.assertEqual(resolutions["diagnosticCriteria"]["resolved_by"], "ai")

            # Unrelated 4th doc adding another property must NOT wipe AI merge or re-create conflict.
            _insert_doc(db, "doc_2025_care", "心肌梗死护理规范（2025）", "2025_care.pdf")
            with db.connect() as conn:
                upsert_node_source(
                    conn,
                    node_id=nid, doc_id="doc_2025_care", name="急性ST段抬高型心肌梗死", label="Disease",
                    dict_term_code="I21.300x004", properties={"specialty": "心内科"}, doc_year=2025,
                )
                reduce_node(conn, nid)
                kept = dict(conn.execute("SELECT * FROM kg_nodes WHERE id = ?", (nid,)).fetchone())
            self.assertEqual(json.loads(kept["properties_json"])["diagnosticCriteria"], merged_text)
            self.assertEqual(json.loads(kept["properties_json"])["specialty"], "心内科")
            self.assertEqual(json.loads(kept["conflicts_json"]), {})

            # New 2026 doc with a brand-new diagnosticCriteria invalidates signature and re-surfaces conflict.
            _insert_doc(db, "doc_2026", "心肌梗死第五版全球定义（2026）", "2026_udmi5.pdf")
            with db.connect() as conn:
                upsert_node_source(
                    conn,
                    node_id=nid, doc_id="doc_2026", name="急性ST段抬高型心肌梗死", label="Disease",
                    dict_term_code="I21.300x004",
                    properties={"diagnosticCriteria": "第五版全球定义最新诊断标准"},
                    doc_year=2026,
                )
                reduce_node(conn, nid)
                reopened = dict(conn.execute("SELECT * FROM kg_nodes WHERE id = ?", (nid,)).fetchone())
            self.assertEqual(len(json.loads(reopened["conflicts_json"])["diagnosticCriteria"]), 4)

    def test_select_older_reasonable_doc_over_newer_unreasonable_extraction(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db, _settings, svc = _make_env(Path(tmp))
            _insert_doc(db, "doc_2019", "2019肥厚型心肌病摘要", "2019.pdf")
            _insert_doc(db, "doc_2010", "2010肥厚型心肌病诊治指南", "2010.pdf")
            now = utc_now()
            nid = "node_hcm"
            good_2010 = "超声心动图或心脏MRI示左心室任一节段舒张末期室壁厚度≥15mm，且不能完全由异常负荷解释。"
            with db.connect() as conn:
                conn.execute(
                    "INSERT INTO kg_nodes(id, doc_id, label, name, code, dict_term_code, "
                    "properties_json, status, quality_score, created_at, updated_at) "
                    "VALUES (?, 'doc_2019', 'Disease', '肥厚型心肌病', 'I42.200', 'I42.200', '{}', 'active', 0.9, ?, ?)",
                    (nid, now, now),
                )
                upsert_node_source(
                    conn, node_id=nid, doc_id="doc_2019", name="肥厚型心肌病", label="Disease",
                    dict_term_code="I42.200", properties={"diagnosticCriteria": "详见临床综合判断"},
                    evidence={"properties": {"diagnosticCriteria": {"quote": "2019泛泛句子", "page_no": 1}}},
                    doc_year=2019, now=now,
                )
                upsert_node_source(
                    conn, node_id=nid, doc_id="doc_2010", name="肥厚型心肌病", label="Disease",
                    dict_term_code="I42.200", properties={"diagnosticCriteria": good_2010},
                    evidence={"properties": {"diagnosticCriteria": {"quote": "2010完整室壁厚度诊断原句", "page_no": 4}}},
                    doc_year=2010, now=now,
                )
                reduce_node(conn, nid, now=now)

            async def fake_chat(_user: str, **_kwargs) -> str:
                return json.dumps({
                    "resolutions": [{
                        "prop_key": "diagnosticCriteria",
                        "decision": "select",
                        "selected_doc_id": "doc_2010",
                        "reason": "2019年抽取内容为空泛表述不具备诊断价值，2010年内容准确完整，优先采纳2010年。",
                    }]
                }, ensure_ascii=False)

            with mock.patch.object(svc.llm, "_chat", side_effect=fake_chat):
                res = asyncio.run(svc.resolve_graph_conflicts(node_ids=[nid]))

            self.assertEqual(res["selected_properties"], 1)
            with db.connect() as conn:
                row = dict(conn.execute("SELECT * FROM kg_nodes WHERE id = ?", (nid,)).fetchone())
            self.assertEqual(json.loads(row["properties_json"])["diagnosticCriteria"], good_2010)
            self.assertEqual(json.loads(row["conflicts_json"]), {})
            self.assertEqual(json.loads(row["evidence_json"])["properties"]["diagnosticCriteria"]["doc_id"], "doc_2010")

    def test_unresolved_conflict_is_cached_until_force_and_hallucinated_doc_id_degrades_safely(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db, _settings, svc = _make_env(Path(tmp))
            nid = _seed_stemi_three_docs(db)

            calls = 0

            async def fake_chat_hallucinated(_user: str, **_kwargs) -> str:
                nonlocal calls
                calls += 1
                return json.dumps({
                    "resolutions": [
                        {
                            "prop_key": "diagnosticCriteria",
                            "decision": "select",
                            "selected_doc_id": "doc_not_exist",
                            "reason": "编造的文档ID",
                        },
                        {
                            "prop_key": "fabricatedProp",
                            "decision": "merge",
                            "final_value": "不应写入",
                        },
                    ]
                }, ensure_ascii=False)

            with mock.patch.object(svc.llm, "_chat", side_effect=fake_chat_hallucinated):
                res1 = asyncio.run(svc.resolve_graph_conflicts(node_ids=[nid]))
                # Second non-force call skips already-evaluated unresolved signature (zero LLM calls).
                res2 = asyncio.run(svc.resolve_graph_conflicts(node_ids=[nid], force=False))
                # Explicit force re-runs LLM.
                res3 = asyncio.run(svc.resolve_graph_conflicts(node_ids=[nid], force=True))

            self.assertEqual(res1["unresolved_properties"], 1)
            self.assertEqual(res1["resolved_properties"], 0)
            self.assertEqual(res2["processed_nodes"], 0)
            self.assertEqual(res3["processed_nodes"], 1)
            self.assertEqual(calls, 2)

            with db.connect() as conn:
                row = dict(conn.execute("SELECT * FROM kg_nodes WHERE id = ?", (nid,)).fetchone())
            self.assertNotIn("fabricatedProp", json.loads(row["properties_json"]))
            self.assertIn("diagnosticCriteria", json.loads(row["conflicts_json"]))
            self.assertEqual(
                json.loads(row["conflict_resolutions_json"])["diagnosticCriteria"]["decision"],
                "unresolved",
            )

    def test_human_resolution_is_preserved_across_reduce_and_api_endpoint_works(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db, _settings, svc = _make_env(Path(tmp))
            nid = _seed_stemi_three_docs(db)

            # 1) Test HTTP API list counts.conflicts & resolve-conflicts endpoint
            app = FastAPI()
            app.include_router(assets_router, prefix="/api/knowledge")
            app.include_router(review_router, prefix="/api/knowledge")
            app.dependency_overrides[get_knowledge_center_service] = lambda: svc
            client = TestClient(app)

            list_before = client.get("/api/knowledge/kg/nodes").json()
            self.assertEqual(list_before["counts"]["conflicts"], 1)

            async def fake_chat(_user: str, **_kwargs) -> str:
                return json.dumps({
                    "resolutions": [{
                        "prop_key": "diagnosticCriteria",
                        "decision": "select",
                        "selected_doc_id": "doc_2019",
                        "reason": "2019综合指南更完整准确",
                    }]
                }, ensure_ascii=False)

            with mock.patch.object(svc.llm, "_chat", side_effect=fake_chat):
                api_res = client.post("/api/knowledge/kg/resolve-conflicts", json={"force": True})
            self.assertEqual(api_res.status_code, 200)
            self.assertEqual(api_res.json()["resolved_properties"], 1)

            list_after = client.get("/api/knowledge/kg/nodes").json()
            self.assertEqual(list_after["counts"]["conflicts"], 0)
            detail = client.get(f"/api/knowledge/kg/nodes/{nid}").json()
            self.assertEqual(detail["node"]["conflicts"], {})
            self.assertEqual(detail["node"]["conflict_resolutions"]["diagnosticCriteria"]["decision"], "select")

            # 2) Verify human resolution via update_kg_node doesn't pop back after unrelated reduce_node
            nid2 = "node_human_lock"
            now = utc_now()
            with db.connect() as conn:
                conn.execute(
                    "INSERT INTO kg_nodes(id, doc_id, label, name, code, dict_term_code, "
                    "properties_json, status, quality_score, created_at, updated_at) "
                    "VALUES (?, 'doc_2024', 'Disease', '不稳定型心绞痛', 'I20.000', 'I20.000', '{}', 'active', 0.9, ?, ?)",
                    (nid2, now, now),
                )
                upsert_node_source(
                    conn, node_id=nid2, doc_id="doc_2024", name="不稳定型心绞痛", label="Disease",
                    dict_term_code="I20.000", properties={"diagnosticCriteria": "值A"}, doc_year=2024, now=now,
                )
                upsert_node_source(
                    conn, node_id=nid2, doc_id="doc_2019", name="不稳定型心绞痛", label="Disease",
                    dict_term_code="I20.000", properties={"diagnosticCriteria": "值B"}, doc_year=2019, now=now,
                )
                reduce_node(conn, nid2, now=now)

            svc.update_kg_node(
                nid2,
                properties={"diagnosticCriteria": "值B"},
                resolved_conflict_keys=["diagnosticCriteria"],
                adopted_property_sources={"diagnosticCriteria": "doc_2019"},
            )
            # Another doc touches unrelated property -> human-resolved conflict must stay cleared!
            with db.connect() as conn:
                upsert_node_source(
                    conn, node_id=nid2, doc_id="doc_2001", name="不稳定型心绞痛", label="Disease",
                    dict_term_code="I20.000", properties={"specialty": "心内科"}, doc_year=2001, now=now,
                )
                reduce_node(conn, nid2, now=now)
                row2 = dict(conn.execute("SELECT * FROM kg_nodes WHERE id = ?", (nid2,)).fetchone())
            self.assertEqual(json.loads(row2["conflicts_json"]), {})
            self.assertEqual(json.loads(row2["properties_json"])["diagnosticCriteria"], "值B")

    def test_deleting_conflicting_doc_cleans_up_resolution_reversibly(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db, _settings, svc = _make_env(Path(tmp))
            nid = _seed_stemi_three_docs(db)

            async def fake_chat(_user: str, **_kwargs) -> str:
                return json.dumps({
                    "resolutions": [{
                        "prop_key": "diagnosticCriteria",
                        "decision": "merge",
                        "adopted_doc_ids": ["doc_2019", "doc_2024"],
                        "final_value": "融合版诊断依据",
                        "reason": "融合2019与2024",
                    }]
                }, ensure_ascii=False)

            with mock.patch.object(svc.llm, "_chat", side_effect=fake_chat):
                asyncio.run(resolve_node_conflicts_with_llm(db, svc.llm, svc.prompt_service, node_ids=[nid]))

            with mock.patch.object(svc, "_invalidate_business_rows", return_value={}):
                svc.delete_document_cascade("doc_2024")
                svc.delete_document_cascade("doc_2001")

            with db.connect() as conn:
                row = dict(conn.execute("SELECT * FROM kg_nodes WHERE id = ?", (nid,)).fetchone())
            self.assertEqual(row["source_count"], 1)
            self.assertEqual(json.loads(row["conflicts_json"]), {})
            self.assertEqual(json.loads(row["conflict_resolutions_json"]), {})
            self.assertIn("急性心肌损伤", json.loads(row["properties_json"])["diagnosticCriteria"])


if __name__ == "__main__":
    unittest.main()
