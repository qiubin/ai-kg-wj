"""Rule draft generation tests (combination rules from basis edges).

覆盖：
1. 幂等：同一批依据边重复生成不产生重复草稿
2. 依据边语义变化 → 已批规则置 stale 复审
3. 硬闸：LLM 幻觉的 lab_code / 越界序号 / 超上限叶子数被拦截
4. 只取 role=DIAGNOSTIC 且 direction 明确的已审依据边
5. ULN 倍数概念只从引句白名单识别（2/3 倍），其他倍数不识别
"""
from __future__ import annotations

import json
import asyncio
import tempfile
import unittest
from pathlib import Path

from app.core.config import Settings
from app.db.database import Database, utc_now
from app.services.knowledge_center_service import KnowledgeCenterService
from app.services.basis_standard_service import BasisStandardService
from app.services.rule_generation_service import RuleGenerationService


class _FakeLLM:
    """Deterministic stand-in for LLMClient._chat: returns preset candidates."""

    def __init__(self, responses: list[str]):
        self.responses = list(responses)
        self.calls: list[str] = []

    async def _chat(self, user: str, **_kwargs):
        self.calls.append(user)
        if self.responses:
            self._last = self.responses.pop(0)
        return getattr(self, "_last", '{"candidates":[]}')

    @staticmethod
    def _extract_json(text: str) -> str:
        return text

    async def chat_json(self, user: str, **_kwargs):
        # 回归：规则起草改走 LLMClient 公开方法 chat_json，替身同步对齐
        text = await self._chat(user)
        return json.loads(self._extract_json(text))


def _make_settings(root: Path) -> Settings:
    settings = Settings()
    settings.sqlite_path = Path(root) / "test.db"
    settings.upload_dir = Path(root) / "uploads"
    settings.parsed_dir = Path(root) / "parsed"
    settings.upload_dir.mkdir(parents=True, exist_ok=True)
    settings.parsed_dir.mkdir(parents=True, exist_ok=True)
    return settings


def _seed_basis_edge(
    db: Database,
    *,
    rel_id: str,
    disease_code: str = "I21.0",
    disease_name: str = "急性心肌梗死",
    lab_code: str = "CTN",
    lab_name: str = "肌钙蛋白",
    direction: str = "HIGH",
    role: str = "DIAGNOSTIC",
    strength: float = 0.9,
    evidence: str = "肌钙蛋白显著升高提示心肌损伤",
    status: str = "active",
    standard_status: str = "active",
) -> None:
    """造依据边 + 对应依据标准（规则生成只吃「标准已 active」的边）。

    standard_status=None 表示不造标准（用来验证缺标准的边被过滤）。
    """
    now = utc_now()
    with db.connect() as conn:
        conn.execute(
            "INSERT OR IGNORE INTO kg_nodes(id, doc_id, label, name, code, properties_json, status, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (f"node_{disease_code}", "doc1", "Disease", disease_name, disease_code, "{}", "active", now, now),
        )
        conn.execute(
            "INSERT OR IGNORE INTO kg_nodes(id, doc_id, label, name, code, properties_json, status, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (f"node_{rel_id}_end", "doc1", "LabBasis", lab_name, lab_code, "{}", "active", now, now),
        )
        conn.execute(
            "INSERT INTO kg_relationships(id, doc_id, start_node_id, start_node_name, end_node_id, end_node_name, "
            "relation_type, relation_name, properties_json, status, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                rel_id,
                "doc1",
                f"node_{disease_code}",
                disease_name,
                f"node_{rel_id}_end",
                lab_name,
                "DISEASE_HAS_LAB_BASIS",
                "疾病有检验依据",
                json.dumps({"direction": direction, "role": role, "strength": strength,
                            "evidence_text": evidence, "source_name": "测试指南"}, ensure_ascii=False),
                status,
                now,
                now,
            ),
        )
        if standard_status is None:
            return
        from app.services.judgment import judge_from_quote

        judgment = judge_from_quote(evidence, direction)
        conn.execute(
            "INSERT OR REPLACE INTO basis_standards(id, edge_id, doc_id, disease_code, disease_name, "
            "item_kind, item_code, item_name, judgment_json, evidence_text, source_name, "
            "status, content_hash, created_at, updated_at) "
            "VALUES (?, ?, 'doc1', ?, ?, 'lab', ?, ?, ?, ?, '测试指南', ?, ?, ?, ?)",
            (f"bstd_{rel_id}", rel_id, disease_code, disease_name, lab_code, lab_name,
             json.dumps(judgment, ensure_ascii=False), evidence, standard_status,
             f"hash_{rel_id}", now, now),
        )


