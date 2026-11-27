"""判定口径识别的归属纪律（回归：真实指南里出现过的误判）。

阈值只认含指标名的那一个分句：整句里首个数字说的是别的事（心梗定义句里的
「99 百分位」、统计句的 P 值、纳入标准的年龄）时不取，回落方向型。
"""
from __future__ import annotations

import unittest

from app.services.judgment import (
    FLAG_ATTRIBUTION_UNCERTAIN,
    FLAG_JUDGMENT_KIND_MISMATCH,
    FLAG_QUOTE_IS_FRAGMENT,
    FLAG_QUOTE_IS_TITLE,
    judge_from_quote,
    standard_quality_flags,
    validate_judgment,
)

AMI_DEFINITION = (
    "根据第四版'全球心肌梗死定义'标准，心肌梗死是指急性心肌损伤［血清肌钙蛋白增高和（或）回落，"
    "且至少 1 次高于正常参考值上限的 99 百分位］，同时有急性心肌缺血的证据，包括：①心肌缺血症状；"
    "②新发的缺血性心电图改变；③新出现病理性 Q 波；④影像学证据。"
)


class ScopedThresholdTest(unittest.TestCase):
    def judge(self, quote, name, kind="lab", direction=None, aliases=()):
        return judge_from_quote(
            quote, direction or ("POS" if kind == "exam" else "HIGH"),
            item_name=name, item_kind=kind, aliases=aliases,
        )

    def test_definition_sentence_threshold_stays_with_troponin(self):
        # 同一句话里的 99 百分位说的是肌钙蛋白
        self.assertEqual(
            self.judge(AMI_DEFINITION, "肌钙蛋白"),
            {"kind": "percentile", "percentile": 99},
        )
        # 检查项「病理性 Q 波」只是并列证据之一，不能拿肌钙蛋白的百分位当自己的口径
        self.assertEqual(self.judge(AMI_DEFINITION, "病理性Q波", "exam"), {"kind": "direction", "direction": "POS"})

    def test_exam_item_never_gets_percentile_or_multiplier(self):
        quote = "肌钙蛋白高于参考上限第99百分位，ST段抬高"
        self.assertEqual(self.judge(quote, "ST段抬高", "exam"), {"kind": "direction", "direction": "POS"})
        self.assertEqual(self.judge("ST段抬高超过3倍正常上限", "ST段抬高", "exam"), {"kind": "direction", "direction": "POS"})

    def test_multiplier_phrasing_variants(self):
        self.assertEqual(
            self.judge("CK-MB和总CK 作为诊断依据时，其诊断标准值至少应是正常上限值的2 倍。", "CK-MB"),
            {"kind": "uln_multiplier", "multiplier": 2},
        )
        self.assertEqual(
            self.judge("丙氨酸氨基转移酶升高达正常上限 3 倍以上", "ALT", aliases=["丙氨酸氨基转移酶"]),
            {"kind": "uln_multiplier", "multiplier": 3},
        )

    def test_percentile_and_multiplier_need_the_item_named_in_the_quote(self):
        # 指标名不在引句里：百分位 / 倍数是该项化验相对参考上限的程度，不能从别处借
        self.assertEqual(self.judge("BNP 超过3倍正常上限提示心衰", "肌钙蛋白"), {"kind": "direction", "direction": "HIGH"})
        # 有别名就能对上
        self.assertEqual(
            self.judge("CK-MB和总CK 作为诊断依据时，其诊断标准值至少应是正常上限值的2 倍。", "肌酸激酶同工酶", aliases=["CK-MB"]),
            {"kind": "uln_multiplier", "multiplier": 2},
        )

    def test_absolute_threshold_from_named_clause(self):
        self.assertEqual(
            self.judge("相邻两个导联ST段压低≥1 mm", "ST段压低", "exam"),
            {"kind": "absolute", "operator": ">=", "value": 1.0, "unit": "mm"},
        )
        # 指标名不在引句里、整句只有一个阈值：可以采信
        self.assertEqual(self.judge("收缩压>180mmHg 时启动降压", "肌钙蛋白"), {"kind": "absolute", "operator": ">", "value": 180.0, "unit": "mmHg"})
        # 指标名不在引句里、整句有多个不同阈值：不知道是哪个的，不取
        self.assertEqual(
            self.judge("收缩压>180mmHg 或 舒张压<60mmHg 时启动降压", "肌钙蛋白"),
            {"kind": "direction", "direction": "HIGH"},
        )

    def test_statistics_and_inclusion_criteria_are_not_thresholds(self):
        self.assertEqual(self.judge("两组差异有统计学意义(P<0.05)。", "肌钙蛋白"), {"kind": "direction", "direction": "HIGH"})
        self.assertEqual(self.judge("差异显著 P < 0.01", "肌钙蛋白"), {"kind": "direction", "direction": "HIGH"})
        self.assertEqual(self.judge("年龄≥18岁且肌钙蛋白升高", "肌钙蛋白"), {"kind": "direction", "direction": "HIGH"})
        self.assertEqual(self.judge("年龄≥65周岁的患者肌钙蛋白升高", "肌钙蛋白"), {"kind": "direction", "direction": "HIGH"})

    def test_continuation_clause_of_the_same_item(self):
        self.assertEqual(self.judge("肌钙蛋白升高，且超过参考上限2倍", "肌钙蛋白"), {"kind": "uln_multiplier", "multiplier": 2})
        # 延续分句说的是另一项指标：不属于本指标
        self.assertEqual(self.judge("肌钙蛋白升高，且肌酐超过2倍上限", "肌钙蛋白"), {"kind": "direction", "direction": "HIGH"})

    def test_subtype_mention_is_not_the_generic_item(self):
        self.assertEqual(self.judge("肌钙蛋白I 超过3倍正常上限", "肌钙蛋白"), {"kind": "direction", "direction": "HIGH"})
        self.assertEqual(self.judge("肌钙蛋白I 超过3倍正常上限", "肌钙蛋白I"), {"kind": "uln_multiplier", "multiplier": 3})

    def test_legacy_call_without_item_name_keeps_whole_quote(self):
        self.assertEqual(judge_from_quote("肌钙蛋白高于参考值上限的99百分位", "HIGH"), {"kind": "percentile", "percentile": 99})
        self.assertEqual(judge_from_quote("血钾超过11倍正常上限", "HIGH"), {"kind": "direction", "direction": "HIGH"})

    def test_validate_rejects_lab_only_kinds_for_exam(self):
        self.assertEqual(validate_judgment({"kind": "percentile", "percentile": 99}, "exam"), "检查所见只支持方向型或绝对值型判定")
        self.assertEqual(validate_judgment({"kind": "uln_multiplier", "multiplier": 3}, "exam"), "检查所见只支持方向型或绝对值型判定")
        self.assertIsNone(validate_judgment({"kind": "percentile", "percentile": 99}, "lab"))
        self.assertIsNone(validate_judgment({"kind": "absolute", "operator": ">=", "value": 1.0, "unit": "mm"}, "exam"))


