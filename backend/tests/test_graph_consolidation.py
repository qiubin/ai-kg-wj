"""Tests for global canonical KG consolidation, multi-doc provenance, and reversible deletion."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from app.core.config import Settings
from app.db.database import Database, utc_now
from app.services.business_sync_service import BusinessSyncService
from app.services.knowledge_center.graph_consolidation import (
    consolidate_existing_graph,
    find_canonical_node,
    infer_doc_year,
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


class GraphConsolidationTest(unittest.TestCase):
    def test_infer_doc_year(self):
        self.assertEqual(infer_doc_year("06_心肌梗死第五版全球定义(英文EHJ2026)", ""), 2026)
        self.assertEqual(infer_doc_year("急性心肌梗死诊断和治疗指南（2001版）", ""), 2001)
        self.assertEqual(infer_doc_year("无年份文档", "plain.pdf"), 0)

    def test_consolidate_existing_graph_merges_same_code_and_preserves_distinct_subcodes(self):
        with tempfile.TemporaryDirectory() as tmp:
            db, settings, svc = _make_env(Path(tmp))
            _insert_doc(db, "doc_2001", "急性心肌梗死诊断和治疗指南（2001）", "2001.pdf")
            _insert_doc(db, "doc_2019", "急性ST段抬高型心肌梗死指南（2019）", "2019.pdf")
            _insert_doc(db, "doc_2026", "心肌梗死第五版全球定义（EHJ2026）", "2026.pdf")

            now = utc_now()
            with db.connect() as conn:
                # 3 duplicate AMI nodes with same ICD code I21.900 across 3 docs
                for nid, did, alias, crit, score in [
                    ("n_2001", "doc_2001", "AMI", "3条标准中具备2条", 0.82),
                    ("n_2019", "doc_2019", "STEMI", "cTn增高+急性心肌缺血证据", 0.85),
                    ("n_2026", "doc_2026", "MI", "cTn interpreted with clinical assessment", 0.78),
                ]:
                    conn.execute(
                        "INSERT INTO kg_nodes(id, doc_id, label, name, code, dict_code, dict_term_code, "
                        "properties_json, status, quality_score, evidence_json, created_at, updated_at) "
                        "VALUES (?, ?, 'Disease', '急性心肌梗死', 'I21.900', 'K_ICD10_DICT', 'I21.900', ?, 'active', ?, ?, ?, ?)",
                        (
                            nid, did,
                            json.dumps({"aliasSynonym": alias, "diagnosticCriteria": crit, "icd10": "I21.900"}, ensure_ascii=False),
                            score,
                            json.dumps({"mention": {"quote": f"{did} 原文引句", "page_no": 1}}, ensure_ascii=False),
                            now, now,
                        ),
                    )
                # Separate subcode STEMI must NOT be merged into I21.900
                conn.execute(
                    "INSERT INTO kg_nodes(id, doc_id, label, name, code, dict_code, dict_term_code, "
                    "properties_json, status, quality_score, created_at, updated_at) "
                    "VALUES ('n_stemi', 'doc_2019', 'Disease', 'STEMI', 'I21.300x004', 'K_ICD10_DICT', 'I21.300x004', '{}', 'active', 0.9, ?, ?)",
                    (now, now),
                )
                # Duplicate Drug nodes across 2 docs without dict code
                for nid, did in [("drug_1", "doc_2001"), ("drug_2", "doc_2019")]:
                    conn.execute(
                        "INSERT INTO kg_nodes(id, doc_id, label, name, code, properties_json, status, quality_score, created_at, updated_at) "
                        "VALUES (?, ?, 'Drug', '阿司匹林', '', '{}', 'active', 0.8, ?, ?)",
                        (nid, did, now, now),
                    )
                # Duplicate edges from AMI -> 阿司匹林 across 2 docs
                conn.execute(
                    "INSERT INTO kg_relationships(id, doc_id, start_node_id, start_node_name, end_node_id, end_node_name, "
                    "relation_type, relation_name, properties_json, status, quality_score, created_at, updated_at) "
                    "VALUES ('r_1', 'doc_2001', 'n_2001', '急性心肌梗死', 'drug_1', '阿司匹林', 'HAS_DRUG', '用药', '{}', 'active', 0.8, ?, ?)",
                    (now, now),
                )
                conn.execute(
                    "INSERT INTO kg_relationships(id, doc_id, start_node_id, start_node_name, end_node_id, end_node_name, "
                    "relation_type, relation_name, properties_json, status, quality_score, created_at, updated_at) "
                    "VALUES ('r_2', 'doc_2019', 'n_2019', '急性心肌梗死', 'drug_2', '阿司匹林', 'HAS_DRUG', '用药', '{}', 'active', 0.9, ?, ?)",
                    (now, now),
                )

            stats = consolidate_existing_graph(db)
            self.assertEqual(stats["merged_node_groups"], 2)
            self.assertEqual(stats["folded_nodes"], 3)
            self.assertEqual(stats["folded_rels"], 1)

            # Second run must be a strict no-op (idempotent)
            stats2 = consolidate_existing_graph(db)
            self.assertEqual(stats2["folded_nodes"], 0)
            self.assertEqual(stats2["folded_rels"], 0)

            with db.connect() as conn:
                ami_rows = conn.execute(
                    "SELECT * FROM kg_nodes WHERE label = 'Disease' AND dict_term_code = 'I21.900'"
                ).fetchall()
                self.assertEqual(len(ami_rows), 1)
                ami = dict(ami_rows[0])
                self.assertEqual(ami["source_count"], 3)
                self.assertEqual(ami["doc_id"], "doc_2026")  # newest guide wins
                props = json.loads(ami["properties_json"])
                self.assertEqual(props["diagnosticCriteria"], "cTn interpreted with clinical assessment")
                # Union aliases across all 3 docs
                for tok in ("MI", "STEMI", "AMI"):
                    self.assertIn(tok, props["aliasSynonym"])
                # Scalar conflicts recorded with all 3 distinct values
                conflicts = json.loads(ami["conflicts_json"])
                self.assertIn("diagnosticCriteria", conflicts)
                self.assertEqual(len(conflicts["diagnosticCriteria"]), 3)

                # Subcode STEMI stayed independent
                stemi = conn.execute("SELECT * FROM kg_nodes WHERE id = 'n_stemi'").fetchone()
                self.assertIsNotNone(stemi)

                # Only 1 Drug node and 1 deduplicated edge pointing to canonical IDs
                drugs = conn.execute("SELECT * FROM kg_nodes WHERE label = 'Drug' AND name = '阿司匹林'").fetchall()
                self.assertEqual(len(drugs), 1)
                rels = conn.execute("SELECT * FROM kg_relationships WHERE relation_type = 'HAS_DRUG'").fetchall()
                self.assertEqual(len(rels), 1)
                self.assertEqual(rels[0]["start_node_id"], ami["id"])
                self.assertEqual(rels[0]["end_node_id"], drugs[0]["id"])
                self.assertEqual(rels[0]["source_count"], 2)

            # BusinessSyncService._node_properties renders multi-doc source as plain string
            sync = BusinessSyncService(db, settings)
            doc_titles = {
                "doc_2026": "心肌梗死第五版全球定义（EHJ2026）",
                "doc_2019": "急性ST段抬高型心肌梗死指南（2019）",
                "doc_2001": "急性心肌梗死诊断和治疗指南（2001）",
            }
            payload = json.loads(sync._node_properties(ami, doc_titles))
            self.assertIsInstance(payload["source"], str)
            self.assertIn("心肌梗死第五版全球定义", payload["source"])
            self.assertIn("2019", payload["source"])

            # Reversible deletion: deleting doc_2001 keeps canonical AMI alive (2 sources remain)
            # and MUST NOT invalidate AMI in business DB.
            invalidated: list[list[str]] = []
            with mock.patch.object(svc, "_invalidate_business_rows", side_effect=lambda ids, doc_title="": invalidated.append(list(ids)) or {}):
                del_res = svc.delete_document_cascade("doc_2001")
            self.assertEqual(del_res["deleted_kg_nodes"], 0)
            self.assertEqual(invalidated, [[]])

            with db.connect() as conn:
                ami_after = dict(conn.execute("SELECT * FROM kg_nodes WHERE id = ?", (ami["id"],)).fetchone())
                self.assertEqual(ami_after["source_count"], 2)
                self.assertNotIn("doc_2001", json.loads(ami_after["source_doc_ids_json"]))
                conflicts_after = json.loads(ami_after["conflicts_json"])
                self.assertEqual(len(conflicts_after["diagnosticCriteria"]), 2)

            # Deleting remaining 2 docs drops source_count to 0 and removes canonical node
            with mock.patch.object(svc, "_invalidate_business_rows", side_effect=lambda ids, doc_title="": invalidated.append(list(ids)) or {}):
                svc.delete_document_cascade("doc_2019")
                del_last = svc.delete_document_cascade("doc_2026")
            self.assertEqual(del_last["deleted_kg_nodes"], 1)
            self.assertIn(ami["id"], invalidated[-1])

    def test_human_edit_locks_curated_properties_against_new_source_reduce(self):
        with tempfile.TemporaryDirectory() as tmp:
            db, _settings, svc = _make_env(Path(tmp))
            _insert_doc(db, "doc_2019", "2019指南", "2019.pdf")
            _insert_doc(db, "doc_2026", "2026指南", "2026.pdf")
            now = utc_now()
            with db.connect() as conn:
                conn.execute(
                    "INSERT INTO kg_nodes(id, doc_id, label, name, code, dict_term_code, properties_json, status, created_at, updated_at) "
                    "VALUES ('n1', 'doc_2019', 'Disease', '急性心肌梗死', 'I21.900', 'I21.900', ?, 'active', ?, ?)",
                    (json.dumps({"diagnosticCriteria": "旧值"}, ensure_ascii=False), now, now),
                )
                upsert_node_source(
                    conn, node_id="n1", doc_id="doc_2019", name="急性心肌梗死", label="Disease",
                    dict_term_code="I21.900", properties={"diagnosticCriteria": "旧值"}, doc_year=2019, now=now,
                )

            # Human saves curated diagnosticCriteria
            svc.update_kg_node("n1", properties={"diagnosticCriteria": "人工审定权威标准"})

            # New 2026 source arrives and reduces: curated property must NOT be overwritten
            with db.connect() as conn:
                upsert_node_source(
                    conn, node_id="n1", doc_id="doc_2026", name="急性心肌梗死", label="Disease",
                    dict_term_code="I21.900", properties={"diagnosticCriteria": "2026自动抽取文本", "specialty": "心内科"},
                    doc_year=2026, now=now,
                )
                reduce_node(conn, "n1", now=now)
                row = dict(conn.execute("SELECT * FROM kg_nodes WHERE id = 'n1'").fetchone())
            props = json.loads(row["properties_json"])
            self.assertEqual(props["diagnosticCriteria"], "人工审定权威标准")
            self.assertEqual(props["specialty"], "心内科")  # blank property still backfilled
            self.assertEqual(row["source_count"], 2)

    def test_adopt_single_conflict_preserves_remaining_conflicts_and_source_evidence(self):
        with tempfile.TemporaryDirectory() as tmp:
            db, _settings, svc = _make_env(Path(tmp))
            _insert_doc(db, "doc_2019", "2019指南", "2019.pdf")
            _insert_doc(db, "doc_2024", "2024共识", "2024.pdf")
            now = utc_now()
            with db.connect() as conn:
                conn.execute(
                    "INSERT INTO kg_nodes(id, doc_id, label, name, code, dict_term_code, properties_json, status, created_at, updated_at) "
                    "VALUES ('n1', 'doc_2024', 'Disease', '急性ST段抬高型心肌梗死', 'I21.300', 'I21.300', '{}', 'active', ?, ?)",
                    (now, now),
                )
                upsert_node_source(
                    conn, node_id="n1", doc_id="doc_2024", name="急性ST段抬高型心肌梗死", label="Disease",
                    dict_term_code="I21.300",
                    properties={"diagnosticCriteria": "2024诊断标准", "treatment": "2024治疗方案"},
                    evidence={
                        "mention": {"quote": "2024 STEMI 原文", "page_no": 1},
                        "properties": {
                            "diagnosticCriteria": {"quote": "2024 诊断依据原句", "page_no": 2},
                            "treatment": {"quote": "2024 治疗依据原句", "page_no": 5},
                        },
                    },
                    doc_year=2024, now=now,
                )
                upsert_node_source(
                    conn, node_id="n1", doc_id="doc_2019", name="急性ST段抬高型心肌梗死", label="Disease",
                    dict_term_code="I21.300",
                    properties={"diagnosticCriteria": "2019诊断标准", "treatment": "2019治疗方案"},
                    evidence={
                        "mention": {"quote": "2019 STEMI 原文", "page_no": 1},
                        "properties": {
                            "diagnosticCriteria": {"quote": "2019 诊断依据原句", "page_no": 3},
                            "treatment": {"quote": "2019 治疗依据原句", "page_no": 8},
                        },
                    },
                    doc_year=2019, now=now,
                )
                reduce_node(conn, "n1", now=now)

            # 1) Adopt 2019 value for diagnosticCriteria only -> treatment conflict remains, 2019 evidence span restored
            updated1 = svc.update_kg_node(
                "n1",
                properties={"diagnosticCriteria": "2019诊断标准", "treatment": "2024治疗方案"},
                resolved_conflict_keys=["diagnosticCriteria"],
                adopted_property_sources={"diagnosticCriteria": "doc_2019"},
            )
            self.assertEqual(updated1["properties"]["diagnosticCriteria"], "2019诊断标准")
            self.assertNotIn("diagnosticCriteria", updated1["conflicts"])
            self.assertIn("treatment", updated1["conflicts"])
            flags1 = json.loads(updated1["quality_flags"])
            self.assertIn("multi_doc_conflict", flags1)
            ev1 = json.loads(updated1["evidence_json"])
            self.assertEqual(ev1["properties"]["diagnosticCriteria"]["quote"], "2019 诊断依据原句")
            self.assertEqual(ev1["properties"]["diagnosticCriteria"]["doc_id"], "doc_2019")
            self.assertEqual(ev1["properties"]["treatment"]["quote"], "2024 治疗依据原句")

            # 2) Confirm 2024 value for treatment -> conflicts cleared and multi_doc_conflict removed
            updated2 = svc.update_kg_node(
                "n1",
                properties={"diagnosticCriteria": "2019诊断标准", "treatment": "2024治疗方案"},
                resolved_conflict_keys=["treatment"],
                adopted_property_sources={"treatment": "doc_2024"},
            )
            self.assertEqual(updated2["conflicts"], {})
            flags2 = json.loads(updated2["quality_flags"])
            self.assertNotIn("multi_doc_conflict", flags2)
            ev2 = json.loads(updated2["evidence_json"])
            self.assertEqual(ev2["properties"]["treatment"]["quote"], "2024 治疗依据原句")


if __name__ == "__main__":
    unittest.main()