def _seed_symptom_relation_template(db: Database) -> None:
    """症状作为证据来源，需要 Disease 图谱模板声明 HAS_SYMPTOM（可用性跟着模板走）。"""
    with db.connect() as conn:
        conn.execute(
            "INSERT OR IGNORE INTO kg_relation_templates("
            "id, template_id, source_class_code, target_class_code, relation_code, "
            "relation_name, payload_json, created_at) "
            "VALUES ('rt_test_has_symptom', 'tpl_v3_symptom', 'Disease', 'Symptom', "
            "'HAS_SYMPTOM', '症状', '{}', ?)",
            (utc_now(),),
        )


class RuleGenerationServiceTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.db = Database(_make_settings(Path(self._tmp.name)).sqlite_path)
        # kg_* 表由 KnowledgeCenterService 构造时创建；这里只需要它建 schema
        KnowledgeCenterService(self.db, _make_settings(Path(self._tmp.name)))
        BasisStandardService(self.db)  # 建 basis_standards 表（规则依赖它）

    def tearDown(self):
        self._tmp.cleanup()
    def _seed_two_edges(self):
        _seed_basis_edge(self.db, rel_id="r1", lab_code="CTN", lab_name="肌钙蛋白")
        _seed_basis_edge(self.db, rel_id="r2", lab_code="MYO", lab_name="肌红蛋白", evidence="肌红蛋白超过3倍正常上限")

    async def test_idempotent_regeneration(self):
        """同一批边重复生成：dedup_key 命中且内容不变 → 跳过，不产生重复。"""
        self._seed_two_edges()
        llm = _FakeLLM(['{"candidates":[{"leaf_indexes":[1,2],"min_hit":2,"reason":"标志物组合"}]}'])
        service = RuleGenerationService(self.db, llm)
        first = await service.generate_all()
        self.assertEqual(first["created"], 1)
        second = await service.generate_all()
        self.assertEqual(second["created"], 0)
        self.assertEqual(second["skipped"], 1)
        listing = service.list_rules()
        self.assertEqual(listing["total"], 1)

    async def test_standard_change_stales_approved_rule(self):
        """已批规则 + 依据标准判定变化（方向→99百分位）→ 规则退回待审。

        判定权威源是依据标准：标准的口径一变（重起草 / 人工改口径），引用它的规则必须复审。
        人工批过的规则，模型重跑出别的内容也不覆盖——结论归人。
        """
        self._seed_two_edges()
        llm = _FakeLLM(['{"candidates":[{"leaf_indexes":[1,2],"min_hit":2,"reason":"组合"}]}'])
        service = RuleGenerationService(self.db, llm)
        await service.generate_all()
        rule = service.list_rules()["items"][0]
        approved = service.approve_rule(rule["id"])
        self.assertTrue(approved["ok"])
        self.assertEqual(service.list_rules()["items"][0]["human_locked"], 1)

        # 依据边原文出现「99百分位」→ 标准重起草出口径变化 → 关联规则置 stale，叶子同步为新口径
        with self.db.connect() as conn:
            conn.execute(
                "UPDATE kg_relationships SET properties_json = ? WHERE id = 'r1'",
                (json.dumps({
                    "direction": "HIGH", "role": "DIAGNOSTIC", "strength": 0.9,
                    "evidence_text": "肌钙蛋白高于正常参考值上限的99百分位", "source_name": "测试指南",
                }, ensure_ascii=False),),
            )
        std_stats = BasisStandardService(self.db).generate_from_edges()
        self.assertEqual(std_stats["staled"], 1)
        item = RuleGenerationService(self.db, None).list_rules()["items"][0]
        self.assertEqual(item["status"], "stale")
        ctn_leaf = next(leaf for leaf in item["condition"]["leaves"] if leaf["lab_code"] == "CTN")
        self.assertEqual(ctn_leaf["judgment"]["kind"], "percentile")

        # 人工批过的规则：模型重跑出不同的门槛和分级也不覆盖
        llm2 = _FakeLLM(['{"candidates":[{"leaf_indexes":[1,2],"min_hit":2,"tier":"early","reason":"换个说法"}]}'])
        stats = await RuleGenerationService(self.db, llm2).generate_all()
        self.assertEqual(stats["skipped"], 1)
        self.assertEqual(stats["staled"], 0)

    async def test_hallucinated_leaf_rejected(self):
        """硬闸：叶子序号越界（幻觉出不存在的边）→ 候选被丢弃，不落库。"""
        self._seed_two_edges()
        llm = _FakeLLM(['{"candidates":[{"leaf_indexes":[1,9],"min_hit":2,"reason":"幻觉"}]}'])
        service = RuleGenerationService(self.db, llm)
        stats = await service.generate_all()
        self.assertEqual(stats["created"], 0)
        # 单叶/超上限同样被拦
        llm2 = _FakeLLM(['{"candidates":[{"leaf_indexes":[1],"min_hit":1}]}'])
        service2 = RuleGenerationService(self.db, llm2)
        stats2 = await service2.generate_all()
        self.assertEqual(stats2["created"], 0)

    async def test_only_diagnostic_direction_edges_qualify(self):
        """非 DIAGNOSTIC 角色 / 无方向 / 非 active 的边不参与组合。"""
        _seed_basis_edge(self.db, rel_id="r1", lab_code="CTN")
        _seed_basis_edge(self.db, rel_id="r2", lab_code="MYO", role="MONITOR")
        _seed_basis_edge(self.db, rel_id="r3", lab_code="K", direction="")
        _seed_basis_edge(self.db, rel_id="r4", lab_code="NA", status="pending")
        service = RuleGenerationService(self.db, _FakeLLM([]))
        edges = service._load_basis_edges()
        self.assertEqual([e["edge_id"] for e in edges], ["r1"])

    async def test_leaves_carry_standard_judgment(self):
        """叶子判定来自依据标准：引句"超过5倍"→ uln_multiplier 5；无倍数→ direction。"""
        # r2 引句"超过5倍" → 标准判 uln_multiplier 5
        _seed_basis_edge(self.db, rel_id="r1", lab_code="CTN", lab_name="肌钙蛋白")
        _seed_basis_edge(self.db, rel_id="r2", lab_code="MYO", lab_name="肌红蛋白",
                         evidence="肌红蛋白超过5倍正常上限")
        service = RuleGenerationService(self.db, _FakeLLM(['{"candidates":[{"leaf_indexes":[1,2],"min_hit":2,"reason":"组合"}]}']))
        await service.generate_all()
        item = service.list_rules()["items"][0]
        judgments = {leaf["lab_code"]: leaf["judgment"] for leaf in item["condition"]["leaves"]}
        self.assertEqual(judgments["MYO"]["kind"], "uln_multiplier")
        self.assertEqual(judgments["MYO"]["multiplier"], 5)
        self.assertEqual(judgments["CTN"], {"kind": "direction", "direction": "HIGH"})
        # 叶子带标准血缘
        self.assertTrue(all(leaf.get("standard_id") for leaf in item["condition"]["leaves"]))

        # 范围外倍数（11倍）不识别 → 标准回落方向型
        _seed_basis_edge(self.db, rel_id="r5", lab_code="K", lab_name="血钾",
                         evidence="血钾超过11倍正常上限")
        from app.services.judgment import judge_from_quote
        self.assertEqual(judge_from_quote("血钾超过11倍正常上限", "HIGH"),
                         {"kind": "direction", "direction": "HIGH"})

    async def test_approve_trim_leaf_and_threshold(self):
        """审批：删减叶子受最少 2 叶约束；min_hit 被夹在 [2, 叶子数]。"""
        self._seed_two_edges()
        llm = _FakeLLM(['{"candidates":[{"leaf_indexes":[1,2],"min_hit":2,"reason":"组合"}]}'])
        service = RuleGenerationService(self.db, llm)
        await service.generate_all()
        rule_id = service.list_rules()["items"][0]["id"]
        # 两叶规则删一片 → 拒绝
        result = service.approve_rule(rule_id, drop_leaf_index=0)
        self.assertFalse(result["ok"])
        # 直接通过 → active
        self.assertTrue(service.approve_rule(rule_id)["ok"])
        item = service.list_rules()["items"][0]
        self.assertEqual(item["status"], "active")


