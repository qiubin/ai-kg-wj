"""判定求值收敛回归测试（前后端语义对齐）。

覆盖：
1. evaluate_judgment 的 direction+lab 数值化分支：
   - direction=HIGH/LOW 且带回 ref_upper(>0) → 数值判定
   - 缺参考区间 → 回落方向字符串比对（不得默认数值）
   - 数值化口径下缺实测值 → matched=None（待查）
2. simulate_rule（试算端点底层）：
   - k_of_n：hit ≥ min_hit 触发
   - all_groups：组间 AND、组内 OR
   - 缺回报/缺区间叶 matched=None，不参与命中且计入待查说明
3. 前端语义由 frontend vitest 覆盖，此处只测后端。
"""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from app.core.config import Settings
from app.db.database import Database, utc_now
from app.services.judgment import evaluate_judgment, validate_judgment
from app.services.rule_generation_service import RuleGenerationService


def _make_db(root: Path) -> Database:
    settings = Settings()
    settings.sqlite_path = Path(root) / "test.db"
    settings.upload_dir = Path(root) / "uploads"
    settings.parsed_dir = Path(root) / "parsed"
    settings.upload_dir.mkdir(parents=True, exist_ok=True)
    settings.parsed_dir.mkdir(parents=True, exist_ok=True)
    return Database(settings.sqlite_path)


def _insert_rule(
    service: RuleGenerationService,
    rule_id: str,
    leaves: list[dict],
    *,
    logic_mode: str = "k_of_n",
    min_hit: int = 2,
    disease_name: str = "急性心肌梗死",
) -> None:
    now = utc_now()
    cond = {
        "type": "and",
        "logic_mode": logic_mode,
        "tier": "confirm",
        "leaves": leaves,
        "min_hit": min_hit,
    }
    with service.db.connect() as conn:
        conn.execute(
            "INSERT INTO generated_rules(id, disease_code, disease_name, condition_json, "
            "min_hit, dedup_key, source_edge_ids, evidence_texts, status, content_hash, "
            "created_at, updated_at) VALUES (?, 'I21.0', ?, ?, ?, ?, '[]', '[]', 'active', ?, ?, ?)",
            (
                rule_id,
                disease_name,
                json.dumps(cond, ensure_ascii=False),
                min_hit,
                f"dk_{rule_id}",
                f"ch_{rule_id}",
                now,
                now,
            ),
        )


def _lab_leaf(code: str, name: str, direction: str = "HIGH", group_no: int = 1) -> dict:
    return {
        "item_kind": "lab",
        "lab_code": code,
        "lab_name": name,
        "edge_id": f"e_{code}",
        "standard_id": None,
        "group_no": group_no,
        "judgment": {"kind": "direction", "direction": direction},
    }


class CardiacJudgmentTest(unittest.TestCase):
    def test_ami_troponin_invalid_upper_limit_is_unknown(self):
        for rule in ({"kind": "percentile", "percentile": 99}, {"kind": "uln_multiplier", "multiplier": 5}):
            for upper in (None, True, "NaN", "inf", "男≤0.034，女≤0.016", 0, -1):
                result = evaluate_judgment(rule, {"value": 0.042, "ref_upper": upper})
                self.assertIsNone(result["matched"], (rule, upper))
        finding = {"value": 0.042, "ref_upper": 0.026}
        self.assertTrue(evaluate_judgment({"kind": "percentile", "percentile": 99}, finding)["matched"])
        self.assertFalse(evaluate_judgment({"kind": "uln_multiplier", "multiplier": 5}, finding)["matched"])
        for value in (None, 2.5, "inf", 0):
            rule = {"kind": "uln_multiplier", "multiplier": value}
            self.assertIsNotNone(validate_judgment(rule))
            self.assertIsNone(evaluate_judgment(rule, finding)["matched"])

    def test_hcm_wall_measurement_requires_finite_values_and_matching_units(self):
        rule = {"kind": "absolute", "operator": ">=", "value": 15, "unit": "mm"}
        for value, unit, expected in [(14, "mm", False), (15, "mm", True), (15, "cm", None),
                                      ("NaN", "mm", None), (True, "mm", None)]:
            self.assertIs(evaluate_judgment(rule, {"value": value, "unit": unit})["matched"], expected)
        for value in ("inf", "NaN", True):
            self.assertIsNotNone(validate_judgment({**rule, "value": value}, "exam"))


