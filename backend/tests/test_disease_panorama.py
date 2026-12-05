"""Tests for disease panorama overview, multi-hop subgraph, neighbor expansion, and doc/keyword pagination fixes."""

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
from app.services.knowledge_center_service import KnowledgeCenterService


def _make_client(tmpdir: str) -> tuple[TestClient, KnowledgeCenterService, Database]:
    db_path = Path(tmpdir) / "panorama_test.db"
    settings = Settings(sqlite_path=str(db_path))
    db = Database(db_path)
    svc = KnowledgeCenterService(db=db, settings=settings)
    app = FastAPI()
    app.include_router(assets_router, prefix="/api/knowledge")
    app.dependency_overrides[get_knowledge_center_service] = lambda: svc
    return TestClient(app), svc, db


def _seed_multihop_graph(db: Database) -> None:
    now = utc_now()
    with db.connect() as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS basis_standards (
                id TEXT PRIMARY KEY,
                edge_id TEXT,
                doc_id TEXT,
                disease_code TEXT,
                disease_name TEXT,
                item_kind TEXT,
                item_code TEXT,
                item_name TEXT,
                judgment_json TEXT DEFAULT '{}',
                evidence_text TEXT DEFAULT '',
                source_name TEXT DEFAULT '',
                status TEXT DEFAULT 'pending',
                content_hash TEXT DEFAULT '',
                reject_reason TEXT DEFAULT '',
                created_at TEXT,
                updated_at TEXT,
                source_hash TEXT DEFAULT '',
                human_locked INTEGER DEFAULT 0,
                reference_range TEXT DEFAULT '',
                quality_flags TEXT DEFAULT '[]',
                reviewed_by TEXT DEFAULT '',
                reviewed_at TEXT DEFAULT ''
            );
            CREATE TABLE IF NOT EXISTS generated_rules (
                id TEXT PRIMARY KEY,
                doc_id TEXT,
                disease_code TEXT,
                disease_name TEXT,
                rule_type TEXT DEFAULT 'k_of_n',
                condition_json TEXT DEFAULT '{}',
                min_hit INTEGER DEFAULT 1,
                dedup_key TEXT DEFAULT '',
                source_edge_ids TEXT DEFAULT '[]',
                evidence_texts TEXT DEFAULT '[]',
                llm_reason TEXT DEFAULT '',
                test_case_json TEXT DEFAULT '{}',
                status TEXT DEFAULT 'pending',
                content_hash TEXT DEFAULT '',
                reject_reason TEXT DEFAULT '',
                created_at TEXT,
                updated_at TEXT,
                human_locked INTEGER DEFAULT 0,
                quality_flags TEXT DEFAULT '[]',
                reviewed_by TEXT DEFAULT '',
                reviewed_at TEXT DEFAULT ''
            );
            """
        )
        conn.execute(
            "INSERT INTO documents (id, filename, title, file_path, status, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, 'parsed', ?, ?)",
            ("doc_ami", "ami.pdf", "AMI 指南", "/tmp/ami.pdf", now, now),
        )
        conn.execute(
            "INSERT INTO documents (id, filename, title, file_path, status, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, 'parsed', ?, ?)",
            ("doc_hcm", "hcm.pdf", "HCM 指南", "/tmp/hcm.pdf", now, now),
        )

        # Nodes:
        # d_stemi (doc_ami) -> plan1 -> drug1 (shared with d_hcm!) -> regimen1 -> pop1
        # d_stemi -> eb1 (pending ExamBasis)
        # d_mi (doc_ami, sibling of d_stemi) -> sym1
        # d_hcm (doc_hcm) -> drug1, check_hcm
        # orphan_eb (unattached!)
        nodes = [
            ("d_stemi", "doc_ami", "急性ST段抬高型心肌梗死", "Disease", "I21.3", "ICD10", "ICD", "I21.3", "{}", "{}", "active", 0.95, "[]", "{}", json.dumps(["doc_ami"])),
            ("d_mi", "doc_ami", "心肌梗死", "Disease", "I21.9", "ICD10", "ICD", "I21.9", "{}", "{}", "active", 0.9, "[]", "{}", json.dumps(["doc_ami"])),
            ("d_hcm", "doc_hcm", "肥厚型心肌病", "Disease", "I42.2", "ICD10", "ICD", "I42.2", "{}", "{}", "active", 0.9, "[]", "{}", json.dumps(["doc_hcm"])),
            ("plan1", "doc_ami", "药物治疗", "TREATMENT_PALN", "", "", "", "", "{}", "{}", "active", 0.8, "[]", "{}", json.dumps(["doc_ami"])),
            ("drug1", "doc_ami", "硫酸氢氯吡格雷", "Drug", "D001", "DRUG", "药品", "D001", "{}", "{}", "active", 0.9, "[]", "{}", json.dumps(["doc_ami", "doc_hcm"])),
            ("regimen1", "doc_ami", "氯吡格雷负荷300mg", "DosageRegimen", "", "", "", "", "{}", "{}", "active", 0.7, "[]", "{}", json.dumps(["doc_ami"])),
            ("pop1", "doc_ami", "急性冠脉综合征成人", "PopulationStratum", "", "", "", "", "{}", "{}", "active", 0.7, "[]", "{}", json.dumps(["doc_ami"])),
            ("eb1", "doc_ami", "ST段弓背抬高", "ExamBasis", "", "", "", "", "{}", "{}", "pending", 0.6, json.dumps(["basis_no_dict_code"]), "{}", json.dumps(["doc_ami"])),
            ("sym1", "doc_ami", "胸痛", "Symptom", "S001", "SYM", "症状", "S001", "{}", "{}", "active", 0.85, "[]", "{}", json.dumps(["doc_ami"])),
            ("check_hcm", "doc_hcm", "超声心动图", "Check", "C001", "CHK", "检查", "C001", "{}", "{}", "active", 0.85, "[]", "{}", json.dumps(["doc_hcm"])),
            ("orphan_eb", "doc_ami", "游离检查所见", "ExamBasis", "", "", "", "", "{}", "{}", "pending", 0.5, json.dumps(["basis_no_dict_code"]), "{}", json.dumps(["doc_ami"])),
        ]
        for n in nodes:
            conn.execute(
                "INSERT INTO kg_nodes (id, doc_id, name, label, code, dict_code, dict_name, dict_term_code, "
                "properties_json, evidence_json, status, quality_score, quality_flags, conflicts_json, "
                "source_doc_ids_json, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (*n, now, now),
            )

        rels = [
            ("r_dp", "doc_ami", "d_stemi", "急性ST段抬高型心肌梗死", "plan1", "药物治疗", "DISEASE_HAS_TREATMENT_PALN", "治疗方案", "{}", "{}", "active", "[]"),
            ("r_pd", "doc_ami", "plan1", "药物治疗", "drug1", "硫酸氢氯吡格雷", "TREATMENT_PALN_HAS_DRUG", "方案用药", "{}", "{}", "active", "[]"),
            ("r_dr", "doc_ami", "drug1", "硫酸氢氯吡格雷", "regimen1", "氯吡格雷负荷300mg", "DRUG_HAS_DOSAGE_REGIMEN", "用药方案", "{}", "{}", "active", "[]"),
            ("r_rp", "doc_ami", "regimen1", "氯吡格雷负荷300mg", "pop1", "急性冠脉综合征成人", "DOSAGE_REGIMEN_APPLIES_POPULATION_STRATUM", "适用人群", "{}", "{}", "active", "[]"),
            ("r_eb", "doc_ami", "d_stemi", "急性ST段抬高型心肌梗死", "eb1", "ST段弓背抬高", "DISEASE_HAS_EXAM_BASIS", "检查依据", json.dumps({"polarity": "POS", "role": "DIAGNOSTIC"}), json.dumps({"quote": "ST段弓背抬高"}), "pending", json.dumps(["basis_endpoint_no_code"])),
            ("r_mi_sym", "doc_ami", "d_mi", "心肌梗死", "sym1", "胸痛", "HAS_SYMPTOM", "症状", "{}", "{}", "active", "[]"),
            ("r_hcm_drug", "doc_hcm", "d_hcm", "肥厚型心肌病", "drug1", "硫酸氢氯吡格雷", "HAS_DRUG", "推荐用药", "{}", "{}", "active", "[]"),
            ("r_hcm_chk", "doc_hcm", "d_hcm", "肥厚型心肌病", "check_hcm", "超声心动图", "RECOMMEND_CHECK", "推荐检查", "{}", "{}", "active", "[]"),
        ]
        for r in rels:
            conn.execute(
                "INSERT INTO kg_relationships (id, doc_id, start_node_id, start_node_name, end_node_id, end_node_name, "
                "relation_type, relation_name, properties_json, evidence_json, status, quality_flags, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (*r, now, now),
            )

        conn.execute(
            "INSERT INTO basis_standards (id, edge_id, doc_id, disease_code, disease_name, item_kind, item_code, item_name, status, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            ("std1", "r_eb", "doc_ami", "I21.3", "急性ST段抬高型心肌梗死", "exam", "", "ST段弓背抬高", "pending", now, now),
        )
        conn.execute(
            "INSERT INTO generated_rules (id, doc_id, disease_code, disease_name, rule_type, source_edge_ids, status, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            ("rule1", "doc_ami", "I21.3", "急性ST段抬高型心肌梗死", "k_of_n", json.dumps(["r_eb"]), "pending", now, now),
        )


class DiseasePanoramaTests(unittest.TestCase):
    def test_disease_overview_multihop_and_unattached_counts(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            client, _, db = _make_client(tmp)
            _seed_multihop_graph(db)

            res = client.get("/api/knowledge/kg/diseases")
            self.assertEqual(res.status_code, 200)
            body = res.json()

            self.assertEqual(body["summary"]["total_diseases"], 3)
            self.assertEqual(body["summary"]["unattached_count"], 1)  # orphan_eb

            by_id = {item["id"]: item for item in body["items"]}
            stemi = by_id["d_stemi"]
            # depth 1: plan1, eb1 (2); depth 2..4: drug1, regimen1, pop1 (3)
            self.assertEqual(stemi["stats"]["hop1_nodes"], 2)
            self.assertEqual(stemi["stats"]["hop2plus_nodes"], 3)
            self.assertEqual(stemi["stats"]["total_edges"], 5)
            self.assertEqual(stemi["stats"]["standards_count"], 1)
            self.assertEqual(stemi["stats"]["rules_count"], 1)
            # pending: eb1(node) + r_eb(edge) + std1 + rule1 = 4
            self.assertEqual(stemi["stats"]["total_pending"], 4)
            # sibling in same doc: d_mi
            self.assertEqual([s["id"] for s in stemi["siblings"]], ["d_mi"])

            # Filter by doc_id
            hcm_only = client.get("/api/knowledge/kg/diseases", params={"doc_id": "doc_hcm"}).json()
            self.assertEqual([item["id"] for item in hcm_only["items"]], ["d_hcm"])

    def test_disease_subgraph_captures_4_hops_and_does_not_leak_other_disease(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            client, _, db = _make_client(tmp)
            _seed_multihop_graph(db)

            res = client.get("/api/knowledge/kg/diseases/d_stemi/subgraph")
            self.assertEqual(res.status_code, 200)
            body = res.json()

            node_depths = {n["id"]: n["depth"] for n in body["nodes"]}
            self.assertEqual(node_depths["d_stemi"], 0)
            self.assertEqual(node_depths["plan1"], 1)
            self.assertEqual(node_depths["eb1"], 1)
            self.assertEqual(node_depths["drug1"], 2)
            self.assertEqual(node_depths["regimen1"], 3)
            self.assertEqual(node_depths["pop1"], 4)
            # Must NOT leak d_hcm or check_hcm via shared drug1
            self.assertNotIn("d_hcm", node_depths)
            self.assertNotIn("check_hcm", node_depths)
            # drug1 connects to d_hcm outside this subgraph -> external_neighbor_count >= 1
            drug_node = next(n for n in body["nodes"] if n["id"] == "drug1")
            self.assertEqual(drug_node["external_neighbor_count"], 1)

            self.assertEqual(len(body["standards"]), 1)
            self.assertEqual(len(body["rules"]), 1)
            self.assertEqual([s["id"] for s in body["sibling_diseases"]], ["d_mi"])

            # Combined view with sibling d_mi
            combined = client.get(
                "/api/knowledge/kg/diseases/d_stemi/subgraph",
                params={"extra_disease_ids": "d_mi"},
            ).json()
            combined_ids = {n["id"] for n in combined["nodes"]}
            self.assertIn("d_mi", combined_ids)
            self.assertIn("sym1", combined_ids)

    def test_node_neighbors_expands_cross_disease_on_demand(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            client, _, db = _make_client(tmp)
            _seed_multihop_graph(db)

            res = client.get(
                "/api/knowledge/kg/nodes/drug1/neighbors",
                params={"exclude_ids": "plan1,regimen1"},
            )
            self.assertEqual(res.status_code, 200)
            body = res.json()
            self.assertEqual([n["id"] for n in body["nodes"]], ["d_hcm"])
            self.assertEqual([e["id"] for e in body["edges"]], ["r_hcm_drug"])

    def test_list_kg_nodes_doc_filter_keyword_pagination_and_unattached(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            client, _, db = _make_client(tmp)
            _seed_multihop_graph(db)

            # Regression: doc_id filter must actually restrict rows
            hcm_nodes = client.get("/api/knowledge/kg/nodes", params={"doc_id": "doc_hcm", "page_size": 50}).json()
            hcm_ids = {n["id"] for n in hcm_nodes["items"]}
            self.assertEqual(hcm_ids, {"d_hcm", "drug1", "check_hcm"})
            self.assertEqual(hcm_nodes["total"], 3)

            # Regression: keyword search with page_size < total must keep real total
            kw_page1 = client.get("/api/knowledge/kg/nodes", params={"keyword": "心肌", "page": 1, "page_size": 2}).json()
            self.assertEqual(kw_page1["total"], 3)
            self.assertEqual(len(kw_page1["items"]), 2)
            kw_page2 = client.get("/api/knowledge/kg/nodes", params={"keyword": "心肌", "page": 2, "page_size": 2}).json()
            self.assertEqual(kw_page2["total"], 3)
            self.assertEqual(len(kw_page2["items"]), 1)

            # Unattached-only view
            orphans = client.get("/api/knowledge/kg/nodes", params={"unattached_only": "true"}).json()
            self.assertEqual([n["id"] for n in orphans["items"]], ["orphan_eb"])
            self.assertEqual(orphans["total"], 1)


if __name__ == "__main__":
    unittest.main()