KNOWN_DISEASES = {"稳定性心绞痛", "不稳定性心绞痛", "糖尿病", "心力衰竭", "束支传导阻滞", "蛋白尿", "高血压", "心肌梗死"}


class StandardQualityFlagsTest(unittest.TestCase):
    def flags(self, quote, name, kind="lab", direction="HIGH", disease="急性心肌梗死", own=(), known=KNOWN_DISEASES):
        return standard_quality_flags(
            quote, name, {"kind": "direction", "direction": direction}, kind,
            disease_name=disease, own_diseases=own, known_diseases=known,
        )

    def test_title_line_is_flagged(self):
        self.assertEqual(self.flags("急性ST段抬高型心肌梗死诊断和治疗指南（2019）", "ST段抬高", "exam", "POS"), [FLAG_QUOTE_IS_TITLE])

    def test_fragment_is_flagged_but_short_sentence_is_not(self):
        self.assertEqual(self.flags("病理性 Q 波的形成", "病理性Q波", "exam", "POS"), [FLAG_QUOTE_IS_FRAGMENT])
        self.assertEqual(self.flags("肌钙蛋白升高", "肌钙蛋白"), [])
        self.assertEqual(self.flags("肾小球滤过率下降", "肾小球滤过率"), [])

    def test_other_disease_population_is_flagged(self):
        flags = self.flags(
            "非ST 段抬高的稳定性心绞痛患者约30%肌钙蛋白I 升高", "肌钙蛋白I",
            disease="急性ST段抬高型心肌梗死", own=("STEMI",),
        )
        self.assertEqual(flags, [FLAG_ATTRIBUTION_UNCERTAIN])

    def test_own_population_alias_and_generic_words_are_not_flagged(self):
        stemi = dict(disease="急性ST段抬高型心肌梗死", own=("STEMI",))
        # 当前病种自己的人群
        self.assertEqual(self.flags("急性心肌梗死患者肌钙蛋白升高", "肌钙蛋白", disease="心肌梗死"), [])
        # 「LVEF≤40% 或心力衰竭」是在限定本病种人群里的哪些人，不是另一种病
        self.assertEqual(self.flags("LVEF≤40%或心力衰竭的STEMI患者推荐尽早使用ACEI/ARB", "LVEF", **stemi), [])
        self.assertEqual(self.flags("推荐STEMI患者发病早期行超声心动图检查，评价有无室壁瘤", "心室壁瘤", "exam", "POS", **stemi), [])
        # 泛指的人群、词典里查不到的写法都不算
        self.assertEqual(self.flags("所有STEMI患者均应评估血糖状况", "血糖", **stemi), [])
        self.assertEqual(self.flags("CKD患者长期应用ACEI或ARB有可能导致血钾升高", "血钾", disease="高血压"), [])
        self.assertEqual(self.flags("入选患者均签署知情同意书", "肌钙蛋白", disease="心肌梗死"), [])

    def test_attribution_needs_the_disease_dictionary(self):
        quote = "非ST 段抬高的稳定性心绞痛患者约30%肌钙蛋白I 升高"
        self.assertEqual(self.flags(quote, "肌钙蛋白I", disease="急性心肌梗死", known=None), [])

    def test_kind_mismatch_is_flagged(self):
        flags = standard_quality_flags("相邻两个导联新出现ST段抬高", "ST段抬高", {"kind": "percentile", "percentile": 99}, "exam")
        self.assertEqual(flags, [FLAG_JUDGMENT_KIND_MISMATCH])

if __name__ == "__main__":
    unittest.main()
