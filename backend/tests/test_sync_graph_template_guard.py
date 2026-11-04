"""同步脚本关系清空守卫的回归测试。

事故背景：业务库类定义编辑中（出边先置 VALID_FLAG=-1 再调整）跑
`sync_graph_templates_from_biz_db.py --write`，把本地 tpl_biz_TREATMENT_PALN
的关系整组写空，治疗方案下钻关系随闭包一起消失，且被抽取旧缓存掩盖。
守卫要求：本地已有关系而业务库本次读到 0 条时，跳过该模板的覆盖。
"""

import importlib.util
import json
import sys
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "sync_graph_templates_from_biz_db.py"


def load_script():
    spec = importlib.util.spec_from_file_location("sync_graph_templates", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    sys.modules.setdefault("sync_graph_templates", module)
    spec.loader.exec_module(module)
    return module


def payload_with_rels(codes):
    return {
        "node_classes": [{"classCode": "TREATMENT_PALN", "className": "治疗方案"}],
        "relation_templates": [
            {"relationCode": c, "relationName": c, "sourceClassCode": "TREATMENT_PALN", "targetClassCode": "Drug"}
            for c in codes
        ],
    }


def payload_without_rels():
    return {
        "node_classes": [{"classCode": "TREATMENT_PALN", "className": "治疗方案"}],
        "relation_templates": [],
    }


class RelationWipeGuardTest(unittest.TestCase):
    def setUp(self):
        self.mod = load_script()

    def test_wipe_detected_when_local_has_rels_and_biz_reads_none(self):
        existing = {"tpl_biz_TREATMENT_PALN": json.dumps(payload_with_rels(["TREATMENT_PALN_HAS_DRUG"]), ensure_ascii=False)}
        wiped = self.mod.relation_wipe_guard("tpl_biz_TREATMENT_PALN", payload_without_rels(), existing)
        self.assertEqual(wiped, ["TREATMENT_PALN_HAS_DRUG"])

    def test_no_guard_when_biz_still_has_rels(self):
        existing = {"tpl_biz_TREATMENT_PALN": json.dumps(payload_with_rels(["A"]), ensure_ascii=False)}
        self.assertIsNone(self.mod.relation_wipe_guard("tpl_biz_TREATMENT_PALN", payload_with_rels(["B"]), existing))

    def test_no_guard_when_local_has_no_rels(self):
        existing = {"tpl_biz_TREATMENT_PALN": json.dumps(payload_without_rels(), ensure_ascii=False)}
        self.assertIsNone(self.mod.relation_wipe_guard("tpl_biz_TREATMENT_PALN", payload_without_rels(), existing))

    def test_no_guard_when_template_absent_locally(self):
        self.assertIsNone(self.mod.relation_wipe_guard("tpl_biz_TREATMENT_PALN", payload_without_rels(), {}))

    def test_no_guard_on_corrupt_local_payload(self):
        existing = {"tpl_biz_TREATMENT_PALN": "{not json"}
        self.assertIsNone(self.mod.relation_wipe_guard("tpl_biz_TREATMENT_PALN", payload_without_rels(), existing))


if __name__ == "__main__":
    unittest.main()
