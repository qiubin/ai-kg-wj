"""Tests for paginated graph node list, single-node detail, related-nodes, and relationships APIs."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.knowledge.assets import router as assets_router
from app.api.knowledge.providers import get_knowledge_center_service
from app.core.config import Settings
from app.db.database import Database, utc_now
from app.services.graph_evidence_screen import screen_relation
from app.services.knowledge_center.graph_consolidation import reduce_rel, upsert_rel_source
from app.services.knowledge_center_service import KnowledgeCenterService


def _make_service(tmpdir: str) -> tuple[KnowledgeCenterService, Database]:
    db_path = Path(tmpdir) / "paginated_graph_test.db"
    settings = Settings(sqlite_path=str(db_path))
    db = Database(db_path)
    svc = KnowledgeCenterService(db=db, settings=settings)
    return svc, db


def _seed_sample_graph(db: Database) -> None:
    now = utc_now()
    with db.connect() as conn:
        conn.execute(
            "INSERT INTO documents (id, filename, title, file_path, status, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, 'parsed', ?, ?)",
            ("doc1", "stemi_2019.pdf", "STEMI 2019 指南", "/tmp/stemi_2019.pdf", now, now),
        )
        # Graph template with Chinese relation names
        tpl_payload = {
            "node_classes": [{"classCode": "Disease", "className": "疾病"}],
            "relation_templates": [
                {"relationCode": "DISEASE_HAS_EVALUATION_FORM", "relationName": "评估表单"},
                {"relationCode": "DISEASE_HAS_EXAM_BASIS", "relationName": "检查依据"},
            ],
        }
        conn.execute(
            "INSERT INTO knowledge_templates (id, name, template_type, payload_json, created_at, updated_at) "
            "VALUES (?, ?, 'graph', ?, ?, ?)",
            ("tpl1", "疾病", json.dumps(tpl_payload, ensure_ascii=False), now, now),
        )
        # Seed nodes: 1 Disease + 4 neighbors (2 with hard issues, 2 with soft-only or clean)
        nodes = [
            ("d1", "doc1", "急性ST段抬高型心肌梗死", "Disease", "I21.300x004", "ICD10", "ICD字典", "I21.300x004",
             json.dumps({"diagnosticCriteria": "ST段抬高"}, ensure_ascii=False), "{}", "active", 0.92, "[]", "{}"),
            ("eb1", "doc1", "ST段弓背向上抬高", "ExamBasis", "", "", "", "",
             "{}", "{}", "pending", 0.65, json.dumps(["basis_no_dict_code", "no_code"]), "{}"),
            ("lb1", "doc1", "肌钙蛋白I", "LabBasis", "LAB_CTNI", "LAB", "检验字典", "LAB_CTNI",
             json.dumps({"meaning": "升高"}), "{}", "active", 0.88, json.dumps(["multi_doc_conflict"]),
             json.dumps({"meaning": [{"doc_id": "doc1", "doc_title": "指南A", "value": "升高"}, {"doc_id": "doc2", "doc_title": "指南B", "value": "显著升高"}]}),),
            ("ef1", "doc1", "CRUSADE评分", "AssessmentScale", "", "", "", "",
             "{}", "{}", "active", 0.62, json.dumps(["props_empty", "no_code", "no_evidence"]), "{}"),
            ("dr1", "doc1", "阿司匹林", "Drug", "DRUG01", "DRUG", "药品字典", "DRUG01",
             json.dumps({"dose": "300mg"}), "{}", "active", 0.95, "[]", "{}"),
        ]
        for n in nodes:
            conn.execute(
                "INSERT INTO kg_nodes (id, doc_id, name, label, code, dict_code, dict_name, dict_term_code, "
                "properties_json, evidence_json, status, quality_score, quality_flags, conflicts_json, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (*n, now, now),
            )
        rels = [
            ("r1", "doc1", "d1", "急性ST段抬高型心肌梗死", "eb1", "ST段弓背向上抬高",
             "DISEASE_HAS_EXAM_BASIS", "DISEASE_HAS_EXAM_BASIS",
             json.dumps({"polarity": "POS", "role": "DIAGNOSTIC"}), json.dumps({"quote": "ST段弓背抬高", "page_no": 6}),
             "pending", json.dumps(["basis_endpoint_no_code"])),
            ("r2", "doc1", "d1", "急性ST段抬高型心肌梗死", "lb1", "肌钙蛋白I",
             "DISEASE_HAS_LAB_BASIS", "DISEASE_HAS_LAB_BASIS",
             json.dumps({"direction": "HIGH"}), json.dumps({"quote": "肌钙蛋白升高", "page_no": 4}),
             "active", "[]"),
            ("r3", "doc1", "d1", "急性ST段抬高型心肌梗死", "ef1", "CRUSADE评分",
             "DISEASE_HAS_EVALUATION_FORM", "DISEASE_HAS_EVALUATION_FORM",
             "{}", json.dumps({"quote": "使用CRUSADE评分", "page_no": 8}),
             "active", "[]"),
            ("r4", "doc1", "d1", "急性ST段抬高型心肌梗死", "dr1", "阿司匹林",
             "HAS_DRUG", "HAS_DRUG",
             "{}", "{}", "active", "[]"),
        ]
        for r in rels:
            conn.execute(
                "INSERT INTO kg_relationships (id, doc_id, start_node_id, start_node_name, end_node_id, end_node_name, "
                "relation_type, relation_name, properties_json, evidence_json, status, quality_flags, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (*r, now, now),
            )


class GraphPaginatedQueriesTests(unittest.TestCase):
    def test_evidence_groups_keep_spans_and_pagination_separate(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            service, db = _make_service(tmp)
            _seed_sample_graph(db)
            ev = {"quote": "公共引文", "page_no": 1, "chunk_index": 0, "start": 0, "end": 4, "status": "exact"}
            with db.connect() as conn:
                conn.execute("UPDATE kg_relationships SET evidence_json=?", (json.dumps(ev),))
                conn.execute("UPDATE kg_relationships SET evidence_json=? WHERE id='r3'",
                             (json.dumps(dict(ev, start=8, end=12)),))
                conn.execute("UPDATE kg_relationships SET doc_id='other' WHERE id='r4'")
            first = service.list_kg_node_relationships("d1", scope="evidence", page_size=1)
            second = service.list_kg_node_relationships("d1", scope="evidence", page_size=1, page=2)
            self.assertEqual((first["citation_total"], first["total"]), (3, 4))
            self.assertEqual(first["items"][0]["citation_count"], 2)
            self.assertEqual(second["items"][0]["citation_position"], 2)
            self.assertEqual(second["items"][0]["citation_group"], 1)
            active = service.list_kg_node_relationships("d1", scope="evidence", status="active")
            self.assertEqual((active["citation_total"], active["total"]), (3, 3))
            with db.connect() as conn:
                conn.execute("UPDATE kg_relationships SET evidence_json='bad'")
            unmatched = service.list_kg_node_relationships("d1", scope="evidence")
            self.assertEqual((unmatched["citation_total"], unmatched["literal_total"]), (4, 0))

    def test_literal_scope_and_direction_with_mixed_edges(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            service, db = _make_service(tmp)
            _seed_sample_graph(db)
            with db.connect() as conn:
                conn.execute("UPDATE kg_nodes SET properties_json=? WHERE id='d1'",
                             (json.dumps({"aliases": ["STEMI"]}),))
                conn.execute("UPDATE kg_relationships SET start_node_id='dr1', end_node_id='d1', "
                             "evidence_json=? WHERE id='r4'",
                             (json.dumps({"quote": "阿司匹林与STEMI相关", "status": "exact_ws"}),))
            page = service.list_kg_node_relationships("d1", scope="literal", page_size=1)
            self.assertEqual((page["total"], page["literal_total"], page["total_all"]), (1, 1, 4))
            self.assertEqual(page["items"][0]["id"], "r4")
            self.assertEqual(service.list_kg_node_relationships("d1", direction="inbound")["total"], 1)
            self.assertEqual(service.list_kg_node_relationships("d1", direction="outbound")["total"], 3)
            self.assertEqual(service.list_kg_node_relationships("d1", scope="literal", direction="outbound")["total"], 0)
            self.assertEqual(service.list_kg_node_relationships("dr1", scope="literal")["total"], 1)

    def test_literal_screen_custom_template(self) -> None:
        edge = {"status": "active", "doc_id": "one", "relation_type": "CUSTOM"}
        start = {"status": "active", "label": "Device", "name": "仪器"}
        end = {"status": "active", "label": "Component", "name": "模块"}
        ev = {"quote": "仪器在温度≥ 20℃时使用模块", "status": "exact"}
        self.assertEqual(screen_relation(edge, start, end, ev, {"condition": "温度≥20℃"}), "")
        for invalid in (None, [], {}, dict(ev, status="fuzzy"), dict(ev, doc_id="two"),
                        dict(ev, unreviewed_claims=[{}]), dict(ev, quote="仅模块")):
            self.assertTrue(screen_relation(edge, start, end, invalid, {}))
        self.assertTrue(screen_relation(edge, start, end, ev, {"condition": "温度≤20℃"}))
        self.assertTrue(screen_relation(edge, start, end, ev, {"condition": "0℃"}))
        self.assertTrue(screen_relation(edge, start, dict(end, status="pending"), ev, {}))
        self.assertTrue(screen_relation(edge, start, dict(end, label="LabBasis"), ev, {}))
        self.assertTrue(screen_relation(edge, start, dict(end, name="ABC"),
                                        dict(ev, quote="仪器XABC"), {}))

    def test_multi_document_claim_keeps_attributes_and_evidence_together(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            _, db = _make_service(tmp)
            _seed_sample_graph(db)
            with db.connect() as conn:
                def row():
                    reduce_rel(conn, "r4")
                    return dict(conn.execute("SELECT * FROM kg_relationships WHERE id='r4'").fetchone())

                upsert_rel_source(conn, rel_id="r4", doc_id="doc1", properties={"value": 0, "enabled": False},
                                  quality_score=0.7, confidence=0.6, doc_year=2021)
                upsert_rel_source(conn, rel_id="r4", doc_id="doc2", status="pending", doc_year=2025,
                                  properties={"condition": "乙", "recommendation_class": "IIa"},
                                  evidence={"quote": "仅乙"}, source_section="乙章节", confidence=0.99)
                first = row()
                self.assertEqual(json.loads(first["properties_json"]), {"value": 0, "enabled": False})
                self.assertEqual(first["doc_id"], "doc1")
                self.assertEqual(first["source_section"], "")
                self.assertEqual((first["quality_score"], first["confidence"]), (0.7, 0.6))
                self.assertNotIn("quote", json.loads(first["evidence_json"]))
                self.assertEqual(json.loads(first["evidence_json"])["sources"][0]["source_status"], "pending")
                conn.execute("UPDATE kg_rel_sources SET status='active' WHERE rel_id='r4' AND doc_id='doc2'")
                second = row()
                self.assertEqual(second["doc_id"], "doc2")
                self.assertEqual(json.loads(second["evidence_json"])["quote"], "仅乙")
                self.assertNotIn("value", json.loads(second["properties_json"]))
                conn.execute("UPDATE kg_relationships SET reviewed_by='human' WHERE id='r4'")
                upsert_rel_source(conn, rel_id="r4", doc_id="doc1", doc_year=2026,
                                  properties={"condition": "甲"}, evidence={"quote": "仅甲"})
                locked = row()
                self.assertEqual(locked["doc_id"], "doc2")
                self.assertEqual(locked["properties_json"], second["properties_json"])
                self.assertEqual(json.loads(locked["evidence_json"])["quote"], "仅乙")
                self.assertEqual(len(json.loads(locked["evidence_json"])["sources"]), 2)

    def test_manual_relationship_review_preserves_name_and_unresolved_issues(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            service, db = _make_service(tmp)
            _seed_sample_graph(db)
            missing = ["basis_no_direction", "basis_no_evidence", "no_relation_evidence"]
            unresolved = ["basis_endpoint_no_code", "basis_evidence_mismatch"]
            with db.connect() as conn:
                conn.execute(
                    "UPDATE kg_relationships SET quality_flags = ?, evidence_json = ? WHERE id = ?",
                    (json.dumps(missing + unresolved), "{}", "r1"),
                )

            incomplete = service.update_kg_relationship(
                "r1", properties={"role": "DIAGNOSTIC"}, status="active",
            )
            self.assertEqual(json.loads(incomplete["quality_flags"]), missing + unresolved)

            with self.assertRaisesRegex(ValueError, "心电图形态"):
                service.update_kg_relationship(
                    "r1", properties={"role": "DIAGNOSTIC", "polarity": "POS", "evidence_text": "测试指南引句"},
                    status="active",
                )
            custom_name = "人工核对的检查依据"
            saved = service.update_kg_relationship(
                "r1",
                relation_name=custom_name,
                properties={"role": "DIAGNOSTIC", "polarity": "POS", "evidence_text": "心电图可见ST段弓背向上型抬高。"},
                status="active",
            )
            self.assertEqual(json.loads(saved["quality_flags"]), unresolved)
            relations = service.list_kg_node_relationships("d1", keyword=custom_name)
            self.assertEqual(
                [(item["id"], item["relation_name"], item["relation_display_name"]) for item in relations["items"]],
                [("r1", custom_name, custom_name)],
            )
            exam_type = next(
                item for item in relations["relation_type_counts"] if item["code"] == "DISEASE_HAS_EXAM_BASIS"
            )
            self.assertIn("检查依据", exam_type["name"])
            self.assertNotEqual(exam_type["name"], custom_name)
            for flag in missing:
                with self.subTest(flag=flag):
                    self.assertEqual(service.list_kg_node_review_issues("d1", kind="relation", issue=flag)["total"], 0)
            self.assertEqual(
                service.list_kg_node_review_issues("d1", kind="relation", issue="basis_endpoint_no_code")["total"], 1,
            )

    def test_review_issues_and_exact_relationship_filters(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            service, db = _make_service(tmp)
            _seed_sample_graph(db)

            first_page = service.list_kg_node_review_issues("d1", page_size=2)
            next_page = service.list_kg_node_review_issues("d1", page=2, page_size=2)
            detail = service.get_kg_node_detail("d1")["summary"]
            self.assertEqual(first_page["total"], detail["pending_issue_count"])
            self.assertEqual([item["kind"] for item in first_page["items"]], ["related_node", "related_node"])
            self.assertEqual([item["target_id"] for item in next_page["items"]], ["r1"])
            conflicts = service.list_kg_node_review_issues("d1", kind="related_node", issue="multi_doc_conflict")
            self.assertEqual([item["target_id"] for item in conflicts["items"]], ["lb1"])
            self.assertEqual(service.list_kg_node_review_issues("d1", keyword="no-match")["total"], 0)

            pending = service.list_kg_node_relationships("d1", direction="outbound", status="pending")
            self.assertEqual([item["id"] for item in pending["items"]], ["r1"])
            located = service.list_kg_node_relationships("d1", relation_id="r2")
            self.assertEqual([item["id"] for item in located["items"]], ["r2"])
            targets = service.list_kg_node_related_nodes("d1", node_ids=["dr1"])
            self.assertEqual([item["node"]["id"] for item in targets["items"]], ["dr1"])

    def test_nodes_page_detail_related_and_relationships(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            svc, db = _make_service(tmp)
            _seed_sample_graph(db)

            app = FastAPI()
            app.include_router(assets_router, prefix="/api/knowledge")
            app.dependency_overrides[get_knowledge_center_service] = lambda: svc
            client = TestClient(app)

            # 1. Main paginated list
            res = client.get("/api/knowledge/kg/nodes", params={"page": 1, "page_size": 2})
            self.assertEqual(res.status_code, 200)
            body = res.json()
            self.assertEqual(body["total"], 5)
            self.assertEqual(len(body["items"]), 2)
            self.assertEqual(body["counts"]["all"], 5)
            self.assertEqual(body["counts"]["pending"], 1)
            self.assertEqual(body["counts"]["relationships"], 4)

            # Filter by label=Disease & verify per-row relation_count / relation_issue_count
            res_dis = client.get("/api/knowledge/kg/nodes", params={"label": "Disease"})
            self.assertEqual(res_dis.status_code, 200)
            dis_items = res_dis.json()["items"]
            self.assertEqual(len(dis_items), 1)
            self.assertEqual(dis_items[0]["id"], "d1")
            self.assertEqual(dis_items[0]["relation_count"], 4)
            self.assertEqual(dis_items[0]["relation_issue_count"], 1)
            self.assertEqual(dis_items[0]["related_node_count"], 4)

            # Picker mode with exclude_id & keyword
            res_pick = client.get(
                "/api/knowledge/kg/nodes",
                params={"keyword": "阿司", "exclude_id": "d1", "include_summary": "false"},
            )
            self.assertEqual(res_pick.status_code, 200)
            self.assertEqual([x["id"] for x in res_pick.json()["items"]], ["dr1"])

            # 2. Single node detail + summary counts
            det = client.get("/api/knowledge/kg/nodes/d1")
            self.assertEqual(det.status_code, 200)
            det_body = det.json()
            self.assertEqual(det_body["node"]["id"], "d1")
            # Hard issues on neighbors: eb1 (pending + basis_no_dict_code) & lb1 (multi_doc_conflict) -> 2 (NOT ef1 with soft props_empty/no_evidence!)
            self.assertEqual(det_body["summary"]["related_nodes_count"], 4)
            self.assertEqual(det_body["summary"]["related_nodes_issue_count"], 2)
            self.assertEqual(det_body["summary"]["relations_count"], 4)
            self.assertEqual(det_body["summary"]["relations_issue_count"], 1)
            self.assertEqual(det_body["summary"]["disease_code"], "I21.300x004")

            # 3. Related nodes paginated & filtered + Chinese relation names
            rel_nodes = client.get("/api/knowledge/kg/nodes/d1/related-nodes", params={"page": 1, "page_size": 2})
            self.assertEqual(rel_nodes.status_code, 200)
            rn_body = rel_nodes.json()
            self.assertEqual(rn_body["total_all"], 4)
            self.assertEqual(rn_body["issue_total"], 2)
            self.assertEqual(len(rn_body["items"]), 2)
            # Hard-issue nodes come first: eb1 and lb1
            self.assertEqual({x["node"]["id"] for x in rn_body["items"]}, {"eb1", "lb1"})

            # Scope=issues excludes soft-only ef1
            rn_issues = client.get("/api/knowledge/kg/nodes/d1/related-nodes", params={"scope": "issues"})
            self.assertEqual(rn_issues.json()["total"], 2)

            # Soft-only ef1 still shows Chinese relation_name from template ("评估表单") and soft hints
            rn_ef = client.get("/api/knowledge/kg/nodes/d1/related-nodes", params={"label": "AssessmentScale"})
            ef_entry = rn_ef.json()["items"][0]
            self.assertFalse(ef_entry["has_hard_issue"])
            self.assertIn("props_empty", ef_entry["soft_hint_flags"])
            self.assertEqual(ef_entry["relations"][0]["relation_name"], "评估表单")

            # 4. Relationships paginated + template & built-in Chinese mapping + endpoint summary
            rels_res = client.get("/api/knowledge/kg/nodes/d1/relationships", params={"page": 1, "page_size": 10})
            self.assertEqual(rels_res.status_code, 200)
            rels_body = rels_res.json()
            self.assertEqual(rels_body["total_all"], 4)
            self.assertEqual(rels_body["issue_total"], 1)
            by_id = {x["id"]: x for x in rels_body["items"]}
            # All relation display names should be resolved to Chinese (never raw uppercase English code)
            self.assertNotEqual(by_id["r1"]["relation_display_name"], "DISEASE_HAS_EXAM_BASIS")
            self.assertIn("检查依据", by_id["r1"]["relation_display_name"])
            self.assertNotEqual(by_id["r2"]["relation_display_name"], "DISEASE_HAS_LAB_BASIS")
            self.assertIn("检验依据", by_id["r2"]["relation_display_name"])
            self.assertEqual(by_id["r3"]["relation_display_name"], "评估表单")
            self.assertNotEqual(by_id["r4"]["relation_display_name"], "HAS_DRUG")
            self.assertEqual(by_id["r4"]["other_node"]["code"], "DRUG01")
            self.assertEqual(by_id["r1"]["has_issue"], True)

            # 404 check
            self.assertEqual(client.get("/api/knowledge/kg/nodes/not-exist").status_code, 404)


if __name__ == "__main__":
    unittest.main()