class EvaluateJudgmentDirectionNumericTest(unittest.TestCase):
    """direction+lab 数值化：有参考区间按数值，缺区间回落方向比对。"""

    def test_high_with_range_uses_value(self):
        j = {"kind": "direction", "direction": "HIGH"}
        f = {"available": True, "value": 6.5, "ref_upper": 5.0, "ref_lower": 1.0}
        r = evaluate_judgment(j, f)
        self.assertIs(r["matched"], True)
        # 边界：恰好等于上限不算升高
        self.assertIs(evaluate_judgment(j, {**f, "value": 5.0})["matched"], False)

    def test_low_with_range_uses_lower_bound(self):
        j = {"kind": "direction", "direction": "LOW"}
        f = {"available": True, "value": 0.8, "ref_upper": 5.0, "ref_lower": 1.2}
        self.assertIs(evaluate_judgment(j, f)["matched"], True)
        self.assertIs(evaluate_judgment(j, {**f, "value": 1.2})["matched"], False)

    def test_no_range_falls_back_to_dir_string(self):
        # 回归：缺参考上限不得默认数值（如 ref_upper=1），必须回落方向比对
        j = {"kind": "direction", "direction": "HIGH"}
        f = {"available": True, "value": 0.5, "dir": "HIGH"}
        r = evaluate_judgment(j, f)
        self.assertIs(r["matched"], True)
        self.assertIs(evaluate_judgment(j, {**f, "dir": "LOW"})["matched"], False)

    def test_zero_or_missing_upper_is_not_quantitative(self):
        j = {"kind": "direction", "direction": "HIGH"}
        f = {"available": True, "value": 100.0, "ref_upper": 0, "dir": ""}
        # ref_upper<=0 → 回落字符串比对；dir 缺失 → 不命中
        self.assertIs(evaluate_judgment(j, f)["matched"], False)

    def test_quantitative_without_value_is_pending(self):
        j = {"kind": "direction", "direction": "HIGH"}
        f = {"available": True, "ref_upper": 5.0, "ref_lower": 1.0}
        r = evaluate_judgment(j, f)
        self.assertIsNone(r["matched"])

    def test_pos_neg_still_string_compare(self):
        j = {"kind": "direction", "direction": "POS"}
        f = {"available": True, "dir": "POS", "value": 3, "ref_upper": 2}
        self.assertIs(evaluate_judgment(j, f)["matched"], True)

    def test_unavailable_is_pending(self):
        r = evaluate_judgment({"kind": "direction", "direction": "HIGH"}, None)
        self.assertIsNone(r["matched"])


class SimulateRuleTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.db = _make_db(Path(self._tmp.name))
        self.service = RuleGenerationService(self.db)

    def tearDown(self):
        self._tmp.cleanup()

    def test_k_of_n_triggered_at_min_hit(self):
        _insert_rule(
            self.service,
            "sim_1",
            [_lab_leaf("CTN", "肌钙蛋白"), _lab_leaf("MYO", "肌红蛋白"), _lab_leaf("CK", "肌酸激酶")],
            min_hit=2,
        )
        findings = [
            {"code": "CTN", "available": True, "value": 9.0, "ref_upper": 5.0, "ref_lower": 1.0, "dir": ""},
            {"code": "MYO", "available": True, "value": 110.0, "ref_upper": 100.0, "ref_lower": 20.0, "dir": ""},
            {"code": "CK", "available": True, "value": 50.0, "ref_upper": 200.0, "ref_lower": 20.0, "dir": ""},
        ]
        r = self.service.simulate_rule("sim_1", findings)
        self.assertTrue(r["triggered"])
        self.assertEqual(r["hit_leaves"], 2)
        self.assertEqual([x["matched"] for x in r["leaf_results"]], [True, True, False])

    def test_k_of_n_not_triggered_below_min_hit(self):
        _insert_rule(
            self.service,
            "sim_2",
            [_lab_leaf("CTN", "肌钙蛋白"), _lab_leaf("MYO", "肌红蛋白")],
            min_hit=2,
        )
        findings = [
            {"code": "CTN", "available": True, "value": 9.0, "ref_upper": 5.0, "ref_lower": 1.0, "dir": ""},
            {"code": "MYO", "available": True, "value": 50.0, "ref_upper": 100.0, "ref_lower": 20.0, "dir": ""},
        ]
        r = self.service.simulate_rule("sim_2", findings)
        self.assertFalse(r["triggered"])
        self.assertEqual(r["hit_leaves"], 1)

    def test_all_groups_and_between_or_within(self):
        # 组1：CTN 未命中、MYO 命中（组内 OR）；组2：ECG 命中 → 组间 AND 全满足
        _insert_rule(
            self.service,
            "sim_3",
            [
                _lab_leaf("CTN", "肌钙蛋白", group_no=1),
                _lab_leaf("MYO", "肌红蛋白", group_no=1),
                _lab_leaf("ECG", "心电图ST段", direction="POS", group_no=2),
            ],
            logic_mode="all_groups",
            min_hit=3,
        )
        findings = [
            {"code": "CTN", "available": True, "value": 3.0, "ref_upper": 5.0, "ref_lower": 1.0, "dir": ""},
            {"code": "MYO", "available": True, "value": 110.0, "ref_upper": 100.0, "ref_lower": 20.0, "dir": ""},
            {"code": "ECG", "available": True, "dir": "POS"},
        ]
        r = self.service.simulate_rule("sim_3", findings)
        self.assertTrue(r["triggered"])
        self.assertEqual(r["hit_leaves"], 2)
        self.assertEqual(r["group_hits"], 2)
        # 组2 不命中 → 不触发
        r2 = self.service.simulate_rule(
            "sim_3",
            [
                {"code": "MYO", "available": True, "value": 110.0, "ref_upper": 100.0, "ref_lower": 20.0, "dir": ""},
                {"code": "ECG", "available": True, "dir": "NEG"},
            ],
        )
        self.assertFalse(r2["triggered"])
        self.assertEqual(r2["group_hits"], 1)

    def test_missing_lab_is_pending_not_hit(self):
        # 回归：未出报告/缺参考上限 = matched=None 待查，绝不默认数值
        _insert_rule(
            self.service,
            "sim_4",
            [_lab_leaf("CTN", "肌钙蛋白"), _lab_leaf("MYO", "肌红蛋白")],
            min_hit=2,
        )
        findings = [
            {"code": "CTN", "available": True, "value": 9.0, "ref_upper": 5.0, "ref_lower": 1.0, "dir": ""},
            {"code": "MYO", "available": False, "dir": "", "value": None, "ref_upper": None, "ref_lower": None, "unit": ""},
        ]
        r = self.service.simulate_rule("sim_4", findings)
        self.assertFalse(r["triggered"])
        self.assertIsNone(r["leaf_results"][1]["matched"])
        self.assertIn("待查项", r["explanation"])
        self.assertIn("肌红蛋白", r["explanation"])

    def test_direction_high_without_range_falls_back_to_dir(self):
        _insert_rule(
            self.service,
            "sim_5",
            [_lab_leaf("CTN", "肌钙蛋白"), _lab_leaf("MYO", "肌红蛋白")],
            min_hit=2,
        )
        findings = [
            {"code": "CTN", "available": True, "value": 0.4, "dir": "HIGH", "ref_upper": None, "ref_lower": None},
            {"code": "MYO", "available": True, "value": 0.1, "dir": "HIGH", "ref_upper": None, "ref_lower": None},
        ]
        r = self.service.simulate_rule("sim_5", findings)
        self.assertTrue(r["triggered"])  # 缺区间回落方向比对：两叶 dir=HIGH 均命中

    def test_unknown_rule_returns_none(self):
        self.assertIsNone(self.service.simulate_rule("nope", []))


if __name__ == "__main__":
    unittest.main()
