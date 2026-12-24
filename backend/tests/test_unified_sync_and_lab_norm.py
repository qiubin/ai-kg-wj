"""Tests for unified review/auto-confirm sync, bundled standards & rules sync,
LabBasis direction-suffix normalization, and Disease aliasSynonym grounding check.
"""

from __future__ import annotations

import json
import re
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.knowledge.business import router as business_router
from app.core.config import Settings
from app.db.database import Database, utc_now
from app.schemas.knowledge import GraphSyncRequest
from app.services.basis_standard_service import BasisStandardService
from app.services.business_sync_service import BusinessSyncService
from app.services.dict_matcher import DictMatcher
from app.services.knowledge_center_service import KnowledgeCenterService
from app.services.rule_generation_service import RuleGenerationService


class _SmartFakeCursor:
    """Dispatches Oracle dictionary lookups vs upsert lookups deterministically."""

    def __init__(self, conn: "_SmartFakeOracleConn"):
        self.conn = conn
        self.rowcount = 1
        self._next_one = None
        self._next_many: list = []

    def execute(self, sql: str, params=None):
        if params is not None and isinstance(params, (list, tuple)):
            placeholders = re.findall(r":\w+", sql)
            if placeholders and len(placeholders) != len(params):
                raise ValueError(
                    f"Bind mismatch: {len(placeholders)} placeholders vs {len(params)} params"
                )
        self.conn.executed.append((sql, list(params) if isinstance(params, (list, tuple)) else params))
        upper = " ".join(sql.upper().split())
        self._next_one = None
        self._next_many = []

        # Strict dictionary identity lookup (Disease / LabBasis)
        if "FROM ZYCDSS." in upper and "SELECT" in upper and "NEO4J_" not in upper and "KG_" not in upper:
            code = None
            if isinstance(params, (list, tuple)) and params:
                code = str(params[0])
            elif isinstance(params, dict) and params:
                code = str(next(iter(params.values())))
            if code and code in self.conn.dict_lookup:
                self._next_one = self.conn.dict_lookup[code]
        return self

    def fetchone(self):
        return self._next_one

    def fetchall(self):
        return list(self._next_many)


class _SmartFakeOracleConn:
    def __init__(self, dict_lookup: dict[str, tuple[str, str]]):
        self.dict_lookup = dict_lookup
        self.executed: list[tuple[str, object]] = []
        self.commits = 0
        self.rollbacks = 0

    def cursor(self):
        return _SmartFakeCursor(self)

    def commit(self):
        self.commits += 1

    def rollback(self):
        self.rollbacks += 1

    def close(self):
        pass