class RuleGroupingAndGateTest(unittest.IsolatedAsyncioTestCase):
    """同族替代指标归组、同步前自动确认的质量闸、审核血缘。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.db = Database(_make_settings(Path(self._tmp.name)).sqlite_path)
        KnowledgeCenterService(self.db, _make_settings(Path(self._tmp.name)))
        BasisStandardService(self.db)

    def tearDown(self):
        self._tmp.cleanup()

    def _rule(self, service):
        return service.list_rules()["items"][0]

    def _row(self, row_id):
        with self.db.connect() as conn:
            return dict(conn.execute("SELECT * FROM generated_rules WHERE id = ?", (row_id,)).fetchone())

    def _auto_confirm(self):
        with self.db.connect() as conn:
            return RuleGenerationService.auto_confirm(conn, None, utc_now())

    async def test_inferred_groups_are_scoped_review_only_and_require_ecg(self):
        for key, name, direction in (("A", "肌钙蛋白", "HIGH"), ("B", "肌酸激酶同工酶", "HIGH"),
                                     ("C", "ST段抬高", "POS")):
            _seed_basis_edge(self.db, rel_id=key, lab_code=key, lab_name=name, direction=direction,
                             evidence=name + ("升高" if direction == "HIGH" else "阳性"))
        with self.db.connect() as conn:
            conn.execute("UPDATE basis_standards SET population_scope='adult'")
        candidate = dict(basis="inferred", leaf_indexes=[1, 2, 3], groups=[1, 1, 2],
                         tier="confirm", reason="标志物任一异常且心电图异常", combination_quote="", min_hit=2)
        llm = _FakeLLM([json.dumps({"candidates": [candidate]})])
        service = RuleGenerationService(self.db, llm)
        self.assertEqual((await service.generate_all())["created"], 1)
        item = self._rule(service)
        self.assertEqual(item["condition"]["tier"], "early")
        self.assertIn("rule_inferred_review", item["quality_flags"])
        self.assertEqual(self._auto_confirm()["confirmed"], 0)
        self.assertFalse(service.approve_rule(item["id"], drop_leaf_index=2)["ok"])
        findings = [dict(code=k, dir="HIGH") for k in "AB"]
        ecg = dict(code="C", dir="POS")
        def run(inputs, scope="adult"):
            return service.simulate_rule(item["id"], inputs, scope)["triggered"]
        self.assertFalse(run(findings))
        self.assertFalse(run(findings + [dict(code="C", dir="NEG")]))
        self.assertFalse(run(findings + [ecg], "child"))
        self.assertFalse(run(findings + [ecg], ""))
        self.assertTrue(run(findings[:1] + [ecg]))
        self.assertTrue(service.approve_rule(item["id"])["ok"])
        self.assertNotIn("rule_inferred_review", self._rule(service)["quality_flags"])

    async def test_alternative_indicators_are_grouped_as_or(self):
        """肌钙蛋白 / I / T 是互替指标：归到同一组（组内 OR），规则不再要求三项同时升高。"""
        _seed_basis_edge(self.db, rel_id="ctn", lab_code="CTN", lab_name="肌钙蛋白", evidence="肌钙蛋白升高")
        _seed_basis_edge(self.db, rel_id="ctni", lab_code="CTNI", lab_name="肌钙蛋白I", evidence="肌钙蛋白I升高")
        _seed_basis_edge(self.db, rel_id="ctnt", lab_code="CTNT", lab_name="肌钙蛋白T", evidence="肌钙蛋白T升高")
        _seed_basis_edge(self.db, rel_id="st", lab_code="ST", lab_name="ST段抬高", direction="POS",
                         evidence="相邻导联新出现ST段抬高")
        llm = _FakeLLM([json.dumps({"candidates": [{
            "leaf_indexes": [1, 2, 3, 4], "min_hit": 4, "tier": "confirm",
            "reason": "肌钙蛋白及其I/T亚型任一升高，合并ST段抬高",
        }]})])
        stats = await RuleGenerationService(self.db, llm).generate_all()
        self.assertEqual(stats["created"], 1)
        rule = self._rule(RuleGenerationService(self.db, None))
        self.assertEqual(rule["condition"]["logic_mode"], "all_groups")
        self.assertEqual(rule["min_hit"], 2)
        self.assertEqual(
            {leaf["lab_code"]: leaf["group_no"] for leaf in rule["condition"]["leaves"]},
            {"CTN": 1, "CTNI": 1, "CTNT": 1, "ST": 2},
        )
        # 「任一」已经落成分组，不再算意图不一致
        self.assertEqual(rule["quality_flags"], ["rule_complex_logic_review"])
        self.assertIn(" 或 ", rule["condition_text"])

    async def test_single_indicator_alternatives_is_not_a_combination(self):
        """只有肌钙蛋白I 和 T 两项互替指标：这是单项判断，不生成组合规则。"""
        _seed_basis_edge(self.db, rel_id="ctni", lab_code="CTNI", lab_name="肌钙蛋白I", evidence="肌钙蛋白I升高")
        _seed_basis_edge(self.db, rel_id="ctnt", lab_code="CTNT", lab_name="肌钙蛋白T", evidence="肌钙蛋白T升高")
        llm = _FakeLLM(['{"candidates":[{"leaf_indexes":[1,2],"min_hit":2,"reason":"任一阳性即可"}]}'])
        stats = await RuleGenerationService(self.db, llm).generate_all()
        self.assertEqual(stats["created"], 0)
        self.assertEqual(RuleGenerationService(self.db, None).list_rules()["total"], 0)

    async def test_or_intent_mismatch_blocks_auto_confirm_until_human_approves(self):
        _seed_basis_edge(self.db, rel_id="r1", lab_code="CTN", lab_name="肌钙蛋白")
        _seed_basis_edge(self.db, rel_id="r2", lab_code="ST", lab_name="ST段抬高", direction="POS",
                         evidence="相邻导联新出现ST段抬高")
        llm = _FakeLLM(['{"candidates":[{"leaf_indexes":[1,2],"min_hit":2,'
                        '"reason":"肌钙蛋白升高或ST段抬高任一即可确诊"}]}'])
        service = RuleGenerationService(self.db, llm)
        await service.generate_all()
        rule = self._rule(service)
        self.assertEqual(rule["quality_flags"], ["or_intent_mismatch"])
        self.assertEqual(rule["blocking_reasons"], ["说明写的是任一满足，规则却是全部满足"])
        self.assertEqual(self._auto_confirm(), {"confirmed": 0, "blocked": 1, "revoked": 0})
        row = self._row(rule["id"])
        self.assertEqual((row["status"], row["reviewed_by"]), ("pending", ""))

        # 人工通过：记血缘并加锁，自动确认之后不再碰它
        self.assertTrue(service.approve_rule(rule["id"])["ok"])
        row = self._row(rule["id"])
        self.assertEqual((row["status"], row["human_locked"], row["reviewed_by"]), ("active", 1, "human"))
        self.assertTrue(row["reviewed_at"])
        self.assertEqual(self._rule(service)["blocking_reasons"], [])
        self.assertEqual(self._auto_confirm(), {"confirmed": 0, "blocked": 0, "revoked": 0})

    async def test_separate_claims_cannot_be_auto_confirmed_even_with_model_reason(self):
        _seed_basis_edge(self.db, rel_id="r1", lab_code="CTN", lab_name="肌钙蛋白")
        _seed_basis_edge(self.db, rel_id="r2", lab_code="MYO", lab_name="肌红蛋白", evidence="肌红蛋白超过3倍正常上限")
        llm = _FakeLLM(['{"candidates":[{"leaf_indexes":[1,2],"min_hit":2,"reason":"必须同时满足两项"}]}'])
        service = RuleGenerationService(self.db, llm)
        await service.generate_all()
        item = self._rule(service)
        self.assertIn("rule_combination_unverified", item["quality_flags"])
        self.assertEqual(self._auto_confirm()["blocked"], 1)
        self.assertTrue(service.approve_rule(item["id"])["ok"])
        self.assertEqual(self._auto_confirm()["revoked"], 0)

    async def test_live_standard_provenance_can_revoke_auto_confirmation(self):
        quote = "测试判据必须同时符合甲项升高和乙项升高。"
        for name in ("甲项", "乙项"):
            _seed_basis_edge(self.db, rel_id=name, lab_name=name, lab_code=name, evidence=quote)
        service = RuleGenerationService(self.db, _FakeLLM(['{"candidates":[{"leaf_indexes":[1,2],"min_hit":2}]}']))
        await service.generate_all()
        self.assertEqual(self._auto_confirm()["confirmed"], 1)
        with self.db.connect() as conn:
            conn.execute("UPDATE basis_standards SET doc_id='doc2' WHERE edge_id='乙项'")
        self.assertEqual(self._auto_confirm()["revoked"], 1)
        self.assertIn("rule_mixed_documents", self._rule(service)["quality_flags"])

    async def test_role_is_checked_in_the_cited_document(self):
        for name in ("甲项", "乙项"):
            _seed_basis_edge(self.db, rel_id=name, lab_code=name, lab_name=name, evidence=name + "升高")
        with self.db.connect() as conn:
            conn.execute("INSERT INTO kg_rel_sources(rel_id,doc_id,properties_json,updated_at) "
                         "SELECT id,'child',properties_json,updated_at FROM kg_relationships")
            conn.execute("UPDATE kg_relationships SET properties_json=json_set(properties_json,'$.role','SUPPORT')")
            conn.execute("UPDATE basis_standards SET doc_id='child'")
        service = RuleGenerationService(self.db, _FakeLLM(['{"candidates":[{"leaf_indexes":[1,2],"min_hit":2}]}']))
        self.assertEqual((await service.generate_all())["created"], 1)
        self.assertNotIn("upstream_edge_not_diagnostic", self._rule(service)["quality_flags"])
        with self.db.connect() as conn:
            conn.execute("UPDATE kg_rel_sources SET properties_json=json_set(properties_json,'$.role','MONITOR')")
        self.assertIn("upstream_edge_not_diagnostic", self._rule(service)["quality_flags"])

    async def test_gate_checks_upstream_edges_and_records_auto_lineage(self):
        # 合成对照需要明确的共同引句，才能单独测试上游状态变化。
        quote = "测试判据必须同时满足肌钙蛋白升高和肌红蛋白升高。"
        _seed_basis_edge(self.db, rel_id="r1", lab_code="CTN", lab_name="肌钙蛋白", evidence=quote)
        _seed_basis_edge(self.db, rel_id="r2", lab_code="MYO", lab_name="肌红蛋白", evidence=quote)
        llm = _FakeLLM(['{"candidates":[{"leaf_indexes":[1,2],"min_hit":2,"reason":"两种心肌标志物同时升高"}]}'])
        service = RuleGenerationService(self.db, llm)
        await service.generate_all()
        rule = self._rule(service)
        with self.db.connect() as conn:
            props = json.loads(
                conn.execute("SELECT properties_json FROM kg_relationships WHERE id='r1'").fetchone()[0]
            )
            conn.execute("UPDATE kg_relationships SET properties_json = ? WHERE id = 'r1'",
                         (json.dumps({**props, "role": "SUPPORT"}, ensure_ascii=False),))
        # 上游依据边不再是诊断依据：不自动通过，留在待审并说明原因
        self.assertEqual(self._auto_confirm(), {"confirmed": 0, "blocked": 1, "revoked": 0})
        item = self._rule(service)
        self.assertEqual(item["blocking_reasons"], ["依据边不是诊断依据"])
        self.assertEqual(item["status"], "pending")
        with self.db.connect() as conn:
            conn.execute("UPDATE kg_relationships SET properties_json = ? WHERE id = 'r1'",
                         (json.dumps(props, ensure_ascii=False),))
        self.assertEqual(self._auto_confirm(), {"confirmed": 1, "blocked": 0, "revoked": 0})
        row = self._row(rule["id"])
        self.assertEqual((row["status"], row["reviewed_by"]), ("active", "auto"))
        self.assertTrue(row["reviewed_at"])

    async def test_standard_change_refreshes_rule_evidence_and_baseline(self):
        """标准口径变了：规则退回待审，引句和试算基线跟着新口径重算。"""
        _seed_basis_edge(self.db, rel_id="r1", lab_code="CTN", lab_name="肌钙蛋白")
        _seed_basis_edge(self.db, rel_id="r2", lab_code="MYO", lab_name="肌红蛋白", evidence="肌红蛋白超过3倍正常上限")
        llm = _FakeLLM(['{"candidates":[{"leaf_indexes":[1,2],"min_hit":2,"reason":"组合"}]}'])
        service = RuleGenerationService(self.db, llm)
        await service.generate_all()
        self.assertTrue(service.approve_rule(self._rule(service)["id"])["ok"])
        with self.db.connect() as conn:
            props = json.loads(
                conn.execute("SELECT properties_json FROM kg_relationships WHERE id='r1'").fetchone()[0]
            )
            conn.execute("UPDATE kg_relationships SET properties_json = ? WHERE id = 'r1'",
                         (json.dumps({**props, "evidence_text": "肌钙蛋白高于正常参考值上限的99百分位"},
                                     ensure_ascii=False),))
        BasisStandardService(self.db).generate_from_edges()
        item = self._rule(service)
        self.assertEqual(item["status"], "stale")
        leaf = next(l for l in item["condition"]["leaves"] if l["lab_code"] == "CTN")
        self.assertEqual(leaf["judgment"], {"kind": "percentile", "percentile": 99})
        self.assertIn("99百分位", item["evidence_texts"][0])
        baseline = next(f for f in item["test_case"]["findings"] if f["code"] == "CTN")
        self.assertEqual((baseline["value"], baseline["ref_upper"]), (0.13, 0.04))


    async def test_system_confirmed_rule_is_revoked_when_gate_fails_later(self):
        """系统自动通过的规则，上游依据边后来不再是诊断依据：自动退回待审；人工批过的不会被撤回。"""
        # 合成对照需要明确的共同引句，才能单独测试上游状态变化。
        quote = "测试判据必须同时满足肌钙蛋白升高和肌红蛋白升高。"
        _seed_basis_edge(self.db, rel_id="r1", lab_code="CTN", lab_name="肌钙蛋白", evidence=quote)
        _seed_basis_edge(self.db, rel_id="r2", lab_code="MYO", lab_name="肌红蛋白", evidence=quote)
        service = RuleGenerationService(
            self.db, _FakeLLM(['{"candidates":[{"leaf_indexes":[1,2],"min_hit":2,"reason":"组合"}]}']),
        )
        await service.generate_all()
        rule = self._rule(service)
        self.assertEqual(self._auto_confirm(), {"confirmed": 1, "blocked": 0, "revoked": 0})
        self.assertEqual(self._row(rule["id"])["reviewed_by"], "auto")
        with self.db.connect() as conn:
            props = json.loads(
                conn.execute("SELECT properties_json FROM kg_relationships WHERE id='r1'").fetchone()[0]
            )
            conn.execute("UPDATE kg_relationships SET properties_json = ? WHERE id = 'r1'",
                         (json.dumps({**props, "role": "SUPPORT"}, ensure_ascii=False),))
        self.assertEqual(self._auto_confirm(), {"confirmed": 0, "blocked": 0, "revoked": 1})
        row = self._row(rule["id"])
        self.assertEqual((row["status"], row["reviewed_by"]), ("stale", ""))
        self.assertEqual(self._rule(service)["blocking_reasons"], ["依据边不是诊断依据"])
        # 人工通过后加锁：之后的自动确认不再撤回
        self.assertTrue(service.approve_rule(rule["id"])["ok"])
        self.assertEqual(self._auto_confirm(), {"confirmed": 0, "blocked": 0, "revoked": 0})
        self.assertEqual(self._row(rule["id"])["status"], "active")

if __name__ == "__main__":
    unittest.main()
