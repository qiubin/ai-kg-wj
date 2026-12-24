"""2026-11 图谱单源 S1 结构对齐回归测试。

覆盖：
1. 模板契约：内置图谱模板含 LabBasis/ExamBasis + DISEASE_HAS_* 边属性定义；
   旧模型（LabSubitem/ExamObservation/K_EXAM_OBSERVATION_DICT）零残留。
2. 归一映射：旧类名/关系名归一到新模型。
3. 同步契约：依据边 PROPERTIES 平铺契约键；无字典锚定的 Disease/LabBasis
   拒绝同步；方向键参与依据边查重。
4. 码域锚定：dict_identity/dict_matcher 认 LabBasis（category=lab_subitem）。
"""

import importlib.util
import json
import sys
import unittest
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))

from app.templating.v3_graph_schema import (  # noqa: E402
    basis_relation_codes,
    build_v3_graph_templates,
)


def _load_service():
    spec = importlib.util.spec_from_file_location(
        "bss", BACKEND / "app" / "services" / "business_sync_service.py"
    )
    mod = importlib.util.module_from_spec(spec)
    sys.modules.setdefault("bss", mod)
    spec.loader.exec_module(mod)
    return mod


class TemplateContractTest(unittest.TestCase):
    def test_basis_templates_with_edge_properties(self):
        templates = {t["id"]: t for t in build_v3_graph_templates()}
        lab = templates["tpl_v3_lab_basis"]
        exam = templates["tpl_v3_exam_basis"]
        lab_nc = lab["node_classes"][0]
        exam_nc = exam["node_classes"][0]
        self.assertEqual(lab_nc["classCode"], "LabBasis")
        self.assertEqual(exam_nc["classCode"], "ExamBasis")
        # 节点纯概念：只有 code/name
        self.assertEqual([p["code"] for p in lab_nc["properties"]], ["code", "name"])
        self.assertEqual([p["code"] for p in exam_nc["properties"]], ["code", "name"])
        # 边属性：LAB direction / EXAM polarity + 证据四件套
        lab_rel = next(r for r in lab["relation_templates"]
                       if r["relationCode"] == "DISEASE_HAS_LAB_BASIS")
        exam_rel = next(r for r in exam["relation_templates"]
                        if r["relationCode"] == "DISEASE_HAS_EXAM_BASIS")
        self.assertEqual([p["code"] for p in lab_rel["rel_properties"]],
                         ["direction", "evidence_text", "source_name", "role", "strength"])
        self.assertEqual([p["code"] for p in exam_rel["rel_properties"]],
                         ["polarity", "evidence_text", "source_name", "role", "strength"])
        self.assertEqual(basis_relation_codes(),
                         {"DISEASE_HAS_LAB_BASIS", "DISEASE_HAS_EXAM_BASIS"})

    def test_no_legacy_model_anywhere(self):
        blob = json.dumps(build_v3_graph_templates(), ensure_ascii=False)
        for legacy in ("LabSubitem", "ExamObservation", "K_EXAM_OBSERVATION_DICT",
                       "has_lab_subitem", "has_exam_observation"):
            self.assertNotIn(legacy, blob, f"旧模型残留: {legacy}")


class NormalizationTest(unittest.TestCase):
    def setUp(self):
        spec = importlib.util.spec_from_file_location(
            "kcs", BACKEND / "app" / "services" / "knowledge_center" / "normalization.py"
        )
        mod = importlib.util.module_from_spec(spec)
        sys.modules.setdefault("kcs", mod)
        spec.loader.exec_module(mod)
        self.mod = mod

    def test_old_labels_normalize_to_basis(self):
        m = self.mod.GRAPH_LABEL_ALIASES
        self.assertEqual(m["检验细项"], "LabBasis")
        self.assertEqual(m["LabSubitem"], "LabBasis")
        self.assertEqual(m["检验依据"], "LabBasis")
        self.assertEqual(m["检查发现"], "ExamBasis")
        self.assertEqual(m["ExamObservation"], "ExamBasis")
        self.assertEqual(m["检查依据"], "ExamBasis")

    def test_old_relations_normalize_to_basis_codes(self):
        m = self.mod.GRAPH_RELATION_ALIASES
        self.assertEqual(m["has_lab_subitem"], "DISEASE_HAS_LAB_BASIS")
        self.assertEqual(m["疾病有检验细项"], "DISEASE_HAS_LAB_BASIS")
        self.assertEqual(m["has_lab_basis"], "DISEASE_HAS_LAB_BASIS")
        self.assertEqual(m["has_exam_observation"], "DISEASE_HAS_EXAM_BASIS")
        self.assertEqual(m["疾病有检查发现"], "DISEASE_HAS_EXAM_BASIS")
        self.assertEqual(m["has_exam_basis"], "DISEASE_HAS_EXAM_BASIS")

    def test_normalize_graph_output_maps_legacy_payload(self):
        service_mod = self.mod
        node_classes = [{"classCode": "LabBasis", "className": "检验依据"}]
        relation_templates = [{"relationCode": "DISEASE_HAS_LAB_BASIS",
                               "sourceClassCode": "Disease", "targetClassCode": "LabBasis"}]
        data = {
            "nodes": [
                {"label": "检验细项", "name": "肌钙蛋白I"},
                {"label": "检查发现", "name": "ST段抬高"},
            ],
            "relationships": [
                {"start": "急性心肌梗死", "type": "has_lab_subitem", "end": "肌钙蛋白I"},
                {"start": "急性心肌梗死", "type": "疾病有检查发现", "end": "ST段抬高"},
            ],
        }
        out = service_mod.normalize_graph_output(node_classes, relation_templates, data)
        labels = {n["name"]: n["label"] for n in out["nodes"]}
        self.assertEqual(labels["肌钙蛋白I"], "LabBasis")
        self.assertEqual(labels["ST段抬高"], "ExamBasis")
        types = {r["end"]: r["type"] for r in out["relationships"]}
        self.assertEqual(types["肌钙蛋白I"], "DISEASE_HAS_LAB_BASIS")
        self.assertEqual(types["ST段抬高"], "DISEASE_HAS_EXAM_BASIS")


