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
        """已批规则 + 依据标准判定变化（方向→99百分位）→ 重新生成时置 stale。

        判定权威源是依据标准：标准变了，引用它的规则必须复审。
        """
        self._seed_two_edges()
        llm = _FakeLLM(['{"candidates":[{"leaf_indexes":[1,2],"min_hit":2,"reason":"组合"}]}'])
        service = RuleGenerationService(self.db, llm)
        await service.generate_all()
        rule = service.list_rules()["items"][0]
        self.assertTrue(service.approve_rule(rule["id"])["ok"])

        # 标准判定变化：r1 的判定从 HIGH 改为 percentile 99（并保持 active）
        now = utc_now()
        with self.db.connect() as conn:
            conn.execute(
                "UPDATE basis_standards SET judgment_json = ?, content_hash = ?, updated_at = ? "
                "WHERE edge_id = 'r1'",
                (json.dumps({"kind": "percentile", "percentile": 99}), "hash_changed", now),
            )

        llm2 = _FakeLLM(['{"candidates":[{"leaf_indexes":[1,2],"min_hit":2,"reason":"组合"}]}'])
        stats = await RuleGenerationService(self.db, llm2).generate_all()
        self.assertEqual(stats["staled"], 1)
        item = RuleGenerationService(self.db, None).list_rules()["items"][0]
        self.assertEqual(item["status"], "stale")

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


if __name__ == "__main__":
    unittest.main()
