"""提示词必须跟随模板：类型判定规则里提到的类码只能来自当前模板。

背景：实体识别提示词的「类型判定硬性规则」曾把 ExamItem/Medication/LabItem 写死；
模板换成业务库的 Check/LabCheck/Drug 后，规则会指向不存在的类型，把模型往模板外引
（产出 unknown_type，最终被拒）。这里钉住"规则随模板变化"的行为。
"""

import tempfile
import unittest
from pathlib import Path

from app.core.config import Settings
from app.db.database import Database
from app.services.prompt_service import PromptService


def make_classes(*pairs: tuple[str, str]) -> list[dict[str, str]]:
    return [{"classCode": code, "className": name} for code, name in pairs]


class GraphTypeRulesTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        settings = Settings(
            data_dir=Path(self.tmp.name),
            upload_dir=Path(self.tmp.name) / "uploads",
            parsed_dir=Path(self.tmp.name) / "parsed",
            sqlite_path=Path(self.tmp.name) / "sqlite" / "test.db",
        )
        settings.ensure_dirs()
        self.service = PromptService(Database(settings.sqlite_path))
        self.service.ensure_tables()

    def tearDown(self):
        self.tmp.cleanup()

    def test_rules_follow_business_class_codes(self):
        classes = make_classes(
            ("Disease", "疾病"), ("Symptom", "症状"), ("Drug", "药品项目"),
            ("Check", "检查项目"), ("LabCheck", "检验项目"),
        )
        system, _ = self.service.build_graph_multi_class_identify_prompt(classes, "文档片段")
        self.assertIn("只能归 Drug", system)
        # 2026-11 规则改成带例子的长句（"检查方法/项目（如心电图…）只能归 Check"）。
        # 断言只锁类码、不锁措辞 —— 改文案不该让测试红。
        self.assertIn("只能归 Check", system)
        self.assertIn("只能归 LabCheck", system)
        for absent in ("Medication", "ExamItem", "LabItem"):
            self.assertNotIn(absent, system, f"规则不应提及模板外的类码 {absent}")

    def test_rules_still_work_with_legacy_codes(self):
        classes = make_classes(
            ("Disease", "疾病"), ("Medication", "药品"),
            ("ExamItem", "检查项目"), ("LabItem", "检验项目"),
        )
        system, _ = self.service.build_graph_multi_class_identify_prompt(classes, "文档片段")
        self.assertIn("只能归 Medication", system)
        self.assertIn("只能归 ExamItem", system)
        self.assertIn("只能归 LabItem", system)

    def test_rules_omit_absent_classes(self):
        system, _ = self.service.build_graph_multi_class_identify_prompt(
            make_classes(("Disease", "疾病")), "文档片段"
        )
        self.assertIn("不得归为 Disease", system)
        self.assertIn("模板无症状类型时不要输出这些词", system)
        self.assertNotIn("只能归", system, "没有药品/检查/检验类时不应出现指派规则")

    def test_presence_example_uses_template_codes(self):
        _, prompt = self.service.build_graph_class_presence_prompt(
            make_classes(("Disease", "疾病"), ("Check", "检查项目")), "文档片段"
        )
        self.assertIn('["Disease", "Check"]', prompt)
        self.assertNotIn('"Medication"', prompt)


if __name__ == "__main__":
    unittest.main()
