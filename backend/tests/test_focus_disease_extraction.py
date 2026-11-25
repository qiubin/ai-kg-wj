"""Tests for optional focus-disease extraction & cross-document disease-level rule drafting."""

from __future__ import annotations

import asyncio
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.core.config import Settings
from app.db.database import Database, utc_now
from app.services.basis_standard_service import BasisStandardService
from app.services.dict_local_synonyms import ensure_table as ensure_syn_table
from app.services.knowledge_center.normalization import (
    expand_focus_disease_context,
    matches_focus_disease,
    normalize_focus_diseases,
)
from app.services.knowledge_center_service import KnowledgeCenterService
from app.services.prompt_service import PromptService
from app.services.rule_generation_service import RuleGenerationService
from app.services.task_service import TaskService


def _make_db(tmpdir: str) -> tuple[Database, Settings]:
    db_path = Path(tmpdir) / "focus_test.db"
    settings = Settings(
        data_dir=Path(tmpdir),
        sqlite_path=db_path,
        llm_api_url="http://mock.local/v1",
        llm_api_key="test-key",
        llm_model="mock-model",
    )
    return Database(db_path), settings


def _seed_lexicon_and_synonyms(db: Database) -> None:
    now = utc_now()
    ensure_syn_table(db)
    with db.connect() as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS nlp_lexicon_terms (
                id TEXT PRIMARY KEY,
                category TEXT NOT NULL,
                code TEXT NOT NULL DEFAULT '',
                term TEXT NOT NULL,
                synonyms_json TEXT NOT NULL DEFAULT '[]',
                source TEXT NOT NULL DEFAULT 'oracle',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )
            """
        )
        rows = [
            ("d1", "disease", "I21.900", "急性心肌梗死", json.dumps(["AMI", "急性心梗"], ensure_ascii=False)),
            ("d2", "disease", "I21.300x004", "急性ST段抬高型心肌梗死", json.dumps(["STEMI", "急性心肌梗死"], ensure_ascii=False)),
            ("d3", "disease", "I21.400", "急性非ST段抬高型心肌梗死", json.dumps(["NSTEMI"], ensure_ascii=False)),
            ("d4", "disease", "I26.900", "肺栓塞", json.dumps(["PE", "肺血栓栓塞症"], ensure_ascii=False)),
        ]
        for rid, cat, code, term, syns in rows:
            conn.execute(
                "INSERT INTO nlp_lexicon_terms(id, category, code, term, synonyms_json, source, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, 'oracle', ?, ?)",
                (rid, cat, code, term, syns, now, now),
            )
        conn.execute(
            "INSERT INTO dict_synonyms(id, category, target_code, target_term, synonym, norm_synonym, source, enabled, created_at, updated_at) "
            "VALUES ('syn_1', 'disease', 'I21.900', '急性心肌梗死', '急心梗', '急心梗', 'manual', 1, ?, ?)",
            (now, now),
        )


def _seed_doc_and_edge(
    db: Database,
    *,
    doc_id: str,
    disease_id: str,
    disease_name: str,
    disease_code: str,
    item_id: str,
    item_label: str,
    item_name: str,
    item_code: str,
    rel_id: str,
    rel_type: str,
    props: dict,
) -> None:
    now = utc_now()
    with db.connect() as conn:
        conn.execute(
            "INSERT OR IGNORE INTO kg_nodes(id, doc_id, name, label, code, dict_code, dict_term_code, "
            "properties_json, evidence_json, status, quality_score, quality_flags, created_at, updated_at) "
            "VALUES (?, ?, ?, 'Disease', ?, 'KNOWLEDGE_DISEASE', ?, '{}', '', 'active', 1.0, '[]', ?, ?)",
            (disease_id, doc_id, disease_name, disease_code, disease_code, now, now),
        )
        conn.execute(
            "INSERT OR IGNORE INTO kg_nodes(id, doc_id, name, label, code, dict_code, dict_term_code, "
            "properties_json, evidence_json, status, quality_score, quality_flags, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, '', ?, '{}', '', 'active', 1.0, '[]', ?, ?)",
            (item_id, doc_id, item_name, item_label, item_code, item_code, now, now),
        )
        conn.execute(
            "INSERT OR IGNORE INTO kg_relationships(id, doc_id, start_node_id, end_node_id, "
            "start_node_name, end_node_name, relation_type, relation_name, properties_json, "
            "evidence_json, status, quality_score, quality_flags, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, '', 'active', 1.0, '[]', ?, ?)",
            (
                rel_id, doc_id, disease_id, item_id,
                disease_name, item_name, rel_type, rel_type,
                json.dumps(props, ensure_ascii=False), now, now,
            ),
        )


class _StubRuleLLM:
    def __init__(self) -> None:
        self.calls: list[dict] = []

    async def chat_json(self, prompt: str, **kwargs):
        self.calls.append({"prompt": prompt, "kwargs": kwargs})
        return {
            "candidates": [
                {
                    "leaf_indexes": [1, 2],
                    "groups": [1, 2],
                    "tier": "confirm",
                    "min_hit": 2,
                    "reason": "肌钙蛋白升高联合心电图ST段抬高支持诊断",
                }
            ]
        }


class FocusDiseaseExtractionTests(unittest.TestCase):
    def test_normalize_and_expand_icd10_parent_vs_subtype(self):
        with tempfile.TemporaryDirectory() as tmp:
            db, _ = _make_db(tmp)
            _seed_lexicon_and_synonyms(db)

            self.assertEqual(normalize_focus_diseases([]), [])
            self.assertEqual(normalize_focus_diseases(None), [])
            self.assertEqual(
                normalize_focus_diseases([" 急性心肌梗死，STEMI ", "stemi", ""]),
                ["急性心肌梗死", "STEMI"],
            )

            # Parent `.9` code (I21.900) expands to I21.* subtypes and local synonyms
            ctx_parent = expand_focus_disease_context(db, ["急性心肌梗死 (I21.900)"])
            self.assertTrue(matches_focus_disease("急性心肌梗死", ctx_parent))
            self.assertTrue(matches_focus_disease("急心梗", ctx_parent))
            self.assertTrue(matches_focus_disease("STEMI", ctx_parent))
            self.assertTrue(matches_focus_disease("急性非ST段抬高型心肌梗死", ctx_parent))
            self.assertFalse(matches_focus_disease("肺栓塞", ctx_parent, code="I26.900"))

            # Specific subtype (I21.300x004) does NOT pull in NSTEMI (I21.400)
            ctx_stemi = expand_focus_disease_context(db, ["STEMI"])
            self.assertTrue(matches_focus_disease("急性STEMI", ctx_stemi))
            self.assertTrue(matches_focus_disease("急性ST段抬高型心肌梗死", ctx_stemi))
            self.assertFalse(matches_focus_disease("NSTEMI", ctx_stemi, code="I21.400"))

            strict_stemi = expand_focus_disease_context(db, ["急性ST段抬高型心肌梗死 (I21.300x004)"], strict=True)
            self.assertTrue(matches_focus_disease("STEMI", strict_stemi, strict=True))
            self.assertFalse(matches_focus_disease("急性心肌梗死", strict_stemi, code="I21.900", strict=True))
            self.assertFalse(matches_focus_disease("急性非ST段抬高型心肌梗死", strict_stemi, strict=True))

    def test_identify_prompt_injects_focus_block_only_when_provided(self):
        with tempfile.TemporaryDirectory() as tmp:
            db, _ = _make_db(tmp)
            ps = PromptService(db)
            classes = [{"classCode": "Disease", "className": "疾病"}]

            sys_open, prompt_open = ps.build_graph_multi_class_identify_prompt(classes, "正文")
            self.assertNotIn("病种聚焦约束", sys_open)
            self.assertNotIn("目标聚焦病种", prompt_open)

            sys_focus, prompt_focus = ps.build_graph_multi_class_identify_prompt(
                classes, "正文", focus_diseases=["急性心肌梗死", "STEMI"]
            )
            self.assertIn("病种聚焦约束", sys_focus)
            self.assertIn("急性心肌梗死、STEMI", prompt_focus)

    def test_cache_strategy_and_relation_candidate_filtering(self):
        with tempfile.TemporaryDirectory() as tmp:
            db, settings = _make_db(tmp)
            _seed_lexicon_and_synonyms(db)
            kc = KnowledgeCenterService(db, settings)
            payload = {"node_classes": [], "relation_templates": []}

            s_none = kc._graph_cache_strategy(payload)
            s_empty = kc._graph_cache_strategy(payload, focus_diseases=[])
            s_ami_1 = kc._graph_cache_strategy(payload, focus_diseases=["急性心肌梗死", "STEMI"])
            s_ami_2 = kc._graph_cache_strategy(payload, focus_diseases=["STEMI", "急性心肌梗死"])
            s_pe = kc._graph_cache_strategy(payload, focus_diseases=["肺栓塞"])

            self.assertEqual(s_none, s_empty)
            self.assertEqual(s_ami_1, s_ami_2)
            self.assertNotEqual(s_none, s_ami_1)
            self.assertNotEqual(s_ami_1, s_pe)

            # Relation candidate filtering keeps focus disease edges + differential edges,
            # drops side-disease -> LabBasis noise
            nodes = [
                {"name": "急性心肌梗死", "label": "Disease"},
                {"name": "肺栓塞", "label": "Disease"},
                {"name": "肌钙蛋白I", "label": "LabBasis"},
            ]
            rel_tpls = [
                {"relationCode": "DISEASE_HAS_LAB_BASIS", "sourceClassCode": "Disease", "targetClassCode": "LabBasis"},
                {"relationCode": "DIFFERENTIAL_DIAGNOSIS", "sourceClassCode": "Disease", "targetClassCode": "Disease"},
            ]
            chunks = [{"section_title": "诊断与鉴别", "content": "急性心肌梗死与肺栓塞鉴别，检测肌钙蛋白I升高。"}]
            focus_ctx = expand_focus_disease_context(db, ["急性心肌梗死"])
            cands = kc._generate_relation_candidates(nodes, rel_tpls, chunks, focus_ctx=focus_ctx)
            triples = {(c["start"], c["type"], c["end"]) for c in cands}

            self.assertIn(("急性心肌梗死", "DISEASE_HAS_LAB_BASIS", "肌钙蛋白I"), triples)
            self.assertIn(("急性心肌梗死", "DIFFERENTIAL_DIAGNOSIS", "肺栓塞"), triples)
            self.assertNotIn(("肺栓塞", "DISEASE_HAS_LAB_BASIS", "肌钙蛋白I"), triples)

            # An unmatched target leaves the document with no proposed edges.
            unmatched_ctx = expand_focus_disease_context(db, ["罕见未知病种XYZ"])
            cands_open = kc._generate_relation_candidates(nodes, rel_tpls, chunks, focus_ctx=unmatched_ctx)
            self.assertEqual(cands_open, [])

    def test_focused_graph_keeps_supported_edges_for_selected_disease_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            db, settings = _make_db(tmp)
            _seed_lexicon_and_synonyms(db)
            kc = KnowledgeCenterService(db, settings)
            focus = expand_focus_disease_context(db, ["STEMI"], strict=True)
            graph = {
                "nodes": [
                    {"name": "STEMI", "label": "Disease"},
                    {"name": "室性心动过速", "label": "Disease", "properties": {"treatment": "电复律"}},
                    {"name": "电复律", "label": "Treatment"},
                    {"name": "溶栓", "label": "Treatment"},
                    {"name": "药物方案", "label": "DosageRegimen"},
                    {"name": "未证实的检查", "label": "Check"},
                ],
                "relationships": [
                    {"start": "STEMI", "end": "室性心动过速", "evidence": "STEMI可并发室性心动过速"},
                    {"start": "室性心动过速", "end": "电复律", "evidence": "室性心动过速可行电复律"},
                    {"start": "STEMI", "end": "电复律", "evidence": "室性心动过速可行电复律"},
                    {"start": "STEMI", "end": "溶栓", "evidence": "STEMI患者可接受溶栓"},
                    {"start": "溶栓", "end": "药物方案", "evidence": "溶栓的药物方案如下"},
                    {"start": "STEMI", "end": "未证实的检查", "evidence": "原文没有这段话"},
                ],
            }
            chunks = [
                {"section_title": "目标病种", "content": "STEMI可并发室性心动过速。STEMI患者可接受溶栓。溶栓的药物方案如下。"},
                {"section_title": "其他病种", "content": "室性心动过速可行电复律。"},
            ]
            scoped = kc._scope_focused_graph(graph, chunks, focus)
            self.assertEqual({(r["start"], r["end"]) for r in scoped["relationships"]}, {
                ("STEMI", "室性心动过速"), ("STEMI", "溶栓"), ("溶栓", "药物方案"),
            })
            self.assertEqual(next(n for n in scoped["nodes"] if n["name"] == "室性心动过速")["properties"], {})
            self.assertEqual(kc._scope_focused_graph(graph, chunks[1:], focus), {"nodes": [], "relationships": []})

    def test_cross_doc_disease_rule_drafting_and_focus_filtering(self):
        with tempfile.TemporaryDirectory() as tmp:
            db, settings = _make_db(tmp)
            _seed_lexicon_and_synonyms(db)
            KnowledgeCenterService(db, settings)
            bs_svc = BasisStandardService(db)
            llm = _StubRuleLLM()
            rule_svc = RuleGenerationService(db, llm=llm)

            # doc1 contributes lab basis for AMI + lab basis for PE
            _seed_doc_and_edge(
                db, doc_id="doc1", disease_id="n_ami", disease_name="急性心肌梗死", disease_code="I21.900",
                item_id="n_ctni", item_label="LabBasis", item_name="肌钙蛋白I", item_code="LAB_CTNI",
                rel_id="e_ami_lab", rel_type="DISEASE_HAS_LAB_BASIS",
                props={"direction": "HIGH", "role": "DIAGNOSTIC", "evidence_text": "肌钙蛋白I升高超过参考上限"},
            )
            _seed_doc_and_edge(
                db, doc_id="doc1", disease_id="n_pe", disease_name="肺栓塞", disease_code="I26.900",
                item_id="n_ddimer", item_label="LabBasis", item_name="D-二聚体", item_code="LAB_DDIMER",
                rel_id="e_pe_lab", rel_type="DISEASE_HAS_LAB_BASIS",
                props={"direction": "HIGH", "role": "DIAGNOSTIC", "evidence_text": "D-二聚体升高"},
            )
            # doc2 contributes exam basis for the SAME canonical AMI node + exam basis for PE
            _seed_doc_and_edge(
                db, doc_id="doc2", disease_id="n_ami", disease_name="急性心肌梗死", disease_code="I21.900",
                item_id="n_ecg", item_label="ExamBasis", item_name="ST段抬高", item_code="EXAM_ST",
                rel_id="e_ami_exam", rel_type="DISEASE_HAS_EXAM_BASIS",
                props={"polarity": "POS", "role": "DIAGNOSTIC", "evidence_text": "心电图提示ST段抬高"},
            )
            _seed_doc_and_edge(
                db, doc_id="doc2", disease_id="n_pe", disease_name="肺栓塞", disease_code="I26.900",
                item_id="n_ctpa", item_label="ExamBasis", item_name="肺动脉充盈缺损", item_code="EXAM_CTPA",
                rel_id="e_pe_exam", rel_type="DISEASE_HAS_EXAM_BASIS",
                props={"polarity": "POS", "role": "DIAGNOSTIC", "evidence_text": "CTPA示肺动脉充盈缺损"},
            )
            _seed_doc_and_edge(
                db, doc_id="outside", disease_id="n_ami", disease_name="急性心肌梗死", disease_code="I21.900",
                item_id="n_ckmb", item_label="LabBasis", item_name="肌酸激酶同工酶", item_code="LAB_CKMB",
                rel_id="e_outside", rel_type="DISEASE_HAS_LAB_BASIS",
                props={"direction": "HIGH", "role": "DIAGNOSTIC", "evidence_text": "肌酸激酶同工酶升高"},
            )

            # Focus on AMI only: basis standards only created for AMI, not PE
            s1 = bs_svc.generate_from_edges("doc1", focus_diseases=["急性心肌梗死"])
            s2 = bs_svc.generate_from_edges("doc2", focus_diseases=["急性心肌梗死"])
            self.assertEqual(s1["created"], 1)
            self.assertEqual(s2["created"], 1)
            self.assertEqual(bs_svc.generate_from_edges("outside")["created"], 1)

            # Single-doc rule generation would see only 1 edge per doc (< MIN_LEAVES=2)
            single_doc_res = asyncio.run(rule_svc.generate_for_doc("doc1", local_only=True))
            self.assertEqual(single_doc_res["created"], 0)

            # Cross-doc by-disease drafting combines doc1 (lab) + doc2 (exam) for AMI!
            by_disease_res = asyncio.run(
                rule_svc.generate_for_docs_by_disease(
                    ["doc1", "doc2"], focus_diseases=["急性心肌梗死"],
                    edge_ids_by_doc={"doc1": {"e_ami_lab"}, "doc2": {"e_ami_exam"}},
                )
            )
            self.assertEqual(by_disease_res["diseases"], 1)
            self.assertEqual(by_disease_res["created"], 1)
            self.assertEqual(len(llm.calls), 1)
            self.assertIn("急性心肌梗死", llm.calls[0]["prompt"])
            self.assertNotIn("肺栓塞", llm.calls[0]["prompt"])
            self.assertNotIn("肌酸激酶同工酶", llm.calls[0]["prompt"])

    def test_task_service_persists_isolates_and_forwards_focus_diseases(self):
        with tempfile.TemporaryDirectory() as tmp:
            db, settings = _make_db(tmp)
            seen_extracts: list[dict] = []
            seen_rule_calls: list[dict] = []
            seen_independent_rules: list[str] = []

            class _FakeDocSvc:
                def get_document(self, doc_id: str):
                    return {"id": doc_id, "filename": f"{doc_id}.pdf", "status": "parsed"}

                def needs_parse(self, doc):
                    return False

            class _FakeKC:
                def get_template(self, tid: str):
                    return {"id": tid, "name": "tpl", "template_type": "graph", "payload": {}}

                async def extract_document(self, **kwargs):
                    seen_extracts.append(kwargs)
                    await asyncio.sleep(0.02)
                    return {"status": "success", "node_count": 2, "relationship_count": 1, "message": "ok",
                            "graph_ids": ({f"node-{kwargs['doc_id']}"}, {f"edge-{kwargs['doc_id']}"})}

            class _FakeRuleSvc:
                async def generate_for_docs_by_disease(self, doc_ids, *, focus_diseases=None, edge_ids_by_doc=None):
                    seen_rule_calls.append({"doc_ids": list(doc_ids), "focus_diseases": focus_diseases, "edge_ids": edge_ids_by_doc})
                    return {"diseases": 1, "created": 1}

                async def generate_for_doc(self, doc_id, *, local_only=False):
                    assert local_only
                    seen_independent_rules.append(doc_id)
                    return {"created": 1}

            async def _run_scenario():
                ts = TaskService(db, settings, _FakeDocSvc(), _FakeKC())
                ts._rule_generation = _FakeRuleSvc()

                # Submit with focus_diseases=['急性心肌梗死', 'STEMI']
                r1 = await ts.submit_extraction(
                    doc_id=None, doc_ids=["d1", "d2"],
                    knowledge_template_id=None, graph_template_id="gt1",
                    knowledge_type="9999",
                    focus_diseases=["急性心肌梗死", "STEMI"],
                )
                self.assertFalse(r1["reused"])

                # Same docs + reordered focus_diseases reuses in-flight job
                r1_dup = await ts.submit_extraction(
                    doc_id=None, doc_ids=["d2", "d1"],
                    knowledge_template_id=None, graph_template_id="gt1",
                    knowledge_type="9999",
                    focus_diseases=["STEMI", "急性心肌梗死"],
                )
                self.assertTrue(r1_dup["reused"])
                self.assertEqual(r1_dup["job_id"], r1["job_id"])

                # Same docs + different focus_diseases does NOT reuse
                r2 = await ts.submit_extraction(
                    doc_id=None, doc_ids=["d1", "d2"],
                    knowledge_template_id=None, graph_template_id="gt1",
                    knowledge_type="9999",
                    focus_diseases=["肺栓塞"],
                )
                self.assertFalse(r2["reused"])
                self.assertNotEqual(r2["job_id"], r1["job_id"])

                # Same docs + empty focus_diseases (open mode) also works & does NOT reuse
                r3 = await ts.submit_extraction(
                    doc_id=None, doc_ids=["d1", "d2"],
                    knowledge_template_id=None, graph_template_id="gt1",
                    knowledge_type="9999",
                )
                self.assertFalse(r3["reused"])
                self.assertEqual(len(r3["job_ids"]), 2)
                self.assertEqual([ts.get_job(jid)["doc_ids"] for jid in r3["job_ids"]], [["d1"], ["d2"]])

                await asyncio.gather(*list(ts._tasks.values()))

                j1 = ts.get_job(r1["job_id"])
                j3 = ts.get_job(r3["job_id"])
                self.assertEqual(j1["focus_diseases"], ["急性心肌梗死", "STEMI"])
                self.assertEqual(j3["focus_diseases"], [])

                hist = ts.list_history(1, 20, None, None)
                by_id = {it["id"]: it for it in hist["items"]}
                self.assertEqual(by_id[r1["job_id"]]["focus_diseases"], ["急性心肌梗死", "STEMI"])
                self.assertEqual(by_id[r3["job_id"]]["focus_diseases"], [])

            asyncio.run(_run_scenario())

            # Forwarded to extract_document & generate_for_docs_by_disease
            focus_seen = [call.get("focus_diseases") for call in seen_extracts]
            self.assertIn(["急性心肌梗死", "STEMI"], focus_seen)
            self.assertIn(["肺栓塞"], focus_seen)
            self.assertIn(None, focus_seen)
            rule_focuses = [c["focus_diseases"] for c in seen_rule_calls]
            self.assertIn(["急性心肌梗死", "STEMI"], rule_focuses)
            self.assertIn(["肺栓塞"], rule_focuses)
            self.assertCountEqual(seen_independent_rules, ["d1", "d2"])
            self.assertTrue(all(c["edge_ids"] == {"d1": {"edge-d1"}, "d2": {"edge-d2"}} for c in seen_rule_calls))

    def test_extract_api_accepts_optional_focus_diseases(self):
        from fastapi.testclient import TestClient

        import app.main as m
        from app.api.deps import get_task_service

        with tempfile.TemporaryDirectory() as tmp:
            db, settings = _make_db(tmp)

            class _FakeDocSvc:
                def get_document(self, doc_id: str):
                    return {"id": doc_id, "filename": f"{doc_id}.pdf", "status": "parsed"}

                def needs_parse(self, doc):
                    return False

            class _FakeKC:
                def get_template(self, tid: str):
                    return {"id": tid, "name": "tpl", "template_type": "graph", "payload": {}}

                async def extract_document(self, **kwargs):
                    return {"status": "success", "node_count": 1, "relationship_count": 0, "message": "ok"}

            ts = TaskService(db, settings, _FakeDocSvc(), _FakeKC())
            m.app.dependency_overrides[get_task_service] = lambda: ts
            try:
                with TestClient(m.app, raise_server_exceptions=False) as client:
                    # 1. With focus_diseases
                    r1 = client.post(
                        "/api/knowledge/extract",
                        json={
                            "doc_ids": ["doc_a"],
                            "graph_template_id": "tpl_1",
                            "focus_diseases": ["急性心肌梗死 (I21.900)", "STEMI"],
                        },
                    )
                    self.assertEqual(r1.status_code, 200, r1.text)
                    job_id_1 = r1.json()["job_id"]

                    # 2. Without focus_diseases (non-mandatory, backward compatible)
                    r2 = client.post(
                        "/api/knowledge/extract",
                        json={"doc_ids": ["doc_b", "doc_c"], "graph_template_id": "tpl_1"},
                    )
                    self.assertEqual(r2.status_code, 200, r2.text)
                    job_id_2 = r2.json()["job_id"]
                    self.assertEqual(len(r2.json()["job_ids"]), 2)

                    hist = client.get("/api/knowledge/extract/history", params={"page": 1, "page_size": 10})
                    self.assertEqual(hist.status_code, 200, hist.text)
                    by_id = {item["id"]: item for item in hist.json()["items"]}
                    self.assertEqual(
                        by_id[job_id_1]["focus_diseases"], ["急性心肌梗死 (I21.900)", "STEMI"]
                    )
                    self.assertEqual(by_id[job_id_2]["focus_diseases"], [])
                    self.assertEqual([by_id[job]["doc_ids"] for job in r2.json()["job_ids"]], [["doc_b"], ["doc_c"]])
            finally:
                m.app.dependency_overrides.clear()


if __name__ == "__main__":
    unittest.main()