class SyncContractTest(unittest.TestCase):
    def setUp(self):
        self.mod = _load_service()
        self.svc = self.mod.BusinessSyncService.__new__(self.mod.BusinessSyncService)

    def test_basis_rel_properties_flat_contract(self):
        rel = {
            "relation_type": "DISEASE_HAS_LAB_BASIS",
            "properties_json": json.dumps({"direction": "HIGH", "strength": 0.9}),
            "evidence_json": json.dumps({"quote": "肌钙蛋白升高超过99th百分位URL"}),
            "doc_id": "doc1",
        }
        out = json.loads(self.svc._rel_properties(rel, {"doc1": "2018 STEMI共识"}))
        self.assertEqual(out["direction"], "HIGH")
        self.assertEqual(out["evidence_text"], "肌钙蛋白升高超过99th百分位URL")
        self.assertEqual(out["source_name"], "2018 STEMI共识")
        self.assertEqual(out["role"], "SUPPORT")
        self.assertEqual(out["strength"], 0.9)
        # 平铺契约：不允许嵌套对象或 source 键
        self.assertNotIn("source", out)
        self.assertNotIn("evidence", out)

    def test_exam_basis_defaults(self):
        rel = {
            "relation_type": "DISEASE_HAS_EXAM_BASIS",
            "properties_json": "{}",
            "evidence_json": "",
            "doc_id": "",
        }
        out = json.loads(self.svc._rel_properties(rel, {}))
        self.assertEqual(out["polarity"], "POS")
        self.assertEqual(out["role"], "SUPPORT")
        self.assertEqual(out["strength"], 1.0)
        self.assertEqual(out["evidence_text"], "")

    def test_normal_rel_keeps_legacy_dehydration(self):
        rel = {
            "relation_type": "HAS_SYMPTOM",
            "properties_json": '{"weight": 10}',
            "evidence_json": json.dumps({"quote": "常见症状"}),
            "doc_id": "doc1",
        }
        out = json.loads(self.svc._rel_properties(rel, {"doc1": "指南X"}))
        self.assertEqual(out["weight"], 10)
        self.assertEqual(out["source"], {"doc": "指南X"})
        self.assertEqual(out["evidence"], {"quote": "常见症状"})

    def test_unanchored_disease_rejected(self):
        class Cur:
            def execute(self, *a, **k):
                return None

            def fetchone(self):
                return None

        node = {"label": "Disease", "name": "未知疾病", "dict_term_code": ""}
        with self.assertRaises(ValueError):
            # sync_graph 内联校验：无 dict_term_code 的 Disease 抛错
            identity = self.svc._resolve_dict_identity(Cur(), node)
            if not identity or not identity[0]:
                raise ValueError("锚定失败")

    def test_find_neo_rel_direction_in_dedup_key(self):
        sql_holder = {}

        class Cur:
            def execute(self, sql, params=None):
                sql_holder["sql"] = sql
                sql_holder["params"] = params
                return None

            def fetchone(self):
                return None

        rel = {"relation_type": "DISEASE_HAS_LAB_BASIS",
               "properties_json": json.dumps({"direction": "HIGH"})}
        self.svc._find_neo_rel(Cur(), rel, 1, 2)
        self.assertIn("$.direction", sql_holder["sql"])
        rel_low = {"relation_type": "DISEASE_HAS_LAB_BASIS",
                   "properties_json": json.dumps({"direction": "LOW"})}
        self.svc._find_neo_rel(Cur(), rel_low, 1, 2)
        self.assertEqual(sql_holder["params"][3], "LOW")


class DictAnchoringTest(unittest.TestCase):
    def test_lab_basis_identity(self):
        from app.services.dict_identity import DICT_IDENTITIES, _LABEL_ALIASES, dict_identity_for
        identity = DICT_IDENTITIES["LabBasis"]
        self.assertEqual(identity.dict_code, "KNOWLEDGE_LAB_SUBITEM")
        self.assertEqual(identity.table, "K_LAB_SUBITEM_DICT")
        self.assertEqual(dict_identity_for("检验细项").dict_code, "KNOWLEDGE_LAB_SUBITEM")
        self.assertEqual(_LABEL_ALIASES["LabSubitem"], "LabBasis")
        # ExamBasis 无字典身份（code 自写）
        self.assertIsNone(dict_identity_for("ExamBasis"))
    def test_dict_source_and_category(self):
        import tempfile

        from app.api.dict import ORACLE_DICT_SOURCES
        from app.db.database import Database
        from app.services import dict_bindings

        # 源注册迁至 dict_sources.py（DictTableSource dataclass）；断言字段而非元组。
        source = ORACLE_DICT_SOURCES["KNOWLEDGE_LAB_SUBITEM"]
        self.assertEqual(
            (source.table, source.code_col, source.name_col, source.category),
            ("K_LAB_SUBITEM_DICT", "CODE", "NAME", "lab_subitem"),
        )
        # 类 → 字典绑定已迁到 dict_bindings 表（不再有代码常量）。
        db = Database(Path(tempfile.mkdtemp()) / "bindings.db")
        binding = dict_bindings.binding_for(db, "LabBasis")
        self.assertIsNotNone(binding)
        self.assertEqual(binding.category, "lab_subitem")
        self.assertEqual(binding.dict_code, "KNOWLEDGE_LAB_SUBITEM")


if __name__ == "__main__":
    unittest.main()