class LabDirectionSuffixNormalizationTest(unittest.TestCase):
    """LabBasis 末尾方向/状态词剥离，且不误伤非检验类别。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Database(Path(self.tmp.name) / "test.db")
        with self.db.connect() as conn:
            conn.execute(
                "CREATE TABLE IF NOT EXISTS nlp_lexicon_terms ("
                "id TEXT PRIMARY KEY, code TEXT NOT NULL DEFAULT '', term TEXT NOT NULL, "
                "synonyms_json TEXT NOT NULL DEFAULT '[]', category TEXT NOT NULL DEFAULT 'disease', "
                "icd_category TEXT NOT NULL DEFAULT '', is_core INTEGER NOT NULL DEFAULT 0, "
                "extra_json TEXT NOT NULL DEFAULT '{}', created_at TEXT NOT NULL, updated_at TEXT NOT NULL)"
            )
            rows = [
                ("l1", "S100423", "肌钙蛋白", ["血清肌钙蛋白"], "lab_subitem"),
                ("l2", "S100473", "肌钙蛋白I", ["cTnI"], "lab_subitem"),
                ("s1", "SYM01", "血压", [], "symptom"),
            ]
            for rid, code, term, syns, cat in rows:
                conn.execute(
                    "INSERT INTO nlp_lexicon_terms(id, code, term, synonyms_json, category, created_at, updated_at) "
                    "VALUES (?, ?, ?, ?, ?, datetime('now'), datetime('now'))",
                    (rid, code, term, json.dumps(syns, ensure_ascii=False), cat),
                )
        self.matcher = DictMatcher(self.db)

    def tearDown(self):
        self.tmp.cleanup()

    def test_lab_basis_strips_direction_suffix_and_matches(self):
        nodes = [
            {"id": "n1", "name": "血清肌钙蛋白增高", "label": "LabBasis"},
            {"id": "n2", "name": "肌钙蛋白显著升高", "label": "LabBasis"},
            {"id": "n3", "name": "cTnI阳性", "label": "LabBasis"},
        ]
        res = self.matcher.match_nodes(nodes, "血清肌钙蛋白增高，肌钙蛋白显著升高，cTnI阳性")
        self.assertTrue(res["n1"].matched)
        self.assertEqual(res["n1"].term_code, "S100423")
        self.assertEqual(res["n1"].standard_term, "肌钙蛋白")

        self.assertTrue(res["n2"].matched)
        self.assertEqual(res["n2"].term_code, "S100423")

        self.assertTrue(res["n3"].matched)
        self.assertEqual(res["n3"].term_code, "S100473")

    def test_non_lab_category_does_not_strip_direction_suffix(self):
        nodes = [{"id": "s1", "name": "血压升高", "label": "Symptom"}]
        res = self.matcher.match_nodes(nodes, "患者血压升高")
        # Symptom 不应剥离方向词去强挂成 "血压"
        self.assertFalse(res["s1"].matched)


class DiseaseAliasSynonymGroundingTest(unittest.TestCase):
    """basis_evidence_mismatch 检查必须兼容 aliasSynonym 及大小写/空格差异。"""

    def test_alias_synonym_prevents_false_evidence_mismatch(self):
        with tempfile.TemporaryDirectory() as tmp:
            settings = Settings(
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
            svc = KnowledgeCenterService(db, settings)
            now = utc_now()
            with db.connect() as conn:
                conn.execute(
                    "INSERT INTO documents(id, filename, title, mime_type, status, file_path, created_at, updated_at) "
                    "VALUES ('doc-stemi', 'stemi.md', 'STEMI指南', 'text/markdown', 'parsed', 'stemi.md', ?, ?)",
                    (now, now),
                )
                conn.execute(
                    "INSERT INTO chunks(id, doc_id, doc_title, content, page_no, section_title, chunk_index, metadata_json, created_at) "
                    "VALUES ('chk-1', 'doc-stemi', 'STEMI指南', "
                    "'典型 stemi 患者血清肌钙蛋白高于正常参考值上限第99百分位。', 1, '2 STEMI 诊断', 0, '{}', ?)",
                    (now,),
                )
                conn.execute(
                    "INSERT INTO chunks(id, doc_id, doc_title, content, page_no, section_title, chunk_index, metadata_json, created_at) "
                    "VALUES ('chk-2', 'doc-stemi', 'STEMI指南', "
                    "'急性肺栓塞患者 D-二聚体明显增高。', 2, '3 肺栓塞鉴别', 1, '{}', ?)",
                    (now,),
                )
                conn.execute(
                    "CREATE TABLE IF NOT EXISTS nlp_lexicon_terms ("
                    "id TEXT PRIMARY KEY, code TEXT NOT NULL DEFAULT '', term TEXT NOT NULL, "
                    "synonyms_json TEXT NOT NULL DEFAULT '[]', category TEXT NOT NULL DEFAULT 'disease', "
                    "icd_category TEXT NOT NULL DEFAULT '', is_core INTEGER NOT NULL DEFAULT 0, "
                    "extra_json TEXT NOT NULL DEFAULT '{}', created_at TEXT NOT NULL, updated_at TEXT NOT NULL)"
                )
                conn.execute(
                    "INSERT INTO nlp_lexicon_terms(id, code, term, synonyms_json, category, created_at, updated_at) "
                    "VALUES ('d1', 'I21.300x004', '急性ST段抬高型心肌梗死', '[\"STEMI\"]', 'disease', ?, ?)",
                    (now, now),
                )
                conn.execute(
                    "INSERT INTO nlp_lexicon_terms(id, code, term, synonyms_json, category, created_at, updated_at) "
                    "VALUES ('d2', 'I26.900', '急性肺栓塞', '[]', 'disease', ?, ?)",
                    (now, now),
                )
                conn.execute(
                    "INSERT INTO nlp_lexicon_terms(id, code, term, synonyms_json, category, created_at, updated_at) "
                    "VALUES ('l1', 'S100423', '肌钙蛋白', '[\"血清肌钙蛋白\"]', 'lab_subitem', ?, ?)",
                    (now, now),
                )
                conn.execute(
                    "INSERT INTO nlp_lexicon_terms(id, code, term, synonyms_json, category, created_at, updated_at) "
                    "VALUES ('l2', 'S100999', 'D-二聚体', '[]', 'lab_subitem', ?, ?)",
                    (now, now),
                )

            parsed = {
                "_document_text": (
                    "2 STEMI 诊断\n典型 stemi 患者血清肌钙蛋白高于正常参考值上限第99百分位。\n"
                    "3 肺栓塞鉴别\n急性肺栓塞患者 D-二聚体明显增高。"
                ),
                "nodes": [
                    {
                        "name": "急性ST段抬高型心肌梗死",
                        "label": "Disease",
                        "properties": {"icd10": "I21.300x004", "aliasSynonym": "STEMI；急性心肌梗死"},
                    },
                    {
                        "name": "急性肺栓塞",
                        "label": "Disease",
                        "properties": {"icd10": "I26.900"},
                    },
                    {
                        "name": "肌钙蛋白",
                        "label": "LabBasis",
                        "properties": {},
                    },
                    {
                        "name": "D-二聚体",
                        "label": "LabBasis",
                        "properties": {},
                    },
                ],
                "relationships": [
                    {
                        "start": "急性ST段抬高型心肌梗死",
                        "end": "肌钙蛋白",
                        "type": "DISEASE_HAS_LAB_BASIS",
                        "name": "检验依据",
                        "properties": {
                            "direction": "HIGH",
                            "role": "DIAGNOSTIC",
                            "evidence_text": "典型 stemi 患者血清肌钙蛋白高于正常参考值上限第99百分位。",
                        },
                    },
                    {
                        "start": "急性肺栓塞",
                        "end": "D-二聚体",
                        "type": "DISEASE_HAS_LAB_BASIS",
                        "name": "检验依据",
                        "properties": {
                            "direction": "HIGH",
                            "role": "DIAGNOSTIC",
                            "evidence_text": "急性肺栓塞患者 D-二聚体明显增高。",
                        },
                    },
                    {
                        "start": "急性ST段抬高型心肌梗死",
                        "end": "D-二聚体",
                        "type": "DISEASE_HAS_LAB_BASIS",
                        "name": "检验依据",
                        "properties": {
                            "direction": "HIGH",
                            "role": "SUPPORT",
                            "evidence_text": "急性肺栓塞患者 D-二聚体明显增高。",
                        },
                    },
                ],
            }
            svc._persist_graph(doc_id="doc-stemi", parsed=parsed)
            with db.connect() as conn:
                rels = {
                    (r["start_node_name"], r["end_node_name"]): (r["status"], json.loads(r["quality_flags"] or "[]"))
                    for r in conn.execute(
                        "SELECT start_node_name, end_node_name, status, quality_flags FROM kg_relationships "
                        "WHERE relation_type = 'DISEASE_HAS_LAB_BASIS'"
                    ).fetchall()
                }
            # 命中 aliasSynonym (STEMI / stemi) -> 不误报 basis_evidence_mismatch，直接 active
            stemi_ctn = rels[("急性ST段抬高型心肌梗死", "肌钙蛋白")]
            self.assertNotIn("basis_evidence_mismatch", stemi_ctn[1])
            self.assertEqual(stemi_ctn[0], "active")
            # 原文与章节仅提急性肺栓塞、完全未提 STEMI/别名 -> 仍正确标记 basis_evidence_mismatch
            stemi_ddimer = rels[("急性ST段抬高型心肌梗死", "D-二聚体")]
            self.assertIn("basis_evidence_mismatch", stemi_ddimer[1])
            self.assertEqual(stemi_ddimer[0], "pending")


class UnifiedAutoConfirmAndBundledSyncTest(unittest.TestCase):
    """同步即确认 + 图谱/依据标准/组合规则一站式联动同步。"""

    def _setup_fixture(self, tmp: str):
        settings = Settings(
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
        KnowledgeCenterService(db, settings)
        BasisStandardService(db)
        RuleGenerationService(db)
        service = BusinessSyncService(db, settings)

        now = utc_now()
        with db.connect() as conn:
            conn.execute(
                "INSERT INTO documents(id, filename, title, mime_type, status, file_path, created_at, updated_at) "
                "VALUES ('doc-1', 'stemi.md', 'STEMI诊断指南', 'text/markdown', 'parsed', 'stemi.md', ?, ?)",
                (now, now),
            )
            # 1) 目标病种 STEMI (active, coded)
            # 2) 已挂码检验依据 肌钙蛋白 (active, coded)
            # 3) 待核对检查依据 ST段抬高(弓背向上) (pending, 非强锚定标签 -> 可直接确认并同步)
            # 4) 缺字典码检验依据 未挂码指标 (pending, LabBasis 不再拦截 -> 直接确认并同步)
            # 5) 缺字典码疾病 未知病种 (pending, Disease 强锚定 -> 拦截留在 failed 且维持 pending)
            # 6) 无关病种 肺炎 (active, coded) -> 仅同步 STEMI 时不误触其标准/规则
            for nid, label, name, status, dcode, flags in [
                ("n-stemi", "Disease", "急性ST段抬高型心肌梗死", "active", "I21.300x004", "[]"),
                ("n-ctn", "LabBasis", "肌钙蛋白", "active", "S100423", "[]"),
                ("n-st", "ExamBasis", "ST段抬高(弓背向上)", "pending", "", '["basis_no_dict_code"]'),
                ("n-uncoded-lab", "LabBasis", "未挂码指标", "pending", "", '["basis_no_dict_code"]'),
                ("n-bad-disease", "Disease", "未知病种", "pending", "", '["no_code"]'),
                ("n-pneu", "Disease", "肺炎", "active", "J18.900", "[]"),
            ]:
                conn.execute(
                    "INSERT INTO kg_nodes(id, doc_id, label, name, code, dict_term_code, "
                    "properties_json, quality_flags, status, created_at, updated_at) "
                    "VALUES (?, 'doc-1', ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        nid, label, name, dcode, dcode,
                        json.dumps({"icd10": dcode} if label == "Disease" else {}, ensure_ascii=False),
                        flags, status, now, now,
                    ),
                )
            # 合成同步用例，明确两项条件的组合依据。
            shared_quote = "测试判据必须同时满足肌钙蛋白高于参考上限第99百分位和ST段抬高(弓背向上)阳性。"
            # 关系：三条 pending 依据边（含指向未挂码 LabBasis 的边，均不拦截直接确认同步）
            for rid, end_id, end_name, rtype, props, flags in [
                (
                    "r-ctn", "n-ctn", "肌钙蛋白", "DISEASE_HAS_LAB_BASIS",
                    {"direction": "HIGH", "role": "DIAGNOSTIC", "evidence_text": shared_quote},
                    '["basis_evidence_mismatch"]',
                ),
                (
                    "r-st", "n-st", "ST段抬高(弓背向上)", "DISEASE_HAS_EXAM_BASIS",
                    {"polarity": "POS", "role": "DIAGNOSTIC", "evidence_text": shared_quote},
                    '["basis_endpoint_no_code"]',
                ),
                (
                    "r-uncoded-lab", "n-uncoded-lab", "未挂码指标", "DISEASE_HAS_LAB_BASIS",
                    {"direction": "HIGH", "evidence_text": "未挂码指标升高"},
                    '["basis_endpoint_no_code"]',
                ),
            ]:
                conn.execute(
                    "INSERT INTO kg_relationships(id, doc_id, start_node_id, start_node_name, "
                    "end_node_id, end_node_name, relation_type, relation_name, properties_json, "
                    "quality_flags, status, created_at, updated_at) "
                    "VALUES (?, 'doc-1', 'n-stemi', '急性ST段抬高型心肌梗死', ?, ?, ?, '依据', ?, ?, 'pending', ?, ?)",
                    (rid, end_id, end_name, rtype, json.dumps(props, ensure_ascii=False), flags, now, now),
                )

            # 规则叶子引用的两条单项标准（待审；规则能否自动通过要看它们有没有被质量闸拦下）
            for sid, edge, kind, code, name, judgment, evidence in (
                ("bstd_r-ctn", "r-ctn", "lab", "S100423", "肌钙蛋白",
                 {"kind": "percentile", "percentile": 99}, shared_quote),
                ("bstd_r-st", "r-st", "exam", "ST段抬高(弓背向上)", "ST段抬高(弓背向上)",
                 {"kind": "direction", "direction": "POS"}, shared_quote),
            ):
                conn.execute(
                    "INSERT INTO basis_standards(id, edge_id, doc_id, disease_code, disease_name, "
                    "item_kind, item_code, item_name, judgment_json, evidence_text, source_name, "
                    "status, content_hash, created_at, updated_at) "
                    "VALUES (?, ?, 'doc-1', 'I21.300x004', '急性ST段抬高型心肌梗死', ?, ?, ?, ?, ?, "
                    "'STEMI诊断指南', 'pending', ?, ?, ?)",
                    (sid, edge, kind, code, name, json.dumps(judgment), evidence, f"h-{sid}", now, now),
                )

            # 组合规则：
            # - rule-stemi-pending: STEMI pending 规则（应自动确认并推送）
            # - rule-stemi-rejected: STEMI 已拒绝规则（绝不复活、不推送）
            # - rule-pneu-pending: 肺炎 pending 规则（仅同步 STEMI 时不触动）
            stemi_cond = json.dumps(
                {
                    "type": "and",
                    "min_hit": 2,
                    "leaves": [
                        {
                            "lab_code": "S100423",
                            "lab_name": "肌钙蛋白",
                            "edge_id": "r-ctn",
                            "evidence_text": shared_quote,
                            "standard_id": "bstd_r-ctn",
                            "item_kind": "lab",
                            "judgment": {"kind": "percentile", "percentile": 99},
                        },
                        {
                            "lab_code": "ST段抬高(弓背向上)",
                            "lab_name": "ST段抬高(弓背向上)",
                            "edge_id": "r-st",
                            "evidence_text": shared_quote,
                            "standard_id": "bstd_r-st",
                            "item_kind": "exam",
                            "judgment": {"kind": "direction", "direction": "POS"},
                        },
                    ],
                },
                ensure_ascii=False,
            )
            for rule_id, dcode, dname, status in [
                ("rule-stemi-pending", "I21.300x004", "急性ST段抬高型心肌梗死", "pending"),
                ("rule-stemi-rejected", "I21.300x004", "急性ST段抬高型心肌梗死", "rejected"),
                ("rule-pneu-pending", "J18.900", "肺炎", "pending"),
            ]:
                conn.execute(
                    "INSERT INTO generated_rules(id, doc_id, disease_code, disease_name, rule_type, "
                    "condition_json, min_hit, dedup_key, source_edge_ids, evidence_texts, llm_reason, "
                    "test_case_json, status, content_hash, created_at, updated_at) "
                    "VALUES (?, 'doc-1', ?, ?, 'combination', ?, 2, ?, '[]', '[]', '指南诊断标准', 'null', ?, 'h', ?, ?)",
                    (rule_id, dcode, dname, stemi_cond, f"dk-{rule_id}", status, now, now),
                )

            # 无关病种的 pending 依据标准
            conn.execute(
                "INSERT INTO basis_standards(id, edge_id, doc_id, disease_code, disease_name, "
                "item_kind, item_code, item_name, judgment_json, evidence_text, source_name, "
                "status, content_hash, created_at, updated_at) "
                "VALUES ('bstd_pneu', 'r-pneu', 'doc-1', 'J18.900', '肺炎', 'lab', 'W1', '白细胞', "
                "'{\"kind\":\"direction\",\"direction\":\"HIGH\"}', '白细胞升高', '肺炎指南', 'pending', 'hp', ?, ?)",
                (now, now),
            )

        return db, service

    def test_pending_scope_conflicts_are_not_confirmed_by_parent_sync(self):
        with tempfile.TemporaryDirectory() as tmp:
            db, service = self._setup_fixture(tmp)
            with db.connect() as conn:
                conn.execute("UPDATE kg_relationships SET quality_flags=? WHERE id='r-st'",
                             (json.dumps(["plan_strategy_mismatch"]),))
                conn.execute("UPDATE kg_relationships SET quality_flags=? WHERE id='r-ctn'",
                             (json.dumps(["grade_not_in_quote"]),))
            for nodes, doc in [(["n-stemi"], None), (None, "doc-1"), (None, None)]:
                _, rels = service._load_graph_data(nodes, doc, include_pending=True)
                ids = {rel["id"] for rel in rels}
                self.assertNotIn("r-st", ids)
                self.assertNotIn("r-ctn", ids)
                self.assertIn("r-uncoded-lab", ids)
            with db.connect() as conn:
                conn.execute("UPDATE kg_relationships SET status='active' WHERE id='r-st'")
            _, rels = service._load_graph_data(["n-stemi"], None, include_pending=True)
            self.assertIn("r-st", {rel["id"] for rel in rels})

    def test_sync_graph_auto_confirms_pending_and_bundles_standards_and_rules(self):
        with tempfile.TemporaryDirectory() as tmp:
            db, service = self._setup_fixture(tmp)
            fake_conn = _SmartFakeOracleConn(
                dict_lookup={
                    "I21.300x004": ("D_STEMI", "急性ST段抬高型心肌梗死"),
                    "S100423": ("L_CTN", "肌钙蛋白"),
                }
            )
            with patch.object(service, "_connect", return_value=fake_conn):
                res = service.sync_graph(
                    node_ids=["n-stemi", "n-bad-disease"],
                    include_pending=True,
                    include_rules=True,
                )

            # 1) 节点与关系同步计数：n-stemi, n-ctn, n-st, n-uncoded-lab（未挂码 LabBasis 不拦截！）全部成功；
            #    仅未挂码 Disease（n-bad-disease）因强锚定留在 failed
            self.assertEqual(res["inserted_nodes"], 4)
            self.assertEqual(res["inserted_relationships"], 3)
            self.assertEqual(res["auto_approved_nodes"], 2)          # n-st, n-uncoded-lab
            self.assertEqual(res["auto_approved_relationships"], 3)  # r-ctn, r-st, r-uncoded-lab
            failed_ids = {f["id"] for f in res["failed"]}
            self.assertEqual(failed_ids, {"n-bad-disease"})

            # 2) 本地状态校验：成功同步的 pending（含未挂码 LabBasis）自动置 active，未挂码 Disease 仍维持 pending
            with db.connect() as conn:
                statuses = {
                    r["id"]: r["status"]
                    for r in conn.execute("SELECT id, status FROM kg_nodes").fetchall()
                }
                rel_statuses = {
                    r["id"]: r["status"]
                    for r in conn.execute("SELECT id, status FROM kg_relationships").fetchall()
                }
                rule_statuses = {
                    r["id"]: r["status"]
                    for r in conn.execute("SELECT id, status FROM generated_rules").fetchall()
                }
                std_rows = {
                    r["id"]: (r["disease_code"], r["status"])
                    for r in conn.execute("SELECT id, disease_code, status FROM basis_standards").fetchall()
                }

            self.assertEqual(statuses["n-st"], "active")
            self.assertEqual(statuses["n-uncoded-lab"], "active")
            self.assertEqual(statuses["n-bad-disease"], "pending")
            self.assertEqual(rel_statuses["r-ctn"], "active")
            self.assertEqual(rel_statuses["r-st"], "active")
            self.assertEqual(rel_statuses["r-uncoded-lab"], "active")

            # 3) 依据标准与组合规则联动确认与隔离
            self.assertEqual(rule_statuses["rule-stemi-pending"], "active")
            self.assertEqual(rule_statuses["rule-stemi-rejected"], "rejected")  # 已拒绝绝不复活
            self.assertEqual(rule_statuses["rule-pneu-pending"], "pending")     # 无关病种不受影响
            self.assertEqual(std_rows["bstd_pneu"][1], "pending")
            stemi_stds = [st for dcode, st in std_rows.values() if dcode == "I21.300x004"]
            self.assertGreaterEqual(len(stemi_stds), 1)
            self.assertTrue(all(st == "active" for st in stemi_stds))

            # 4) 返回摘要与 Oracle SQL 验证
            self.assertIsNotNone(res["standards_sync"])
            self.assertGreaterEqual(res["standards_sync"]["inserted"], 1)
            self.assertIsNotNone(res["rules_sync"])
            self.assertEqual(res["rules_sync"]["inserted"], 1)
            self.assertEqual(res["rules_sync"]["leaves"], 2)

            sqls = [s for s, _ in fake_conn.executed]
            self.assertTrue(any("INSERT INTO ZYCDSS.KG_STANDARDS" in s.upper() for s in sqls))
            self.assertTrue(any("INSERT INTO ZYCDSS.KG_RULES" in s.upper() for s in sqls))
            self.assertTrue(any("INSERT INTO ZYCDSS.KG_RULE_LEAVES" in s.upper() for s in sqls))

    def test_sync_auto_confirm_skips_blocked_rules(self):
        """同步前的自动确认要过质量闸：说明写「任一」、结构却是全部满足的规则留在待审，不推送。"""
        with tempfile.TemporaryDirectory() as tmp:
            db, service = self._setup_fixture(tmp)
            now = utc_now()
            with db.connect() as conn:
                cond = json.dumps({"type": "and", "logic_mode": "k_of_n", "min_hit": 2, "leaves": [
                    {"lab_code": "X1", "lab_name": "指标甲", "edge_id": "r-ctn", "standard_id": "bstd_r-ctn",
                     "item_kind": "lab", "judgment": {"kind": "percentile", "percentile": 99}},
                    {"lab_code": "X2", "lab_name": "指标乙", "edge_id": "r-st", "standard_id": "bstd_r-st",
                     "item_kind": "exam", "judgment": {"kind": "direction", "direction": "POS"}},
                ]}, ensure_ascii=False)
                conn.execute(
                    "INSERT INTO generated_rules(id, doc_id, disease_code, disease_name, rule_type, "
                    "condition_json, min_hit, dedup_key, source_edge_ids, evidence_texts, llm_reason, "
                    "test_case_json, status, content_hash, created_at, updated_at) "
                    "VALUES ('rule-stemi-or', 'doc-1', 'I21.300x004', '急性ST段抬高型心肌梗死', "
                    "'combination', ?, 2, 'dk-or', '[]', '[]', '任一阳性即可确诊', 'null', 'pending', 'h-or', ?, ?)",
                    (cond, now, now),
                )
            fake_conn = _SmartFakeOracleConn(
                dict_lookup={"I21.300x004": ("D_STEMI", "急性ST段抬高型心肌梗死"),
                             "S100423": ("L_CTN", "肌钙蛋白")},
            )
            with patch.object(service, "_connect", return_value=fake_conn):
                res = service.sync_graph(node_ids=["n-stemi"], include_pending=True, include_rules=True)
            # 过闸的规则自动通过并记 auto，被拦的留在待审
            self.assertEqual(res["rules_sync"]["auto_confirmed"], 1)
            self.assertEqual(res["rules_sync"]["auto_blocked"], 1)
            self.assertEqual(res["rules_sync"]["inserted"], 1)
            with db.connect() as conn:
                rows = {
                    r["id"]: (r["status"], r["reviewed_by"])
                    for r in conn.execute("SELECT id, status, reviewed_by FROM generated_rules")
                }
            self.assertEqual(rows["rule-stemi-pending"], ("active", "auto"))
            self.assertEqual(rows["rule-stemi-or"], ("pending", ""))
            self.assertEqual(rows["rule-stemi-rejected"], ("rejected", ""))


    def test_sync_graph_default_python_flags_keep_backward_compatibility(self):
        """Python 层默认 include_pending=False, include_rules=False 不破坏既有单测契约。"""
        with tempfile.TemporaryDirectory() as tmp:
            db, service = self._setup_fixture(tmp)
            fake_conn = _SmartFakeOracleConn(
                dict_lookup={"I21.300x004": ("D_STEMI", "急性ST段抬高型心肌梗死")}
            )
            with patch.object(service, "_connect", return_value=fake_conn):
                res = service.sync_graph(node_ids=["n-stemi"])
            # 未开启 include_pending 时，3 条 pending 关系均不会被带出，仅同步 n-stemi 本身
            self.assertEqual(res["inserted_nodes"], 1)
            self.assertEqual(res["inserted_relationships"], 0)
            self.assertIsNone(res["standards_sync"])
            self.assertIsNone(res["rules_sync"])

    def test_http_api_defaults_to_active_only_with_rules(self):
        """HTTP API 默认 include_pending=False, include_rules=True 并透传返回字段。"""
        req = GraphSyncRequest()
        self.assertFalse(req.include_pending)
        self.assertTrue(GraphSyncRequest(include_pending=True).include_pending)
        self.assertTrue(req.include_rules)

        app = FastAPI()
        app.include_router(business_router, prefix="/api/knowledge")
        captured: dict[str, object] = {}

        def _fake_sync_graph(self, node_ids=None, doc_id=None, dry_run=False, include_pending=False, include_rules=False):
            captured.update(
                node_ids=node_ids,
                doc_id=doc_id,
                dry_run=dry_run,
                include_pending=include_pending,
                include_rules=include_rules,
            )
            return {
                "target": "zycdss.neo4j_node / zycdss.neo4j_relationship",
                "batch_id": "b1",
                "status": "success",
                "message": "图谱同步完成",
                "total_nodes": 1,
                "inserted_nodes": 1,
                "updated_nodes": 0,
                "total_relationships": 0,
                "inserted_relationships": 0,
                "updated_relationships": 0,
                "auto_approved_nodes": 1,
                "auto_approved_relationships": 2,
                "standards_sync": {"target": "zycdss.kg_standards", "total": 2, "inserted": 2, "updated": 0, "invalidated": 0, "failed": [], "status": "success"},
                "rules_sync": {"target": "zycdss.kg_rules / zycdss.kg_rule_leaves", "total": 1, "inserted": 1, "updated": 0, "leaves": 2, "invalidated": 0, "failed": [], "status": "success"},
                "failed": [],
                "preview": {},
            }

        with patch.object(BusinessSyncService, "sync_graph", _fake_sync_graph):
            client = TestClient(app)
            resp = client.post("/api/knowledge/sync-business/graph", json={"node_ids": ["n-stemi"]})

        self.assertEqual(resp.status_code, 200)
        self.assertFalse(captured["include_pending"])
        self.assertTrue(captured["include_rules"])
        body = resp.json()
        self.assertEqual(body["auto_approved_nodes"], 1)
        self.assertEqual(body["auto_approved_relationships"], 2)
        self.assertEqual(body["standards_sync"]["inserted"], 2)
        self.assertEqual(body["rules_sync"]["leaves"], 2)


if __name__ == "__main__":
    unittest.main()
