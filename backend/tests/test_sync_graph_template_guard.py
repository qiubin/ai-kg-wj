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

    def test_refresh_preserves_local_relationship_properties_including_explicit_removal(self):
        code = "TREATMENT_PALN_HAS_DRUG"
        payload = payload_with_rels([code])
        self.mod.preserve_relation_properties(payload, None)
        self.assertEqual(payload["relation_templates"][0]["rel_properties"][0]["code"], "usage_note")

        for fields in ([{"code": "custom_note", "type": "string"}], []):
            payload["relation_templates"][0]["rel_properties"] = fields
            refreshed = payload_with_rels([code])
            self.mod.preserve_relation_properties(refreshed, json.dumps(payload))
            self.assertEqual(refreshed["relation_templates"][0]["rel_properties"], fields)

    def test_build_maps_sort_remark_and_parent_into_node_class(self):
        classes = {
            "00": ("NODE", "图谱节点标签", 0, "", ""),
            "1": ("Disease", "疾病", 1000, "模板 E01；疾病主类", "00"),
            "2": ("EXAM_PLAN", "检查方案", 106, "", "1"),
        }
        built, dropped = self.mod.build(classes, {}, {})
        self.assertEqual(dropped, {})
        by_code = {
            item[2]["node_classes"][0]["classCode"]: item[2]["node_classes"][0]
            for item in built
        }
        disease = by_code["Disease"]
        self.assertEqual(disease["order"], 1000)
        self.assertEqual(disease["remark"], "模板 E01；疾病主类")
        self.assertEqual(disease["parentClassCode"], "NODE")
        self.assertEqual(disease["parentClassName"], "图谱节点标签")
        # 属性只来自业务库（不再补 name）；业务库没给属性时就是空的
        self.assertEqual(disease["properties"], [])
        exam_plan = by_code["EXAM_PLAN"]
        self.assertEqual(exam_plan["parentClassCode"], "Disease")
        self.assertEqual(exam_plan["parentClassName"], "疾病")

    def test_build_keeps_all_attrs_and_governance_last(self):
        """属性集合与业务库一致；字典/治理字段排最后并标 required=False。"""
        classes = {"1": ("Disease", "疾病", 1000, "", "00")}
        attrs = {
            "1": [
                ("spell", "拼音码", 2),
                ("name", "名称", 1),
                ("auditStatus", "审核状态", 3),
            ]
        }
        built, dropped = self.mod.build(classes, attrs, {})
        self.assertEqual(dropped, {})
        props = built[0][2]["node_classes"][0]["properties"]
        self.assertEqual([p["id"] for p in props], ["name", "spell", "auditStatus"])
        self.assertNotIn("required", props[0])
        self.assertFalse(props[1]["required"])
        self.assertFalse(props[2]["required"])


if __name__ == "__main__":
    unittest.main()
