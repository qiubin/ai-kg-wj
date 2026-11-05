"""字典归名 / 缩写归并的行为回归。

背景：同义词只解决"能不能挂上码"，节点名仍是原文写法（STEMI、替格瑞洛、
溶栓治疗…）。落库前按字典标准名收敛，并修掉缩写归并把父类折进亚型的 bug。
"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from app.core.config import Settings
from app.db.database import Database
from app.services.dict_matcher import DictMatch
from app.services.knowledge_center_service import KnowledgeCenterService


def make_service(root: str) -> KnowledgeCenterService:
    settings = Settings(
        data_dir=Path(root),
        upload_dir=Path(root) / "uploads",
        parsed_dir=Path(root) / "parsed",
        sqlite_path=Path(root) / "sqlite" / "test.db",
    )
    settings.ensure_dirs()
    return KnowledgeCenterService(Database(settings.sqlite_path), settings)


class CanonicalNameTest(unittest.TestCase):
    def test_renames_to_standard_term_and_keeps_alias(self):
        with tempfile.TemporaryDirectory() as tmp:
            service = make_service(tmp)
            nodes = [
                {"label": "Disease", "name": "STEMI", "properties": {}},
                {"label": "Disease", "name": "心肌梗死", "properties": {}},
            ]
            matches = {
                "Disease|STEMI": DictMatch(
                    name="STEMI", matched=True, exact=True, dict_code="ICD10_DICT",
                    term_code="I21.300x004", standard_term="急性ST段抬高型心肌梗死",
                ),
            }
            entity_info = {("Disease", "STEMI"): {"evidence": "STEMI 溶栓"}}
            name_redirect: dict[str, str] = {}
            name_label = {"STEMI": "Disease", "心肌梗死": "Disease"}

            renamed = service._canonicalize_dict_names(
                nodes, matches, entity_info, name_redirect, name_label)

            self.assertEqual(renamed, [("STEMI", "急性ST段抬高型心肌梗死")])
            self.assertEqual(nodes[0]["name"], "急性ST段抬高型心肌梗死")
            # 原名进别名、键迁移（后续挂码/证据查找靠它）
            self.assertIn("STEMI", entity_info[("Disease", "急性ST段抬高型心肌梗死")]["merged_aliases"])
            self.assertIn("Disease|急性ST段抬高型心肌梗死", matches)
            self.assertEqual(name_redirect["STEMI"], "急性ST段抬高型心肌梗死")
            self.assertEqual(name_label["急性ST段抬高型心肌梗死"], "Disease")
            # 不同码的父类不动
            self.assertEqual(nodes[1]["name"], "心肌梗死")

    def test_rename_when_other_label_holds_name(self):
        """别的标签占着同名不该拦住改名：AMI(Disease) → 急性心肌梗死(Complication 同名)。"""
        with tempfile.TemporaryDirectory() as tmp:
            service = make_service(tmp)
            nodes = [
                {"label": "Disease", "name": "AMI", "properties": {}},
                {"label": "Complication", "name": "急性心肌梗死", "properties": {"evidence_text": "x"}},
            ]
            matches = {
                "Disease|AMI": DictMatch(
                    name="AMI", matched=True, exact=True, dict_code="ICD10_DICT",
                    term_code="I21.900", standard_term="急性心肌梗死",
                ),
            }
            renamed = service._canonicalize_dict_names(
                nodes, matches, {}, {}, {"AMI": "Disease", "急性心肌梗死": "Complication"})
            self.assertEqual(renamed, [("AMI", "急性心肌梗死")])
            # 归名后同名 → 折叠，Disease 优先，属性并入
            folded = service._fold_same_name_nodes(nodes)
            self.assertEqual(len(folded), 1)
            self.assertEqual(folded[0]["label"], "Disease")
            self.assertEqual(folded[0]["properties"].get("evidence_text"), "x")

    def test_same_label_holder_blocks_rename(self):
        """同标签已有同名但不同码：不抢名字。"""
        with tempfile.TemporaryDirectory() as tmp:
            service = make_service(tmp)
            nodes = [
                {"label": "Disease", "name": "AMI", "properties": {}},
                {"label": "Disease", "name": "急性心肌梗死", "properties": {}},
            ]
            matches = {
                "Disease|AMI": DictMatch(
                    name="AMI", matched=True, exact=True, dict_code="ICD10_DICT",
                    term_code="I21.900", standard_term="急性心肌梗死",
                ),
            }
            renamed = service._canonicalize_dict_names(
                nodes, matches, {}, {}, {"AMI": "Disease", "急性心肌梗死": "Disease"})
            self.assertEqual(renamed, [])
            self.assertEqual(nodes[0]["name"], "AMI")

    def test_skips_non_codable_label(self):
        """依据类没有字典身份，跨字典命中的码不能拿来改名（ST段抬高 ≠ NSTEMI）。"""
        with tempfile.TemporaryDirectory() as tmp:
            service = make_service(tmp)
            nodes = [{"label": "ExamBasis", "name": "ST段抬高", "properties": {}}]
            matches = {
                "ExamBasis|ST段抬高": DictMatch(
                    name="ST段抬高", matched=True, exact=False, dict_code="ICD10_DICT",
                    term_code="I21.401", standard_term="急性非ST段抬高型心肌梗死",
                ),
            }
            renamed = service._canonicalize_dict_names(
                nodes, matches, {}, {}, {"ST段抬高": "ExamBasis"})
            self.assertEqual(renamed, [])
            self.assertEqual(nodes[0]["name"], "ST段抬高")

    def test_skips_inexact_match(self):
        """tier2 子串命中只挂码，不改名（尿激酶原→重组人尿激酶原 之外的情况不可控）。"""
        with tempfile.TemporaryDirectory() as tmp:
            service = make_service(tmp)
            nodes = [{"label": "Drug", "name": "尿激酶原", "properties": {}}]
            matches = {
                "Drug|尿激酶原": DictMatch(
                    name="尿激酶原", matched=True, exact=False, dict_code="KNOWLEDGE_DRUG",
                    term_code="D120258", standard_term="重组人尿激酶原",
                ),
            }
            renamed = service._canonicalize_dict_names(
                nodes, matches, {}, {}, {"尿激酶原": "Drug"})
            self.assertEqual(renamed, [])
            self.assertEqual(nodes[0]["name"], "尿激酶原")


class AbbreviationMergeTest(unittest.TestCase):
    def test_truncated_full_name_does_not_fold_parent(self):
        """PDF 空格曾被正则截断成"段抬高型心肌梗死"，后缀命中父类"心肌梗死"。"""
        with tempfile.TemporaryDirectory() as tmp:
            service = make_service(tmp)
            data = {"nodes": [
                {"label": "Disease", "name": "STEMI", "properties": {}},
                {"label": "Disease", "name": "心肌梗死", "properties": {}},
            ], "relationships": []}
            text = "溶栓治疗是急性 ST 段抬高型心肌梗死 （ STEMI ）最重要的救治措施。"
            folded = service._merge_abbreviation_aliases(data, text)
            self.assertEqual(folded, 0, "全称节点不在候选里时，不得把父类心肌梗死并进 STEMI")
            self.assertEqual([n["name"] for n in data["nodes"]], ["STEMI", "心肌梗死"])

    def test_chinese_name_beats_acronym(self):
        """纯 ASCII 缩写永远让位给中文名（旧实现按 Unicode 排序，STEMI 反而赢）。"""
        with tempfile.TemporaryDirectory() as tmp:
            service = make_service(tmp)
            data = {"nodes": [
                {"label": "Disease", "name": "STEMI", "properties": {}},
                {"label": "Disease", "name": "心肌梗死", "properties": {}},
            ], "relationships": []}
            text = "患者为心肌梗死（STEMI）患者。"
            folded = service._merge_abbreviation_aliases(data, text)
            self.assertEqual(folded, 1)
            self.assertEqual(
                [n["name"] for n in data["nodes"]],
                ["心肌梗死", "心肌梗死"],
                "缩写应并入中文名，而不是反过来",
            )


if __name__ == "__main__":
    unittest.main()
