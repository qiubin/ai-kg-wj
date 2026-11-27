"""Dict matcher tests: automaton build, exact/alias/variant linking."""

from __future__ import annotations

import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from app.db.database import Database
from app.services.dict_matcher import DictMatcher


def _seed(db: Database) -> None:
    with db.connect() as conn:
        conn.execute(
            "CREATE TABLE IF NOT EXISTS nlp_lexicon_terms ("
            "id TEXT PRIMARY KEY, code TEXT NOT NULL DEFAULT '', term TEXT NOT NULL, "
            "synonyms_json TEXT NOT NULL DEFAULT '[]', category TEXT NOT NULL DEFAULT 'disease', "
            "icd_category TEXT NOT NULL DEFAULT '', is_core INTEGER NOT NULL DEFAULT 0, "
            "extra_json TEXT NOT NULL DEFAULT '{}', created_at TEXT NOT NULL, updated_at TEXT NOT NULL)"
        )
        rows = [
            ("t1", "I10", "高血压", ["高血压病", "原发性高血压"], "disease"),
            ("t2", "N18", "慢性肾脏病", ["CKD"], "disease"),
            ("t3", "I20", "心绞痛", ["angina"], "disease"),
            ("t4", "R51", "头痛", [], "symptom"),
        ]
        for rid, code, term, syn, cat in rows:
            conn.execute(
                "INSERT INTO nlp_lexicon_terms(id, code, term, synonyms_json, category, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, datetime('now'), datetime('now'))",
                (rid, code, term, json.dumps(syn), cat),
            )


class DictMatcherTest(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.db = Database(Path(self.tmp.name) / "test.db")
        _seed(self.db)
        self.matcher = DictMatcher(self.db)

    def tearDown(self):
        self.tmp.cleanup()

    def _match(self, name: str, text: str = ""):
        res = self.matcher.match_nodes([{"id": f"x|{name}", "name": name}], text)
        return res[f"x|{name}"]

    def test_whitespace_in_name_and_text_normalized(self):
        """PDF 空格归一：带空格的名称/正文仍能精确锚定与计频。"""
        m = self._match("高 血 压", "高 血 压 是最常见的心血管疾病")
        self.assertTrue(m.matched)
        self.assertTrue(m.exact)
        self.assertEqual(m.term_code, "I10")
        self.assertGreater(m.doc_frequency, 0)

        m = self._match("高血压", "高血压是最常见的心血管疾病")
        self.assertTrue(m.matched)
        self.assertTrue(m.exact)
        self.assertEqual(m.term_code, "I10")
        self.assertEqual(m.dict_code, "ICD10_DICT")

    def test_alias_links_to_standard(self):
        m = self._match("CKD", "慢性肾脏病 CKD")
        self.assertTrue(m.matched)
        self.assertEqual(m.term_code, "N18")
        self.assertEqual(m.standard_term, "慢性肾脏病")

    def test_exact_name_still_links_when_doc_mentions_it(self):
        m = self._match("高血压", "文中多次出现高血压")
        self.assertTrue(m.matched)
        self.assertTrue(m.exact)

    def test_substring_of_longer_term_is_only_a_suggestion(self):
        """「肾脏病」之于「慢性肾脏病」：不自动挂码，只把相近词条作为建议返回（真实数据里约四成是错挂）。"""
        m = self._match("肾脏病", "慢性肾脏病 CKD")
        self.assertFalse(m.matched)
        self.assertEqual([s["term"] for s in m.suggestions], ["慢性肾脏病"])

    def test_unmatched_when_absent(self):
        m = self._match("不存在的病名", "")
        self.assertFalse(m.matched)

    def test_symptom_category_uses_symptom_dict(self):
        m = self._match("头痛", "")
        self.assertTrue(m.matched)
        self.assertEqual(m.dict_code, "KNOWLEDGE_SYMPTOM")

    def test_doc_frequency_recorded(self):
        m = self._match("高血压", "高血压 高血压 高血压")
        self.assertEqual(m.doc_frequency, 3)


if __name__ == "__main__":
    unittest.main()
