# -*- coding: utf-8 -*-
"""类 → 字典绑定表（dict_bindings）回归测试。

覆盖迁移口径：
1. 内置种子逐项等价于迁移前 dict_matcher.LABEL_TO_CATEGORY 的 19 条；
2. category → dict_code 与迁移前"词条实际盖到的戳"一致
   （disease→ICD10_DICT、exam_basis/tcm→空串不参与匹配）；
3. 幂等：重复 ensure 不重复插入、不覆盖人工行；
4. 表改动即时生效（按表指纹失效缓存，不用重启）；
5. DictMatcher 不再持有代码常量，码域从表里取。
"""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))

from app.db.database import Database  # noqa: E402
from app.services import dict_bindings  # noqa: E402
from app.services.dict_matcher import DictMatcher  # noqa: E402


class DictBindingsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Database(Path(self.tmp.name) / "bindings.db")
        dict_bindings.invalidate_cache()
        dict_bindings.ensure_table(self.db)
        # 生产默认 2s 节流（热路径省 sqlite 连接）；测试里关掉，改表立即可见。
        self._orig_refresh = dict_bindings._REFRESH_SECONDS
        dict_bindings._REFRESH_SECONDS = 0

    def tearDown(self):
        dict_bindings._REFRESH_SECONDS = self._orig_refresh
        dict_bindings.invalidate_cache()
        self.tmp.cleanup()

    # ---------------------------------------------------------- 种子

    def test_seed_covers_all_legacy_labels(self):
        bindings = dict_bindings.load_bindings(self.db)
        self.assertEqual(len(bindings), len(dict_bindings.BUILTIN_BINDINGS))
        self.assertEqual(set(bindings), set(dict_bindings.BUILTIN_CATEGORIES))

    def test_category_matches_builtin_projection(self):
        self.assertEqual(
            dict_bindings.category_map(self.db),
            dict_bindings.BUILTIN_CATEGORIES,
        )

    def test_key_bindings(self):
        disease = dict_bindings.binding_for(self.db, "Disease")
        self.assertEqual(disease.category, "disease")
        # 生效值是 ICD10_DICT（Disease 节点实际带的码），
        # 不是 dict_identity 里那个 KNOWLEDGE_DISEASE 登记值。
        self.assertEqual(disease.dict_code, "ICD10_DICT")
        self.assertEqual(disease.dict_table, "K_ICD10_DICT")

        lab = dict_bindings.binding_for(self.db, "LabBasis")
        self.assertEqual(
            (lab.category, lab.dict_code, lab.dict_table),
            ("lab_subitem", "KNOWLEDGE_LAB_SUBITEM", "K_LAB_SUBITEM_DICT"),
        )

        # 未配置的类 = 不挂码（治疗方案 / 评估表单 / 人群分层…）
        for unmapped in ("TREATMENT_PALN", "AssessmentScale", "PopulationStratum", "Component"):
            self.assertIsNone(dict_bindings.binding_for(self.db, unmapped), unmapped)

    def test_complication_anchors_to_disease_domain(self):
        """Complication 迁移前就在 LABEL_TO_CATEGORY 里（挂 ICD10 码），保持。"""
        binding = dict_bindings.binding_for(self.db, "Complication")
        self.assertIsNotNone(binding)
        self.assertEqual((binding.category, binding.dict_code), ("disease", "ICD10_DICT"))

    # ------------------------------------------- category → dict_code

    def test_category_dict_code(self):
        codes = dict_bindings.category_dict_code(self.db)
        self.assertEqual(codes["disease"], "ICD10_DICT")
        self.assertEqual(codes["symptom"], "KNOWLEDGE_SYMPTOM")
        self.assertEqual(codes["lab_subitem"], "KNOWLEDGE_LAB_SUBITEM")
        self.assertEqual(codes["procedure"], "KNOWLEDGE_OPERATION")
        # 中医暂时使用业务库 K_KNOWLEDGE TYPE=24 参与 AC 挂码
        self.assertEqual(codes["tcm"], "TCM_KNOWLEDGE")
        # 本地所见字典走 ExamBasisDict 精确归一，不进 AC 自动机
        self.assertEqual(codes["exam_basis"], "")

    def test_matchable_flag(self):
        self.assertTrue(dict_bindings.binding_for(self.db, "Drug").matchable)
        self.assertFalse(dict_bindings.binding_for(self.db, "ExamBasis").matchable)
        tcm = dict_bindings.binding_for(self.db, "TcmPrescription")
        self.assertTrue(tcm.matchable)
        self.assertEqual(tcm.dict_code, "TCM_KNOWLEDGE")
        self.assertEqual(tcm.dict_table, "K_KNOWLEDGE")
        self.assertEqual(tcm.source_kind, "oracle_knowledge")
        self.assertEqual(tcm.sync_mode, "best_effort")

    def test_create_binding_inherits_category_and_never_wipes_siblings(self):
        """新增类绑定归入已有 category 时自动继承字典，绝不清空同类别兄弟行。"""
        binding, affected = dict_bindings.upsert_binding(self.db, "DiseaseSubtype", category="disease")
        self.assertEqual(binding.dict_code, "ICD10_DICT")
        self.assertEqual(binding.dict_table, "K_ICD10_DICT")
        self.assertEqual(affected, 0)
        self.assertEqual(dict_bindings.binding_for(self.db, "Disease").dict_code, "ICD10_DICT")

        # 即便新增时误传空串 dict_code=''，也不得把 disease 类别清空
        binding2, affected2 = dict_bindings.upsert_binding(
            self.db, "DiseaseVariant", category="disease", dict_code=""
        )
        self.assertEqual(binding2.dict_code, "ICD10_DICT")
        self.assertEqual(affected2, 0)
        self.assertEqual(dict_bindings.binding_for(self.db, "Disease").dict_code, "ICD10_DICT")

    def test_tcm_legacy_empty_row_auto_migrated_on_seed(self):
        """老库里 TcmPrescription.dict_code='' 的内置行重跑建表初始化后自动升为 TCM_KNOWLEDGE。"""
        with self.db.connect() as conn:
            conn.execute(
                "UPDATE dict_bindings SET dict_code = '', dict_table = '', dict_name = '' "
                "WHERE class_code = 'TcmPrescription'"
            )
        dict_bindings.invalidate_cache()
        dict_bindings._create_and_seed(self.db)
        dict_bindings.invalidate_cache()
        tcm = dict_bindings.binding_for(self.db, "TcmPrescription")
        self.assertEqual(tcm.dict_code, "TCM_KNOWLEDGE")
        self.assertEqual(tcm.dict_table, "K_KNOWLEDGE")

    def test_sync_resolve_dict_identity_for_all_bound_classes_and_tcm(self):
        """BusinessSyncService 统一按 dict_bindings + dict_sources 查回全部绑定类与中医 K_KNOWLEDGE TYPE=24 的 DICT_ID。"""
        from app.core.config import Settings
        from app.services.business_sync_service import BusinessSyncService

        root = Path(self.tmp.name)
        settings = Settings(
            _env_file=None, data_dir=root, sqlite_path=self.db.path,
            upload_dir=root / "u", parsed_dir=root / "p",
        )
        sync_svc = BusinessSyncService(self.db, settings)

        class _FakeCur:
            def __init__(self, row):
                self.row = row
                self.calls = []

            def execute(self, sql, params=None):
                self.calls.append((sql, params))

            def fetchone(self):
                return self.row

        # 1) 药品节点（非强契约类）：有码即查 K_DRUG_DICT 写 DICT_ID
        cur_drug = _FakeCur(("DRUG_ID_1", "阿司匹林肠溶片"))
        res_drug = sync_svc._resolve_dict_identity(cur_drug, {"label": "Drug", "dict_term_code": "D001"})
        self.assertEqual(res_drug, ("DRUG_ID_1", "阿司匹林肠溶片"))
        self.assertIn("zycdss.K_DRUG_DICT", cur_drug.calls[0][0])

        # 2) 中医方剂节点：有码即查 K_KNOWLEDGE WHERE ID = :1 AND TYPE = '24'
        cur_tcm = _FakeCur(("TCM_ROW_99", "血府逐瘀汤"))
        res_tcm = sync_svc._resolve_dict_identity(cur_tcm, {"label": "TcmPrescription", "dict_term_code": "TCM_ROW_99"})
        self.assertEqual(res_tcm, ("TCM_ROW_99", "血府逐瘀汤"))
        self.assertIn("zycdss.K_KNOWLEDGE", cur_tcm.calls[0][0])
        self.assertIn("TYPE = :2", cur_tcm.calls[0][0])
        self.assertEqual(cur_tcm.calls[0][1], ("TCM_ROW_99", "24"))

        # 3) 非强契约类无码：不发 Oracle 查询，返回 None（不阻断同步）
        cur_empty = _FakeCur(None)
        self.assertIsNone(sync_svc._resolve_dict_identity(cur_empty, {"label": "Drug", "dict_term_code": ""}))
        self.assertEqual(cur_empty.calls, [])

        # 4) 强契约类（Disease）无码：返回 ("", "") 由 sync_graph 拒推
        self.assertEqual(sync_svc._resolve_dict_identity(cur_empty, {"label": "Disease", "dict_term_code": ""}), ("", ""))

    # ---------------------------------------------------------- 幂等

    def test_reseed_is_idempotent_and_keeps_edits(self):
        with self.db.connect() as conn:
            conn.execute(
                "UPDATE dict_bindings SET dict_name = '人工改名', updated_at = 'x' "
                "WHERE class_code = 'Drug'"
            )
            conn.execute(
                "INSERT INTO dict_bindings(class_code, category, dict_code, dict_table, "
                "dict_name, dict_seq, source, enabled, created_at, updated_at) "
                "VALUES ('Herb', 'tcm', '', '', '', '', 'user', 1, 'x', 'x')"
            )
        dict_bindings.invalidate_cache()
        # 再跑一次初始化（模拟进程重启后的 ensure）
        dict_bindings._create_and_seed(self.db)
        dict_bindings.invalidate_cache()

        bindings = dict_bindings.load_bindings(self.db)
        self.assertEqual(len(bindings), len(dict_bindings.BUILTIN_BINDINGS) + 1)
        self.assertEqual(bindings["Drug"].dict_name, "人工改名")   # 人工值不被种子覆盖
        self.assertEqual(bindings["Herb"].source, "user")          # 自建行不丢

    def test_table_change_takes_effect_without_restart(self):
        self.assertEqual(dict_bindings.binding_for(self.db, "Symptom").dict_code, "KNOWLEDGE_SYMPTOM")
        with self.db.connect() as conn:
            conn.execute(
                "UPDATE dict_bindings SET dict_code = '', updated_at = 'changed' "
                "WHERE class_code = 'Symptom'"
            )
        # 不调 invalidate_cache：模拟页面改绑后在不重启的进程里生效
        self.assertEqual(dict_bindings.binding_for(self.db, "Symptom").dict_code, "")
        # 该 category 的所有类都清空 dict_code → 词条退出匹配（空串口径）
        self.assertEqual(dict_bindings.category_dict_code(self.db)["symptom"], "")

    def test_disabled_binding_is_not_codable(self):
        with self.db.connect() as conn:
            conn.execute(
                "UPDATE dict_bindings SET enabled = 0, updated_at = 'off' "
                "WHERE class_code = 'Drug'"
            )
        self.assertIsNone(dict_bindings.binding_for(self.db, "Drug"))
        self.assertNotIn("Drug", dict_bindings.category_map(self.db))


class MatcherUsesTableTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Database(Path(self.tmp.name) / "matcher.db")
        dict_bindings.invalidate_cache()
        self._orig_refresh = dict_bindings._REFRESH_SECONDS
        dict_bindings._REFRESH_SECONDS = 0

    def tearDown(self):
        dict_bindings._REFRESH_SECONDS = self._orig_refresh
        dict_bindings.invalidate_cache()
        self.tmp.cleanup()

    def test_no_code_constant_left(self):
        """迁移后不允许再出现代码常量（否则表和常量又会漂）。"""
        self.assertFalse(hasattr(DictMatcher, "LABEL_TO_CATEGORY"))

    def test_matcher_categories_come_from_table(self):
        matcher = DictMatcher(self.db)
        self.assertEqual(matcher._categories()["LabBasis"], "lab_subitem")
        with self.db.connect() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO dict_bindings(class_code, category, dict_code, "
                "dict_table, dict_name, dict_seq, source, enabled, created_at, updated_at) "
                "VALUES ('TREATMENT_PALN', 'treatment', 'KNOWLEDGE_TREATMENT', '', '', '', 'user', 1, 'x', 'x')"
            )
        # 新增一个类的绑定，matcher 立即认得（加类不改代码）
        self.assertEqual(matcher._categories()["TREATMENT_PALN"], "treatment")

    def test_unmapped_label_gets_no_category(self):
        matcher = DictMatcher(self.db)
        self.assertIsNone(matcher._categories().get("Component"))
        self.assertIsNone(matcher._categories().get("VITAL_SIGNS"))


if __name__ == "__main__":
    unittest.main()
