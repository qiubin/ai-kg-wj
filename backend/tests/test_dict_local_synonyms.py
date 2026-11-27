# -*- coding: utf-8 -*-
"""Knowledge 本地同义词表（dict_synonyms）服务、匹配叠加与 API 回归测试。"""

from __future__ import annotations

import asyncio
import json
import tempfile
import unittest
from pathlib import Path

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.dict import router as dict_router
from app.db.database import Database, get_db
from app.services import dict_bindings, dict_local_synonyms
from app.services.dict_matcher import DictMatcher
from app.services.exam_basis_dict import ExamBasisDict


def _seed_mirror_terms(db: Database, rows: list[tuple[str, str, str, str]]) -> None:
    with db.connect() as conn:
        conn.execute(
            "CREATE TABLE IF NOT EXISTS nlp_lexicon_terms ("
            "id TEXT PRIMARY KEY, code TEXT NOT NULL DEFAULT '', "
            "term TEXT NOT NULL, synonyms_json TEXT NOT NULL DEFAULT '[]', "
            "category TEXT NOT NULL, icd_category TEXT NOT NULL DEFAULT '', "
            "is_core INTEGER NOT NULL DEFAULT 0, "
            "created_at TEXT NOT NULL, updated_at TEXT NOT NULL)"
        )
        conn.executemany(
            "INSERT INTO nlp_lexicon_terms(id, code, term, synonyms_json, category, icd_category, is_core, created_at, updated_at) "
            "VALUES (?, ?, ?, '[]', ?, '', 0, '2026-11-23T00:00:00Z', '2026-11-23T00:00:00Z')",
            rows,
        )


class DictLocalSynonymsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Database(Path(self.tmp.name) / "syn.db")
        dict_bindings.invalidate_cache()
        dict_bindings.ensure_table(self.db)
        ExamBasisDict.invalidate()
        _seed_mirror_terms(
            self.db,
            [
                ("t1", "S100473", "肌钙蛋白I", "lab_subitem"),
                ("t2", "3231", "肌酸激酶同工酶", "lab_subitem"),
                ("t3", "st段压低", "ST段压低", "exam_basis"),
            ],
        )

    def tearDown(self):
        ExamBasisDict.invalidate()
        dict_bindings.invalidate_cache()
        self.tmp.cleanup()

    def test_crud_and_conflict_guard(self):
        res = dict_local_synonyms.add_synonyms(
            self.db,
            category="lab_subitem",
            target_code="S100473",
            target_term="肌钙蛋白I",
            synonyms="cTnI, 心脏肌钙蛋白I, 肌钙蛋白I",
            source="manual",
        )
        # 与标准词同形的「肌钙蛋白I」被跳过，新增 2 条
        self.assertEqual(res["added"], 2)
        self.assertEqual(res["skipped"], ["肌钙蛋白I"])
        self.assertEqual(res["conflicts"], [])

        # 同义词大小写/空格归一冲突：不能把 CTNI 改指到 3231
        res2 = dict_local_synonyms.add_synonyms(
            self.db,
            category="lab_subitem",
            target_code="3231",
            target_term="肌酸激酶同工酶",
            synonyms=["cTnI", "CK-MB"],
        )
        self.assertEqual(res2["added"], 1)
        self.assertEqual(len(res2["conflicts"]), 1)
        self.assertEqual(res2["conflicts"][0]["existing_code"], "S100473")

        listing = dict_local_synonyms.list_synonyms(self.db, category="lab_subitem")
        self.assertEqual(listing["total"], 3)
        self.assertEqual(listing["stats"]["enabled"], 3)

        # 编辑文本 & 启停 & 删除
        syn_id = res["items"][0]["id"]
        updated = dict_local_synonyms.update_synonym(self.db, syn_id, enabled=False)
        self.assertFalse(updated["enabled"])
        deleted = dict_local_synonyms.delete_synonym(self.db, syn_id)
        self.assertEqual(deleted["deleted"], syn_id)

    def test_mirror_standard_name_of_another_code_is_a_conflict(self):
        """「血钾」在字典里是别的编码的标准名：不能在本表里把它改指「钾」。"""
        _seed_mirror_terms(self.db, [("t4", "S100733", "血钾", "lab_subitem"), ("t5", "3245", "钾", "lab_subitem")])
        res = dict_local_synonyms.add_synonyms(
            self.db,
            category="lab_subitem",
            target_code="3245",
            target_term="钾",
            synonyms=["血钾", "血清 K", "钾离子"],
        )
        self.assertEqual(res["added"], 2)
        self.assertEqual(len(res["conflicts"]), 1)
        self.assertEqual(res["conflicts"][0]["existing_code"], "S100733")
        self.assertEqual(res["conflicts"][0]["existing_term"], "血钾")
        with self.db.connect() as conn:
            stored = [r[0] for r in conn.execute("SELECT synonym FROM dict_synonyms")]
        self.assertNotIn("血钾", stored)


    def test_dict_matcher_overlays_local_synonyms_immediately(self):
        matcher = DictMatcher(self.db)
        # 初始镜像不含 cTnI，匹配不上
        before = matcher.match_nodes([{"id": "n1", "label": "LabBasis", "name": "cTnI"}], "患者 cTnI 明显升高")
        self.assertFalse(before["n1"].matched)

        # 写入独立 dict_synonyms 表（无需手动清缓存，指纹自动触发重建）
        res = dict_local_synonyms.add_synonyms(
            self.db,
            category="lab_subitem",
            target_code="S100473",
            target_term="肌钙蛋白I",
            synonyms=["cTnI"],
        )
        after = matcher.match_nodes([{"id": "n1", "label": "LabBasis", "name": "cTnI"}], "患者 cTnI 明显升高")
        self.assertTrue(after["n1"].matched)
        self.assertEqual(after["n1"].term_code, "S100473")
        self.assertEqual(after["n1"].standard_term, "肌钙蛋白I")

        # 停用后立即不再命中
        dict_local_synonyms.update_synonym(self.db, res["items"][0]["id"], enabled=False)
        disabled = matcher.match_nodes([{"id": "n1", "label": "LabBasis", "name": "cTnI"}], "患者 cTnI 明显升高")
        self.assertFalse(disabled["n1"].matched)

    def test_exam_basis_dict_overlays_local_synonyms_immediately(self):
        self.assertIsNone(ExamBasisDict.lookup(self.db, "ST 段下移"))
        dict_local_synonyms.add_synonyms(
            self.db,
            category="exam_basis",
            target_code="st段压低",
            target_term="ST段压低",
            synonyms=["ST段下移"],
        )
        hit = ExamBasisDict.lookup(self.db, "ST 段下移")
        self.assertEqual(hit, ("st段压低", "ST段压低"))

    def test_ai_suggest_grounds_codes_and_skips_hallucinations(self):
        class _FakeLLM:
            async def chat_json(self, user, system="", **kwargs):
                return {
                    "items": [
                        {"code": "S100473", "synonyms": ["cTnI", "心脏肌钙蛋白I"]},
                        {"code": "FAKE_CODE_999", "synonyms": ["幽灵指标"]},
                    ]
                }

        res = asyncio.run(
            dict_local_synonyms.ai_suggest_synonyms(
                self.db,
                _FakeLLM(),
                category="lab_subitem",
                query="肌钙",
                limit=10,
            )
        )
        self.assertEqual(res["scanned_terms"], 1)
        codes = {s["target_code"] for s in res["suggestions"]}
        syns = {s["synonym"] for s in res["suggestions"]}
        self.assertEqual(codes, {"S100473"})
        self.assertEqual(syns, {"cTnI", "心脏肌钙蛋白I"})

    def test_ai_suggest_by_disease_grounds_lab_and_marks_new_exam_terms(self):
        # 额外塞一条有轻微命名差异的检验标准词，验证二段对齐不编造编码
        _seed_mirror_terms(
            self.db,
            [("t4", "S9001", "N端脑钠肽前体", "lab_subitem")],
        )

        class _FakeDiseaseLLM:
            def __init__(self):
                self.calls = 0

            async def chat_json(self, user, system="", **kwargs):
                self.calls += 1
                if self.calls == 1:
                    return {
                        "lab_items": [
                            {"standard_name": "肌钙蛋白I", "synonyms": ["cTnI", "心肌肌钙蛋白I"]},
                            {"standard_name": "N端-B型钠尿肽前体", "synonyms": ["NT-proBNP"]},
                            {"standard_name": "字典中完全不存在的虚构蛋白XYZ", "synonyms": ["FAKE-XYZ"]},
                        ],
                        "exam_findings": [
                            {"standard_name": "ST段压低", "synonyms": ["ST段下移"]},
                            {"standard_name": "左束支传导阻滞", "synonyms": ["LBBB", "新发LBBB"]},
                            {"standard_name": "室壁节段性运动异常", "synonyms": []},
                        ],
                    }
                # 第 2 轮：为未精确命中的检验指标从候选中选择真实编码
                return {"matches": [{"idx": 1, "code": "S9001"}]}

        res = asyncio.run(
            dict_local_synonyms.ai_suggest_by_disease(
                self.db,
                _FakeDiseaseLLM(),
                disease_name="急性心肌梗死",
                include_lab=True,
                include_exam=True,
            )
        )
        self.assertEqual(res["mode"], "disease")
        self.assertEqual(res["disease_name"], "急性心肌梗死")
        self.assertEqual(res["lab_matched_terms"], 2)
        self.assertEqual(res["exam_matched_terms"], 1)
        self.assertEqual(res["new_exam_terms"], 2)
        self.assertEqual(res["unmatched_lab"], ["字典中完全不存在的虚构蛋白XYZ"])

        by_syn = {(s["category"], s["synonym"]): s for s in res["suggestions"]}
        # 精确命中 lab_subitem
        self.assertEqual(by_syn[("lab_subitem", "cTnI")]["target_code"], "S100473")
        # 模糊经 LLM 对齐的 lab_subitem，原 standard_name 也顺带作为同义词
        self.assertEqual(by_syn[("lab_subitem", "NT-proBNP")]["target_code"], "S9001")
        self.assertEqual(by_syn[("lab_subitem", "N端-B型钠尿肽前体")]["target_code"], "S9001")
        # 已有检查所见：is_new_term=False
        self.assertFalse(by_syn[("exam_basis", "ST段下移")]["is_new_term"])
        # 新检查所见（带别名）：is_new_term=True
        self.assertTrue(by_syn[("exam_basis", "LBBB")]["is_new_term"])
        self.assertEqual(by_syn[("exam_basis", "LBBB")]["target_term"], "左束支传导阻滞")
        # 新检查所见（无额外别名）：用自身作为条目供勾选收录
        self.assertTrue(by_syn[("exam_basis", "室壁节段性运动异常")]["is_new_term"])

    def test_ai_suggest_from_pending_scans_uncoded_nodes(self):
        with self.db.connect() as conn:
            conn.execute(
                "CREATE TABLE IF NOT EXISTS kg_nodes ("
                "id TEXT PRIMARY KEY, label TEXT NOT NULL, name TEXT NOT NULL, "
                "status TEXT NOT NULL DEFAULT 'pending', dict_term_code TEXT DEFAULT '')"
            )
            conn.executemany(
                "INSERT INTO kg_nodes(id, label, name, status, dict_term_code) VALUES (?, ?, ?, ?, ?)",
                [
                    ("d1", "Disease", "急性心肌梗死", "active", "I21.9"),
                    ("p1", "LabBasis", "肌钙蛋白 I 定量", "pending", ""),
                    ("p2", "LabBasis", "已有编码指标", "active", "3231"),
                ],
            )

        # list_synonyms 顺带返回图谱已有病种列表
        listing = dict_local_synonyms.list_synonyms(self.db)
        self.assertEqual(listing["disease_options"], ["急性心肌梗死"])

        class _FakeAlignLLM:
            async def chat_json(self, user, system="", **kwargs):
                return {"matches": [{"idx": 0, "code": "S100473"}]}

        res = asyncio.run(
            dict_local_synonyms.ai_suggest_from_pending(
                self.db,
                _FakeAlignLLM(),
                category="lab_subitem",
                limit=20,
            )
        )
        self.assertEqual(res["mode"], "pending")
        self.assertEqual(res["scanned_terms"], 1)
        self.assertEqual(len(res["suggestions"]), 1)
        self.assertEqual(res["suggestions"][0]["synonym"], "肌钙蛋白 I 定量")
        self.assertEqual(res["suggestions"][0]["target_code"], "S100473")

    def test_http_api_roundtrip(self):
        app = FastAPI()
        app.include_router(dict_router, prefix="/api")
        app.dependency_overrides[get_db] = lambda: self.db

        with TestClient(app) as client:
            created = client.post(
                "/api/dict/synonyms",
                json={
                    "category": "lab_subitem",
                    "target_code": "3231",
                    "target_term": "肌酸激酶同工酶",
                    "synonyms": "CK-MB, CKMB",
                },
            )
            self.assertEqual(created.status_code, 200, created.text)
            self.assertEqual(created.json()["added"], 1)  # CK-MB 与 CKMB 归一化后同形去重为 1 条

            batch = client.post(
                "/api/dict/synonyms/batch",
                json={
                    "items": [
                        {
                            "category": "exam_basis",
                            "target_code": "st段压低",
                            "target_term": "ST段压低",
                            "synonym": "ST段下移",
                            "source": "ai",
                        },
                        {
                            "category": "exam_basis",
                            "target_code": "左束支传导阻滞",
                            "target_term": "左束支传导阻滞",
                            "synonym": "LBBB",
                            "source": "ai",
                            "is_new_term": True,
                        },
                        {
                            "category": "exam_basis",
                            "target_code": "室壁节段性运动异常",
                            "target_term": "室壁节段性运动异常",
                            "synonym": "室壁节段性运动异常",
                            "source": "ai",
                            "is_new_term": True,
                        },
                    ]
                },
            )
            self.assertEqual(batch.status_code, 200, batch.text)
            self.assertEqual(batch.json()["added"], 2)
            self.assertEqual(batch.json()["new_terms"], 2)
            # 新收录的检查所见及其同义词立即可被 ExamBasisDict 命中
            self.assertEqual(ExamBasisDict.lookup(self.db, "LBBB"), ("左束支传导阻滞", "左束支传导阻滞"))
            self.assertEqual(
                ExamBasisDict.lookup(self.db, "室壁节段性运动异常"),
                ("室壁节段性运动异常", "室壁节段性运动异常"),
            )

            listed = client.get("/api/dict/synonyms", params={"category": "exam_basis"}).json()
            self.assertEqual(listed["total"], 2)
            syn_id = listed["items"][0]["id"]

            upd = client.put(f"/api/dict/synonyms/{syn_id}", json={"enabled": False})
            self.assertEqual(upd.status_code, 200)
            self.assertFalse(upd.json()["enabled"])

            dele = client.delete(f"/api/dict/synonyms/{syn_id}")
            self.assertEqual(dele.status_code, 200)
            self.assertEqual(client.get("/api/dict/synonyms", params={"category": "exam_basis"}).json()["total"], 1)

            # 回归：/synonyms/ai-suggest 必须先于 /synonyms/{syn_id} 注册，绝不能返回 405；
            # 并覆盖 category（向后兼容）、disease、pending 三种模式
            from unittest.mock import AsyncMock, patch

            with patch(
                "app.services.dict_local_synonyms.ai_suggest_synonyms",
                new=AsyncMock(return_value={"category": "lab_subitem", "scanned_terms": 1, "suggestions": []}),
            ):
                ai_resp = client.post("/api/dict/synonyms/ai-suggest", json={"category": "lab_subitem"})
                self.assertEqual(ai_resp.status_code, 200, ai_resp.text)

            with patch(
                "app.services.dict_local_synonyms.ai_suggest_by_disease",
                new=AsyncMock(
                    return_value={
                        "mode": "disease",
                        "disease_name": "急性心肌梗死",
                        "scanned_terms": 2,
                        "suggestions": [],
                    }
                ),
            ) as mock_disease:
                ai_dis = client.post(
                    "/api/dict/synonyms/ai-suggest",
                    json={"mode": "disease", "disease_name": "急性心肌梗死", "include_lab": True, "include_exam": True},
                )
                self.assertEqual(ai_dis.status_code, 200, ai_dis.text)
                self.assertEqual(ai_dis.json()["disease_name"], "急性心肌梗死")
                mock_disease.assert_awaited_once()

            with patch(
                "app.services.dict_local_synonyms.ai_suggest_from_pending",
                new=AsyncMock(return_value={"mode": "pending", "scanned_terms": 3, "suggestions": []}),
            ) as mock_pending:
                ai_pen = client.post("/api/dict/synonyms/ai-suggest", json={"mode": "pending", "limit": 20})
                self.assertEqual(ai_pen.status_code, 200, ai_pen.text)
                self.assertEqual(ai_pen.json()["mode"], "pending")
                mock_pending.assert_awaited_once()


if __name__ == "__main__":
    unittest.main()
