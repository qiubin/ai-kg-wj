# -*- coding: utf-8 -*-
"""业务同义词表 → 本地镜像合并逻辑的回归测试（纯函数，无 IO）。"""
import unittest

from app.services.dict_synonyms import (
    merge_synonyms,
    normalize,
    plan_updates,
    split_synonyms,
)


class SplitSynonymsTest(unittest.TestCase):
    def test_mixed_separators(self):
        self.assertEqual(
            split_synonyms("AMI,心梗，急性心梗、急性心肌梗塞;心机梗塞|MI\n心梗2"),
            ["AMI", "心梗", "急性心梗", "急性心肌梗塞", "心机梗塞", "MI", "心梗2"],
        )

    def test_empty_and_none(self):
        self.assertEqual(split_synonyms(""), [])
        self.assertEqual(split_synonyms(None), [])
        self.assertEqual(split_synonyms(" ,  ,"), [])

    def test_normalize_folds_noise(self):
        self.assertEqual(normalize("CK-MB"), normalize("CK MB"))
        self.assertEqual(normalize("ＣＫ－ＭＢ"), normalize("ck-mb"))


class MergeSynonymsTest(unittest.TestCase):
    def test_appends_and_dedupes(self):
        merged, added = merge_synonyms(["AMI"], ["心梗", "AMI", "ami"])
        self.assertEqual(merged, ["AMI", "心梗"])
        self.assertEqual(added, 1)

    def test_drops_alias_equal_to_term(self):
        merged, added = merge_synonyms([], ["急性心肌梗死", "AMI"], term="急性心肌梗死")
        self.assertEqual(merged, ["AMI"])
        self.assertEqual(added, 1)

    def test_keeps_existing_order(self):
        merged, _ = merge_synonyms(["丙", "甲"], ["乙"])
        self.assertEqual(merged, ["丙", "甲", "乙"])


class PlanUpdatesTest(unittest.TestCase):
    def setUp(self):
        self.local = [
            {"id": "t1", "code": "I21.900", "term": "急性心肌梗死", "synonyms": []},
            {"id": "t2", "code": "D126395", "term": "呋塞米", "synonyms": ["速尿"]},
            {"id": "t3", "code": "", "term": "冠状动脉造影术", "synonyms": []},
        ]

    def test_match_by_code_first(self):
        updates, stats = plan_updates(
            self.local,
            [{"word_key": "急性心肌梗死", "word_value": "AMI,心梗", "dict_code": "I21.900",
              "dict_type": "ICD10_DICT"}],
        )
        self.assertEqual(stats["matched"], 1)
        self.assertEqual(updates[0]["id"], "t1")
        self.assertEqual(updates[0]["synonyms"], ["AMI", "心梗"])
        self.assertEqual(stats["synonyms_added"], 2)

    def test_matches_by_term_when_code_missing(self):
        updates, _ = plan_updates(
            self.local,
            [{"word_key": "冠状动脉造影术", "word_value": "冠脉造影", "dict_code": None,
              "dict_type": "KNOWLEDGE_OPERATION"}],
        )
        self.assertEqual(updates[0]["id"], "t3")

    def test_unmatched_counted_not_raised(self):
        updates, stats = plan_updates(
            self.local,
            [{"word_key": "不存在的词", "word_value": "别名", "dict_code": "X1",
              "dict_type": "ICD10_DICT"}],
        )
        self.assertEqual(updates, [])
        self.assertEqual(stats["unmatched"], 1)

    def test_already_present_alias_not_counted(self):
        updates, stats = plan_updates(
            self.local,
            [{"word_key": "呋塞米", "word_value": "速尿", "dict_code": "D126395",
              "dict_type": "KNOWLEDGE_DRUG"}],
        )
        self.assertEqual(stats["synonyms_added"], 0)
        self.assertEqual(updates[0]["synonyms"], ["速尿"])

    def test_empty_word_value_ignored(self):
        updates, stats = plan_updates(
            self.local,
            [{"word_key": "呋塞米", "word_value": "", "dict_code": "D126395",
              "dict_type": "KNOWLEDGE_DRUG"}],
        )
        self.assertEqual(updates, [])
        self.assertEqual(stats["mapping_rows"], 0)


if __name__ == "__main__":
    unittest.main()
